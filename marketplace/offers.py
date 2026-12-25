"""Offers buyers made on an item, as the owner notes them down.

Flipper never sends, answers, or withdraws an offer on a marketplace. The owner does that there and
notes the outcome here.

An accepted offer is an agreement, not a sale. Nothing has been paid yet, so it changes neither the
item nor the books, and the sale is recorded on its own once the money has arrived.

Who made an offer is not recorded. Buyer names, contact details, and addresses do not belong in the
note, and the note's text is never copied into the item history, which cannot be edited later.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

from inventory.amounts import clean_text, format_money, parse_day, required_usd
from inventory.errors import InventoryValidationError, RecordNotFoundError
from inventory.events import changed_fields, record_event
from marketplace.channels import channel_label
from marketplace.listings import listing_in, platform_key

if TYPE_CHECKING:
    from inventory.store import InventoryStore

OFFER_NOTE_MAX = 500
OFFER_NOTE_LABEL = "offer note (no buyer names, contact details, or addresses)"
OFFER_STATUSES: dict[str, str] = {
    "open": "Open",
    "countered": "Countered",
    "accepted": "Accepted",
    "declined": "Declined",
    "expired": "Expired",
    "withdrawn": "Withdrawn by the buyer",
}
UNDECIDED = ("open", "countered")
DECISIONS = tuple(status for status in OFFER_STATUSES if status not in UNDECIDED)
_FIELD_LABELS = {"amount_cents": "amount", "received_on": "date", "note": "note"}


class OfferNotFoundError(RecordNotFoundError):
    """No offer has the requested O-number."""


@dataclass(frozen=True)
class OfferRecord:
    """One offer as the owner noted it.

    ``decided_on`` is the day of the decision, or of the counter-offer while that one is waiting
    for an answer. ``note`` is free text about the offer itself. Buyer names, contact details, and
    addresses do not belong in it.
    """

    internal_id: int
    offer_id: str
    inventory_internal_id: int
    inventory_id: str
    listing_id: str | None
    platform: str
    amount_cents: int
    status: str
    counter_cents: int | None
    received_on: str
    decided_on: str | None
    note: str
    created_at: str
    updated_at: str
    sale_came_back: bool  # whether the item was sold since the last answer, and returned

    @property
    def label(self) -> str:
        """The marketplace's display name."""
        return channel_label(self.platform)

    @property
    def undecided(self) -> bool:
        return self.status in UNDECIDED

    @property
    def needs_answer(self) -> bool:
        """Whether the owner has to answer. After a counter-offer it is the buyer's turn."""
        return self.status == "open"

    @property
    def agreed_cents(self) -> int | None:
        """The price both sides agreed on, or ``None`` unless the offer was accepted."""
        if self.status != "accepted":
            return None
        return self.amount_cents if self.counter_cents is None else self.counter_cents

    @property
    def awaits_sale(self) -> bool:
        """Whether both sides agreed and the item is still to be paid, as long as it is in stock.

        An offer has done its part once the item was sold. When that sale comes back, the item needs
        a new buyer, and the old agreement says nothing about them.
        """
        return self.status == "accepted" and not self.sale_came_back

    @property
    def is_pending(self) -> bool:
        """Whether something still has to happen, as long as the item is in stock."""
        return self.undecided or self.awaits_sale


# The item was gone between a sale and its return, so an answer from that time belongs to that sale.
# On the day of the return itself, what was noted first decides.
_OFFER_SELECT = """SELECT offer.*, item.inventory_id, listing.listing_id, EXISTS (
        SELECT 1 FROM sales
        JOIN sale_returns AS back
          ON back.sale_internal_id = sales.internal_id AND back.cancelled_at IS NULL
        LEFT JOIN sale_voids ON sale_voids.sale_internal_id = sales.internal_id
        WHERE sales.inventory_internal_id = offer.inventory_internal_id
          AND sale_voids.sale_internal_id IS NULL
          AND (back.returned_on, back.created_at) >= (offer.decided_on, offer.updated_at)
    ) AS sale_came_back
    FROM listing_offers AS offer
    JOIN inventory_items AS item ON item.internal_id = offer.inventory_internal_id
    LEFT JOIN marketplace_listings AS listing
      ON listing.internal_id = offer.listing_internal_id"""


