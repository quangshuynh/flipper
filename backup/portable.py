"""Everything Flipper has recorded, in open formats that need no Flipper to read.

A backup exists so that Flipper can restore itself. A portable export exists for the owner: one ZIP
archive with the same records as JSON and CSV, and a README that explains them, so the records stay
usable in a spreadsheet, in another program, or long after Flipper is gone. Nothing reads an export
back in.

What the code below keeps true:

- The source database is opened read-only and copied once with SQLite's backup API. Everything else
  works on that private copy, so a running Flipper waits for one short read at most.
- The list of tables comes from the database, never from this module. A table added by a later
  migration is exported without a change here and only lacks a description in the README.
- Whatever is left out is named in the README, the manifest, and ``flipper.json``. Serial numbers
  are left out by default, by column name, in every table. Text the owner typed is never altered, so
  a serial number repeated in a note cannot be removed; the README and the manifest say where it is.
- The archive is written under a hidden name, checked like any other export, and only then renamed.
- The same database and the same ``now`` give the same bytes.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import math
import ntpath
import os
import re
import sqlite3
import tempfile
import textwrap
import time
import unicodedata
import zipfile
import zlib
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from itertools import chain
from pathlib import Path
from typing import BinaryIO

from backup.fingerprint import open_read_only
from backup.service import RENAME_RETRY_DELAYS, altered_attachment, missing_attachment
from inventory.store import CURRENT_SCHEMA_VERSION, InventoryStore
from reports.csv_export import CSV_ENCODING, escape_text, export_inventory_csv, export_sales_csv
from reports.csv_export import ExportError as CsvExportError

EXPORT_FORMAT = "flipper-portable-export"
EXPORT_FORMAT_VERSION = 1
README_FILENAME = "README.txt"
DATA_FILENAME = "flipper.json"
INVENTORY_FILENAME = "inventory.csv"
SALES_FILENAME = "sales.csv"
TABLES_DIRNAME = "tables"
ATTACHMENTS_DIRNAME = "attachments"
MANIFEST_FILENAME = "manifest.json"
CHECKSUM_KEY = "manifest_sha256"

_CHUNK_BYTES = 1024 * 1024
_ZIP_EPOCH = datetime(1980, 1, 1, tzinfo=timezone.utc)
# Matches serial_number, serial_no, gpu_serial and serial_numbers_json, but not serialized_at.
_SERIAL_COLUMN = re.compile(r"(?:^|_)serials?(?:no|nums?|numbers?)?\d*(?:_|$)", re.IGNORECASE)
# A shorter serial number would be found in years, prices, and model names all over the data.
_SERIAL_SEARCH_LENGTH = 5
_WORD = re.compile(r"\w+")
# Everything Windows refuses in a file name, which covers every path separator, and control codes.
_REFUSED_CHARACTERS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f-\x9f]')
# Long enough to recognize a file, short enough that extracting it stays below Windows' path limit.
_NAME_BYTES = 100
_EXTENSION_BYTES = 10

_SERIALS_WHY = (
    "A serial number identifies one exact device, so it is only exported when you ask for it."
)
_ATTACHMENTS_WHY = "They can be large, and receipts can show names and addresses."
_TABLE_NOTES = {
    "app_profile": "Real data (live) or demonstration data (demo).",
    "costs_never_known": "Unknown costs that you do not want to be asked for.",
    "fee_profiles": "Selling fees of a marketplace, used for estimates.",
    "inventory_attachments": "The photos, receipts and other files kept with an item.",
    "inventory_items": "Your items. inventory_id is the Q-number.",
    "item_archives": "Items you took out of the active list, and why.",
    "item_details": "Brand, model, condition, accessories and warranty.",
    "item_events": "History of an item: what changed, and when.",
    "item_expenses": "Repairs, parts and other costs added to an item.",
    "item_pricing": "What you entered to plan an asking price.",
    "item_serials": "Serial numbers of an item and its parts.",
    "listing_drafts": "Listing text and prices you are preparing.",
    "listing_offers": "Offers you received.",
    "listing_platform_texts": "Listing text written for one marketplace.",
    "listing_prices": "Every asking price a listing has had.",
    "manual_sales": "Which sales you entered by hand, with your note.",
    "market_comparables": "Prices of similar items that you collected.",
    "market_values": "Values you gave items, each with its day and condition.",
    "marketplace_listings": "Your listings on any marketplace.",
    "prospect_plans": "What you assumed about a possible purchase.",
    "prospects": "Items you considered buying.",
    "purchase_costs": "What the price covers, the tax, and the shipping to you.",
    "research_snapshots": "Saved results of checking a listing before buying.",
    "sale_costs": "Fees, shipping, refunds and other amounts of a sale.",
    "sale_reconciliation_confirmations": "Which costs of a sale you confirmed as complete.",
    "sale_returns": "Sales where the item came back to you.",
    "sale_voids": "Sales you undid because they were a mistake.",
    "sales": "Your sales. sale_id is the S-number.",
    "schema_migrations": "Versions of the database, and when each was installed.",
    "sourcing_travel": "Miles, fuel and other costs of fetching an item.",
    "valuation_snapshots": "Estimates Flipper made for an item, and when.",
}
_SEQUENCE_NOTE = "The last number given out, so that none is used twice."
_UNKNOWN_TABLE_NOTE = "Not described in this text yet."


class ExportError(RuntimeError):
    """An export could not be made, or is not intact. ``problems`` holds every reason found."""

    def __init__(self, *problems: str) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class PortableExport:
    """A finished archive, as its own manifest describes it."""

    path: Path
    created_at: str
    schema_version: int
    row_counts: Mapping[str, int]
    attachment_count: int
    serials_included: bool


@dataclass(frozen=True)
class _Table:
    name: str
    path: str
    columns: tuple[str, ...]
    rows: tuple[tuple[object, ...], ...]


@dataclass(frozen=True)
class _Attachment:
    attachment_id: str
    label: str
    source: Path
    size: int
    path: str


@dataclass(frozen=True)
class _Contents:
    """All that goes into an archive, read completely before any of it is written.

    Columns are named ``table.column``. ``attachments`` is empty unless they were asked for, while
    ``attachment_records`` always counts what the database lists.
    """

    created: datetime
    schema_version: int
    demonstration: bool
    tables: tuple[_Table, ...]
    serials_included: bool
    serial_columns: tuple[str, ...]
    serial_count: int
    serials_in_text: tuple[str, ...]
    attachments_included: bool
    attachment_records: int
    attachments: tuple[_Attachment, ...]
    inventory_csv: bytes
    sales_csv: bytes


def export_filename(now: datetime) -> str:
    """The archive name for one moment, also for offering ``portable_bytes`` as a download."""
    return f"flipper-export-{_utc_moment(now):%Y%m%dT%H%M%SZ}.zip"


def export_portable(
    database: Path,
    output_dir: Path,
    *,
    attachment_root: Path | None = None,
    include_attachments: bool = False,
    include_serials: bool = False,
    now: datetime | None = None,
) -> PortableExport:
    """Write one verified archive into ``output_dir`` and never replace an existing file.

    Attachments are read from ``attachment_root``, or from the ``attachments`` folder next to the
    database. A failure leaves nothing behind.
    """
    database = Path(database)
    created = _utc_moment(now)
    final = Path(output_dir) / export_filename(created)
    _refuse_existing(final)
    root = None
    if include_attachments:
        root = Path(attachment_root or database.parent / ATTACHMENTS_DIRNAME)
    try:
        contents = _collect(
            database, created=created, include_serials=include_serials, attachment_root=root
        )
        return _publish(contents, final)
    except OSError as exc:
        raise ExportError(f"the export could not be completed: {exc.strerror or exc}") from exc


def portable_bytes(
    database: Path, *, include_serials: bool = False, now: datetime | None = None
) -> bytes:
    """Return the archive itself, for a download. Attachments are left out, and it says so."""
    created = _utc_moment(now)
    target = io.BytesIO()
    try:
        contents = _collect(
            Path(database), created=created, include_serials=include_serials, attachment_root=None
        )
        _write_archive(contents, target)
        _check_archive(target)
    except OSError as exc:
        raise ExportError(f"the export could not be completed: {exc.strerror or exc}") from exc
    return target.getvalue()


def verify_export(path: Path) -> PortableExport:
    """Prove that an archive is complete and unchanged, or raise with every problem found."""
    path = Path(path)
    if path.is_dir():
        raise ExportError(f"{path} is a folder; name the export file in it")
    if not path.is_file():
        raise ExportError(f"there is no file at {path.absolute()}")
    try:
        manifest = _check_archive(path)
    except OSError as exc:
        raise ExportError(f"the export could not be read: {exc.strerror or exc}") from exc
    return PortableExport(
        path=path,
        created_at=manifest["created_at"],
        schema_version=manifest["schema_version"],
        row_counts=manifest["row_counts"],
        attachment_count=manifest["attachment_count"],
        serials_included=manifest["serials_included"],
    )


# Reading the database


def _collect(
    database: Path, *, created: datetime, include_serials: bool, attachment_root: Path | None
) -> _Contents:
    """Read everything from one private copy; ``attachment_root`` is None to leave files out."""
    with _scratch_directory() as scratch:
        copy = scratch / "flipper.db"
        try:
            _copy_database(database, copy)
            with closing(open_read_only(copy, immutable=True)) as connection:
                # Names have to be text: SQLite then reports one that is not, instead of passing on
                # its bytes.
                connection.text_factory = str
                names = _table_names(connection)
                schema_version = _check_database(connection, names)
                tables = _read_tables(connection, names)
                attachment_rows = _attachment_rows(connection, names)
        except FileNotFoundError as exc:
            raise ExportError(str(exc)) from exc
        except (sqlite3.Error, UnicodeDecodeError) as exc:
            # A damaged file can hold table names, and so error messages, that are not text.
            raise ExportError(
                f"the database {database.absolute()} could not be read: {exc}"
            ) from exc
        # Last, because opening the copy as a store migrates it when it is from an older Flipper.
        inventory_csv, sales_csv = _spreadsheets(copy)
    serials = _serials(tables)
    serials_in_text: tuple[str, ...] = ()
    if not include_serials:
        tables = tuple(_without(table, serials) for table in tables)
        serials_in_text = _columns_repeating(chain.from_iterable(serials.values()), tables)
    return _Contents(
        created=created,
        schema_version=schema_version,
        demonstration=_is_demonstration(tables),
        tables=tables,
        serials_included=include_serials,
        serial_columns=tuple(serials),
        serial_count=sum(map(len, serials.values())),
        serials_in_text=serials_in_text,
        attachments_included=attachment_root is not None,
        attachment_records=len(attachment_rows),
        attachments=(
            () if attachment_root is None else _locate_attachments(attachment_rows, attachment_root)
        ),
        inventory_csv=inventory_csv,
        sales_csv=sales_csv,
    )


@contextmanager
def _scratch_directory() -> Iterator[Path]:
    """A private folder for the working copy, which holds even what the export leaves out."""
    directory = tempfile.TemporaryDirectory(prefix="flipper-export-")
    try:
        yield Path(directory.name)
    finally:
        with suppress(OSError):
            _retry_refused(directory.cleanup)


def _copy_database(source: Path, target: Path) -> None:
    """Copy one committed state in a single step, holding only a read lock on the source."""
    with closing(open_read_only(source)) as reader, closing(sqlite3.connect(target)) as writer:
        reader.backup(writer, pages=-1)


def _decode(value: bytes) -> str | bytes:
    """Stored text as text; bytes that are not valid UTF-8 stay bytes instead of being guessed."""
    try:
        return value.decode("utf-8")
    except UnicodeDecodeError:
        return value


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _table_names(connection: sqlite3.Connection) -> list[str]:
    """Every table except SQLite's own, in an order that does not depend on creation."""
    rows = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    return sorted(name for (name,) in rows if not name.lower().startswith("sqlite_"))


