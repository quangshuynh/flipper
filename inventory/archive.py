"""Taking an item out of stock without selling it, and bringing it back.

An archived item keeps its record, costs, and history. The reason decides what it means for the
books: something thrown away or lost is a loss, something kept for personal use is not, and an item
entered by mistake never counted at all.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from inventory.amounts import clean_text
from inventory.errors import InventoryValidationError
from inventory.events import record_event

if TYPE_CHECKING:
    from inventory.store import InventoryRecord, InventoryStore

ARCHIVE_REASONS: dict[str, str] = {
    "kept": "Kept for my own use",
    "disposed": "Thrown away or recycled",
    "lost": "Lost, stolen, or destroyed",
    "entered_in_error": "Entered by mistake",
    "split": "Split into other items",
    "other": "Other",
}
# Reasons that turn what the item cost into a loss.
WRITE_OFF_REASONS = frozenset({"disposed", "lost"})
REASON_NOT_RECORDED = "Reason not recorded"


def archive_reason_label(reason: str | None) -> str:
    return ARCHIVE_REASONS.get(reason or "", REASON_NOT_RECORDED)


def archive_item(
    store: InventoryStore, inventory_id: str, *, reason: str, note: str | None = None
) -> InventoryRecord:
    """Archive an item, or correct why an archived one left stock.

    Without a ``note``, an archived item keeps the one it has.
    """
    if reason not in ARCHIVE_REASONS:
        raise InventoryValidationError(
            f"archive reason must be one of: {', '.join(ARCHIVE_REASONS)}"
        )
    text = None if note is None else clean_text(note, "note", 500)
    with store.transaction() as connection:
        item = store.item_row(connection, inventory_id)
        at = store.now()
        if item["status"] != "archived":
            store.transition_row(connection, item, "archived", record=False)
        previous = connection.execute(
            "SELECT reason, note FROM item_archives WHERE inventory_internal_id = ?",
            (item["internal_id"],),
        ).fetchone()
        if text is None:
            text = "" if previous is None else previous["note"]
        connection.execute(
            """INSERT INTO item_archives (inventory_internal_id, archived_at, reason, note)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (inventory_internal_id) DO UPDATE SET
                reason = excluded.reason, note = excluded.note""",
            (item["internal_id"], at, reason, text),
        )
        before = previous["reason"] if previous is not None else None
        changes = {"archive_reason": (before, reason)}
        if item["status"] != "archived":
            changes = {"status": (item["status"], "archived"), **changes}
        record_event(
            connection,
            item["internal_id"],
            at=at,
            kind="archived",
            summary=f"Archived: {ARCHIVE_REASONS[reason]}{f' ({text})' if text else ''}",
            changes=changes,
        )
    return store.get(inventory_id)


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
