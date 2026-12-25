"""Append-only history of what changed on each inventory item, and when.

Every mutation writes its event through :func:`record_event` inside its own transaction, so an
event exists exactly when the change it describes was committed. Events are never edited or
deleted. ``changes`` keeps the previous and new value of each edited field, which is what lets an
edit be undone later.

Serial numbers and buyer details must never be placed in a summary or in ``changes``.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from inventory.store import InventoryStore

SUMMARY_MAX = 500
Scalar = str | int | bool | None
Change = tuple[Scalar, Scalar]


class ItemEventNotFoundError(LookupError):
    """No history event has the requested identifier for this item."""


@dataclass(frozen=True)
class ItemEvent:
    """One committed change. ``changes`` maps a field name to its (previous, new) values."""

    event_id: int
    inventory_internal_id: int
    inventory_id: str
    occurred_at: str
    kind: str
    subject_id: str | None
    summary: str
    changes: Mapping[str, Change] = field(default_factory=dict)
    reverts_event_id: int | None = None
    reverted_by_event_id: int | None = None


def changed_fields(before: Mapping[str, Scalar], after: Mapping[str, Scalar]) -> dict[str, Change]:
    """Return only the fields whose stored value actually differs, in ``after`` order."""
    return {
        name: (before.get(name), value)
        for name, value in after.items()
        if before.get(name) != value
    }


def record_event(
    connection: sqlite3.Connection,
    inventory_internal_id: int,
    *,
    at: str,
    kind: str,
    summary: str,
    subject_id: str | None = None,
    changes: Mapping[str, Change] | None = None,
    reverts_event_id: int | None = None,
) -> int:
    """Append one event inside the caller's transaction and return its identifier."""
    text = " ".join(summary.split())
    if len(text) > SUMMARY_MAX:
        text = text[: SUMMARY_MAX - 1].rstrip() + "…"
    payload = (
        json.dumps(
            {name: list(pair) for name, pair in changes.items()},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        if changes
        else None
    )
    cursor = connection.execute(
        """INSERT INTO item_events (
            inventory_internal_id, occurred_at, kind, subject_id, summary, changes_json,
            reverts_event_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (inventory_internal_id, at, kind, subject_id, text, payload, reverts_event_id),
    )
    event_id = cursor.lastrowid
    assert event_id is not None
    return event_id


_EVENT_SELECT = """SELECT item_events.*, inventory_items.inventory_id,
        (SELECT MIN(undo.event_id) FROM item_events AS undo
          WHERE undo.reverts_event_id = item_events.event_id) AS reverted_by_event_id
    FROM item_events
    JOIN inventory_items ON inventory_items.internal_id = item_events.inventory_internal_id"""


def _event(row: sqlite3.Row) -> ItemEvent:
    stored = json.loads(row["changes_json"]) if row["changes_json"] else {}
    return ItemEvent(
        event_id=row["event_id"],
        inventory_internal_id=row["inventory_internal_id"],
        inventory_id=row["inventory_id"],
        occurred_at=row["occurred_at"],
        kind=row["kind"],
        subject_id=row["subject_id"],
        summary=row["summary"],
        changes={name: (pair[0], pair[1]) for name, pair in stored.items()},
        reverts_event_id=row["reverts_event_id"],
        reverted_by_event_id=row["reverted_by_event_id"],
    )


def events_in(connection: sqlite3.Connection, inventory_internal_id: int) -> list[ItemEvent]:
    """Return one item's events as the open connection sees them, newest first."""
    rows = connection.execute(
        f"{_EVENT_SELECT} WHERE item_events.inventory_internal_id = ? "
        "ORDER BY item_events.event_id DESC",
        (inventory_internal_id,),
    ).fetchall()
    return [_event(row) for row in rows]


class ItemHistory:
    """Read access to recorded item events."""

    def __init__(self, store: InventoryStore) -> None:
        self._store = store

    def list(self, inventory_id: str) -> list[ItemEvent]:
        """Return one item's events, newest first."""
        with self._store.reading() as connection:
            item = self._store.item_row(connection, inventory_id)
            return events_in(connection, item["internal_id"])

    def get(self, inventory_id: str, event_id: int) -> ItemEvent:
        item = self._store.get(inventory_id)
        with self._store.reading() as connection:
            row = connection.execute(
                f"{_EVENT_SELECT} WHERE item_events.inventory_internal_id = ? "
                "AND item_events.event_id = ?",
                (item.internal_id, event_id),
            ).fetchone()
        if row is None:
            raise ItemEventNotFoundError(f"history event {event_id} was not found")
        return _event(row)

    def recent(self, limit: int = 10) -> list[ItemEvent]:
        """Return the newest events across every item."""
        with self._store.reading() as connection:
            rows = connection.execute(
                f"{_EVENT_SELECT} ORDER BY item_events.event_id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [_event(row) for row in rows]
