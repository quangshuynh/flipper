"""Purchases the owner is considering, from the first look to the decision.

A prospect is the manual form of ``deals/manual.py``, typed by the owner and checked by the same
code, but kept in the database. Its asking price is what a seller wants and never becomes a cost:
what was really paid is entered with the purchase and belongs to the inventory item.

Passing on a prospect can be taken back. When it is bought, its comparables move to the new item,
and the prospect stays as a read-only record of what was known before the purchase. Only a purchase
that was entered by mistake is taken back, once its item is archived as that.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from types import MappingProxyType
from typing import TYPE_CHECKING

from deals.categories import DealCategory, normalize_category
from deals.manual import (
    MAX_LOCATION_LENGTH,
    MAX_NOTES_LENGTH,
    MAX_TITLE_LENGTH,
    MAX_URL_LENGTH,
    ManualOpportunity,
    create_manual_opportunity,
    validate_reference_url,
)
from deals.models import SourceIdentity
from hardware.catalog import CATEGORIES
from inventory.amounts import clean_text, parse_usd, required_usd
from inventory.errors import InventoryValidationError, RecordNotFoundError
from inventory.events import record_event

if TYPE_CHECKING:
    from inventory.store import InventoryStore

PROSPECT_FIELDS = (
    "source",
    "title",
    "category",
    "base_price",
    "currency",
    "source_url",
    "location_text",
    "condition",
    "inbound_shipping",
    "notes",
)
WATCHING = "watching"
PASSED = "passed"
BOUGHT = "bought"
PROSPECT_STATUSES: dict[str, str] = {WATCHING: "Watching", PASSED: "Passed", BOUGHT: "Bought"}
PROSPECT_NOTE_MAX = 2_000
PROSPECT_SOURCES: dict[str, str] = {
    SourceIdentity.FACEBOOK_MARKETPLACE.value: "Facebook Marketplace",
    SourceIdentity.EBAY.value: "eBay",
    SourceIdentity.HARDWARESWAP.value: "r/hardwareswap",
    SourceIdentity.MERCARI.value: "Mercari",
    SourceIdentity.SWAPPA.value: "Swappa",
    SourceIdentity.CRAIGSLIST.value: "Craigslist",
    SourceIdentity.LOCAL.value: "Local seller",
    SourceIdentity.ESTATE_SALE.value: "Estate sale",
    SourceIdentity.OTHER.value: "Somewhere else",
}
_ITEM_CATEGORIES = {spec.key: spec.label for spec in CATEGORIES}
# The categories of an item come first. The wider ones after them are for everything else.
PROSPECT_CATEGORIES: dict[str, str] = _ITEM_CATEGORIES | {
    category.slug: category.label for category in DealCategory
}
USD = "USD"


class ProspectNotFoundError(RecordNotFoundError):
    """No prospect has the requested P-number."""


@dataclass(frozen=True)
class ProspectRecord:
    """One possible purchase. ``fields`` always has every name in ``PROSPECT_FIELDS``."""

    internal_id: int
    prospect_id: str
    title: str
    fields: Mapping[str, str]
    status: str
    note: str
    inventory_id: str | None  # the item it became, once it was bought
    bought_on: str | None  # the purchase date of that item, if it is known
    bought_by_mistake: bool  # that item was archived as entered by mistake
    created_at: str
    updated_at: str
    decided_at: str | None  # when the owner entered that it was passed on or bought

    @property
    def research_key(self) -> str:
        """The name under which copies of its research are saved."""
        return research_key(self.prospect_id)

    @property
    def item_category(self) -> str:
        """What it is filed under once it is an item. A wider category does not say, so it is ""."""
        category = self.fields["category"]
        return category if category in _ITEM_CATEGORIES else ""

    def opportunity(self) -> ManualOpportunity:
        """Return the prospect in the form that the deal calculations take."""
        return create_manual_opportunity(dict(self.fields))


def research_key(prospect_id: str) -> str:
    return f"manual:{prospect_id}"


def parse_currency(value: str | None) -> str:
    """Return a three-letter code. A blank is refused, because a guess would mislabel a price."""
    code = (value or "").strip().upper()
    if not re.fullmatch("[A-Z]{3}", code):
        raise InventoryValidationError("currency must be a three-letter code such as USD")
    return code


def parse_source_url(value: str | None) -> str | None:
    """Return a link for the owner to open later. Flipper itself never requests it."""
    text = clean_text(value, "link", MAX_URL_LENGTH)
    try:
        return validate_reference_url(text)
    except ValueError as exc:
        raise InventoryValidationError(
            "the link must start with https:// and contain no user name or password"
        ) from exc


def _plain(cents: int) -> str:
    return str(Decimal(cents).scaleb(-2))


def _json(form: Mapping[str, str]) -> str:
    return json.dumps(form, ensure_ascii=False)


def _category(text: str) -> str:
    """Return the key of an item's category, or the slug of a wider one."""
    if (key := text.casefold()) in _ITEM_CATEGORIES:
        return key
    try:
        return normalize_category(text).slug
    except ValueError as exc:
        raise InventoryValidationError("category must be a recognized deal category") from exc