def _offer(row: sqlite3.Row) -> OfferRecord:
    return OfferRecord(
        internal_id=row["internal_id"],
        offer_id=row["offer_id"],
        inventory_internal_id=row["inventory_internal_id"],
        inventory_id=row["inventory_id"],
        listing_id=row["listing_id"],
        platform=row["platform"],
        amount_cents=row["amount_cents"],
        status=row["status"],
        counter_cents=row["counter_cents"],
        received_on=row["received_on"],
        decided_on=row["decided_on"],
        note=row["note"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        sale_came_back=bool(row["sale_came_back"]),
    )


def _offer_in(connection: sqlite3.Connection, offer_id: str) -> OfferRecord:
    row = connection.execute(
        f"{_OFFER_SELECT} WHERE offer.offer_id = ?", (offer_id.strip().upper(),)
    ).fetchone()
    if row is None:
        raise OfferNotFoundError(f"offer {offer_id} was not found")
    return _offer(row)


def _offers_in(
    connection: sqlite3.Connection, where: str, parameters: tuple[int, ...] = ()
) -> list[OfferRecord]:
    """Offers in the order they were received."""
    rows = connection.execute(
        f"{_OFFER_SELECT} WHERE {where} ORDER BY offer.received_on, offer.internal_id", parameters
    )
    return [_offer(row) for row in rows]


def why_over(offer: OfferRecord, item_status: str) -> str:
    """Say why no sale has to follow an accepted offer any more, or nothing if one does."""
    if item_status in ("sold", "archived"):
        return f"{offer.inventory_id} is {'sold already' if item_status == 'sold' else 'archived'}."
    if offer.sale_came_back:
        return f"{offer.inventory_id} was sold and came back since then, so this offer is over."
    return ""


def _amount(value: str | Decimal, label: str) -> int:
    cents = required_usd(value, label)
    if cents == 0:
        raise InventoryValidationError(f"{label} must be more than zero")
    return cents


def _require_undecided(offer: OfferRecord) -> None:
    if not offer.undecided:
        raise InventoryValidationError(
            f"offer {offer.offer_id} is already {offer.status}; reopen it before changing it"
        )


def _require_not_before_receipt(day: str, offer: OfferRecord, label: str) -> None:
    if day < offer.received_on:
        raise InventoryValidationError(
            f"{label} cannot be before the offer was received on {offer.received_on}"
        )


def _require_no_other_accepted(connection: sqlite3.Connection, offer: OfferRecord) -> None:
    accepted = _offers_in(
        connection,
        "offer.status = 'accepted' AND offer.inventory_internal_id = ?",
        (offer.inventory_internal_id,),
    )
    other = next((one for one in accepted if one.awaits_sale), None)
    if other is not None:
        raise InventoryValidationError(
            f"offer {offer.offer_id} cannot be accepted, because {other.offer_id} is "
            f"already accepted for {offer.inventory_id}; reopen that one first"
        )


def _of(offer: OfferRecord) -> str:
    return f"offer of {format_money(offer.amount_cents)}"


class Offers:
    """Reads and changes the recorded offers."""

    def __init__(self, store: InventoryStore) -> None:
        self._store = store

    def require_in_stock(self, inventory_id: str) -> None:
        """Refuse an item that is gone, before anything about a new offer is asked."""
        with self._store.reading() as connection:
            self._require_in_stock(connection, self._store.item_row(connection, inventory_id))

    def _require_in_stock(self, connection: sqlite3.Connection, item: sqlite3.Row) -> None:
        self._store.require_in_stock(connection, item, "recording an offer")

    def receive(
        self,
        inventory_id: str,
        *,
        amount: str | Decimal,
        received_on: str | date,
        platform: str = "",
        listing_id: str = "",
        note: str = "",
    ) -> OfferRecord:
        """Note an offer on an item that is acquired or listed.

        With a ``listing_id`` the marketplace is taken from that listing. Buyer names, contact
        details, and addresses do not belong in ``note``.
        """
        cents = _amount(amount, "offer amount")
        day = parse_day(received_on, "offer date", now=self._store.now())
        text = clean_text(note, OFFER_NOTE_LABEL, OFFER_NOTE_MAX)
        listed_as = (listing_id or "").strip()
        key = "" if listed_as else platform_key(platform)
        with self._store.transaction() as connection:
            item = self._store.item_row(connection, inventory_id)
            self._require_in_stock(connection, item)
            listing = listing_in(connection, listed_as) if listed_as else None
            if listing is not None:
                if listing.inventory_internal_id != item["internal_id"]:
                    raise InventoryValidationError(
                        f"listing {listing.listing_id} belongs to {listing.inventory_id}, not to "
                        f"{item['inventory_id']}"
                    )
                key = listing.platform
            at = self._store.now()
            offer_id = self._store.next_identifier(connection, "offer_id_sequence", "O")
            connection.execute(
                """INSERT INTO listing_offers (
                    offer_id, inventory_internal_id, listing_internal_id, platform, amount_cents,
                    status, received_on, note, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'open', ?, ?, ?, ?)""",
                (
                    offer_id,
                    item["internal_id"],
                    listing.internal_id if listing is not None else None,
                    key,
                    cents,
                    day,
                    text,
                    at,
                    at,
                ),
            )
            record_event(
                connection,
                item["internal_id"],
                at=at,
                kind="offer_received",
                subject_id=offer_id,
                summary=(
                    f"{offer_id}: offer of {format_money(cents)} on {channel_label(key)} received"
                    f" on {day}{f' for {listing.listing_id}' if listing is not None else ''}"
                ),
            )
            return _offer_in(connection, offer_id)

    def counter(
        self, offer_id: str, *, amount: str | Decimal, decided_on: str | date
    ) -> OfferRecord:
        """Note the price asked in return. A new counter-offer replaces the one before it."""
        cents = _amount(amount, "counter-offer amount")
        day = parse_day(decided_on, "counter-offer date", now=self._store.now())
        with self._store.transaction() as connection:
            offer = _offer_in(connection, offer_id)
            _require_undecided(offer)
            item = self._store.item_row(connection, offer.inventory_id)
            self._store.require_in_stock(connection, item, f"countering offer {offer.offer_id}")
            _require_not_before_receipt(day, offer, "counter-offer date")
            return self._change(
                connection,
                offer,
                kind="offer_countered",
                summary=f"{_of(offer)} countered with {format_money(cents)} on {day}",
                status="countered",
                counter_cents=cents,
                decided_on=day,
            )

    def decide(self, offer_id: str, status: str, *, decided_on: str | date) -> OfferRecord:
        """Note how an offer ended. Accepting it records no sale and leaves the item alone.

        An offer can also be decided after its item was sold or archived, because the sale is often
        recorded first and the offers are tidied up later.
        """
        if status not in DECISIONS:
            raise InventoryValidationError(f"decision must be one of: {', '.join(DECISIONS)}")
        day = parse_day(decided_on, "decision date", now=self._store.now())
        with self._store.transaction() as connection:
            offer = _offer_in(connection, offer_id)
            _require_undecided(offer)
            _require_not_before_receipt(day, offer, "decision date")
            if offer.decided_on is not None and day < offer.decided_on:
                raise InventoryValidationError(
                    f"decision date cannot be before the counter-offer on {offer.decided_on}"
                )
            agreed = ""
            if status == "accepted":
                self._require_item_there(connection, offer, day)
                _require_no_other_accepted(connection, offer)
                if offer.counter_cents is not None:
                    agreed = f" at {format_money(offer.counter_cents)}"
            return self._change(
                connection,
                offer,
                kind="offer_decided",
                summary=f"{_of(offer)} {status}{agreed} on {day}",
                status=status,
                decided_on=day,
            )

    def reopen(self, offer_id: str) -> OfferRecord:
        """Take back a decision or a counter-offer: the offer is open again at its own amount."""
        with self._store.transaction() as connection:
            offer = _offer_in(connection, offer_id)
            if offer.status == "open":
                raise InventoryValidationError(f"offer {offer.offer_id} is already open")
            return self._change(
                connection,
                offer,
                kind="offer_reopened",
                summary=f"{_of(offer)} reopened, it was {offer.status}",
                status="open",
                counter_cents=None,
                decided_on=None,
            )

    def edit(
        self, offer_id: str, *, amount: str | Decimal, received_on: str | date, note: str
    ) -> OfferRecord:
        """Correct an undecided offer. The same rule about buyer details applies to ``note``."""
        cents = _amount(amount, "offer amount")
        day = parse_day(received_on, "offer date", now=self._store.now())
        text = clean_text(note, OFFER_NOTE_LABEL, OFFER_NOTE_MAX)
        with self._store.transaction() as connection:
            offer = _offer_in(connection, offer_id)
            _require_undecided(offer)
            if offer.decided_on is not None and day > offer.decided_on:
                raise InventoryValidationError(
                    f"offer date cannot be after the counter-offer on {offer.decided_on}"
                )
            facts = {"amount_cents": cents, "received_on": day, "note": text}
            edited = changed_fields({name: getattr(offer, name) for name in facts}, facts)
            return self._change(
                connection,
                offer,
                kind="offer_edited",
                summary=f"edited {', '.join(_FIELD_LABELS[name] for name in edited)} of the offer",
                **facts,
            )

    def get(self, offer_id: str) -> OfferRecord:
        with self._store.reading() as connection:
            return _offer_in(connection, offer_id)

    def list(self, inventory_id: str | None = None) -> list[OfferRecord]:
        """Offers for one item, or for every item, in the order they were received."""
        return self._of_item(inventory_id, "1")

    def waiting(self, inventory_id: str | None = None) -> list[OfferRecord]:
        """Those that wait for an answer or, once a price is agreed, for the sale.

        Items that are sold or archived are left out: nobody has to answer an offer on something
        that is gone.
        """
        found = self._of_item(
            inventory_id,
            "offer.status IN ('open', 'countered', 'accepted') "
            "AND item.status IN ('acquired', 'listed')",
        )
        return [offer for offer in found if offer.is_pending]

    def _of_item(self, inventory_id: str | None, where: str) -> list[OfferRecord]:
        parameters: tuple[int, ...] = ()
        if inventory_id is not None:
            where += " AND offer.inventory_internal_id = ?"
            parameters = (self._store.get(inventory_id).internal_id,)
        with self._store.reading() as connection:
            return _offers_in(connection, where, parameters)

    def _require_item_there(
        self, connection: sqlite3.Connection, offer: OfferRecord, day: str
    ) -> None:
        """Refuse an agreement from the time between a sale and its return.

        It would count for the sale that came back, and so ask for no sale any more.
        """
        item = offer.inventory_internal_id
        gone = self._store.came_back_after(connection, item, day, until=day)
        if gone:
            raise InventoryValidationError(
                f"{offer.inventory_id} was sold as {gone[0]['sale_id']} then and came back on "
                f"{gone[0]['returned_on']}; enter the day you agreed"
            )

    def _change(
        self,
        connection: sqlite3.Connection,
        offer: OfferRecord,
        *,
        kind: str,
        summary: str,
        **values: str | int | None,
    ) -> OfferRecord:
        """Store new values with their history event. Repeating the stored values does nothing."""
        changes = changed_fields({name: getattr(offer, name) for name in values}, values)
        if not changes:
            return offer
        at = self._store.now()
        assignments = ", ".join(f"{name} = ?" for name in values)
        connection.execute(
            f"UPDATE listing_offers SET {assignments}, updated_at = ? WHERE internal_id = ?",
            (*values.values(), at, offer.internal_id),
        )
        # In the history "status" always means the item's own status, which an offer never changes.
        if "status" in changes:
            changes = {"offer_status": changes.pop("status"), **changes}
        changes.pop("note", None)
        record_event(
            connection,
            offer.inventory_internal_id,
            at=at,
            kind=kind,
            subject_id=offer.offer_id,
            summary=f"{offer.offer_id}: {summary}",
            changes=changes,
        )
        return _offer_in(connection, offer.offer_id)
