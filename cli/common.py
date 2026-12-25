"""What the commands of the resale features share: opening the store, errors, dates, and wording.

A command is a function that gets the opened store and the parsed arguments, prints what was
recorded, and returns an exit status only when that is part of its answer. Whether an answer is
valid is decided by the module that owns the fact, never here.
"""

from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
import textwrap
from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime, timezone
from decimal import Decimal
from functools import wraps
from typing import NoReturn, TextIO

from inventory.amounts import format_exact, format_money, format_percent, format_share
from inventory.costs import CostBasis
from inventory.errors import (
    InventoryNotFoundError,
    InventoryValidationError,
    RecordNotFoundError,
)
from inventory.events import ItemEventNotFoundError
from inventory.store import (
    InventoryRecord,
    InventoryStore,
    SaleCostNotFoundError,
    SaleCostValidationError,
    SaleImportError,
    SaleNotFoundError,
    SourcingTravelValidationError,
)
from marketplace.channels import CHANNELS
from research.comparable_import import ComparableImportError
from sales.bounds import Bound, with_limit

UNKNOWN = "unknown"
WIDTH = 80
# Parts of the help that several commands share.
MARKETPLACES = f"{', '.join(CHANNELS)}, or another name"
DATE = "YYYY-MM-DD, default today"
NOTHING_TO_CHANGE = "nothing to change; name what to change with an option"

# What the modules raise for a wrong answer, a number that does not exist, or a database or file
# that cannot be used. Any other exception is a bug and must not look like a typing mistake.
REPORTED_ERRORS = (
    InventoryValidationError,
    InventoryNotFoundError,
    RecordNotFoundError,
    ItemEventNotFoundError,
    SaleNotFoundError,
    SaleCostNotFoundError,
    SaleCostValidationError,
    SaleImportError,
    SourcingTravelValidationError,
    ComparableImportError,
    RuntimeError,
    sqlite3.Error,
    OSError,
)

_NUMBER = re.compile(r"-?([0-9]+(\.[0-9]*)?|[0-9]{1,3}(,[0-9]{3})+(\.[0-9]*)?|\.[0-9]+)")
_MOST_DIGITS = 18  # what the database can hold in one column

Command = Callable[[InventoryStore, argparse.Namespace], int | None]


class Parser(argparse.ArgumentParser):
    """Reads a command line. The parsers of the commands in it are of the same kind.

    argparse repeats what it cannot place, and that can be a serial number.
    """

    private = False  # whether what was typed must not even be repeated as a wrong command

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.set_defaults(parser=self)  # that of the command itself takes the place of the others

    def parse_args(self, args=None, namespace=None):
        parsed, unknown = self.parse_known_args(args, namespace)
        if unknown:
            names = (text.partition("=")[0] for text in unknown)
            options = ", ".join(name for name in names if re.fullmatch("--[a-z-]+", name))
            # The parser of the command shows how it is written.
            parsed.parser.error(
                f"unknown option: {options}"
                if options
                else "there is more here than the command takes"
            )
        return parsed

    def error(self, message: str) -> NoReturn:
        # A value that an option cannot take. Its sentence would be lost below the long list of
        # everything else the command takes.
        if wrong := re.fullmatch(r"argument (\S+): (must .+)", message):
            self.exit(2, f"Error: {wrong[1]} {wrong[2]}\n")
        if self.private:
            message = (
                "choose one of these commands; what was typed is not repeated here, because it "
                "may be a serial number"
            )
        super().error(message)


# Registering


def add_group(
    commands: argparse._SubParsersAction,
    name: str,
    help_text: str,
    *,
    nested: bool = False,
    attachments: bool = False,
) -> argparse._SubParsersAction:
    """Add a group such as ``listings`` and return the object that takes its commands.

    ``main.py`` fills in where the records are, and for a group that needs them also where the
    attached files are.
    """
    group = commands.add_parser(name, help=help_text, description=_sentence(help_text))
    if not nested:  # a group inside another one shares the options of the outer group
        group.add_argument("--database", default=None, help=argparse.SUPPRESS)
    if attachments:
        group.add_argument("--attachment-root", help=argparse.SUPPRESS)
    return group.add_subparsers(dest=f"{name}_command", required=True)


def add_command(
    group: argparse._SubParsersAction, name: str, run: Command, help_text: str, *, more: str = ""
) -> argparse.ArgumentParser:
    """Add one command to a group. ``more`` is only shown by the command's own ``--help``."""
    description = " ".join((_sentence(help_text), more)).strip()
    parser = group.add_parser(
        name, help=help_text, description=description, formatter_class=_HelpFormatter
    )
    parser.set_defaults(handler=_handler(run))
    return parser


class _HelpFormatter(argparse.HelpFormatter):
    """Name the value of an option after the option, not after the form field it fills."""

    def _get_default_metavar_for_optional(self, action: argparse.Action) -> str:
        return action.option_strings[0].strip("-").replace("-", "_").upper()


def _sentence(text: str) -> str:
    return f"{capital(text)}."


