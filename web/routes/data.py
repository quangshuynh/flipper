"""Your data: keeping a second copy of it, taking it along, and checking that it adds up."""

from __future__ import annotations

import errno
import json
import os
import re
import shutil
import sqlite3
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool

from backup.portable import ExportError, export_filename, portable_bytes
from backup.service import (
    ATTACHMENTS_DIRNAME,
    BACKUP_FORMAT,
    DATABASE_FILENAME,
    MANIFEST_FILENAME,
    BackupError,
    BackupResult,
    create_backup,
    demo_backup_dir,
    is_demo_backup,
    verify_backup,
)
from reports.records_check import Finding, RecordsBusyError, check_records
from storage_config import StorageConfig
from web.context import open_store, post_fields, redirect, render, storage, submitted_forms
from web.item_page import explain

router = APIRouter()

BACKUPS_SHOWN = 10
OLD_AFTER = timedelta(days=30)
_FILL_IN = "path of your backup"

_one_backup_at_a_time = threading.Lock()
_RECORD_NUMBER = re.compile(r"[A-Z]\d+")
# The records that have a page of their own, and where it is.
_LINKED_NUMBER = re.compile(r"\b(Q\d{4,}|S\d{6,})\b")
_PAGES = {"Q": "/inventory/", "S": "/sales/"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _counted(number: int, noun: str) -> str:
    return f"{number:,} {noun}{'' if number == 1 else 's'}"


# Backups


@dataclass(frozen=True)
class Backup:
    """A backup as its own manifest describes it."""

    path: Path
    created: datetime
    size: int
    of_demo: bool


def _read_backup(folder: Path) -> Backup | None:
    """What a backup says about itself, or ``None`` for anything else that lies there."""
    try:
        manifest = json.loads((folder / MANIFEST_FILENAME).read_bytes())
        if manifest["format"] != BACKUP_FORMAT:
            return None
        created = datetime.fromisoformat(manifest["created_at"]).astimezone(timezone.utc)
        database_size = manifest["database"]["size_bytes"]
        size = database_size + manifest["attachments"]["total_bytes"]
        # Copied halfway, or emptied by hand. Only a full check reads the content.
        if (folder / DATABASE_FILENAME).stat().st_size != database_size:
            return None
        of_demo = is_demo_backup(folder, manifest)
    except (KeyError, OSError, OverflowError, TypeError, ValueError):
        return None
    return Backup(folder, created, size, of_demo)


def _backup_folder(settings: StorageConfig) -> tuple[Path, bool]:
    """Where these records are backed up to, and whether they are the examples of a demo."""
    folder = demo_backup_dir(settings.inventory_database)
    return (settings.backup_dir, False) if folder is None else (folder, True)


def _backups_in(folder: Path, *, of_demo: bool) -> list[Backup]:
    """Every backup of such records in the folder, newest first. This hashes nothing.

    A backup of a demo never stands among those of real records. Whoever took it for the newest
    one would believe that their own records are safe.
    """
    found = [
        backup
        for entry in folder.iterdir()
        # A dot in front marks a backup that is still being written, or never got finished.
        if not entry.name.startswith(".")
        and (backup := _read_backup(entry)) is not None
        and backup.of_demo == of_demo
    ]
    return sorted(found, key=lambda backup: backup.created, reverse=True)


def _why(error: Exception, folder: Path) -> str:
    """Why the backup folder could not be used, in words the owner can act on."""
    if getattr(error, "errno", None) == errno.ENOSPC or "disk is full" in str(error):
        return "The drive is full."
    if isinstance(error, PermissionError):
        # The refused file can also be an attachment that another program holds open.
        refused = Path(error.filename or folder)
        return f"Access to {folder if refused.is_relative_to(folder) else refused} was refused."
    if isinstance(error, FileExistsError | NotADirectoryError):
        return "There is a file where the folder should be."
    if isinstance(error, FileNotFoundError) and not Path(folder.anchor).exists():
        return "The drive it is on cannot be found. Check that it is connected."
    if isinstance(error, OSError):
        return f"The computer reported: {error.strerror or error}."
    return explain(error)


def _restore_command(backup: Backup | None, database: Path) -> str:
    """Restore into a new folder beside the one that holds the current records.

    Without a backup, as on a new computer, the owner fills in its path. The new folder is then
    named like a backup too, because Git ignores such a name in the folder of the program.
    """
    source, name = (backup.path, backup.path.name) if backup else (_FILL_IN, "flipper-backup")
    target = database.parent.parent / f"{name}-restored"
    return f'python main.py backup restore "{source}" --destination "{target}"'


def _page(request: Request, *, status_code: int = 200, **context):
    """Show the page. It needs nothing from the database, so it helps when that is damaged."""
    settings = storage()
    folder, of_demo = _backup_folder(settings)
    backups, unreadable = [], ""
    try:
        backups = _backups_in(folder, of_demo=of_demo)
    except OSError as exc:
        # A missing folder on a drive that is there is simply waiting for its first backup.
        if not (isinstance(exc, FileNotFoundError) and Path(folder.anchor).exists()):
            unreadable = _why(exc, folder)
    newest = backups[0] if backups else None
    age = _now() - newest.created if newest else None
    database = Path(os.path.abspath(settings.inventory_database))
    files = settings.attachment_root or database.parent / ATTACHMENTS_DIRNAME
    return render(
        request,
        "data.html",
        section="settings",
        title="Your data",
        database=database,
        attached_files=os.path.abspath(files),
        folder=folder,
        of_demo=of_demo,
        unreadable=unreadable,
        newest=newest,
        days=age.days if newest else None,
        outdated=newest is not None and age > OLD_AFTER,
        backups=backups[:BACKUPS_SHOWN],
        older=len(backups[BACKUPS_SHOWN:]),
        # Nobody has a backup elsewhere that belongs into a demo.
        restore=_restore_command(newest, database) if newest or not of_demo else "",
        status_code=status_code,
        **{"message": request.query_params.get("message", ""), **context},
    )


@router.get("/settings/data", response_class=HTMLResponse)
def data_page(request: Request):
    return _page(request)


def _make_backup(folder: Path, attachment_root: Path | None) -> BackupResult:
    made = create_backup(open_store().path, folder, attachment_root=attachment_root, clock=_now)
    checked = verify_backup(made.path)
    if not checked.ok:
        # Nothing may stay behind that looks like a backup and is not one.
        shutil.rmtree(made.path, ignore_errors=True)
        raise BackupError("the finished backup failed its check: " + "; ".join(checked.problems))
    return made


def _stored(made: BackupResult) -> str:
    """What is in the backup and where it is. The full path stays out of addresses and logs."""
    rows, files = made.manifest["table_row_counts"], made.manifest["attachments"]["count"]
    text = (
        f"Backup made and checked: {_counted(rows['inventory_items'], 'item')}, "
        f"{_counted(rows['sales'], 'sale')}, and {_counted(files, 'attached file')}. "
        f"It is called {made.path.name} and lies in the folder shown below."
    )
    if made.unreferenced_files:
        extra = _counted(len(made.unreferenced_files), "file")
        text += f" Not in it: {extra} from the attachment folder that no item uses."
    return text


def _back_up(request: Request, fields: Mapping[str, str]):
    """Make one backup. A second click waits for the first one, and then gets its answer."""
    with _one_backup_at_a_time:
        if (earlier := submitted_forms.earlier(fields)) is not None:
            return earlier
        settings = storage()
        folder, _of_demo = _backup_folder(settings)
        try:
            made = _make_backup(folder, settings.attachment_root)
        except (BackupError, OSError) as exc:
            reason = _why(exc, folder)
            return _page(request, error_message=f"No backup was made. {reason}", status_code=503)
        return submitted_forms.remember(fields, redirect("/settings/data", message=_stored(made)))


@router.post("/settings/data/backup")
async def back_up(request: Request):
    fields = await post_fields(request)
    return await run_in_threadpool(_back_up, request, fields)


# Export


@router.get("/settings/data/export.zip")
def download_export(request: Request, serials: str = ""):
    now, include_serials = _now(), serials == "yes"
    try:
        archive = portable_bytes(open_store().path, include_serials=include_serials, now=now)
    except ExportError as exc:
        return _page(
            request,
            serials=include_serials,
            error_message=f"No file was made. {explain(exc)}",
            status_code=503,
        )
    return Response(
        archive,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{export_filename(now)}"'},
    )


# Records check


def _sentence(finding: Finding) -> list[tuple[str, str]]:
    """The finding in pieces, each with the address of the item or sale it names, or a blank."""
    # The text about a numbered record goes on from its number. Any other text is complete.
    numbered = _RECORD_NUMBER.fullmatch(finding.subject)
    text = f"{finding.subject} {finding.text}" if numbered else finding.text
    return [
        (piece, f"{_PAGES[piece[0]]}{piece}" if _LINKED_NUMBER.fullmatch(piece) else "")
        for piece in _LINKED_NUMBER.split(text)
        if piece
    ]


@router.get("/settings/data/check", response_class=HTMLResponse)
def check_page(request: Request):
    """Check the records now. This only reads, so opening the page again checks again."""
    checked, stopped = None, ""
    try:
        checked = check_records(open_store())
    except RecordsBusyError as exc:
        stopped = explain(exc)
    except (sqlite3.DatabaseError, ArithmeticError, LookupError, TypeError, ValueError) as exc:
        # Damage that stops the calculation, such as text where an amount belongs.
        missing = "a record refers to one that does not exist"
        detail = missing if isinstance(exc, LookupError) else exc
        stopped = (
            f"Something in the database cannot be read ({detail}). "
            "If this happens every time, go back to your newest backup."
        )
    return render(
        request,
        "data_check.html",
        section="settings",
        title="Records check",
        stopped=stopped,
        scope=(
            f"{_counted(checked.items, 'item')}, {_counted(checked.sales, 'sale')}, "
            f"and {_counted(checked.costs, 'selling cost')}"
            if checked
            else ""
        ),
        nothing_yet=checked is not None and not (checked.items or checked.sales),
        problems=[_sentence(found) for found in checked.problems] if checked else [],
        notices=[_sentence(found) for found in checked.notices] if checked else [],
        status_code=503 if stopped else 200,
    )
