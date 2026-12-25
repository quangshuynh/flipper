"""Exact parsing for the amounts, dates, and addresses people type.

A blank amount is ``None``, which always means unknown. Zero must be typed to be recorded.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

from inventory.errors import InventoryValidationError

MAX_USD_CENTS = 9_999_999_999
URL_MAX = 2000
_PLAIN_AMOUNT = re.compile(r"\d+(\.\d*)?|\.\d+")
_GROUPED_AMOUNT = re.compile(r"\d{1,3}(,\d{3})+(\.\d*)?")


def plain_number(value: str | Decimal | int) -> str | None:
    """Return the digits of a nonnegative number, or ``None`` if it is not clearly one.

    A leading dollar sign and correct thousands separators are accepted. Anything ambiguous, such
    as a decimal comma, is not.
    """
    text = format(value, "f") if isinstance(value, Decimal) else str(value).strip()
    text = text.removeprefix("$").strip()
    if _GROUPED_AMOUNT.fullmatch(text):
        text = text.replace(",", "")
    return text if _PLAIN_AMOUNT.fullmatch(text) else None


def parse_usd(value: str | Decimal | int | None, label: str) -> int | None:
    """Return exact nonnegative cents, or ``None`` when the amount was left blank.

    Anything ambiguous, such as a third decimal place, is rejected instead of guessed.
    """
    if value is None or not str(value).strip():
        return None
    text = plain_number(value)
    if text is None:
        raise InventoryValidationError(f"{label} must be a dollar amount such as 249.99")
    try:
        cents = Decimal(text) * 100
    except InvalidOperation as exc:  # pragma: no cover - the pattern already excludes this
        raise InventoryValidationError(f"{label} must be a dollar amount such as 249.99") from exc
    typed = not isinstance(value, Decimal)
    if cents != cents.to_integral_value() or (typed and _has_a_third_place(text)):
        raise InventoryValidationError(f"{label} must have at most two decimal places")
    if cents > MAX_USD_CENTS:
        raise InventoryValidationError(f"{label} is too large")
    return int(cents)


def _has_a_third_place(text: str) -> bool:
    """Whether a typed number has three digits after its point, such as 1.250.

    In much of the world that is more than a thousand, so it is not even read as 1.25.
    """
    return len(text.partition(".")[2]) > 2


def required_usd(value: str | Decimal | int | None, label: str) -> int:
    """Like :func:`parse_usd`, for amounts that have to be entered."""
    cents = parse_usd(value, label)
    if cents is None:
        raise InventoryValidationError(f"{label} is required")
    return cents


def parse_percent(value: str | None, label: str, *, highest: int = 100) -> int | None:
    """Return whole basis points (13.6% is 1360), or ``None`` when left blank."""
    text = (value or "").strip().removesuffix("%").strip()
    if not text:
        return None
    if not _PLAIN_AMOUNT.fullmatch(text):
        raise InventoryValidationError(f"{label} must be a percentage such as 13.6")
    if _has_a_third_place(text):
        raise InventoryValidationError(f"{label} must have at most two decimal places")
    points = Decimal(text) * 100
    if points > highest * 100:
        raise InventoryValidationError(f"{label} must be at most {highest}%")
    return int(points)


def parse_day(
    value: str | date | None, label: str, *, now: str | None = None, required: bool = True
) -> str | None:
    """Return a canonical ``YYYY-MM-DD`` date.

    With ``now`` (a UTC timestamp) a date in the future is rejected. One day of slack keeps "today"
    valid for people whose local calendar is ahead of UTC. A year before 1900 is always a typing
    mistake: the date field of a browser turns "26" into the year 26.
    """
    text = value.isoformat() if isinstance(value, date) else (value or "").strip()
    if not text:
        if required:
            raise InventoryValidationError(f"{label} is required")
        return None
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise InventoryValidationError(f"{label} must be a date such as 2026-09-01") from exc
    if parsed.isoformat() != text:
        raise InventoryValidationError(f"{label} must be a date such as 2026-09-01")
    if parsed.year < 1900:
        raise InventoryValidationError(
            f"{label} is in the year {parsed.year}; enter all four digits of the year"
        )
    if now is not None and parsed > date.fromisoformat(now[:10]) + timedelta(days=1):
        raise InventoryValidationError(f"{label} cannot be in the future")
    return text


def clean_text(value: str | None, label: str, limit: int, *, multiline: bool = False) -> str:
    """Trim user text, normalize its line breaks, and enforce a length limit."""
    text = (value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not multiline:
        text = " ".join(text.split())
    # Control characters, and halves of a character that UTF-8 cannot store.
    if any((char < " " and char not in "\n\t") or "\ud800" <= char <= "\udfff" for char in text):
        raise InventoryValidationError(f"{label} contains characters that cannot be stored")
    if len(text) > limit:
        raise InventoryValidationError(f"{label} must be at most {limit} characters")
    return text


def parse_url(value: str | None, label: str, *, limit: int = URL_MAX) -> str | None:
    """Return a plain HTTPS address, or ``None`` when left blank. Pages show it as a link."""
    url = (value or "").strip()
    if not url:
        return None
    try:
        parts = urlsplit(url)
        valid = parts.scheme == "https" and parts.hostname and "@" not in parts.netloc
    except ValueError:
        valid = False
    if not valid or len(url) > limit or not url.isprintable() or " " in url:
        # The rejected text may contain a password, so the message does not repeat it.
        raise InventoryValidationError(
            f"{label} must be an HTTPS address of at most {limit} characters, without spaces and "
            "without a user name or password"
        )
    return url


def format_money(cents: int, currency: str = "USD") -> str:
    """Format exact hundredths the way the rest of the app does, for example ``USD 1,249.50``."""
    sign = "-" if cents < 0 else ""
    units, remainder = divmod(abs(cents), 100)
    return f"{currency} {sign}{units:,}.{remainder:02d}"


def format_exact(amount: Decimal, currency: str = "USD") -> str:
    """Format an amount that may have fractions of a cent, and show all of them."""
    places = max(2, -amount.as_tuple().exponent)
    return f"{currency} {amount:,.{places}f}"


def currency_name(code: str) -> str:
    """Name a currency inside a sentence, for example ``US dollars``, or by its code."""
    return "US dollars" if code == "USD" else code


def format_share(share: Decimal) -> str:
    """Write a share such as 0.249 in percent with one decimal, and never as a negative zero."""
    text = f"{share * 100:,.1f}%"
    return "0.0%" if text == "-0.0%" else text


def format_percent(basis_points: int) -> str:
    """Format a rate without trailing zeros, for example ``13.6`` for 1360 basis points."""
    whole, hundredths = divmod(abs(basis_points), 100)
    sign = "-" if basis_points < 0 else ""
    return f"{sign}{whole}.{hundredths:02d}".rstrip("0").rstrip(".")