def _handler(run: Command) -> Callable[[argparse.Namespace], int]:
    def handle(args: argparse.Namespace) -> int:
        try:
            return run(InventoryStore(args.database, reuse_schema_check=True), args) or 0
        except REPORTED_ERRORS as exc:
            print_error(exc, args.database)
            return 1

    return handle


def print_error(error: Exception, database: str | None) -> None:
    """Say why a command failed. SQLite does not say which file it cannot use."""
    message = str(error)
    if database and isinstance(error, sqlite3.Error):
        message = f"{message}: {os.path.abspath(database)}"
    print(f"Error: {message}", file=sys.stderr)


def reads_everything(run: Command) -> Command:
    """Let a command that works with all records name the one that finds a damaged record.

    Without it, text where an amount belongs would end the command in an error of Python.
    """

    @wraps(run)
    def explained(store: InventoryStore, args: argparse.Namespace) -> int | None:
        try:
            return run(store, args)
        except REPORTED_ERRORS:
            raise
        except (ArithmeticError, LookupError, TypeError, ValueError) as exc:
            raise InventoryValidationError(
                f"a record cannot be read ({exc}); to look for a damaged one: reports check"
            ) from exc

    return explained


# Reading options


def today() -> date:
    """The day on the owner's calendar, which is what a date option starts with."""
    return date.today()


def report_day() -> date:
    """The day that ages are counted to: the one in UTC, as in every report and page."""
    return datetime.now(timezone.utc).date()


def check_numbers(args: argparse.Namespace) -> None:
    """Refuse text that cannot be the number of an item or a purchase, without repeating it.

    The modules name what they cannot find. When the owner forgets the item, a serial number
    stands in its place.
    """
    item, owner = getattr(args, "inventory_id", None), getattr(args, "owner", None)
    if item is not None and not re.fullmatch(r"[Qq]\d+", item):
        raise InventoryValidationError("an item is named by its number, such as Q0001")
    if owner is not None and not re.fullmatch(r"[PpQq]\d+", owner):
        raise InventoryValidationError(
            "an item or a possible purchase is named by its number, such as Q0001 or P0001"
        )


def day_or_today(value: str | None) -> str:
    return today().isoformat() if value is None else value


def typed(value: str | None) -> str:
    """Return the text for a form field. The word ``unknown`` says the same as a blank."""
    return "" if value is None or value.strip().casefold() == UNKNOWN else value


def exact_number(text: str) -> Decimal:
    """Read an option for a module that takes a number instead of the text of a form.

    Which numbers make sense is decided there, so this one can be negative or have many decimals.
    """
    entered = text.strip().removeprefix("$")
    if not _NUMBER.fullmatch(entered):
        raise argparse.ArgumentTypeError("must be a number such as 249.99")
    if sum(map(str.isdigit, entered)) > _MOST_DIGITS:
        raise argparse.ArgumentTypeError(f"must be a number with at most {_MOST_DIGITS} digits")
    return Decimal(entered.replace(",", ""))


def exact_amount(text: str) -> Decimal:
    """Read an amount of money that will be recorded, with the rule of every form.

    Three digits after the point are refused, also when they are zeros: in much of the world 1.250
    is more than a thousand.
    """
    amount = exact_number(text)
    if len(text.strip().partition(".")[2]) > 2:
        raise argparse.ArgumentTypeError("must have at most two decimal places")
    return amount


def whole_number(text: str) -> int:
    if not re.fullmatch(r"-?[0-9]{1,9}", text.strip()):
        raise argparse.ArgumentTypeError("must be a whole number such as 3")
    return int(text)


def or_unknown(read: Callable[[str], object]) -> Callable[[str], str]:
    """Check an option that the word ``unknown`` can clear, and hand it on as text for a form."""

    def read_unless_unknown(text: str) -> str:
        return str(read(text)) if typed(text).strip() else ""

    return read_unless_unknown


def edited(stored: Mapping[str, str], args: argparse.Namespace) -> dict[str, str]:
    """Return a stored form with the options that were given in place of its answers.

    Each option has the name of its form field as ``dest``. Options left out keep what is stored.
    """
    given = {
        name: typed(getattr(args, name)) for name in stored if getattr(args, name, None) is not None
    }
    if not given:
        raise InventoryValidationError(NOTHING_TO_CHANGE)
    return {**stored, **given}


# Wording


def money(cents: int | None, currency: str = "USD") -> str:
    """Exact money, or ``unknown``. A known zero is shown as zero."""
    return UNKNOWN if cents is None else format_money(cents, currency)


def money_range(low: int, high: int, currency: str = "USD") -> str:
    lowest, highest = money(low, currency), money(high, currency)
    return lowest if low == high else f"{lowest} to {highest}"


def dollars(amount: Decimal | None, currency: str = "USD") -> str:
    """Like :func:`money`, for exact dollars, which can have fractions of a cent.

    Imported sales can be in another currency.
    """
    return UNKNOWN if amount is None else format_exact(amount, currency)


def percent(share: Decimal) -> str:
    """A share such as 0.249 in percent, rounded for reading."""
    return format_share(share)


def signed_percent(bps: int) -> str:
    """A correction in percent, such as -10% or +2.5%."""
    return f"{'+' if bps > 0 else ''}{format_percent(bps)}%"


