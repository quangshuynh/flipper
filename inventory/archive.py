"""Taking an item out of stock without selling it, and bringing it back.

An archived item keeps its record, costs, and history. The reason decides what it means for the
books: something thrown away or lost is a loss, and so is what a seller did not refund. Something
kept for personal use is no loss, and an item entered by mistake never counted at all.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

from inventory.amounts import clean_text, parse_day, parse_usd
from inventory.costs import write_expense
from inventory.errors import InventoryValidationError
from inventory.events import changed_fields, record_event

if TYPE_CHECKING:
    from inventory.store import InventoryRecord, InventoryStore

ARCHIVE_REASONS: dict[str, str] = {
    "kept": "Kept for my own use",
    "disposed": "Thrown away or recycled",
    "lost": "Lost, stolen, or destroyed",
    "sent_back": "Sent back to the seller",
    "split": "Split into other items",
    "other": "Other",
    "entered_in_error": "Entered by mistake",
}
# Reasons that turn what the item cost, less what was refunded, into a loss.
WRITE_OFF_REASONS = frozenset({"disposed", "lost", "sent_back"})
REASON_NOT_RECORDED = "Reason not recorded"


def archive_reason_label(reason: str | None) -> str:
    return ARCHIVE_REASONS.get(reason or "", REASON_NOT_RECORDED)


def archive_item(
    store: InventoryStore,
    inventory_id: str,
    *,
    reason: str,
    note: str | None = None,
    left_on: str | date | None = None,
    refund: str | Decimal | None = None,
    return_shipping: str | Decimal | None = None,
) -> InventoryRecord:
    """Take an item out of stock without a sale, or correct what was recorded about that.

    ``left_on`` is the day it left, which is today unless another one is given. ``refund`` is what
    the seller paid back for it, and ``return_shipping`` what sending it back cost. Both become
    costs of the item. Sending an item back needs a refund, unless one is among its costs already.
    A correction keeps the note and the day that it does not name.
    """
    if reason not in ARCHIVE_REASONS:
        raise InventoryValidationError(
            f"archive reason must be one of: {', '.join(ARCHIVE_REASONS)}"
        )
    text = None if note is None else clean_text(note, "note", 500)
    day = parse_day(left_on, "the day it left your stock", now=store.now(), required=False)
    refunded = parse_usd(refund, "the refund from the seller")
    sending = parse_usd(return_shipping, "the cost of sending it back")
    with store.transaction() as connection:
        item = store.item_row(connection, inventory_id)
        at = store.now()
        before = _archived_as(connection, item)
        if item["status"] != "archived":
            store.transition_row(connection, item, "archived", record=False)
        if day is None:
            # The purchase can be dated a day ahead of UTC, which is where today comes from.
            day = before["left_on"] or max(at[:10], item["acquired_at"] or "")
        _require_day(connection, item, day)
        if before["reason"] == "sent_back" and (refunded or sending):
            raise InventoryValidationError(
                f"{item['inventory_id']} was sent back already; correct what was refunded among "
                "its costs"
            )
        if refunded:
            write_expense(
                store, connection, item, category="seller_refund", cents=refunded, day=day
            )
        elif refunded is None and reason == "sent_back" and before["reason"] != reason:
            _require_refund(connection, item)
        if sending:
            write_expense(
                store,
                connection,
                item,
                category="other",
                cents=sending,
                day=day,
                note="Sending it back to the seller",
            )
        after = {
            "status": "archived",
            "reason": reason,
            "note": before["note"] or "" if text is None else text,
            "left_on": day,
        }
        changes = changed_fields(before, after)
        if changes:
            # Noon UTC keeps the entered calendar day in every report, which all use the UTC date.
            same_day = day == before["left_on"]
            connection.execute(
                """INSERT INTO item_archives (inventory_internal_id, archived_at, reason, note)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (inventory_internal_id) DO UPDATE SET
                    archived_at = excluded.archived_at, reason = excluded.reason,
                    note = excluded.note""",
                (
                    item["internal_id"],
                    before["archived_at"] if same_day else f"{day}T12:00:00Z",
                    reason,
                    after["note"],
                ),
            )
            aside = f" ({after['note']})" if after["note"] else ""
            record_event(
                connection,
                item["internal_id"],
                at=at,
                kind="archived",
                summary=f"Archived on {day}: {ARCHIVE_REASONS[reason]}{aside}",
                changes={_CHANGE_NAMES[name]: change for name, change in changes.items()},
            )
    return store.get(inventory_id)


_CHANGE_NAMES = {
    "status": "status",
    "reason": "archive_reason",
    "note": "archive_note",
    "left_on": "archived_on",
}


def _archived_as(connection: sqlite3.Connection, item: sqlite3.Row) -> dict[str, str | None]:
    """What is recorded about an item that has left already, or nothing."""
    row = connection.execute(
        "SELECT * FROM item_archives WHERE inventory_internal_id = ?", (item["internal_id"],)
    ).fetchone()
    if row is None or item["status"] != "archived":
        return dict.fromkeys(("reason", "note", "left_on", "archived_at")) | {
            "status": item["status"]
        }
    return {
        "status": "archived",
        "reason": row["reason"],
        "note": row["note"],
        "left_on": row["archived_at"][:10],
        "archived_at": row["archived_at"],
    }


def _require_day(connection: sqlite3.Connection, item: sqlite3.Row, day: str) -> None:
    """Refuse a day on which the owner did not have the item yet, or did not have it back yet."""
    why = ""
    if item["acquired_at"] is not None and day < item["acquired_at"]:
        why = f"you bought it on {item['acquired_at']}"
    back = connection.execute(
        """SELECT sales.sale_id, returned.returned_on
        FROM sale_returns AS returned JOIN sales ON sales.internal_id = returned.sale_internal_id
        WHERE sales.inventory_internal_id = ? AND returned.cancelled_at IS NULL
          AND sales.internal_id NOT IN (SELECT sale_internal_id FROM sale_voids)
          AND returned.returned_on > ?
        ORDER BY returned.returned_on DESC LIMIT 1""",
        (item["internal_id"], day),
    ).fetchone()
    if back is not None:
        why = f"it came back from {back['sale_id']} on {back['returned_on']}"
    if why:
        raise InventoryValidationError(
            f"{item['inventory_id']} cannot have left your stock on {day}, because {why}; "
            "correct one of the two dates"
        )


def _require_refund(connection: sqlite3.Connection, item: sqlite3.Row) -> None:
    """Without the refund, everything the item cost would count as lost."""
    recorded = connection.execute(
        """SELECT 1 FROM item_expenses
        WHERE inventory_internal_id = ? AND category = 'seller_refund' AND voided_at IS NULL""",
        (item["internal_id"],),
    ).fetchone()
    if recorded is None:
        raise InventoryValidationError("enter what the seller paid back, or 0 if nothing came back")


def bring_back(store: InventoryStore, inventory_id: str) -> InventoryRecord:
    """Return an archived item to stock. Its earlier archive reason stays in the history."""
    with store.transaction() as connection:
        item = store.item_row(connection, inventory_id)
        if item["status"] in ("acquired", "listed"):
            raise InventoryValidationError(
                f"{item['inventory_id']} is {item['status']}, not archived"
            )
        store.transition_row(connection, item, "acquired")
    return store.get(inventory_id)