def _check_database(connection: sqlite3.Connection, names: list[str]) -> int:
    """Return the schema version, or refuse data that could not be exported completely."""
    if "schema_migrations" not in names:
        raise ExportError("this is not a Flipper database")
    version = connection.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] or 0
    if version > CURRENT_SCHEMA_VERSION:
        raise ExportError(
            f"the database has version {version}, but this Flipper only knows version "
            f"{CURRENT_SCHEMA_VERSION}; update Flipper and export again"
        )
    if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ExportError("the database is damaged: SQLite's integrity check found problems")
    if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ExportError("the database is damaged: some records refer to records that are missing")
    return version


def _key_order(connection: sqlite3.Connection, name: str) -> str:
    """The columns of the primary key, or SQLite's row number for a table without one."""
    info = connection.execute(f"PRAGMA table_info({_quote(name)})").fetchall()
    key = sorted((row[5], row[1]) for row in info if row[5])
    return ", ".join(_quote(column) for _position, column in key) or "rowid"


def _read_tables(connection: sqlite3.Connection, names: list[str]) -> tuple[_Table, ...]:
    """Read every table in primary-key order, whatever columns it has."""
    orders = [_key_order(connection, name) for name in names]
    # A value, unlike a name, may be anything.
    connection.text_factory = _decode
    used: set[str] = set()
    tables = []
    for name, order in zip(names, orders, strict=True):
        cursor = connection.execute(f"SELECT * FROM {_quote(name)} ORDER BY {order}")
        path = f"{TABLES_DIRNAME}/{_unique_name(_safe_name(f'{name}.csv'), used)}"
        columns = tuple(column[0] for column in cursor.description)
        tables.append(_Table(name, path, columns, tuple(cursor.fetchall())))
    return tuple(tables)


