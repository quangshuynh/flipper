"""The text that sells an item: what a buyer may know, and the wording its owner saved.

:mod:`marketplace.assistant` writes a text from the item's records whenever one is needed. Only what
the owner changed is stored here, once per marketplace, so an unchanged text keeps following the
records. Nothing in this module reaches a marketplace.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date

from hardware.catalog import UnknownCategoryError, category
from inventory.amounts import clean_text
from inventory.details import ItemDetails, ItemDetailsRepository, warranty_state
from inventory.errors import InventoryValidationError
from inventory.events import record_event
from inventory.store import InventoryStore
from marketplace.assistant import (
    Check,
    ListingFacts,
    PlatformDraft,
    checks,
    text_problems,
    undisclosed,
)
from marketplace.listings import MarketplaceListings
from marketplace.platforms import Platform, platform
from marketplace.pricing import ItemPricing

EDITABLE_STATUSES = ("acquired", "listed")
TITLE_MAX = 300
BODY_MAX = 10_000
FLAWS_MAX = 2_000

# Before there was a text for each marketplace, an item had one draft, and it was written for eBay.
_DRAFT_PLATFORM = "ebay"


@dataclass(frozen=True)
class EarlierCondition:
    """The condition in that one draft, and the answer in the item's details that says the same."""

    label: str
    condition: str | None  # None when the owner has to decide between two answers


_DRAFT_CONDITIONS = {
    "new": EarlierCondition("New", "new"),
    "open_box": EarlierCondition("Open box", "open_box"),
    "used": EarlierCondition("Used", None),  # nobody was asked whether it had been tested
    "for_parts": EarlierCondition("For parts or not working", "for_parts"),
}


@dataclass(frozen=True)
class SavedText:
    """The owner's own version of a listing text for one marketplace."""

    platform: str
    title: str
    body: str
    saved_at: str


class ListingTexts:
    """The saved texts of an item, and the flaws that every one of its texts discloses."""

    def __init__(self, store: InventoryStore) -> None:
        self._store = store

    def by_platform(self, inventory_id: str) -> dict[str, SavedText]:
        """Every saved text of an item, the latest one first."""
        item = self._store.get(inventory_id)
        with self._store.reading() as connection:
            return _texts_in(connection, item.internal_id)

    def save(self, inventory_id: str, platform_key: str, *, title: str, body: str) -> SavedText:
        """Keep the owner's version for one marketplace, in place of an earlier one."""
        chosen = platform(platform_key)
        title = clean_text(title, "title", TITLE_MAX)
        body = clean_text(body, "description", BODY_MAX, multiline=True)
        if not title and not body:
            raise InventoryValidationError("write a title or a description first")
        with self._store.transaction() as connection:
            item = self._editable(connection, inventory_id)
            at = self._store.now()
            before = _texts_in(connection, item["internal_id"]).get(chosen.key)
            connection.execute(
                """INSERT INTO listing_platform_texts (
                    inventory_internal_id, platform, title, body, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (inventory_internal_id, platform) DO UPDATE SET
                    title = excluded.title, body = excluded.body,
                    updated_at = excluded.updated_at""",
                (item["internal_id"], chosen.key, title, body, at),
            )
            if before is None or (before.title, before.body) != (title, body):
                record_event(
                    connection,
                    item["internal_id"],
                    at=at,
                    kind="listing_text_saved",
                    summary=f"{_name_of_text(chosen)} saved",
                )
        return SavedText(chosen.key, title, body, at)

    def remove(self, inventory_id: str, platform_key: str) -> None:
        """Go back to the text that follows the item's records."""
        with self._store.transaction() as connection:
            item = self._editable(connection, inventory_id)
            if platform_key not in _texts_in(connection, item["internal_id"]):
                return
            record_event(
                connection,
                item["internal_id"],
                at=self._store.now(),
                kind="listing_text_cleared",
                summary=f"{_name_of_text(platform(platform_key))} cleared, so it follows the "
                "records again",
            )
            connection.execute(
                "DELETE FROM listing_platform_texts "
                "WHERE inventory_internal_id = ? AND platform = ?",
                (item["internal_id"], platform_key),
            )
            if platform_key == _DRAFT_PLATFORM:
                # Otherwise the text from before would show up again.
                connection.execute(
                    "UPDATE listing_drafts SET title = '', description = '' "
                    "WHERE inventory_internal_id = ?",
                    (item["internal_id"],),
                )

    def earlier_condition(self, inventory_id: str) -> EarlierCondition | None:
        """What the draft of an earlier version says, as long as the item has no condition itself.

        It is only offered. Whether it is still right is for the owner to say.
        """
        item = self._store.get(inventory_id)
        details = ItemDetailsRepository(self._store).get(item.inventory_id)
        if details is not None and details.condition is not None:
            return None
        with self._store.reading() as connection:
            draft = _draft(connection, item.internal_id)
        return _DRAFT_CONDITIONS.get(draft["condition"]) if draft is not None else None

    def flaws(self, inventory_id: str) -> str:
        """What the owner recorded as wrong with an item. Empty when nothing was recorded."""
        item = self._store.get(inventory_id)
        with self._store.reading() as connection:
            draft = _draft(connection, item.internal_id)
        return draft["defects"] if draft is not None else ""

    def save_flaws(self, inventory_id: str, flaws: str) -> str:
        """Record the known flaws, one per line, or "None" for an item without any."""
        flaws = clean_text(flaws, "flaws", FLAWS_MAX, multiline=True)
        with self._store.transaction() as connection:
            item = self._editable(connection, inventory_id)
            at = self._store.now()
            draft = _draft(connection, item["internal_id"])
            before = draft["defects"] if draft is not None else ""
            # The time of the row stays: it says when the text of an earlier version was saved.
            connection.execute(
                """INSERT INTO listing_drafts (inventory_internal_id, defects, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT (inventory_internal_id) DO UPDATE SET defects = excluded.defects""",
                (item["internal_id"], flaws, at),
            )
            if flaws != before:
                record_event(
                    connection,
                    item["internal_id"],
                    at=at,
                    kind="flaws_edited",
                    summary=_flaws_changed(before, flaws),
                    changes={"flaws": (before or None, flaws or None)},
                )
        return flaws

    def _editable(self, connection: sqlite3.Connection, inventory_id: str) -> sqlite3.Row:
        item = self._store.item_row(connection, inventory_id)
        if item["status"] not in EDITABLE_STATUSES:
            raise InventoryValidationError(
                f"{item['inventory_id']} is {item['status']}, so its listing text can no longer be "
                "changed"
            )
        return item


