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


def _date_check(column: str) -> str:
    return f"length({column}) = 10 AND date({column}) IS {column}"


def _sequence(connection: sqlite3.Connection, table: str) -> None:
    """Create a singleton counter for identifiers that are never reused."""
    connection.execute(
        f"""CREATE TABLE {table} (
            singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
            last_value INTEGER NOT NULL CHECK (last_value >= 0)
        )"""
    )
    connection.execute(f"INSERT INTO {table} (singleton, last_value) VALUES (1, 0)")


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


def _item_costs(connection: sqlite3.Connection) -> None:
    """v17: itemized purchase costs and an expense ledger whose rows are voided, never deleted."""
    connection.execute(
        f"""CREATE TABLE purchase_costs (
            inventory_internal_id INTEGER PRIMARY KEY,
            cost_scope TEXT NOT NULL CHECK (cost_scope IN ('all_in', 'itemized')),
            purchase_tax_cents INTEGER
                CHECK (purchase_tax_cents IS NULL OR purchase_tax_cents >= 0),
            inbound_shipping_cents INTEGER
                CHECK (inbound_shipping_cents IS NULL OR inbound_shipping_cents >= 0),
            updated_at TEXT NOT NULL CHECK ({_timestamp_check("updated_at")}),
            CHECK (
                cost_scope = 'itemized'
                OR (purchase_tax_cents IS NULL AND inbound_shipping_cents IS NULL)
            ),
            FOREIGN KEY (inventory_internal_id) REFERENCES inventory_items(internal_id)
                ON DELETE RESTRICT
        )"""
    )
    _sequence(connection, "expense_id_sequence")
    connection.execute(
        f"""CREATE TABLE item_expenses (
            internal_id INTEGER PRIMARY KEY,
            expense_id TEXT NOT NULL UNIQUE,
            inventory_internal_id INTEGER NOT NULL,
            category TEXT NOT NULL CHECK (length(category) BETWEEN 1 AND 40),
            effect TEXT NOT NULL CHECK (effect IN ('cost', 'credit')),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            incurred_on TEXT NOT NULL CHECK ({_date_check("incurred_on")}),
            note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 500),
            created_at TEXT NOT NULL CHECK ({_timestamp_check("created_at")}),
            voided_at TEXT CHECK (voided_at IS NULL OR ({_timestamp_check("voided_at")})),
            void_reason TEXT NOT NULL DEFAULT '' CHECK (length(void_reason) <= 500),
            FOREIGN KEY (inventory_internal_id) REFERENCES inventory_items(internal_id)
                ON DELETE RESTRICT
        )"""
    )
    connection.execute(
        "CREATE INDEX item_expenses_by_item ON item_expenses (inventory_internal_id)"
    )


MIGRATIONS: tuple[tuple[int, Migration], ...] = (
    (16, _item_history),
    (17, _item_costs),
)

CURRENT_SCHEMA_VERSION = MIGRATIONS[-1][0]


def apply_pending(connection: sqlite3.Connection, applied: set[int]) -> None:
    """Run every migration above that is not in ``applied``, inside the caller's transaction."""
    for version, migrate in MIGRATIONS:
        if version not in applied:
            migrate(connection)
            connection.execute("INSERT INTO schema_migrations (version) VALUES (?)", (version,))