def _serials(tables: tuple[_Table, ...]) -> dict[str, list[object]]:
    """The serial numbers in every column meant for them, whichever table that is in."""
    return {
        f"{table.name}.{column}": [row[index] for row in table.rows if row[index] is not None]
        for table in tables
        for index, column in enumerate(table.columns)
        if _SERIAL_COLUMN.search(column)
    }


def _without(table: _Table, columns: Collection[str]) -> _Table:
    """The same rows with null in place of every value in the named columns."""
    hidden = {i for i, column in enumerate(table.columns) if f"{table.name}.{column}" in columns}
    if not hidden:
        return table
    rows = tuple(
        tuple(None if i in hidden else value for i, value in enumerate(row)) for row in table.rows
    )
    return replace(table, rows=rows)


def _columns_repeating(serials: Iterable[object], tables: tuple[_Table, ...]) -> tuple[str, ...]:
    """Columns where the owner's own text still shows a serial number that was left out."""
    needles = {str(serial).casefold() for serial in serials}
    needles = {needle for needle in needles if len(needle) >= _SERIAL_SEARCH_LENGTH}
    if not needles:
        return ()
    # Text that repeats a number has a word that contains the number's longest word. Looking there
    # first is far quicker than reading a long history again for every single number.
    longest = {needle: max(_WORD.findall(needle), key=len, default="") for needle in needles}
    found = []
    for table in tables:
        for index, column in enumerate(table.columns):
            values = (row[index] for row in table.rows)
            text = "\n".join(value for value in values if isinstance(value, str)).casefold()
            words = "\n".join(set(_WORD.findall(text)))
            if any(word in words and needle in text for needle, word in longest.items()):
                found.append(f"{table.name}.{column}")
    return tuple(found)


