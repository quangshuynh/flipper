"""Leave a database as a crash or a power failure in the middle of a change does."""

import subprocess
import sys
from pathlib import Path

# The small cache makes SQLite write to the file before the change is finished.
_CRASH = """
import os, sqlite3, sys
connection = sqlite3.connect(sys.argv[1])
connection.execute("PRAGMA cache_size = 1")
connection.execute("BEGIN IMMEDIATE")
connection.execute("UPDATE inventory_items SET title = 'Half written'")
connection.execute("CREATE TABLE filler (x)")
connection.executemany("INSERT INTO filler VALUES (?)", [("y" * 4000,)] * 200)
os._exit(9)
"""


def crash_while_writing(database: Path) -> Path:
    """Return the journal that is left. Only with it can the unfinished change be taken back."""
    before = database.stat().st_size
    assert subprocess.run([sys.executable, "-c", _CRASH, str(database)]).returncode == 9
    journal = database.with_name(f"{database.name}-journal")
    assert journal.stat().st_size > 0 and database.stat().st_size > before
    return journal
