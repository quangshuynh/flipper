"""The owner's notes about the listings they keep on each marketplace.

Flipper never publishes, changes, or ends anything on a marketplace. A listing here only records
where an item is offered, since when, and for how much, so its price can be followed over time and
nothing stays online unnoticed after the item is gone. The owner makes every real change on the
marketplace itself and notes it here.

An item and its listings change together, in one transaction: a new listing marks an acquired item
as listed, and ending the last one returns it to acquired. Both can be taken back.

A sale closes the listing it came from through the three functions at the end of this module. They
run inside the sale's own transaction and leave the item's status to it.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

from inventory.amounts import (
    clean_text,
    format_money,
    parse_day,
    parse_url,
    parse_usd,
    required_usd,
)
from inventory.errors import InventoryValidationError, RecordNotFoundError
from inventory.events import Change, changed_fields, record_event
from marketplace.channels import channel_key, channel_label, own_ebay_listing

if TYPE_CHECKING:
    from inventory.store import InventoryStore

LISTING_NOTE_MAX = 500
# A price that has stood still for longer than this should be looked at again.
PRICE_REVIEW_DAYS = 30
SOLD = "sold"
# Stored reason -> label. The owner chooses among the first three; only a sale sets "sold".
END_REASONS: dict[str, str] = {
    "ended": "Taken down by me",
    "expired": "Expired",
    "removed": "Removed by the marketplace",
    SOLD: "Sold",
}
_FIELD_LABELS = {
    "url": "URL",
    "buyer_shipping_cents": "buyer shipping",
    "listed_on": "listing date",
    "note": "note",
}


class ListingNotFoundError(RecordNotFoundError):
    """No listing has the requested L-number."""


@dataclass(frozen=True)
class ListingRecord:
    """One listing as the owner noted it. ``buyer_shipping_cents`` is ``None`` while unknown.

    ``sale_internal_id`` is the sale that last closed the listing. It stays when that sale is
    voided, so only ``end_reason`` says whether the listing counts as sold.
    """

    internal_id: int
    listing_id: str
    inventory_internal_id: int
    inventory_id: str
    platform: str
    url: str | None
    asking_price_cents: int
    priced_on: str  # when the current price took effect
    price_kept_on: str | None  # when the owner last looked at it since then, and left it
    buyer_shipping_cents: int | None
    listed_on: str
    ended_on: str | None
    end_reason: str | None
    sale_internal_id: int | None
    note: str
    created_at: str
    updated_at: str

    @property
    def active(self) -> bool:
        return self.ended_on is None

    @property
    def label(self) -> str:
        """The marketplace's display name."""
        return channel_label(self.platform)

    def days_listed(self, today: date) -> int:
        """Whole days since the listing date, counted up to the end date once it has ended."""
        last = today if self.ended_on is None else date.fromisoformat(self.ended_on)
        # A listing dated by a local calendar ahead of UTC can start one day after ``today``.
        return max(0, (last - date.fromisoformat(self.listed_on)).days)

    @property
    def price_decided_on(self) -> str:
        """The day on which the owner last set the price, or looked at it and kept it."""
        return self.price_kept_on or self.priced_on

    def days_at_price(self, today: date) -> int:
        """Whole days since the current price took effect."""
        return max(0, (today - date.fromisoformat(self.priced_on)).days)

    def price_is_old(self, today: date) -> bool:
        """Whether it is time to look at the price again. Keeping it starts the count anew."""
        waited = (today - date.fromisoformat(self.price_decided_on)).days
        return self.active and waited > PRICE_REVIEW_DAYS


@dataclass(frozen=True)
class PricePoint:
    """One asking price and the day it took effect."""

    price_cents: int
    effective_on: str
    recorded_at: str


_LISTING_SELECT = """SELECT listing.*, item.inventory_id,
        (SELECT max(effective_on) FROM listing_prices
          WHERE listing_internal_id = listing.internal_id) AS priced_on
    FROM marketplace_listings AS listing
    JOIN inventory_items AS item ON item.internal_id = listing.inventory_internal_id"""