def _canonical(fields: Mapping[str, str]) -> dict[str, str]:
    """Check the form and return the text to store.

    Amounts become plain numbers and the category its key, so "$1,250" is understood here as it is
    everywhere else, and the stored form always rebuilds the same opportunity.
    """
    form = {name: (fields.get(name) or "").strip() for name in PROSPECT_FIELDS}
    if not form["source"]:
        raise InventoryValidationError("say where you found it")
    category = _category(form["category"])
    shipping = parse_usd(form["inbound_shipping"], "shipping to you")
    form |= {
        "title": clean_text(form["title"], "title", MAX_TITLE_LENGTH),
        "category": category,
        "base_price": _plain(required_usd(form["base_price"], "asking price")),
        "currency": parse_currency(fields.get("currency", USD)),
        "source_url": parse_source_url(form["source_url"]) or "",
        "location_text": clean_text(form["location_text"], "location", MAX_LOCATION_LENGTH),
        "inbound_shipping": "" if shipping is None else _plain(shipping),
        "notes": clean_text(form["notes"], "notes", MAX_NOTES_LENGTH, multiline=True),
    }
    try:
        create_manual_opportunity(form)
    except ValueError as exc:
        raise InventoryValidationError(str(exc)) from exc
    return form


_PROSPECT_SELECT = """SELECT prospects.*, inventory_items.inventory_id,
        inventory_items.acquired_at AS bought_on,
        COALESCE(inventory_items.status = 'archived'
            AND item_archives.reason = 'entered_in_error', 0) AS bought_by_mistake
    FROM prospects
    LEFT JOIN inventory_items ON inventory_items.internal_id = prospects.inventory_internal_id
    LEFT JOIN item_archives
        ON item_archives.inventory_internal_id = prospects.inventory_internal_id"""