def amount_text(cents: int | None) -> str:
    """The text of a stored amount in a form field, blank while it is unknown."""
    return "" if cents is None else f"{Decimal(cents).scaleb(-2):.2f}"


def heading(record: InventoryRecord) -> str:
    return f"{record.inventory_id}: {record.title}"


def print_priced(record: InventoryRecord) -> None:
    """Begin a list of amounts with the item, and say what they are for if it is several units."""
    print(heading(record))
    if record.quantity != 1:
        print(f"Every amount is for all {record.quantity} units together, as its cost is")


def capital(text: str) -> str:
    """Begin a line with text that also stands in the middle of one."""
    return f"{text[:1].upper()}{text[1:]}"


def counted(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def one_line(text: str) -> str:
    return " ".join(text.split())


def moment(stored: str) -> str:
    """A stored moment without its seconds. Every stored moment is in UTC."""
    return f"{stored[:10]} {stored[11:16]} UTC"


def line(*parts: object) -> str:
    """One record on one line. Parts that are empty are left out."""
    return " | ".join(str(part) for part in parts if part not in (None, ""))


def print_wrapped(
    text: str, *, indent: str = "", hanging: str = "  ", file: TextIO | None = None
) -> None:
    """Print a sentence or a long enumeration so that it fits an ordinary terminal."""
    filled = textwrap.fill(
        # No line may end between a currency and its amount.
        re.sub(r"\b([A-Z]{3}) (?=-?\d)", "\\1\0", text),
        WIDTH,
        initial_indent=indent,
        subsequent_indent=f"{indent}{hanging}",
        break_long_words=False,
        break_on_hyphens=False,
    )
    print(filled.replace("\0", " "), file=file)


def so_far(amount: Decimal | None, currency: str = "USD", *, complete: bool) -> str:
    """An amount, with a word that says when more of it can become known."""
    return dollars(amount, currency) + ("" if complete or amount is None else " so far")


def gain(amount: Decimal, bound: Bound) -> tuple[str, str]:
    """Name a profit or a loss, and its amount with what is certain about it."""
    loss = amount < 0
    return "loss" if loss else "profit", with_limit(dollars(abs(amount)), bound, loss=loss)


def item_cost(basis: CostBasis) -> str:
    """Everything an item cost, as far as it is known, and not only its purchase price."""
    return so_far(basis.recorded, complete=basis.complete)


def print_unknown(names: Iterable[str], *, indent: str = "") -> None:
    """Name what is still unknown, or print nothing when everything is known."""
    if missing := ", ".join(names):
        print_wrapped(f"Still unknown: {missing}", indent=indent)


def print_unknown_costs(basis: CostBasis, inventory_id: str) -> None:
    """Name what is still unknown about the cost of an item, each with the command to enter it."""
    trip = [name for name in basis.to_enter if name in basis.unknown_travel]
    others = [name for name in basis.to_enter if name not in trip]
    for names, command in ((others, "set-costs"), (trip, "travel")):
        if names:
            print_wrapped(f"Still unknown: {', '.join(names)} (inventory {command} {inventory_id})")
    print_given_up(basis.given_up, f"inventory set-costs {inventory_id}")


def print_given_up(names: Iterable[str], command: str, *, indent: str = "") -> None:
    """Name the unknown costs that nobody is asked for, with the command that changes that."""
    if given_up := ", ".join(names):
        print_wrapped(f"You will never know: {given_up} ({command} --ask-again)", indent=indent)


def print_cost_so_far(record: InventoryRecord, *, indent: str = "") -> None:
    basis = record.cost_basis
    print(f"{indent}Cost so far: {dollars(basis.recorded)}")
    if basis.recorded is None and (known := basis.additions + basis.travel):
        print(f"{indent}Known without the purchase price: {dollars(known)}")
    print_unknown(basis.to_enter, indent=indent)
    command = f"inventory set-costs {record.inventory_id}"
    print_given_up(basis.given_up, command, indent=indent)


def add_asking_options(parser: argparse.ArgumentParser) -> None:
    """Let a command that takes costs also take the statement that there is nothing to enter."""
    parser.add_argument(
        "--never-known",
        action="store_true",
        help="you will never know what is still unknown, so do not ask for it any more",
    )
    parser.add_argument(
        "--ask-again", action="store_true", help="ask for what you said you will never know"
    )


def asks_again(args: argparse.Namespace, *, others: Iterable[object]) -> bool | None:
    """Read those options: ``None`` without any. Neither goes together with anything else."""
    if not (args.never_known or args.ask_again):
        return None
    if args.never_known and args.ask_again:
        raise InventoryValidationError("choose --never-known or --ask-again, not both")
    if any(value not in (None, False) for value in others):
        option = "--never-known" if args.never_known else "--ask-again"
        raise InventoryValidationError(
            f"{option} stands on its own; enter the rest with another command"
        )
    return args.ask_again


def print_asking(names: Iterable[str], *, again: bool) -> None:
    named = ", ".join(names)
    done = "Asked for again" if again else "Not asked for any more"
    print_wrapped(f"{done}: {named}" if named else "Nothing changed")