def _listing(row: sqlite3.Row) -> ListingRecord:
    return ListingRecord(
        internal_id=row["internal_id"],
        listing_id=row["listing_id"],
        inventory_internal_id=row["inventory_internal_id"],
        inventory_id=row["inventory_id"],
        platform=row["platform"],
        url=row["url"],
        asking_price_cents=row["asking_price_cents"],
        priced_on=row["priced_on"],
        price_kept_on=row["price_kept_on"],
        buyer_shipping_cents=row["buyer_shipping_cents"],
        listed_on=row["listed_on"],
        ended_on=row["ended_on"],
        end_reason=row["end_reason"],
        sale_internal_id=row["sale_internal_id"],
        note=row["note"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _select(
    connection: sqlite3.Connection, where: str, *parameters: str | int
) -> list[ListingRecord]:
    rows = connection.execute(
        f"{_LISTING_SELECT} WHERE {where} ORDER BY listing.listed_on, listing.internal_id",
        parameters,
    ).fetchall()
    return [_listing(row) for row in rows]


def listing_in(connection: sqlite3.Connection, listing_id: str) -> ListingRecord:
    """Return one listing as the caller's transaction sees it, or raise."""
    found = _select(connection, "listing.listing_id = ?", listing_id.strip().upper())
    if not found:
        raise ListingNotFoundError(f"listing {listing_id} was not found")
    return found[0]


def platform_key(text: str | None) -> str:
    """Return the marketplace value to store, reporting a bad one like any other bad input."""
    try:
        return channel_key(text or "")
    except ValueError as exc:
        raise InventoryValidationError(str(exc)) from exc


def require_in_stock(item: sqlite3.Row, action: str) -> None:
    """Refuse to offer an item that has left stock, and say how it can come back."""
    if item["status"] == "sold":
        raise InventoryValidationError(
            f"{item['inventory_id']} is sold; void its sale or record a return before {action}"
        )
    if item["status"] == "archived":
        raise InventoryValidationError(
            f"{item['inventory_id']} is archived; bring it back to inventory before {action}"
        )


def _noon(day: str) -> str:
    # Noon UTC keeps the entered calendar day in reports, which all use the UTC date.
    return f"{day}T12:00:00Z"


def _require_active(listing: ListingRecord) -> None:
    if not listing.active:
        raise InventoryValidationError(
            f"listing {listing.listing_id} already ended on {listing.ended_on}; reopen it first if "
            "that was a mistake"
        )


def _active_listings(
    connection: sqlite3.Connection, inventory_internal_id: int
) -> list[ListingRecord]:
    return _select(
        connection,
        "listing.inventory_internal_id = ? AND listing.ended_on IS NULL",
        inventory_internal_id,
    )


def _active_on(
    connection: sqlite3.Connection, inventory_internal_id: int, platform: str
) -> ListingRecord | None:
    """Find an item's active listing on one marketplace. Custom names match in any case."""
    for listing in _active_listings(connection, inventory_internal_id):
        if listing.platform.casefold() == platform.casefold():
            return listing
    return None


def _require_free_marketplace(
    connection: sqlite3.Connection, inventory_internal_id: int, platform: str
) -> None:
    other = _active_on(connection, inventory_internal_id, platform)
    if other is not None:
        raise InventoryValidationError(
            f"marketplace {other.label} already has active listing {other.listing_id} for "
            f"{other.inventory_id}; change that one, or end it first"
        )


def _prices(connection: sqlite3.Connection, listing: ListingRecord) -> list[PricePoint]:
    rows = connection.execute(
        "SELECT * FROM listing_prices WHERE listing_internal_id = ? ORDER BY internal_id",
        (listing.internal_id,),
    ).fetchall()
    return [PricePoint(row["price_cents"], row["effective_on"], row["recorded_at"]) for row in rows]


def _to_price(connection: sqlite3.Connection, listing_id: str, day: str) -> ListingRecord:
    """Return a listing whose price can be decided about on that day, or say why it cannot."""
    listing = listing_in(connection, listing_id)
    _require_active(listing)
    if day < listing.priced_on:
        raise InventoryValidationError(
            f"price date cannot be before {listing.priced_on}, when the current price took effect"
        )
    return listing


def _add_price(
    connection: sqlite3.Connection, listing_internal_id: int, cents: int, day: str, at: str
) -> None:
    connection.execute(
        "INSERT INTO listing_prices (listing_internal_id, price_cents, effective_on, recorded_at) "
        "VALUES (?, ?, ?, ?)",
        (listing_internal_id, cents, day, at),
    )


def _write_end(
    connection: sqlite3.Connection,
    listing: ListingRecord,
    *,
    reason: str | None,
    on: str | None,
    at: str,
    sale_internal_id: int | None = None,
) -> dict[str, Change]:
    """Store why and when a listing ended, or ``None`` for both to reopen it.

    A sale link is replaced by the next sale but never cleared, so restoring a voided sale still
    finds the listing it had closed.
    """
    connection.execute(
        """UPDATE marketplace_listings SET ended_on = ?, end_reason = ?, updated_at = ?,
            sale_internal_id = COALESCE(?, sale_internal_id)
        WHERE internal_id = ?""",
        (on, reason, at, sale_internal_id, listing.internal_id),
    )
    return {"ended_on": (listing.ended_on, on), "end_reason": (listing.end_reason, reason)}


def _record(
    connection: sqlite3.Connection,
    listing: ListingRecord,
    *,
    at: str,
    kind: str,
    summary: str,
    changes: dict[str, Change],
) -> None:
    """Write the one history event of a change. ``status`` in ``changes`` is the item's status."""
    record_event(
        connection,
        listing.inventory_internal_id,
        at=at,
        kind=kind,
        subject_id=listing.listing_id,
        summary=f"{listing.listing_id}: {summary}",
        changes=changes,
    )


def _check_listing_date(connection: sqlite3.Connection, listing: ListingRecord, day: str) -> None:
    """Keep a corrected listing date before everything that happened to the listing later."""
    if listing.ended_on is not None and day > listing.ended_on:
        raise InventoryValidationError(
            f"listing date cannot be after the listing ended on {listing.ended_on}"
        )
    later_prices = _prices(connection, listing)[1:]
    if later_prices and day > later_prices[0].effective_on:
        raise InventoryValidationError(
            f"listing date cannot be after the price change on {later_prices[0].effective_on}"
        )


def _follow_listing_date(connection: sqlite3.Connection, listing: ListingRecord, day: str) -> None:
    """Move the dates that were taken from a listing date which has just been corrected."""
    connection.execute(
        """UPDATE listing_prices SET effective_on = ? WHERE internal_id = (
            SELECT MIN(internal_id) FROM listing_prices WHERE listing_internal_id = ?)""",
        (day, listing.internal_id),
    )
    # The item's listed date moves only if it came from this listing, and never to a later day
    # than another active listing has, because the item has been listed at least since then.
    active = _active_listings(connection, listing.inventory_internal_id)
    since = min([day, *(other.listed_on for other in active)])
    connection.execute(
        "UPDATE inventory_items SET listed_at = ? WHERE internal_id = ? AND listed_at = ?",
        (_noon(since), listing.inventory_internal_id, _noon(listing.listed_on)),
    )


class MarketplaceListings:
    """Reads and changes the recorded listings."""

    def __init__(self, store: InventoryStore) -> None:
        self._store = store

    def start(
        self,
        inventory_id: str,
        *,
        platform: str,
        asking_price: str | Decimal,
        listed_on: str | date,
        url: str = "",
        buyer_shipping: str | Decimal = "",
        note: str = "",
    ) -> ListingRecord:
        """Note that an item is now offered on a marketplace.

        A blank ``buyer_shipping`` stays unknown; 0 says that the buyer pays none. Details about
        buyers do not belong in ``note``.
        """
        key = platform_key(platform)
        price = required_usd(asking_price, "asking price")
        shipping = parse_usd(buyer_shipping, "buyer shipping")
        day = parse_day(listed_on, "listing date", now=self._store.now())
        link = parse_url(url, "listing URL")
        text = clean_text(note, "listing note", LISTING_NOTE_MAX)
        with self._store.transaction() as connection:
            item = self._store.item_row(connection, inventory_id)
            require_in_stock(item, "listing it")
            _require_free_marketplace(connection, item["internal_id"], key)
            at = self._store.now()
            listing_id = self._store.next_identifier(connection, "listing_id_sequence", "L")
            row = connection.execute(
                """INSERT INTO marketplace_listings (
                    listing_id, inventory_internal_id, platform, url, asking_price_cents,
                    buyer_shipping_cents, listed_on, note, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (listing_id, item["internal_id"], key, link, price, shipping, day, text, at, at),
            )
            _add_price(connection, row.lastrowid, price, day, at)
            listing = listing_in(connection, listing_id)
            changes = self._mark_listed(connection, item, listing)
            _record(
                connection,
                listing,
                at=at,
                kind="listing_started",
                summary=f"listed on {listing.label} for {format_money(price)} on {day}",
                changes=changes,
            )
            return listing

    def edit(
        self,
        listing_id: str,
        *,
        url: str,
        buyer_shipping: str | Decimal,
        note: str,
        listed_on: str | date,
    ) -> ListingRecord:
        """Correct what was noted about a listing, also after it has ended.

        The first price took effect on the listing date, and an item's own listed date can come
        from it too. Both follow when that date is corrected.
        """
        facts = {
            "url": parse_url(url, "listing URL"),
            "buyer_shipping_cents": parse_usd(buyer_shipping, "buyer shipping"),
            "listed_on": parse_day(listed_on, "listing date", now=self._store.now()),
            "note": clean_text(note, "listing note", LISTING_NOTE_MAX),
        }
        with self._store.transaction() as connection:
            listing = listing_in(connection, listing_id)
            changes = changed_fields({name: getattr(listing, name) for name in facts}, facts)
            if not changes:
                return listing
            if "listed_on" in changes:
                _check_listing_date(connection, listing, facts["listed_on"])
            at = self._store.now()
            connection.execute(
                """UPDATE marketplace_listings SET url = ?, buyer_shipping_cents = ?,
                    listed_on = ?, note = ?, updated_at = ?
                WHERE internal_id = ?""",
                (*facts.values(), at, listing.internal_id),
            )
            if "listed_on" in changes:
                _follow_listing_date(connection, listing, facts["listed_on"])
            edited = ", ".join(_FIELD_LABELS[name] for name in changes)
            # History can never be edited, so it says that a note changed but not what it said.
            changes.pop("note", None)
            _record(
                connection,
                listing,
                at=at,
                kind="listing_edited",
                summary=f"edited {edited} of the {listing.label} listing",
                changes=changes,
            )
            return listing_in(connection, listing.listing_id)

    def reprice(
        self, listing_id: str, price: str | Decimal, *, effective_on: str | date
    ) -> ListingRecord:
        """Note a new asking price. Earlier prices stay in the price history.

        The same price on a later day means that it was kept.
        """
        cents = required_usd(price, "asking price")
        day = parse_day(effective_on, "price date", now=self._store.now())
        with self._store.transaction() as connection:
            listing = _to_price(connection, listing_id, day)
            if cents == listing.asking_price_cents:
                return self._keep(connection, listing, day)
            at = self._store.now()
            connection.execute(
                "UPDATE marketplace_listings SET asking_price_cents = ?, price_kept_on = NULL, "
                "updated_at = ? WHERE internal_id = ?",
                (cents, at, listing.internal_id),
            )
            _add_price(connection, listing.internal_id, cents, day, at)
            _record(
                connection,
                listing,
                at=at,
                kind="listing_repriced",
                summary=(
                    f"{listing.label} price changed from "
                    f"{format_money(listing.asking_price_cents)} to {format_money(cents)} on {day}"
                ),
                changes={"asking_price_cents": (listing.asking_price_cents, cents)},
            )
            return listing_in(connection, listing.listing_id)

    def keep_price(self, listing_id: str, *, on: str | date) -> ListingRecord:
        """Note that the owner looked at the asking price and leaves it as it is."""
        day = parse_day(on, "price date", now=self._store.now())
        with self._store.transaction() as connection:
            return self._keep(connection, _to_price(connection, listing_id, day), day)

    def _keep(
        self, connection: sqlite3.Connection, listing: ListingRecord, day: str
    ) -> ListingRecord:
        if day <= listing.price_decided_on:
            return listing
        at = self._store.now()
        connection.execute(
            "UPDATE marketplace_listings SET price_kept_on = ?, updated_at = ? "
            "WHERE internal_id = ?",
            (day, at, listing.internal_id),
        )
        _record(
            connection,
            listing,
            at=at,
            kind="listing_price_kept",
            summary=(
                f"{listing.label} price kept at {format_money(listing.asking_price_cents)} on {day}"
            ),
            changes={"price_kept_on": (listing.price_kept_on, day)},
        )
        return listing_in(connection, listing.listing_id)

    def end(self, listing_id: str, *, reason: str, ended_on: str | date) -> ListingRecord:
        """Note that a listing is no longer online and did not lead to a sale.

        Ending the last active listing returns a listed item to acquired. An item linked to an
        eBay listing stays listed, because that listing may still be live.
        """
        if reason == SOLD:
            raise InventoryValidationError(
                "end reason cannot be sold; record the sale instead, which ends the listing it "
                "came from"
            )
        if reason not in END_REASONS:
            choices = ", ".join(key for key in END_REASONS if key != SOLD)
            raise InventoryValidationError(f"end reason must be one of: {choices}")
        day = parse_day(ended_on, "end date", now=self._store.now())
        with self._store.transaction() as connection:
            listing = listing_in(connection, listing_id)
            _require_active(listing)
            # Price changes are not checked: a wrongly dated one cannot be corrected afterwards,
            # so it must not stand in the way of the real end date.
            if day < listing.listed_on:
                raise InventoryValidationError(
                    f"end date cannot be before the listing date {listing.listed_on}"
                )
            item = self._store.item_row(connection, listing.inventory_id)
            at = self._store.now()
            changes = _write_end(connection, listing, reason=reason, on=day, at=at)
            if (
                item["status"] == "listed"
                and not own_ebay_listing(item["marketplace"], item["marketplace_item_id"])
                and not _active_listings(connection, item["internal_id"])
            ):
                self._store.transition_row(connection, item, "acquired", record=False)
                changes["status"] = ("listed", "acquired")
            _record(
                connection,
                listing,
                at=at,
                kind="listing_ended",
                summary=f"{listing.label} listing {reason} on {day}",
                changes=changes,
            )
            return listing_in(connection, listing.listing_id)

    def reopen(self, listing_id: str) -> ListingRecord:
        """Take back an end that was noted by mistake, and mark the item as listed again."""
        with self._store.transaction() as connection:
            listing = listing_in(connection, listing_id)
            if listing.active:
                raise InventoryValidationError(f"listing {listing.listing_id} is still active")
            item = self._store.item_row(connection, listing.inventory_id)
            require_in_stock(item, f"reopening listing {listing.listing_id}")
            _require_free_marketplace(connection, item["internal_id"], listing.platform)
            at = self._store.now()
            changes = _write_end(connection, listing, reason=None, on=None, at=at)
            changes.update(self._mark_listed(connection, item, listing))
            _record(
                connection,
                listing,
                at=at,
                kind="listing_reopened",
                summary=f"{listing.label} listing reopened",
                changes=changes,
            )
            return listing_in(connection, listing.listing_id)

    def get(self, listing_id: str) -> ListingRecord:
        with self._store.reading() as connection:
            return listing_in(connection, listing_id)

    def prices(self, listing_id: str) -> list[PricePoint]:
        """Every asking price of one listing, oldest first."""
        with self._store.reading() as connection:
            return _prices(connection, listing_in(connection, listing_id))

    def still_online(self) -> list[ListingRecord]:
        """Active listings of items that are sold or archived, for the owner to take down."""
        with self._store.reading() as connection:
            return _select(
                connection, "listing.ended_on IS NULL AND item.status IN ('sold', 'archived')"
            )

    def list(
        self, inventory_id: str | None = None, *, active_only: bool = False
    ) -> list[ListingRecord]:
        """Listings of one item, or of every item, in the order they were listed."""
        where = "listing.ended_on IS NULL" if active_only else "1"
        parameters: tuple[int, ...] = ()
        if inventory_id is not None:
            where += " AND listing.inventory_internal_id = ?"
            parameters = (self._store.get(inventory_id).internal_id,)
        with self._store.reading() as connection:
            return _select(connection, where, *parameters)

    def _mark_listed(
        self, connection: sqlite3.Connection, item: sqlite3.Row, listing: ListingRecord
    ) -> dict[str, Change]:
        """Move an acquired item to listed as of the listing date. Returns its status change."""
        if item["status"] != "acquired":
            return {}
        self._store.transition_row(
            connection,
            item,
            "listed",
            event_timestamp=_noon(listing.listed_on),
            record=False,
        )
        return {"status": ("acquired", "listed")}


def end_for_sale(
    connection: sqlite3.Connection,
    listing_id: str,
    *,
    inventory_internal_id: int,
    sale_internal_id: int,
    sale_id: str,
    on: str,
    at: str,
) -> None:
    """Close the listing an item was sold through. Its other listings stay active."""
    listing = listing_in(connection, listing_id)
    if listing.inventory_internal_id != inventory_internal_id:
        raise InventoryValidationError(
            f"listing {listing.listing_id} belongs to {listing.inventory_id}, not to the item that "
            "was sold"
        )
    _require_active(listing)
    _end_by_sale(connection, listing, sale_internal_id, sale_id, on=on, at=at)


def reopen_for_voided_sale(
    connection: sqlite3.Connection, sale_internal_id: int, *, at: str
) -> None:
    """Reopen what a voided sale had closed, but nothing the owner ended themselves.

    A listing also stays closed when its item has since been listed again on that marketplace. The
    newer listing is the real one then.
    """
    sale_id = _sale_number(connection, sale_internal_id)
    closed = _select(
        connection,
        "listing.sale_internal_id = ? AND listing.end_reason = ?",
        sale_internal_id,
        SOLD,
    )
    for listing in closed:
        if _active_on(connection, listing.inventory_internal_id, listing.platform) is not None:
            continue
        changes = _write_end(connection, listing, reason=None, on=None, at=at)
        _record(
            connection,
            listing,
            at=at,
            kind="listing_reopened",
            summary=f"{listing.label} listing reopened because sale {sale_id} was voided",
            changes=changes,
        )


def end_again_for_restored_sale(
    connection: sqlite3.Connection, sale_internal_id: int, *, on: str, at: str
) -> None:
    """Close the listings of a restored sale again, as far as they are still open."""
    sale_id = _sale_number(connection, sale_internal_id)
    reopened = _select(
        connection,
        "listing.sale_internal_id = ? AND listing.ended_on IS NULL",
        sale_internal_id,
    )
    for listing in reopened:
        _end_by_sale(connection, listing, sale_internal_id, sale_id, on=on, at=at)


def _end_by_sale(
    connection: sqlite3.Connection,
    listing: ListingRecord,
    sale_internal_id: int,
    sale_id: str,
    *,
    on: str,
    at: str,
) -> None:
    # The two dates come from different places, so a sale can appear to precede its listing.
    ended_on = max(on, listing.listed_on)
    changes = _write_end(
        connection, listing, reason=SOLD, on=ended_on, at=at, sale_internal_id=sale_internal_id
    )
    _record(
        connection,
        listing,
        at=at,
        kind="listing_ended",
        summary=f"{listing.label} listing ended on {ended_on} by sale {sale_id}",
        changes=changes,
    )


def _sale_number(connection: sqlite3.Connection, sale_internal_id: int) -> str:
    row = connection.execute(
        "SELECT sale_id FROM sales WHERE internal_id = ?", (sale_internal_id,)
    ).fetchone()
    if row is None:
        raise RecordNotFoundError("the sale of this listing was not found")
    return row["sale_id"]