def prospect_from(row: sqlite3.Row) -> ProspectRecord:
    return ProspectRecord(
        internal_id=row["internal_id"],
        prospect_id=row["prospect_id"],
        title=row["title"],
        fields=MappingProxyType(json.loads(row["fields_json"])),
        status=row["status"],
        note=row["note"],
        inventory_id=row["inventory_id"],
        bought_on=row["bought_on"],
        bought_by_mistake=bool(row["bought_by_mistake"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        decided_at=row["decided_at"],
    )


def prospect_row(connection: sqlite3.Connection, prospect_id: str) -> sqlite3.Row:
    """Return the stored prospect as the open connection sees it, or raise."""
    row = connection.execute(
        f"{_PROSPECT_SELECT} WHERE prospects.prospect_id = ?", (prospect_id.strip().upper(),)
    ).fetchone()
    if row is None:
        raise ProspectNotFoundError(f"prospect {prospect_id} was not found")
    return row


def prospects_in(
    connection: sqlite3.Connection, *, status: str | None = None
) -> list[ProspectRecord]:
    """Return every prospect, or those with one status, newest first."""
    where, parameters = "", ()
    if status is not None:
        if status not in PROSPECT_STATUSES:
            raise InventoryValidationError(f"status must be one of: {', '.join(PROSPECT_STATUSES)}")
        where, parameters = "WHERE prospects.status = ?", (status,)
    rows = connection.execute(
        f"{_PROSPECT_SELECT} {where} ORDER BY prospects.internal_id DESC", parameters
    ).fetchall()
    return [prospect_from(row) for row in rows]


def unbought_prospect_row(connection: sqlite3.Connection, prospect_id: str) -> sqlite3.Row:
    """Return a prospect that may still be changed, which a bought one may not."""
    row = prospect_row(connection, prospect_id)
    if row["status"] == BOUGHT:
        raise InventoryValidationError(
            f"prospect {row['prospect_id']} was already bought as {row['inventory_id']} and can no "
            "longer be changed"
        )
    return row


def mark_bought(
    connection: sqlite3.Connection, prospect_id: str, *, inventory_internal_id: int, at: str
) -> None:
    """Link a prospect to the item just created from it, inside the caller's transaction.

    The comparables move along, because from now on they are evidence of what the item is worth.
    Saved copies of its research are linked to the item, to compare them with how it turns out.
    Their own dates stay as they were: nobody looked those prices up again. A reason for passing
    on it earlier no longer holds. The caller writes the history event for the new item.
    """
    prospect = unbought_prospect_row(connection, prospect_id)
    connection.execute(
        """UPDATE prospects
        SET status = ?, note = '', inventory_internal_id = ?, decided_at = ?, updated_at = ?
        WHERE internal_id = ?""",
        (BOUGHT, inventory_internal_id, at, at, prospect["internal_id"]),
    )
    connection.execute(
        """UPDATE market_comparables SET prospect_internal_id = NULL, inventory_internal_id = ?
        WHERE prospect_internal_id = ?""",
        (inventory_internal_id, prospect["internal_id"]),
    )
    connection.execute(
        """UPDATE research_snapshots SET inventory_internal_id = ?
        WHERE opportunity_identity = ? AND inventory_internal_id IS NULL""",
        (inventory_internal_id, research_key(prospect["prospect_id"])),
    )


def _take_back(connection: sqlite3.Connection, prospect: sqlite3.Row, *, at: str) -> None:
    """Undo :func:`mark_bought` for an item that was entered by mistake.

    Whatever was found for the item since is about the same product, so all of its prices move back.
    """
    if not prospect["bought_by_mistake"]:
        raise InventoryValidationError(
            f"prospect {prospect['prospect_id']} was already bought as {prospect['inventory_id']}; "
            f"if that was a mistake, archive {prospect['inventory_id']} as entered by mistake first"
        )
    item = prospect["inventory_internal_id"]
    connection.execute(
        """UPDATE prospects
        SET status = ?, inventory_internal_id = NULL, decided_at = NULL, updated_at = ?
        WHERE internal_id = ?""",
        (WATCHING, at, prospect["internal_id"]),
    )
    prices = connection.execute(
        """UPDATE market_comparables SET inventory_internal_id = NULL, prospect_internal_id = ?
        WHERE inventory_internal_id = ?""",
        (prospect["internal_id"], item),
    ).rowcount
    connection.execute(
        """UPDATE research_snapshots SET inventory_internal_id = NULL
        WHERE opportunity_identity = ? AND inventory_internal_id = ?""",
        (research_key(prospect["prospect_id"]), item),
    )
    moved = ", and the prices found moved back to it" if prices else ""
    record_event(
        connection,
        item,
        at=at,
        kind="purchase_taken_back",
        subject_id=prospect["prospect_id"],
        summary=f"{prospect['prospect_id']} is watched again{moved}",
    )


class Prospects:
    """Keeps possible purchases until they are passed on or bought."""

    def __init__(self, store: InventoryStore) -> None:
        self._store = store

    def create(self, fields: Mapping[str, str]) -> ProspectRecord:
        """Start watching a possible purchase. Names outside ``PROSPECT_FIELDS`` are ignored."""
        form = _canonical(fields)
        with self._store.transaction() as connection:
            at = self._store.now()
            prospect_id = self._store.next_identifier(
                connection, "prospect_id_sequence", "P", width=4
            )
            connection.execute(
                """INSERT INTO prospects (
                    prospect_id, title, fields_json, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)""",
                (prospect_id, form["title"], _json(form), WATCHING, at, at),
            )
            return prospect_from(prospect_row(connection, prospect_id))

    def update(self, prospect_id: str, fields: Mapping[str, str]) -> ProspectRecord:
        """Replace the whole form, so an optional field that is left out becomes blank."""
        form = _canonical(fields)
        with self._store.transaction() as connection:
            row = unbought_prospect_row(connection, prospect_id)
            connection.execute(
                "UPDATE prospects SET title = ?, fields_json = ?, updated_at = ? "
                "WHERE internal_id = ?",
                (form["title"], _json(form), self._store.now(), row["internal_id"]),
            )
            return prospect_from(prospect_row(connection, prospect_id))

    def set_status(
        self, prospect_id: str, status: str, *, note: str | None = None
    ) -> ProspectRecord:
        """Pass on a prospect or watch it again. The note stays as it is unless one is given.

        One that was bought can be watched again once its item is archived as entered by mistake.
        """
        if status not in {WATCHING, PASSED}:
            raise InventoryValidationError(
                "status must be watching or passed; recording the purchase is what marks a "
                "prospect as bought"
            )
        text = None if note is None else clean_text(note, "note", PROSPECT_NOTE_MAX, multiline=True)
        with self._store.transaction() as connection:
            at = self._store.now()
            row = prospect_row(connection, prospect_id)
            if status == WATCHING and row["status"] == BOUGHT:
                _take_back(connection, row, at=at)
            row = unbought_prospect_row(connection, prospect_id)
            # Only the first pass sets the date. Changing the note later is not a new decision.
            decided_at = (row["decided_at"] or at) if status == PASSED else None
            connection.execute(
                """UPDATE prospects
                SET status = ?, note = COALESCE(?, note), decided_at = ?, updated_at = ?
                WHERE internal_id = ?""",
                (status, text, decided_at, at, row["internal_id"]),
            )
            return prospect_from(prospect_row(connection, prospect_id))

    def get(self, prospect_id: str) -> ProspectRecord:
        with self._store.reading() as connection:
            return prospect_from(prospect_row(connection, prospect_id))

    def bought_as(self, inventory_internal_id: int) -> ProspectRecord | None:
        """Return the prospect that an item came from, if it came from one."""
        with self._store.reading() as connection:
            row = connection.execute(
                f"{_PROSPECT_SELECT} WHERE prospects.inventory_internal_id = ?",
                (inventory_internal_id,),
            ).fetchone()
        return None if row is None else prospect_from(row)

    def list(self, *, status: str | None = None) -> list[ProspectRecord]:
        """Return every prospect, or those with one status, newest first."""
        with self._store.reading() as connection:
            return prospects_in(connection, status=status)
