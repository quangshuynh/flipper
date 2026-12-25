"""Shared helpers for tests that inspect or imitate an older database schema."""

import sqlite3
from contextlib import closing

from inventory import migrations
from inventory.migrations import CURRENT_SCHEMA_VERSION
from inventory.store import InventoryStore


def all_versions(*, missing=()):
    """Rows expected from ``SELECT version FROM schema_migrations`` once fully migrated."""
    return [
        (version,) for version in range(1, CURRENT_SCHEMA_VERSION + 1) if version not in missing
    ]


def database_at_version(path, version, monkeypatch):
    """Create a genuine older database by running only the migrations up to ``version``.

    Rows must then be inserted with SQL: current mutations expect the current schema.
    """
    older = tuple(entry for entry in migrations.MIGRATIONS if entry[0] <= version)
    # The store applies the first fifteen itself, and leaves out what is marked as applied.
    left_out = [(later,) for later in range(version + 1, migrations.MIGRATIONS[0][0])]
    if left_out:
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(
                "CREATE TABLE schema_migrations "
                "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )
            connection.executemany("INSERT INTO schema_migrations (version) VALUES (?)", left_out)
    with monkeypatch.context() as patched:
        patched.setattr(migrations, "MIGRATIONS", older)
        InventoryStore(path).initialize()
    if left_out:
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.executemany("DELETE FROM schema_migrations WHERE version = ?", left_out)
    return path
