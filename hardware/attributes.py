"""Typed product details: how one answer is read, stored and shown.

A category in ``hardware.catalog`` is only a list of these specifications. Reading and formatting
live here, once per kind of value, so that a new category needs no code of its own.

Unknown is never stored as an answer. A blank field parses to ``None`` and is not recorded, which
keeps it apart from "no" and from a known zero.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

MAX_TEXT_LENGTH = 120
_GB_PER_TB = 1000  # as drives are sold, not 1024

# Upper limits for a specification that sets none, so that every error can name a full range.
_LARGEST_NUMBER = 1_000_000_000
_LARGEST_CAPACITY_GB = 1000 * _GB_PER_TB

# ASCII digits only and a bounded length: no signs, exponents, separators or other scripts.
_WHOLE = re.compile(r"[0-9]{1,12}")
_DECIMAL = re.compile(r"[0-9]{1,12}(?:\.[0-9]{1,3})?|\.[0-9]{1,3}")
_CAPACITY = re.compile(rf"({_DECIMAL.pattern}) ?(GB|TB)?", re.IGNORECASE)

# The spaces in "2 x 16 GB" and "2 TB" that a listing title can do without.
_SPACED_SIZE = re.compile(r"(?<=\d) (?:(x) (?=\d)|(?=[GT]B\b))")

Value = str | int | bool


class AttributeKind(StrEnum):
    TEXT = "text"
    INTEGER = "integer"
    DECIMAL = "decimal"  # stored as canonical text such as "4.5", so it stays exact
    CAPACITY = "capacity"  # stored as whole gigabytes
    CHOICE = "choice"
    YES_NO = "yes_no"  # yes, no, or not recorded


class AttributeValidationError(ValueError):
    """An answer that cannot be recorded. The message starts with the label of the field."""


@dataclass(frozen=True)
class AttributeSpec:
    """One detail of a product.

    ``key`` is stored with every item, and so is the text of a choice: neither may change once it
    has been used. ``suggestions`` are offered but not enforced, ``choices`` are enforced.
    """

    key: str
    label: str
    kind: AttributeKind = AttributeKind.TEXT
    unit: str = ""
    choices: tuple[str, ...] = ()
    suggestions: tuple[str, ...] = ()
    minimum: int | None = None
    maximum: int | None = None
    hint: str = ""
    title_format: str = ""  # such as "{value}-Core"; empty keeps it out of listing titles
    buyer_facing: bool = True  # False keeps an internal check out of listing text


def parse_value(spec: AttributeSpec, raw: str) -> Value | None:
    """Read one submitted answer. Blank means not recorded; an unreadable answer raises."""
    text = _tidy(raw)
    return _PARSERS[spec.kind](spec, text) if text else None


def format_value(spec: AttributeSpec, value: Value) -> str:
    """Text for a spec table: "16 GB", "4.5 GHz", "98%", "Yes"."""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if spec.kind is AttributeKind.CAPACITY and isinstance(value, int):
        return _capacity_text(value)
    if not spec.unit:
        return str(value)
    return f"{value}%" if spec.unit == "%" else f"{value} {spec.unit}"


def compact_value(spec: AttributeSpec, value: Value) -> str:
    """Text for a listing title, where space is short: "2TB", "4.5GHz", "2x16GB"."""
    if spec.unit:
        return f"{value}{spec.unit}"
    return _SPACED_SIZE.sub(r"\1", format_value(spec, value))


def input_value(spec: AttributeSpec, value: Value | None) -> str:
    """Text for a form field. ``parse_value`` reads it back as the same value."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if spec.kind is AttributeKind.CAPACITY:
        return format_value(spec, value)  # with its unit, since a bare number means GB
    return str(value)


def _tidy(raw: str) -> str:
    """Collapse whitespace and drop the invisible marks that copied web text can carry.

    Without this, an unseen mark in front of "8" would be refused for no reason a person could see.
    """
    visible = (character for character in raw if unicodedata.category(character) != "Cf")
    return " ".join("".join(visible).split())