def _is_demonstration(tables: tuple[_Table, ...]) -> bool:
    """A demonstration database says so itself; one from before that existed is real data."""
    for table in tables:
        if table.name == "app_profile":
            mode = table.columns.index("mode")
            return any(row[mode] == "demo" for row in table.rows)
    return False


def _spreadsheets(copy: Path) -> tuple[bytes, bytes]:
    """The two CSV files Flipper already offers, built from the same copy as everything else."""
    store = InventoryStore(copy, reuse_schema_check=True, copy_before_upgrade=False)
    try:
        return export_inventory_csv(store), export_sales_csv(store)
    except CsvExportError as exc:
        raise ExportError(str(exc)) from exc


# Attachments


def _attachment_rows(
    connection: sqlite3.Connection, names: list[str]
) -> list[tuple[str, str, str, int, str]]:
    if "inventory_attachments" not in names:
        return []
    # These become file names, so damaged text is made readable here instead of kept as bytes.
    connection.text_factory = lambda value: value.decode("utf-8", "replace")
    return connection.execute(
        "SELECT files.attachment_id, files.stored_filename, files.original_filename, "
        "files.byte_size, items.inventory_id "
        "FROM inventory_attachments AS files "
        "JOIN inventory_items AS items ON items.internal_id = files.inventory_internal_id "
        "ORDER BY items.internal_id, files.created_at, files.attachment_id"
    ).fetchall()


def _locate_attachments(
    rows: list[tuple[str, str, str, int, str]], root: Path
) -> tuple[_Attachment, ...]:
    """Find every file and its place in the archive, or report all that are missing or altered.

    Flipper records the size of an attachment but no checksum, so a file that was replaced by
    another one of exactly the same size cannot be noticed here.
    """
    used: dict[str, set[str]] = {}
    located = []
    problems = []
    for attachment_id, stored_name, original_name, size, inventory_id in rows:
        label = f"attachment {attachment_id} of {inventory_id}"
        source = root / stored_name
        if Path(stored_name).name != stored_name:
            problems.append(f"{label} is recorded with an unsafe file name")
        elif not source.is_file():
            problems.append(missing_attachment(attachment_id, inventory_id, source))
        elif (actual := source.stat().st_size) != size:
            problems.append(
                altered_attachment(attachment_id, inventory_id, source, size=actual, recorded=size)
            )
        else:
            folder = _safe_name(inventory_id)
            name = _unique_name(
                _safe_name(original_name), used.setdefault(folder.casefold(), set())
            )
            path = f"{ATTACHMENTS_DIRNAME}/{folder}/{name}"
            located.append(_Attachment(attachment_id, label, source, size, path))
    if problems:
        raise ExportError(*problems)
    return tuple(located)


def _safe_name(name: str) -> str:
    """Turn any recorded name into a plain file name that every system can extract."""
    name = _REFUSED_CHARACTERS.sub("_", unicodedata.normalize("NFC", name)).strip(" .")
    stem, extension = os.path.splitext(name)
    if len(extension.encode("utf-8")) > _EXTENSION_BYTES:
        stem, extension = name, ""
    # Cutting between bytes can split the last character, which "ignore" then drops.
    stem = stem.encode("utf-8")[:_NAME_BYTES].decode("utf-8", "ignore").rstrip(" .")
    name = (stem or "file") + extension
    return f"_{name}" if ntpath.isreserved(name) else name


def _unique_name(name: str, used: set[str]) -> str:
    """Number a name that its folder already has; Windows and macOS ignore upper and lower case."""
    stem, extension = os.path.splitext(name)
    number = 1
    while name.casefold() in used:
        number += 1
        name = f"{stem} ({number}){extension}"
    used.add(name.casefold())
    return name


# Writing the archive


