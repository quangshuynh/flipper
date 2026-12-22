"""Ordered schema migrations from v16 onward.

``InventoryStore.initialize`` applies v1 through v15 itself and then runs every migration listed
here, all inside one transaction. Each migration is append-only: once released it is never edited.
New facts live in side tables that reference ``inventory_items`` or ``sales``, so upgrading never
rebuilds or rewrites a table that already holds a user's records.

Conventions shared by every table below:

- Timestamps are UTC ``YYYY-MM-DDTHH:MM:SSZ`` and dates are ``YYYY-MM-DD``; both are checked.
- USD amounts are exact integer cents. ``NULL`` means unknown and is never treated as zero.
- Human-facing identifiers come from a singleton sequence table and are never reused.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

Migration = Callable[[sqlite3.Connection], None]


def _timestamp_check(column: str) -> str:
    return f"length({column}) = 20 AND substr({column}, 11, 1) = 'T' AND substr({column}, -1) = 'Z'"


def _item_history(connection: sqlite3.Connection) -> None:
    """v16: one append-only event per change to an item, its sales, or their costs."""
    connection.execute(
        f"""CREATE TABLE item_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            inventory_internal_id INTEGER NOT NULL,
            occurred_at TEXT NOT NULL CHECK ({_timestamp_check("occurred_at")}),
            kind TEXT NOT NULL CHECK (length(kind) BETWEEN 1 AND 40),
            subject_id TEXT CHECK (subject_id IS NULL OR length(subject_id) BETWEEN 1 AND 64),
            summary TEXT NOT NULL CHECK (length(summary) BETWEEN 1 AND 500),
            changes_json TEXT CHECK (changes_json IS NULL OR json_valid(changes_json)),
            reverts_event_id INTEGER,
            FOREIGN KEY (inventory_internal_id) REFERENCES inventory_items(internal_id)
                ON DELETE RESTRICT,
            FOREIGN KEY (reverts_event_id) REFERENCES item_events(event_id) ON DELETE RESTRICT
        )"""
    )
    connection.execute(
        "CREATE INDEX item_events_by_item ON item_events (inventory_internal_id, event_id)"
    )
    connection.execute(
        """CREATE TRIGGER item_events_immutable_update BEFORE UPDATE ON item_events
        BEGIN SELECT RAISE(ABORT, 'item history is append-only'); END"""
    )
    connection.execute(
        """CREATE TRIGGER item_events_immutable_delete BEFORE DELETE ON item_events
        BEGIN SELECT RAISE(ABORT, 'item history is append-only'); END"""
    )


MIGRATIONS: tuple[tuple[int, Migration], ...] = ((16, _item_history),)

CURRENT_SCHEMA_VERSION = MIGRATIONS[-1][0]


def apply_pending(connection: sqlite3.Connection, applied: set[int]) -> None:
    """Run every migration above that is not in ``applied``, inside the caller's transaction."""
    for version, migrate in MIGRATIONS:
        if version not in applied:
            migrate(connection)
            connection.execute("INSERT INTO schema_migrations (version) VALUES (?)", (version,))