def _texts_in(connection: sqlite3.Connection, internal_id: int) -> dict[str, SavedText]:
    """The saved texts as the open connection sees them, the latest one first."""
    draft = _draft(connection, internal_id)
    rows = connection.execute(
        "SELECT * FROM listing_platform_texts WHERE inventory_internal_id = ? "
        "ORDER BY updated_at DESC, platform",
        (internal_id,),
    ).fetchall()
    texts = [
        SavedText(row["platform"], row["title"], row["body"], row["updated_at"]) for row in rows
    ]
    if draft is not None and (draft["title"] or draft["description"]):
        texts.append(
            SavedText(_DRAFT_PLATFORM, draft["title"], draft["description"], draft["updated_at"])
        )
    found: dict[str, SavedText] = {}
    for text in texts:
        found.setdefault(text.platform, text)
    return found


def _name_of_text(chosen: Platform) -> str:
    """What the history calls a text. It never repeats one, because it can never be edited."""
    return "Plain listing text" if chosen.key == "plain" else f"Listing text for {chosen.label}"


def _flaws_changed(before: str, after: str) -> str:
    """Say it in one line, such as "Flaws to disclose: Scuff on the lid (was None)"."""
    now, earlier = ("; ".join(flaws.splitlines()) for flaws in (after, before))
    outcome = f": {now}" if now else " cleared"
    return f"Flaws to disclose{outcome}{f' (was {earlier})' if earlier else ''}"


def _draft(connection: sqlite3.Connection, internal_id: int) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT title, description, condition, defects, updated_at FROM listing_drafts "
        "WHERE inventory_internal_id = ?",
        (internal_id,),
    ).fetchone()


def listing_facts(
    store: InventoryStore,
    inventory_id: str,
    platform_key: str,
    *,
    today: date,
    photo_count: int = 0,
) -> ListingFacts:
    """Collect what a buyer may know about an item.

    What the item cost, where it came from, private notes, and serial numbers are left out here. The
    price is the one that is asked for on this marketplace, or else the planned one.
    """
    record = store.get(inventory_id)
    details = ItemDetailsRepository(store).get(record.inventory_id) or ItemDetails()
    planned = ItemPricing(store).inputs(record.inventory_id)
    price, shipping = planned.asking_price_cents, planned.buyer_shipping_cents
    for listing in MarketplaceListings(store).list(record.inventory_id, active_only=True):
        if listing.platform == platform_key:
            price, shipping = listing.asking_price_cents, listing.buyer_shipping_cents
    try:
        kind, attributes = category(details.category).key, details.attributes
    except UnknownCategoryError:
        kind, attributes = "general", {}
    return ListingFacts(
        title=record.title,
        category=kind,
        brand=details.brand,
        model=details.model,
        part_number=details.part_number,
        attributes=attributes,
        condition=details.condition,
        cosmetic_grade=details.cosmetic_grade,
        condition_notes=details.condition_notes,
        defects=ListingTexts(store).flaws(record.inventory_id),
        included=details.included,
        missing=details.missing,
        warranty=warranty_for_buyers(details, today=today),
        asking_price_cents=price,
        buyer_shipping_cents=shipping,
        photo_count=photo_count,
        quantity=record.quantity,
    )


def text_checks(
    facts: ListingFacts, chosen: Platform, written: PlatformDraft, title: str, body: str
) -> list[Check]:
    """What to settle before posting a text, whether it is the one from the records or edited."""
    found = list(checks(facts, chosen))
    if text_lines(title, body) != text_lines(written.title, written.body):
        # These are about the text that Flipper would write, which is not the one to be posted.
        found = [check for check in found if check.field != "text"]
        found += [Check("required", text, "text") for text in undisclosed(facts, title, body)]
    known = {check.text for check in found}
    found += [
        Check("required", text, "text")
        for text in text_problems(title, body, chosen)
        if text not in known
    ]
    return found


def text_lines(title: str, body: str) -> list[str]:
    """A title and text in the form a browser sends them back, for comparing."""
    return [" ".join(title.split()), *(line.rstrip() for line in body.strip().splitlines())]


def warranty_for_buyers(details: ItemDetails, *, today: date) -> str:
    """One sentence that promises no more than what is recorded. Empty when nothing is."""
    state, _ = warranty_state(details, today=today)
    if state == "none":
        return "No warranty."
    if state == "expired":
        return "The warranty has expired."
    if state != "active":
        return ""
    until = ""
    if details.warranty_expires_on:
        last_day = date.fromisoformat(details.warranty_expires_on)
        until = f" until {last_day:%B} {last_day.day}, {last_day.year}"
    if details.warranty_transferable is None:
        return f"Under warranty{until}. Ask the manufacturer whether it moves to a new owner."
    if details.warranty_transferable:
        return f"Under warranty{until}, and the warranty moves to the new owner."
    return "The remaining warranty does not move to a new owner."