def _publish(contents: _Contents, final: Path) -> PortableExport:
    """Write and verify the archive under a hidden name, then give it its real one."""
    final.parent.mkdir(parents=True, exist_ok=True)
    handle, staging_name = tempfile.mkstemp(
        prefix=f".{final.name}.", suffix=".partial", dir=final.parent
    )
    staging = Path(staging_name)
    try:
        with os.fdopen(handle, "w+b") as target:
            _write_archive(contents, target)
            target.flush()
            os.fsync(target.fileno())
        result = verify_export(staging)
        _refuse_existing(final)
        try:
            _retry_refused(lambda: os.rename(staging, final))
        except PermissionError as exc:
            raise ExportError(
                "the finished export could not be moved into place because another program is "
                "using it; try again in a moment"
            ) from exc
    except BaseException:
        with suppress(OSError):
            _retry_refused(staging.unlink)
        raise
    return replace(result, path=final)


def _refuse_existing(final: Path) -> None:
    if final.exists() or final.is_symlink():
        raise ExportError(f"{final.name} already exists; refusing to overwrite it")


def _retry_refused(action: Callable[[], None]) -> None:
    """Repeat a file operation that Windows refuses while a virus scanner reads the new file.

    The refusal clears within moments, so it only counts as a failure after about three seconds.
    """
    for delay in RENAME_RETRY_DELAYS:
        try:
            action()
            return
        except PermissionError:
            time.sleep(delay)
    action()


def _write_archive(contents: _Contents, target: BinaryIO) -> None:
    """Write every file in a fixed order, and last the manifest that vouches for them."""
    files: list[dict[str, object]] = []
    with zipfile.ZipFile(target, "w") as archive:
        for path, data in _text_files(contents):
            archive.writestr(_member(path, contents.created, zipfile.ZIP_DEFLATED), data)
            files.append(_file_entry(path, len(data), hashlib.sha256(data).hexdigest()))
        for attachment in contents.attachments:
            files.append(_add_attachment(archive, attachment, contents.created))
        archive.writestr(
            _member(MANIFEST_FILENAME, contents.created, zipfile.ZIP_DEFLATED),
            _manifest(contents, files),
        )


def _member(path: str, created: datetime, compression: int) -> zipfile.ZipInfo:
    """Describe a file without anything that depends on this computer or the current time."""
    member = zipfile.ZipInfo(path, max(created, _ZIP_EPOCH).timetuple()[:6])
    member.compress_type = compression
    member.create_system = 3
    member.external_attr = 0o644 << 16
    return member


def _file_entry(path: str, size: int, sha256: str, **extra: object) -> dict[str, object]:
    return {"path": path, "size_bytes": size, "sha256": sha256, **extra}


def _add_attachment(
    archive: zipfile.ZipFile, attachment: _Attachment, created: datetime
) -> dict[str, object]:
    """Copy one file, uncompressed because photos and PDFs already are compressed."""
    member = _member(attachment.path, created, zipfile.ZIP_STORED)
    member.file_size = attachment.size
    digest = hashlib.sha256()
    size = 0
    try:
        reader = attachment.source.open("rb")
    except OSError as exc:
        raise ExportError(f"{attachment.label} could not be opened: {exc.strerror}") from exc
    with reader, archive.open(member, "w") as writer:
        while chunk := reader.read(_CHUNK_BYTES):
            digest.update(chunk)
            size += len(chunk)
            writer.write(chunk)
    if size != attachment.size:
        raise ExportError(f"{attachment.label} changed while it was exported")
    return _file_entry(
        attachment.path, size, digest.hexdigest(), attachment_id=attachment.attachment_id
    )


def _text_files(contents: _Contents) -> Iterator[tuple[str, bytes]]:
    yield README_FILENAME, _readme(contents)
    yield DATA_FILENAME, _data_json(contents)
    yield INVENTORY_FILENAME, contents.inventory_csv
    yield SALES_FILENAME, contents.sales_csv
    for table in contents.tables:
        yield table.path, _table_csv(table)


def _summary(contents: _Contents) -> dict[str, object]:
    """What the archive is and is not, stated in the manifest and again in ``flipper.json``."""
    left_out: list[dict[str, object]] = []
    if not contents.serials_included:
        left_out.append(
            {
                "what": "serial numbers",
                "count": contents.serial_count,
                "why": _SERIALS_WHY,
                "columns": list(contents.serial_columns),
                "still_in_text": list(contents.serials_in_text),
            }
        )
    if not contents.attachments_included:
        left_out.append(
            {
                "what": "attachments",
                "count": contents.attachment_records,
                "why": _ATTACHMENTS_WHY,
            }
        )
    return {
        "format": EXPORT_FORMAT,
        "format_version": EXPORT_FORMAT_VERSION,
        "created_at": f"{contents.created:%Y-%m-%dT%H:%M:%SZ}",
        "schema_version": contents.schema_version,
        "demonstration_data": contents.demonstration,
        "serials_included": contents.serials_included,
        "attachments_included": contents.attachments_included,
        "left_out": left_out,
    }


