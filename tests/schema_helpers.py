"""Shared helpers for tests that inspect or imitate an older database schema."""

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
    with monkeypatch.context() as patched:
        patched.setattr(migrations, "MIGRATIONS", older)
        InventoryStore(path).initialize()
    return path
