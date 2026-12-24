"""The copy of a database that is kept before an upgrade changes it.

An older Flipper refuses a database that a newer one has upgraded, so without a copy there is no way
back. The copy is complete and has its final name before anything is changed. If it cannot be made,
nothing is upgraded.
"""

from __future__ import annotations

import errno
import filecmp
import os
import sqlite3
import time
from contextlib import closing, suppress
from itertools import count
from pathlib import Path

from inventory.profile import holds_demo

# What every database has, whether or not anybody ever used it.
_NOT_RECORDS = ("app_profile", "schema_migrations")
# Waits before a refused rename is tried again, about three seconds in total. Windows refuses it
# while another program, such as a virus scanner, reads the new file.
_RENAME_DELAYS = (0.05, 0.1, 0.2, 0.4, 0.8, 1.6)


class UpgradeStoppedError(RuntimeError):
    """The records were not upgraded, because no copy of them could be kept. Nothing changed."""


def worth_a_copy(connection: sqlite3.Connection) -> bool:
    """Whether a database holds anything that somebody recorded, and not only invented records."""
    if holds_demo(connection):
        return False
    tables = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    )
    for (name,) in tables.fetchall():
        # A counter starts at 0. Any other value stands for a number that must not come again.
        used = " WHERE last_value > 0" if name.endswith("_id_sequence") else ""
        if (
            name not in _NOT_RECORDS
            and connection.execute(f'SELECT 1 FROM "{name}"{used} LIMIT 1').fetchone() is not None
        ):
            return True
    return False


def keep_copy(database: Path, version: int) -> Path:
    """Copy a database that has the given schema version beside itself, and return the copy.

    The caller holds the write lock and has changed nothing yet, so the copy is exactly what the
    upgrade starts from. No earlier copy is overwritten. One that is the same, as after an upgrade
    that was interrupted, is used again.
    """
    database = Path(os.path.abspath(database))
    name = f"{database.stem}.before-upgrade-v{version}"
    unfinished = database.with_name(f"{name}.partial{database.suffix}")
    try:
        unfinished.unlink(missing_ok=True)
        _copy(database, unfinished)
        return _give_name(unfinished, database, name)
    except (OSError, sqlite3.Error) as exc:
        with suppress(OSError):
            unfinished.unlink(missing_ok=True)
        raise UpgradeStoppedError(
            "your records were not upgraded, and nothing was changed: "
            + (
                f"there is no room in {database.parent} for the copy that Flipper keeps before an "
                "upgrade"
                if _drive_is_full(exc)
                else "the copy that Flipper keeps before an upgrade could not be made in "
                f"{database.parent} ({exc})"
            )
        ) from exc


def _copy(database: Path, target: Path) -> None:
    """Copy the committed records with SQLite itself, which knows what else belongs to the file."""
    with closing(sqlite3.connect(database)) as reader, closing(sqlite3.connect(target)) as writer:
        # The unfinished copy is thrown away after a failure, so it needs no journal beside it.
        writer.execute("PRAGMA journal_mode = MEMORY")
        reader.backup(writer, pages=-1)


def _give_name(unfinished: Path, database: Path, name: str) -> Path:
    for number in count(1):
        final = database.with_name(f"{name}{f'-{number}' if number > 1 else ''}{database.suffix}")
        if not final.exists():
            _rename(unfinished, final)
            return final
        if filecmp.cmp(unfinished, final, shallow=False):
            unfinished.unlink()
            return final
    raise AssertionError("there is always a free number")


def _rename(source: Path, target: Path) -> None:
    for delay in _RENAME_DELAYS:
        try:
            os.rename(source, target)
            return
        except PermissionError:
            time.sleep(delay)
    os.rename(source, target)


def _drive_is_full(error: Exception) -> bool:
    return (
        getattr(error, "errno", None) == errno.ENOSPC
        or getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL
    )
