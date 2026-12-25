"""Read comparable listings that the owner pastes from their own spreadsheet.

A paste is taken as a whole or not at all, and every problem is reported in one go, by row, so it
can be fixed in the spreadsheet and pasted again. Nothing is guessed: a cell that could mean two
things is a problem, a blank cell is unknown, and unknown is never read as zero.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from functools import partial
from urllib.parse import urlsplit

from deals.comparables import (
    MAX_NOTES_LENGTH,
    MAX_SOURCE_LENGTH,
    MAX_TITLE_LENGTH,
    MAX_URL_LENGTH,
    ComparableCondition,
    ComparableType,
)
from inventory.details import CONDITIONS

IMPORT_COLUMNS: tuple[str, ...] = (
    "type",
    "price",
    "shipping",
    "date",
    "condition",
    "marketplace",
    "title",
    "url",
    "notes",
)
REQUIRED_COLUMNS = ("type", "price")
MAX_IMPORT_ROWS = 100
MAX_LISTED_PROBLEMS = 20
# The same limit as in inventory/amounts.py, so that an imported row can still be edited by hand.
MAX_DOLLARS = Decimal("99999999.99")

_TYPES = {
    "sold": ComparableType.SOLD,
    "asking": ComparableType.ACTIVE_ASKING,
    "active": ComparableType.ACTIVE_ASKING,
}


def _words(text: str) -> str:
    """The words alone, so that "Used, tested" and "used_tested" are the same."""
    return " ".join(re.findall(r"[^\W_]+", text.casefold()))


_SHORT_CONDITIONS = {_words(condition.value): condition for condition in ComparableCondition}
# The pages show longer names, and what they show is taken back.
_CONDITIONS = (
    _SHORT_CONDITIONS
    | {_words(name): ComparableCondition(key) for key, name in CONDITIONS.items()}
    | {"not stated": ComparableCondition.UNKNOWN}
)
_AMOUNT = re.compile(r"\$? ?((?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]{1,2})?)")
# Everything but tab and line feed, plus the halves of characters that a wrong decoding leaves.
_HIDDEN_CHARACTER = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]")


@dataclass(frozen=True)
class ImportedComparable:
    """One pasted row. The fields are in the order of ``IMPORT_COLUMNS``."""

    evidence_type: ComparableType
    price_cents: int
    buyer_shipping_cents: int | None  # None = not recorded, 0 = known to be free
    event_date: date | None
    condition: ComparableCondition
    marketplace: str
    title: str
    url: str
    notes: str


class ComparableImportError(ValueError):
    """Nothing was imported. ``problems`` says what to fix, ``omitted`` how many are not listed."""

    def __init__(self, problems: Sequence[str]) -> None:
        self.problems: tuple[str, ...] = tuple(problems[:MAX_LISTED_PROBLEMS])
        self.omitted = len(problems) - len(self.problems)
        closing = [f"And {self.omitted} more."] if self.omitted else []
        super().__init__("\n".join([*self.problems, *closing]))


class _CellError(ValueError):
    """What is wrong with a cell, worded to follow the name of its column."""


def template_csv() -> str:
    """The header row alone, so no example can be imported as if it were research."""
    return ",".join(IMPORT_COLUMNS) + "\r\n"


def parse_comparables(text: str, *, today: date) -> tuple[ImportedComparable, ...]:
    """Read pasted rows, or raise ``ComparableImportError`` with everything that is wrong.

    Rows are numbered as in a spreadsheet: the first pasted row is row 1 and blank rows count. A
    header without any rows below it is valid and gives an empty result.
    """
    delimiter, rows = _read_table(text)
    if not rows:
        raise ComparableImportError(
            ["There is nothing to import. Start with a row of column names, like type and price."]
        )
    (_, header), *data = rows
    names = [_clean(cell) for cell in header]
    columns = [name.casefold() for name in names]
    if not set(columns) & set(IMPORT_COLUMNS):
        shown = _quoted(", ".join(name for name in names if name))
        raise ComparableImportError(
            [
                "The first row must hold the column names, with commas or tabs between them, such"
                f" as type,price,shipping,date. It reads {shown}."
            ]
        )
    problems = _header_problems(names, columns)
    if len(data) > MAX_IMPORT_ROWS:
        problems.append(f"There are {len(data)} rows. Paste at most {MAX_IMPORT_ROWS} at a time.")
    readers = _readers(today)
    for missing in set(REQUIRED_COLUMNS).difference(columns):
        del readers[missing]  # the header problem covers it; do not repeat it for every row
    imported = []
    for number, cells in data:
        misplaced = _misplaced(cells, columns, delimiter)
        if misplaced:
            problems.append(f"Row {number}: {misplaced}")
            if delimiter == ",":
                continue  # a stray comma shifts the cells after it, so they would all look wrong
        by_column = dict(zip(columns, cells))
        values = []
        for column, read in readers.items():
            try:
                values.append(_read_cell(by_column.get(column, ""), read))
            except _CellError as error:
                problems.append(f"Row {number}: {column} {error}")
        if not problems:
            imported.append(ImportedComparable(*values))
    if problems:
        raise ComparableImportError(problems)
    return tuple(imported)


def _readers(today: date) -> dict[str, Callable[[str], object]]:
    """How each column is read, in the order of the fields of ``ImportedComparable``."""
    return {
        "type": _read_type,
        "price": _read_amount,
        "shipping": _read_shipping,
        "date": partial(_read_date, today=today),
        "condition": _read_condition,
        "marketplace": partial(_read_line, limit=MAX_SOURCE_LENGTH),
        "title": partial(_read_line, limit=MAX_TITLE_LENGTH),
        "url": _read_url,
        "notes": _read_notes,
    }


def _read_table(text: str) -> tuple[str, list[tuple[int, list[str]]]]:
    """Return the delimiter, which the first filled row decides, and the filled rows, numbered."""
    text = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    header = next((line for line in text.split("\n") if _clean(line)), "")
    delimiter = "\t" if "\t" in header else ","
    rows = enumerate(_split_rows(text, delimiter), start=1)
    return delimiter, [(number, cells) for number, cells in rows if any(map(_clean, cells))]


def _split_rows(text: str, delimiter: str) -> Iterator[list[str]]:
    """Split a paste into rows of cells.

    The csv module trusts every opening quotation mark, but spreadsheets paste a title such as
    "READ" RTX 3080 as it is, and a mark without a partner would silently swallow the rows below.
    Here a mark opens a quoted cell only if another one closes that same cell.
    """
    # Pasted cells hold no tabs, so a mark never looks past the next tab for its partner.
    inside = r'[^"\t]|""' if delimiter == "\t" else r'[^"]|""'
    cell = re.compile(rf' *"((?:{inside})*+)" *(?=[{delimiter}\n]|\Z)|([^{delimiter}\n]*)')
    row: list[str] = []
    position = 0
    while True:
        match = cell.match(text, position)
        quoted, plain = match.groups()
        row.append(plain if quoted is None else quoted.replace('""', '"'))
        position = match.end()
        if text[position : position + 1] != delimiter:
            yield row
            row = []
            if position == len(text):
                return
        position += 1


def _header_problems(names: Sequence[str], columns: Sequence[str]) -> list[str]:
    problems = [
        f'The first row needs a column named "{required}".'
        for required in REQUIRED_COLUMNS
        if required not in columns
    ]
    problems.extend(
        f'The first row names "{column}" more than once. Keep one of them.'
        for column in IMPORT_COLUMNS
        if columns.count(column) > 1
    )
    unknown = [
        _quoted(name)
        for name, column in zip(names, columns)
        if column and column not in IMPORT_COLUMNS
    ]
    if unknown:
        problems.append(
            f"These columns cannot be imported: {', '.join(unknown)}. Remove them, or use the"
            f" names {', '.join(IMPORT_COLUMNS)}."
        )
    return problems


def _misplaced(cells: Sequence[str], columns: Sequence[str], delimiter: str) -> str | None:
    """Say why the cells of a row do not line up with the columns, or return None if they do."""
    if _is_two_rows(cells, columns, delimiter):
        return "a quotation mark without a partner joins it with the row below. Remove that mark."
    if delimiter == "," and columns.count("price") == 1:
        price, following = map(_clean, [*cells[columns.index("price") :], "", ""][:2])
        if _is_cut_in_two(price, following):
            return (
                f'price looks cut in two at its comma. Put "{price},{following}" in quotation marks'
                f" or leave out the comma. If it really is {price}, write it with cents."
            )
    stray = [
        cell
        for index, cell in enumerate(cells)
        if _clean(cell) and (index >= len(columns) or not columns[index])
    ]
    if not stray:
        return None
    hint = " Text that contains a comma needs quotation marks." if delimiter == "," else ""
    return f"there is no column name above {_quoted(', '.join(stray))}.{hint}"


def _is_two_rows(cells: Sequence[str], columns: Sequence[str], delimiter: str) -> bool:
    """Whether a stray quotation mark joined rows, so that several lines each read as a row.

    A note with line breaks is fine. Only a row has a type and a price in the right places.
    """
    complete = 0
    for line in delimiter.join(cells).split("\n"):
        alone = dict(zip(columns, map(_clean, line.split(delimiter))))
        if alone.get("type", "").casefold() in _TYPES and _AMOUNT.fullmatch(alone.get("price", "")):
            complete += 1
    return complete > 1


def _is_cut_in_two(price: str, following: str) -> bool:
    """Whether an unquoted "$1,249.99" was split into "$1" and "249.99".

    Read as they stand, those two cells would be a $1.00 sale with $249.99 shipping. A real
    three-digit shipping charge has no leading zero and is hardly ever above the price.
    """
    thousands = re.fullmatch(r"\$? ?([0-9]{1,3})", price)
    rest = re.fullmatch(r"[0-9]{3}(\.[0-9]{1,2})?", following)
    if not thousands or not rest:
        return False
    return following.startswith("0") or Decimal(following) > Decimal(thousands[1])


def _read_cell(cell: str, read: Callable[[str], object]) -> object:
    if _HIDDEN_CHARACTER.search(cell):
        raise _CellError("contains a hidden control character. Clear the cell and type it again.")
    return read(cell)


def _read_type(cell: str) -> ComparableType:
    cell = _clean(cell)
    if cell.casefold() not in _TYPES:
        raise _CellError(f"must be sold or asking, {_found(cell)}")
    return _TYPES[cell.casefold()]


def _read_amount(cell: str) -> int:
    cell = _clean(cell)
    match = _AMOUNT.fullmatch(cell)
    if not match:
        raise _CellError(f"must be a US dollar amount like 249.99 or $1,249.99, {_found(cell)}")
    dollars = Decimal(match[1].replace(",", ""))
    if dollars > MAX_DOLLARS:
        raise _CellError(f"must be at most ${MAX_DOLLARS:,}, {_found(cell)}")
    return int(dollars * 100)


def _read_shipping(cell: str) -> int | None:
    if not _clean(cell):
        return None
    try:
        return _read_amount(cell)
    except _CellError as error:
        raise _CellError(
            f"{error} Write 0 if shipping was free, or leave it blank if you do not know."
        ) from None


def _read_date(cell: str, *, today: date) -> date | None:
    cell = _clean(cell)
    if not cell:
        return None
    for layout in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            day = datetime.strptime(cell, layout).date()
        except ValueError:
            continue
        if day > today:
            raise _CellError(f"is in the future: {day}.")
        return day
    raise _CellError(f"must be a real date like 2026-12-31 or 12/31/2026, {_found(cell)}")


def _read_condition(cell: str) -> ComparableCondition:
    cell = _clean(cell)
    if not cell:
        return ComparableCondition.UNKNOWN
    if (condition := _CONDITIONS.get(_words(cell))) is None:
        known = ", ".join(_SHORT_CONDITIONS)
        raise _CellError(f"must be one of {known}, or blank, {_found(cell)}")
    return condition


def _read_line(cell: str, *, limit: int) -> str:
    return _limited(_one_line(cell), limit)


def _read_notes(cell: str) -> str:
    return _limited(cell.strip(), MAX_NOTES_LENGTH)  # line breaks inside a note are kept


def _read_url(cell: str) -> str:
    url = _limited(_clean(cell), MAX_URL_LENGTH)
    if url and not _is_plain_https(url):
        # The link is not repeated here, because it may hold a password.
        raise _CellError(
            "must be one full link that starts with https:// and has no user name or password."
        )
    return url


def _is_plain_https(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:  # such as an unfinished [address]
        return False
    return (
        parts.scheme == "https"
        and bool(parts.hostname)
        and "@" not in parts.netloc
        and " " not in url
    )


def _limited(text: str, limit: int) -> str:
    if len(text) > limit:
        raise _CellError(f"must be at most {limit} characters, and this has {len(text)}.")
    return text


def _one_line(cell: str) -> str:
    return " ".join(cell.split())


def _clean(cell: str) -> str:
    """Tidy a cell that is not free text, dropping invisible marks copied along from web pages."""
    return _one_line("".join(char for char in cell if unicodedata.category(char) != "Cf"))


def _found(cell: str) -> str:
    return f"not {_quoted(cell)}." if cell else "but it is blank."


def _quoted(cell: str) -> str:
    """Repeat a cell in a message on one line, without hidden characters, and not at length."""
    shown = "".join(char if char.isprintable() else "?" for char in _one_line(cell))
    return f'"{shown}"' if len(shown) <= 60 else f'"{shown[:57]}..."'
