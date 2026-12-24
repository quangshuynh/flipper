"""Create the demonstration, and keep it away from real records.

The one thing that must never happen is that invented records replace somebody's real ones. So the
folder is looked at before anything is written, and whatever is unexpected there is a reason to
stop: a database that does not say it is a demonstration, a file that the demonstration did not
make, or a place where Flipper keeps real records, even if there are none yet.

A demonstration is built in a hidden folder beside its final place, checked, and then renamed. An
interrupted run leaves the old one or none, but never half of a new one.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from backup.fingerprint import open_read_only
from backup.service import is_demo_backup, verify_backup
from demo.builder import build_records
from inventory.profile import DEMO, profile_mode
from inventory.store import InventoryStore
from reports.records_check import check_records
from storage_config import (
    BACKUPS_DIRNAME,
    StorageConfig,
    StorageConfigurationError,
    resolve_storage,
)

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FOLDER = REPOSITORY_ROOT / "data" / "demo"
DATABASE_NAME = "inventory.db"
ATTACHMENTS_NAME = "attachments"
# SQLite keeps these beside the database while it writes, and leaves them after a crash.
_DATABASE_FILES = (
    DATABASE_NAME,
    *(f"{DATABASE_NAME}-{kind}" for kind in ("journal", "wal", "shm")),
)
# Waits before a refused rename is tried again, about three seconds in total.
_RENAME_DELAYS = (0.05, 0.1, 0.2, 0.4, 0.8, 1.6)


class DemoError(RuntimeError):
    """The demonstration was not created or opened, and nothing that existed was changed."""


@dataclass(frozen=True)
class Demo:
    """Where a demonstration is. ``leftover`` is an old one that could not be deleted."""

    folder: Path
    leftover: Path | None = None

    @property
    def database(self) -> Path:
        return self.folder / DATABASE_NAME

    @property
    def attachments(self) -> Path:
        return self.folder / ATTACHMENTS_NAME

    @property
    def backups(self) -> Path:
        return self.folder / BACKUPS_DIRNAME


def create_demo(folder: str | Path, *, today: date, replace: bool = False) -> Demo:
    """Build a demonstration in ``folder``, as somebody would have left it on ``today``.

    The same day always gives the same records. ``replace`` rebuilds a demonstration that is
    already there, and nothing else.
    """
    demo = Demo(Path(folder).resolve())  # links are followed, so the checks see the real place
    _refuse_real_storage(demo.folder)
    old_contents = _contents_of_demo(demo)
    if old_contents and not replace:
        raise DemoError(
            f"there is already a demo in {demo.folder}; add --replace to delete it and build a "
            "new one"
        )
    demo.folder.parent.mkdir(parents=True, exist_ok=True)
    staging = _hidden_sibling(demo.folder, "partial")
    try:
        _build(Demo(staging), today)
        return _put_in_place(staging, demo, old_contents)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def open_demo(folder: str | Path, *, today: date) -> Demo:
    """Return the demonstration in ``folder``, which is created if there is none yet."""
    demo = Demo(Path(folder).resolve())
    if not demo.database.exists():
        return create_demo(folder, today=today)
    _require_demo(demo.database)
    return demo


def _refuse_real_storage(folder: Path) -> None:
    """Refuse every place that the settings name for real records, whether or not any exist."""
    for real in _real_storage():
        database = real.inventory_database.resolve()
        attachments = (real.attachment_root or database.parent / "attachments").resolve()
        own_places = [attachments, real.backup_dir.resolve()]
        if real.credential_file is not None:
            own_places.append(real.credential_file.parent.resolve())
        if database.is_relative_to(folder) or any(
            place.is_relative_to(folder) or folder.is_relative_to(place) for place in own_places
        ):
            raise DemoError(
                f"{folder} is where Flipper keeps your real records; choose another folder"
            )


def _real_storage() -> list[StorageConfig]:
    """Return where the command line and the web app would each look for real records.

    Without a setting, one starts from the working directory and the other from the repository.
    """
    try:
        return [resolve_storage(default_root=root) for root in ("", REPOSITORY_ROOT)]
    except StorageConfigurationError as exc:
        raise DemoError(
            f"it is not clear where your real records are, so nothing was created: {exc}"
        ) from exc


def _contents_of_demo(demo: Demo) -> list[Path]:
    """Return everything the demonstration that is already there consists of, if there is one.

    Each folder comes after its own contents, so the list can be deleted in this order.
    """
    folder = demo.folder
    if not folder.exists():
        return []
    if not folder.is_dir():
        raise DemoError(f"{folder} is a file; choose a folder")
    if not any(folder.iterdir()):
        return []
    if not demo.database.is_file():
        raise DemoError(f"{folder} holds files that do not belong to a demo; choose another folder")
    files = {folder / name for name in _DATABASE_FILES} | {
        demo.attachments / name for name in _require_demo(demo.database)
    }
    contents = list(_below(folder))
    backups = [path for path in contents if path.parent == demo.backups and _is_own_backup(path)]

    def belongs(path: Path) -> bool:
        if _is_link(path):
            return False
        if any(path.is_relative_to(backup) for backup in backups):
            return True
        return path in ((demo.attachments, demo.backups) if path.is_dir() else files)

    strangers = sorted(path for path in contents if not belongs(path))
    if strangers:
        raise DemoError(
            f"{strangers[0]} does not belong to the demo, so nothing was changed; move it "
            "somewhere else first"
        )
    return contents


def _below(folder: Path) -> Iterator[Path]:
    """Everything in a folder, each folder after its own contents. Links are not followed."""
    for path in folder.iterdir():
        if path.is_dir() and not _is_link(path):
            yield from _below(path)
        yield path


def _is_own_backup(path: Path) -> bool:
    """Whether this is a complete and unchanged backup of a demonstration, and nothing more."""
    checked = verify_backup(path)
    return checked.ok and is_demo_backup(path, checked.manifest)


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _require_demo(database: Path) -> set[str]:
    """Return the names of its attachment files, or refuse a database that is not marked.

    The file is only read. A real database of an older version stays exactly as it is.
    """
    try:
        connection = open_read_only(database)
        try:
            connection.text_factory = str
            if profile_mode(connection) == DEMO:
                rows = connection.execute("SELECT stored_filename FROM inventory_attachments")
                return {name for (name,) in rows}
        finally:
            connection.close()
    except (OSError, sqlite3.Error):
        pass  # no database at all, or one from before there were demonstrations
    raise DemoError(f"{database} is not a demo database, so it was not touched")


def _build(demo: Demo, today: date) -> None:
    build_records(demo.database, demo.attachments, today=today)
    problems = check_records(InventoryStore(demo.database)).problems
    if problems:
        first = problems[0]
        raise DemoError(f"the new demo contradicts itself: {first.subject} {first.text}")


def _put_in_place(staging: Path, demo: Demo, old_contents: list[Path]) -> Demo:
    """Give the finished folder its name. An old demonstration comes back if that fails."""
    if not old_contents:
        if demo.folder.exists():
            demo.folder.rmdir()  # it was empty, or this fails
        _rename(staging, demo.folder)
        return demo
    aside = _hidden_sibling(demo.folder, "old")
    aside.rmdir()  # only its name is needed
    try:
        _rename(demo.folder, aside)
        _rename(staging, demo.folder)
    except BaseException:
        if not demo.folder.exists():
            _rename(aside, demo.folder)
        raise
    try:
        # One by one, so that a file which appeared in the meantime is not deleted with them.
        for path in old_contents:
            old = aside / path.relative_to(demo.folder)
            if old.is_dir():
                old.rmdir()
            else:
                old.unlink(missing_ok=True)
        aside.rmdir()
    except OSError:
        return Demo(demo.folder, leftover=aside)
    return demo


def _hidden_sibling(folder: Path, suffix: str) -> Path:
    return Path(tempfile.mkdtemp(prefix=f".{folder.name}.", suffix=f".{suffix}", dir=folder.parent))


def _rename(source: Path, target: Path) -> None:
    """Rename a folder, and wait a moment while a virus scanner still reads one of its files."""
    for delay in _RENAME_DELAYS:
        try:
            os.rename(source, target)
            return
        except PermissionError:
            time.sleep(delay)
    try:
        os.rename(source, target)
    except PermissionError as exc:
        raise DemoError(
            f"{source} is in use; stop the program that has it open, such as a running demo, "
            "and try again"
        ) from exc
