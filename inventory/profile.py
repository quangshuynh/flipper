"""Whether a database holds the owner's real records or the invented ones of the demonstration.

The answer is stored in the database itself, so it stays true when a file is moved, renamed, or
opened with other settings. Pages use it to say what is on screen, and nothing but a database that
carries the mark is ever replaced by a new demonstration.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

from inventory.errors import InventoryValidationError

if TYPE_CHECKING:
    from inventory.store import InventoryStore

LIVE = "live"
DEMO = "demo"
# Everything the owner enters is one of these or belongs to one of them.
_RECORDS = ("inventory_items", "prospects", "fee_profiles", "research_snapshots")


def is_demo(store: InventoryStore) -> bool:
    """Say whether the store holds invented records that may be deleted at any time."""
    with store.reading() as connection:
        return profile_mode(connection) == DEMO


def require_own_records(store: InventoryStore) -> None:
    """Keep what comes from the owner's eBay account out of a demonstration."""
    if is_demo(store):
        raise InventoryValidationError(
            "This is a demo with example records, so nothing from your eBay account is stored in "
            "it."
        )


def profile_mode(connection: sqlite3.Connection) -> str:
    """Return ``LIVE`` or ``DEMO``. A database that does not say is taken for a real one."""
    row = connection.execute("SELECT mode FROM app_profile WHERE singleton = 1").fetchone()
    return LIVE if row is None else row[0]


def holds_demo(connection: sqlite3.Connection) -> bool:
    """Ask a file of any version as it is. One from before there were demos holds real records."""
    table = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'app_profile'"
    if connection.execute(table).fetchone() is None:
        return False
    marked = connection.execute("SELECT 1 FROM app_profile WHERE mode = ?", (DEMO,))
    return marked.fetchone() is not None


def mark_as_demo(connection: sqlite3.Connection) -> None:
    """Turn a new database into a demonstration, inside the caller's transaction.

    The mark allows the file to be deleted later, so a database that already holds records is
    refused. There is no way back either: invented records never become real ones.
    """
    for table in _RECORDS:
        if connection.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is not None:
            raise InventoryValidationError(
                "only an empty database can become a demo, and this one holds records"
            )
    connection.execute("UPDATE app_profile SET mode = ? WHERE singleton = 1", (DEMO,))