def _manifest(contents: _Contents, files: list[dict[str, object]]) -> bytes:
    manifest = {
        **_summary(contents),
        "attachment_count": len(contents.attachments),
        "row_counts": {table.name: len(table.rows) for table in contents.tables},
        "files": files,
    }
    manifest[CHECKSUM_KEY] = _checksum(manifest)
    return (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _checksum(manifest: Mapping[str, object]) -> str:
    """Hash the rest of the manifest, so that an edit to the manifest itself is noticed too."""
    body = {key: value for key, value in manifest.items() if key != CHECKSUM_KEY}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


# Values


def _data_json(contents: _Contents) -> bytes:
    """Every table as a list of objects, one row on each line."""
    header = "".join(
        f"  {_json(key)}: {_json(value)},\n" for key, value in _summary(contents).items()
    )
    tables = ",\n".join(_table_json(table) for table in contents.tables)
    return f'{{\n{header}  "tables": {{\n{tables}\n  }}\n}}\n'.encode("utf-8")


def _table_json(table: _Table) -> str:
    keys = [_json(column) for column in table.columns]
    rows = []
    for row in table.rows:
        fields = (
            f"{key}: {_json_value(column, value)}"
            for key, column, value in zip(keys, table.columns, row, strict=True)
        )
        rows.append("      {" + ", ".join(fields) + "}")
    body = "[\n" + ",\n".join(rows) + "\n    ]" if rows else "[]"
    return f"    {_json(table.name)}: {body}"


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


def _json_value(column: str, value: object) -> str:
    if isinstance(value, bytes):
        return _json({"base64": base64.b64encode(value).decode("ascii")})
    if isinstance(value, float) and not math.isfinite(value):
        return _json(str(value))
    if isinstance(value, str) and column.lower().endswith("_json") and _is_json(value):
        # Copied as stored rather than parsed and written again, which could round a number.
        return value
    return _json(value)


def _is_json(text: str) -> bool:
    def refuse(constant: str) -> None:
        raise ValueError(f"{constant} is not JSON")

    try:
        json.loads(text, parse_constant=refuse)
    except (ValueError, RecursionError):
        return False
    return True


def _table_csv(table: _Table) -> bytes:
    """One table with the same conventions as Flipper's own CSV files."""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerow([_csv_value(column) for column in table.columns])
    writer.writerows([_csv_value(value) for value in row] for row in table.rows)
    return buffer.getvalue().encode(CSV_ENCODING)


def _csv_value(value: object) -> str:
    """Only text can be mistaken for a formula; a negative amount stays a number."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return "base64:" + base64.b64encode(value).decode("ascii")
    return escape_text(value) if isinstance(value, str) else str(value)


# README


def _readme(contents: _Contents) -> bytes:
    lines = [
        "FLIPPER EXPORT",
        "",
        f"Made on {contents.created:%Y-%m-%d} at {contents.created:%H:%M:%S} UTC. "
        f"Database version {contents.schema_version}.",
        "",
        *_readme_introduction(contents),
        *_readme_files(contents),
        *_readme_left_out(contents),
        *_README_VALUES.splitlines(),
        *_readme_tables(contents),
    ]
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


def _readme_introduction(contents: _Contents) -> list[str]:
    lines = []
    if contents.demonstration:
        lines += ["THIS IS DEMONSTRATION DATA. The items and sales in it are made up.", ""]
    lines += [
        "This archive holds your Flipper records in files that you can read without Flipper.",
        "It is not a backup, because Flipper cannot load it again. For that, also run:",
        "    python main.py backup create --output-dir FOLDER",
        "",
        "Keep it private. It shows what you paid, your notes and your order numbers.",
    ]
    if contents.serials_included and contents.serial_count:
        lines.append(f"It also contains serial numbers ({contents.serial_count}).")
    if contents.attachments:
        lines += [
            f"It also contains your photos and documents ({len(contents.attachments)}), which can",
            "show names, addresses and serial numbers.",
        ]
    return lines


def _readme_files(contents: _Contents) -> list[str]:
    lines = [
        "",
        "",
        "WHICH FILE IS WHAT",
        "",
        "inventory.csv   Your items, one line each, with costs and dates, for a spreadsheet.",
        "sales.csv       Your sales, one line each, with fees and profit, for a spreadsheet.",
    ]
    if any(table.name == "sale_voids" for table in contents.tables):
        lines += [
            "                A sale that you undid as a mistake is not in this file. It is in",
            "                tables/sales.csv, and tables/sale_voids.csv says when you undid it.",
        ]
    lines += [
        "flipper.json    Every table with every row, for other programs.",
        "tables/         The same tables and rows, with one CSV file for each table.",
    ]
    if contents.attachments:
        lines += [
            "attachments/    Your photos and documents, with one folder for each item. A name that",
            "                Windows does not allow, or that an item has twice, was adjusted.",
            "                manifest.json gives the attachment_id of each file.",
        ]
    return lines + [
        "manifest.json   The size and SHA-256 checksum of every other file. They show whether a",
        "                file was changed or is missing.",
    ]


def _readme_left_out(contents: _Contents) -> list[str]:
    lines = ["", "", "WHAT IS LEFT OUT, AND WHY", ""]
    if not contents.serials_included:
        lines += [
            f"Serial numbers: {contents.serial_count or 'none recorded'}",
            f"    {_SERIALS_WHY}",
        ]
        if contents.serial_count:
            lines += [
                "    The rows are here, but the number is null in flipper.json and empty in the",
                "    CSV files:",
                *_indented(contents.serial_columns),
            ]
        lines += [
            "    Text that you typed is never changed. If you wrote a serial number into a title,",
            "    a note or a listing, it is still in this archive.",
        ]
        if contents.serials_in_text:
            lines += [
                "    That is the case here. Look at these columns before you share the archive:",
                *_indented(contents.serials_in_text),
            ]
        lines.append("")
    if not contents.attachments_included:
        lines += [
            "Photos, receipts and other attachments: "
            f"{contents.attachment_records or 'none recorded'}",
            f"    {_ATTACHMENTS_WHY}",
        ]
        if contents.attachment_records:
            lines += [
                "    The files stay in Flipper's attachment folder. The table",
                "    inventory_attachments lists them.",
            ]
        lines.append("")
    if contents.serials_included and contents.attachments_included:
        lines += ["Nothing that Flipper has recorded was left out.", ""]
    return lines + [
        "Flipper's settings, passwords and eBay sign-in details are kept outside its database and",
        "are never exported. The internal tables of the database program SQLite are skipped too.",
    ]


def _indented(names: Iterable[str]) -> list[str]:
    return textwrap.wrap(", ".join(names), 88, initial_indent=" " * 8, subsequent_indent=" " * 8)


_README_VALUES = """

HOW TO READ THE VALUES

Unknown is not zero.
    null in flipper.json and an empty cell in a CSV file mean unknown, not recorded or not
    applicable. 0 means known to be zero. An item with an empty acquisition_cost_cents has an
    unknown cost. An item with 0 was free.
    A CSV file shows an empty text as an empty cell too. flipper.json keeps the two apart:
    null is not recorded, and "" is an empty text.

Money
    Columns ending in _cents are whole cents. 24999 is 249.99.
    Columns ending in _minor belong to the column ending in _scale next to them, which says
    how many digits follow the decimal point. 8307 with scale 2 is 83.07. Miles are written
    the same way.
    Columns ending in _bps are hundredths of a percent. 1360 is 13.6 percent.
    Amounts are US dollars, unless the row has a currency column that says otherwise.
    inventory.csv, sales.csv and the table research_snapshots have ordinary amounts such as
    249.99. Nothing was rounded, except a trip with a fraction of a cent, such as 7.125, from
    an earlier version of Flipper. The table sourcing_travel has it exactly.

Dates and times
    Dates are written as year-month-day: 2026-09-20.
    Times are in UTC, written as 2026-09-20T12:00:00Z or as 2026-09-20 12:00:00.

Links between tables
    inventory_internal_id is the internal_id of a row in inventory_items, where inventory_id
    is the Q-number you know. sale_internal_id leads to a row in sales in the same way.

Lists and details
    Columns ending in _json hold more than one value. They are ordinary JSON in flipper.json,
    and the same JSON as text in the CSV files.

Yes and no
    1 is yes and 0 is no, in columns such as excluded or is_baseline.

Text that looks like a formula
    A CSV text that starts with = + - @ or with a tab or a line break has an apostrophe (')
    in front, so that a spreadsheet shows it instead of running it. The apostrophe is not
    part of your data. flipper.json has the exact text.

Data that is neither text nor a number is written as base64.
"""


def _readme_tables(contents: _Contents) -> list[str]:
    # A longer name of a later table then only moves its own line.
    width = max(map(len, _TABLE_NOTES))
    lines = ["", "", "TABLES, WITH THEIR NUMBER OF ROWS", ""]
    for table in contents.tables:
        note = _TABLE_NOTES.get(table.name, _UNKNOWN_TABLE_NOTE)
        if table.name.endswith("_id_sequence"):
            note = _SEQUENCE_NOTE
        lines.append(f"{table.name:<{width}} {len(table.rows):>7}   {note}")
    return lines


# Checking an archive

# What reading a damaged archive can raise, depending on which of its bytes are wrong.
_UNREADABLE = (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, ValueError)


def _check_archive(source: Path | BinaryIO) -> dict:
    """Return the manifest of an intact archive, or raise with every problem found."""
    try:
        archive = zipfile.ZipFile(source)
    except _UNREADABLE as exc:
        raise ExportError("the export is not a readable ZIP archive") from exc
    with archive:
        manifest = _read_manifest(archive)
        problems = _file_problems(archive, manifest) or _data_problems(archive, manifest)
    if problems:
        raise ExportError(*problems)
    return manifest


def _read_manifest(archive: zipfile.ZipFile) -> dict:
    """Load the manifest and make sure it can be trusted before using anything it says."""
    if MANIFEST_FILENAME not in archive.namelist():
        raise ExportError(f"{MANIFEST_FILENAME} is missing; this is not a complete export")
    try:
        manifest = json.loads(archive.read(MANIFEST_FILENAME))
    except _UNREADABLE as exc:
        raise ExportError(f"{MANIFEST_FILENAME} is damaged") from exc
    if not isinstance(manifest, dict) or manifest.get("format") != EXPORT_FORMAT:
        raise ExportError("this archive is not a portable export from Flipper")
    version = manifest.get("format_version")
    if version != EXPORT_FORMAT_VERSION:
        raise ExportError(
            f"the export has format version {version}, but this Flipper only reads version "
            f"{EXPORT_FORMAT_VERSION}"
        )
    if manifest.get(CHECKSUM_KEY) != _checksum(manifest) or not _is_complete(manifest):
        raise ExportError(f"{MANIFEST_FILENAME} was changed after the export")
    return manifest


def _is_complete(manifest: dict) -> bool:
    """Whether all that this module reads from a manifest is there, with the right types."""
    expected = {
        "created_at": str,
        "schema_version": int,
        "serials_included": bool,
        "left_out": list,
        "attachment_count": int,
        "row_counts": dict,
        "files": list,
    }
    return (
        all(isinstance(manifest.get(key), kind) for key, kind in expected.items())
        and all(isinstance(entry, dict) for entry in manifest["left_out"])
        and all(
            isinstance(entry, dict)
            and isinstance(entry.get("path"), str)
            and {"size_bytes", "sha256"} <= entry.keys()
            for entry in manifest["files"]
        )
        and any(entry["path"] == DATA_FILENAME for entry in manifest["files"])
    )


def _file_problems(archive: zipfile.ZipFile, manifest: dict) -> list[str]:
    """Compare the files in the archive with the manifest, in both directions."""
    problems = []
    found = Counter(name for name in archive.namelist() if not name.endswith("/"))
    expected = {MANIFEST_FILENAME}
    for entry in manifest["files"]:
        expected.add(entry["path"])
        label = _label(entry)
        if entry["path"] not in found:
            problems.append(f"{label} is missing")
            continue
        measured = _measure(archive, entry["path"])
        if measured is None:
            problems.append(f"{label} is damaged")
        elif measured != (entry["size_bytes"], entry["sha256"]):
            problems.append(f"{label} was changed after the export")
    for name in sorted(found):
        if name not in expected:
            problems.append(f"{name} does not belong to this export")
        elif found[name] > 1:
            problems.append(f"{name} is in the archive more than once")
    return problems


def _label(entry: dict) -> str:
    """Name a file in a message; an attachment by its ID, because its name may be private."""
    if "attachment_id" not in entry:
        return entry["path"]
    folder = entry["path"].rpartition("/")[0]
    return f"attachment {entry['attachment_id']} in {folder}"


def _measure(archive: zipfile.ZipFile, path: str) -> tuple[int, str] | None:
    """The size and checksum of a file as it is now, or None if it cannot be unpacked."""
    digest = hashlib.sha256()
    size = 0
    try:
        with archive.open(path) as reader:
            while chunk := reader.read(_CHUNK_BYTES):
                digest.update(chunk)
                size += len(chunk)
    except _UNREADABLE:
        return None
    return size, digest.hexdigest()


def _data_problems(archive: zipfile.ZipFile, manifest: dict) -> list[str]:
    """Hold ``flipper.json`` to what the manifest says about rows and about what is left out."""
    tables = json.loads(archive.read(DATA_FILENAME))["tables"]
    problems = []
    if {name: len(rows) for name, rows in tables.items()} != manifest["row_counts"]:
        problems.append(f"{DATA_FILENAME} does not have the rows that {MANIFEST_FILENAME} counts")
    withheld = {name for entry in manifest["left_out"] for name in entry.get("columns", ())}
    shown = {
        f"{table}.{column}"
        for table, rows in tables.items()
        for row in rows
        for column, value in row.items()
        if value is not None
    }
    for name in sorted(withheld & shown):
        problems.append(f"{DATA_FILENAME} shows {name}, which should have been left out")
    return problems


def _utc_moment(now: datetime | None) -> datetime:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be a timezone-aware datetime")
    return now.astimezone(timezone.utc).replace(microsecond=0)