def _parse_text(spec: AttributeSpec, text: str) -> str:
    if len(text) > MAX_TEXT_LENGTH:
        raise AttributeValidationError(f"{spec.label} must be at most {MAX_TEXT_LENGTH} characters")
    # Cs is half of a broken character, which could be accepted here but never saved or shown.
    if any(unicodedata.category(character) in ("Cc", "Cs") for character in text):
        raise AttributeValidationError(f"{spec.label} must not contain control characters")
    return text


def _parse_integer(spec: AttributeSpec, text: str) -> int:
    number = _number_in_range(spec, text, _WHOLE)
    if number is None:
        raise AttributeValidationError(f"{spec.label} must be a whole number {_range(spec)}")
    return int(number)


def _parse_decimal(spec: AttributeSpec, text: str) -> str:
    number = _number_in_range(spec, text, _DECIMAL)
    if number is None:
        raise AttributeValidationError(
            f"{spec.label} must be a number {_range(spec)}, with at most 3 decimals"
        )
    return _plain(number)


def _parse_capacity(spec: AttributeSpec, text: str) -> int:
    lowest = max(spec.minimum or 1, 1)
    highest = _LARGEST_CAPACITY_GB if spec.maximum is None else spec.maximum
    match = _CAPACITY.fullmatch(text)
    if match:
        in_terabytes = (match[2] or "").upper() == "TB"
        gigabytes = Decimal(match[1]) * (_GB_PER_TB if in_terabytes else 1)
        if gigabytes == int(gigabytes) and lowest <= gigabytes <= highest:
            return int(gigabytes)
    raise AttributeValidationError(
        f"{spec.label} must be a size from {_capacity_text(lowest)} to {_capacity_text(highest)},"
        " in whole GB"
    )


def _parse_choice(spec: AttributeSpec, text: str) -> str:
    for choice in spec.choices:
        if choice.casefold() == text.casefold():
            return choice
    raise AttributeValidationError(f"{spec.label} must be one of: {', '.join(spec.choices)}")


def _parse_yes_no(spec: AttributeSpec, text: str) -> bool:
    answer = text.casefold()
    if answer not in ("yes", "no"):
        raise AttributeValidationError(f"{spec.label} must be yes or no")
    return answer == "yes"


_PARSERS: dict[AttributeKind, Callable[[AttributeSpec, str], Value]] = {
    AttributeKind.TEXT: _parse_text,
    AttributeKind.INTEGER: _parse_integer,
    AttributeKind.DECIMAL: _parse_decimal,
    AttributeKind.CAPACITY: _parse_capacity,
    AttributeKind.CHOICE: _parse_choice,
    AttributeKind.YES_NO: _parse_yes_no,
}


def _limits(spec: AttributeSpec) -> tuple[int, int]:
    return spec.minimum or 0, _LARGEST_NUMBER if spec.maximum is None else spec.maximum


def _range(spec: AttributeSpec) -> str:
    lowest, highest = _limits(spec)
    return f"from {lowest} to {format_value(spec, highest)}"


def _number_in_range(spec: AttributeSpec, text: str, pattern: re.Pattern[str]) -> Decimal | None:
    """The number, or None if it is malformed or out of range.

    The unit of the field may be typed too, because figures are often copied as "4.5 GHz".
    """
    if spec.unit and text.casefold().endswith(spec.unit.casefold()):
        text = text[: -len(spec.unit)].rstrip()
    if not pattern.fullmatch(text):
        return None
    lowest, highest = _limits(spec)
    number = Decimal(text)
    return number if lowest <= number <= highest else None


def _plain(number: Decimal) -> str:
    text = format(number, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _capacity_text(gigabytes: int) -> str:
    """Terabytes when two decimals are enough to be exact, otherwise gigabytes."""
    if gigabytes >= _GB_PER_TB and gigabytes % 10 == 0:
        return f"{_plain(Decimal(gigabytes) / _GB_PER_TB)} TB"
    return f"{gigabytes} GB"
