"""Commands about one item: what it is, its serial numbers, and its way in and out of stock."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from cli.common import (
    UNKNOWN,
    add_command,
    add_group,
    dollars,
    gain,
    heading,
    item_cost,
    line,
    print_cost_so_far,
    print_unknown_costs,
    print_wrapped,
    today,
    typed,
)
from cli.costs import expense_line
from cli.research import value_line
from cli.sales import profit_text, result_text
from cli.selling import listing_line, offer_line, print_still_online, print_without_a_sale
from hardware.attributes import (
    AttributeKind,
    AttributeSpec,
    AttributeValidationError,
)
from hardware.catalog import (
    CATEGORIES,
    CategorySpec,
    UnknownCategoryError,
    category,
    describe,
    parse_attributes,
)
from inventory.archive import (
    ARCHIVE_REASONS,
    WRITE_OFF_REASONS,
    archive_item,
    archive_reason_label,
    bring_back,
    entered_when_it_left,
)
from inventory.details import (
    CONDITIONS,
    COSMETIC_GRADES,
    FIELD_LABELS,
    WARRANTY_STATUSES,
    ItemDetails,
    ItemDetailsRepository,
    SerialRecord,
    form_fields,
    parse_details,
    warranty_state,
)
from inventory.errors import InventoryValidationError
from inventory.store import InventoryRecord, InventoryStore
from marketplace.listings import MarketplaceListings
from marketplace.offers import Offers
from reports.item_sales import load_item_sales, over_all
from reports.service import ACTIVE_INVENTORY_STATUSES, SaleReportRow
from research.prospects import Prospects
from research.values import ItemValues
from sales.bounds import Bound
from utils.wording import capital

_LISTS = ("included", "missing")
_CHOICES = {
    "condition": CONDITIONS,
    "cosmetic_grade": COSMETIC_GRADES,
    "warranty_status": WARRANTY_STATUSES,
}
# Asked about in "Not recorded". The other fields are notes, which most items do not need.
_WORTH_RECORDING = (
    "brand",
    "model",
    "part_number",
    "condition",
    "cosmetic_grade",
    "included",
    "warranty_status",
)


def add_commands(inventory) -> None:
    details = add_command(inventory, "details", _details, "show what an item is and its condition")
    details.add_argument("inventory_id")

    edit = add_command(
        inventory,
        "describe",
        _describe,
        "record what an item is and its condition",
        more="Answers that you do not name stay as they are.",
    )
    edit.add_argument("inventory_id")
    edit.add_argument(
        "--set",
        nargs="+",
        action="extend",
        required=True,
        metavar="KEY=VALUE",
        help="for example condition=used_tested. See inventory categories for the keys. KEY= "
        "clears an answer; included=NAME and missing=NAME each add one part to their list",
    )

    categories = add_command(
        inventory, "categories", _categories, "list the categories, or the keys of one"
    )
    categories.add_argument("category", nargs="?")

    _add_serial_commands(inventory)

    archive = add_command(
        inventory,
        "archive",
        _archive,
        "take an item out of stock without selling it",
        more="For an item that is archived already it corrects the reason, and the day or the note "
        "if you name them.",
    )
    archive.add_argument("inventory_id")
    archive.add_argument("--reason", required=True, help=", ".join(ARCHIVE_REASONS))
    archive.add_argument("--date", help="day it left your stock (YYYY-MM-DD, default today)")
    archive.add_argument(
        "--refund", help="what the seller paid back, 0 for nothing. sent_back needs it"
    )
    archive.add_argument("--return-shipping", help="what sending it back to the seller cost you")
    archive.add_argument("--note", help="a note for yourself")
    back = add_command(inventory, "bring-back", _bring_back, "return an archived item to stock")
    back.add_argument("inventory_id")


def print_known(store: InventoryStore, record: InventoryRecord) -> None:
    """Print what else is recorded about an item. ``inventory show`` ends with it."""
    basis = record.cost_basis
    if basis.itemized or basis.additions + basis.travel:
        print("Costs")
        print_cost_so_far(record, indent="  ")

    details = ItemDetailsRepository(store).get(record.inventory_id)
    if details is not None:
        print("Details")
        print(f"  Category: {_spec(details.category).label}")
        if details.condition:
            print(f"  Condition: {CONDITIONS[details.condition]}")
        if details.warranty_status or details.warranty_expires_on:
            print(f"  Warranty: {warranty_state(details, today=today())[1]}")

    if record.status == "archived":
        reason = archive_reason_label(record.archive_reason)
        print("Archived")
        print(f"  {line(record.left_on or UNKNOWN, reason, record.archive_note)}")

    listings = MarketplaceListings(store).list(record.inventory_id, active_only=True)
    offers = [
        offer
        for offer in Offers(store).list(record.inventory_id)
        if record.status in ACTIVE_INVENTORY_STATUSES and offer.is_pending
    ]
    if listings or offers:
        print("Listings and offers")
        for listing in listings:
            print(f"  {listing_line(listing)}")
        for offer in offers:
            print(f"  {offer_line(offer)}")

    sales = load_item_sales(store, record)
    if sales.rows or record.status == "sold":
        print("Sales")
        print_without_a_sale(record, sales, indent="  ")
        for row in sales.rows:
            print(f"  {_sale_with_result(row)}")
        if len(sales.rows) > 1 and sales.result is not None:
            result = profit_text(sales.result.profit, sales.result.bound)
            print(f"  {over_all(len(sales.rows))}: {result}")

    values = ItemValues(store)
    value, why_none = values.current(record.inventory_id), values.why_none(record.inventory_id)
    if value is not None:
        print("Estimated value")
        print(f"  {value_line(value)}")
    elif why_none and record.status in ACTIVE_INVENTORY_STATUSES:
        print("Estimated value")
        print(f"  {line(UNKNOWN, why_none)}")


def _sale_with_result(row: SaleReportRow) -> str:
    sale = row.sale
    return line(
        sale.sale_id,
        sale.marketplace,
        dollars(sale.gross_amount, sale.currency),
        sale.sold_on,
        f"returned {sale.returned_on}" if sale.returned else "",
        result_text(row),
    )


# What an item is


def _spec(key: str) -> CategorySpec:
    """Reading must not fail when the catalog no longer has a stored category."""
    try:
        return category(key)
    except UnknownCategoryError:
        return CategorySpec(key=key, label=key, short_label=key, title_noun="")


def _details(store: InventoryStore, args: argparse.Namespace) -> None:
    _print_details(store, store.get(args.inventory_id))


def _print_details(store: InventoryStore, record: InventoryRecord) -> None:
    repository = ItemDetailsRepository(store)
    details = repository.get(record.inventory_id) or ItemDetails()
    spec = _spec(details.category)
    print(heading(record))
    print(f"Category: {spec.label}")
    for name in ("brand", "model", "part_number", "condition", "cosmetic_grade"):
        if value := getattr(details, name):
            _print_field(name, _CHOICES.get(name, {}).get(value, value))
    if details.condition_notes:
        _print_field("condition_notes", details.condition_notes)
    for label, text in describe(spec, details.attributes):
        print(f"{label}: {text}")
    for name in _LISTS:
        if parts := getattr(details, name):
            _print_field(name, "; ".join(parts))
    if details.warranty_status or details.warranty_expires_on:
        print(f"Warranty: {warranty_state(details, today=today())[1]}")
    if details.warranty_transferable is not None:
        _print_field("warranty_transferable", "yes" if details.warranty_transferable else "no")
    if details.warranty_note:
        _print_field("warranty_note", details.warranty_note)
    for serial in repository.serials(record.inventory_id):
        print(f"Serial number: {_serial_line(serial)}")

    open_questions = [name for name in _WORTH_RECORDING if not getattr(details, name)]
    open_questions += [
        attribute.key for attribute in spec.attributes if attribute.key not in details.attributes
    ]
    if open_questions:
        print_wrapped(f"Not recorded: {', '.join(open_questions)}")


def _print_field(name: str, text: str) -> None:
    print(f"{capital(FIELD_LABELS[name])}: {text.replace(chr(10), f'{chr(10)}  ')}")


def _describe(store: InventoryStore, args: argparse.Namespace) -> None:
    repository = ItemDetailsRepository(store)
    record = store.get(args.inventory_id)
    stored = repository.get(record.inventory_id) or ItemDetails()
    answers = [_answer(position, text) for position, text in enumerate(args.set, start=1)]
    fields, dropped = _with_answers(stored, answers)
    if not repository.save(record.inventory_id, parse_details(fields)):
        print("Nothing changed")
    if dropped:
        print_wrapped(f"Dropped, because the new category has no place for it: {dropped}")
    _print_details(store, record)


def _answer(position: int, text: str) -> tuple[str, str]:
    name, separator, value = text.partition("=")
    if not separator or not name.strip():
        # The text is not repeated, because it can be a serial number.
        raise InventoryValidationError(
            "write every answer as KEY=VALUE, such as condition=used_tested "
            f"(answer {position} is not written like that)"
        )
    return name.strip().removeprefix("attr:"), typed(value)


def _with_answers(
    stored: ItemDetails, answers: Sequence[tuple[str, str]]
) -> tuple[dict[str, str], str]:
    """Put answers into the form of an item. Also name stored ones that a new category drops."""
    fields = form_fields(stored)
    chosen = next((value for name, value in reversed(answers) if name == "category"), None)
    spec = _spec(stored.category)
    dropped: list[str] = []
    if chosen is not None:
        former, spec = spec, category(parse_details({"category": chosen}).category)
        for attribute in former.attributes:
            text = fields.pop(f"attr:{attribute.key}")
            if text and _fits(spec, attribute.key, text):
                fields[f"attr:{attribute.key}"] = text
            elif text:
                dropped.append(f"{attribute.label} {text}")
        fields["category"] = spec.key

    keys = {attribute.key for attribute in spec.attributes}
    suggested = {name.casefold(): name for name in spec.accessories}
    lists = {name: list(getattr(stored, name)) for name in _LISTS}
    for name, value in answers:
        if name in lists:
            lists[name] = [*lists[name], suggested.get(value.casefold(), value)] if value else []
        elif name in keys:
            fields[f"attr:{name}"] = value
        elif name in FIELD_LABELS:
            if name != "category":
                fields[name] = value
        else:
            known = ", ".join((*FIELD_LABELS, *(attribute.key for attribute in spec.attributes)))
            raise InventoryValidationError(
                f"{name} is not a key for {spec.label}; the keys are: {known}"
            )
    fields = {name: text for name, text in fields.items() if not name.startswith("included:")}
    fields["included_other"] = "\n".join(lists["included"])
    fields["missing"] = "\n".join(lists["missing"])
    return fields, "; ".join(dropped)


def _fits(spec: CategorySpec, key: str, text: str) -> bool:
    try:
        parse_attributes(spec, {key: text})
    except AttributeValidationError:
        return False
    return True


def _categories(store: InventoryStore, args: argparse.Namespace) -> None:
    if args.category is None:
        for spec in CATEGORIES:
            print(line(spec.key, spec.label))
        return
    spec = category(parse_details({"category": args.category}).category)
    print(line(spec.key, spec.label))
    print("Keys of every category")
    for name, label in FIELD_LABELS.items():
        if name != "category":
            label = "" if label == name.replace("_", " ") else label
            print_wrapped(line(name, label, _accepted_text(name)), indent="  ")
    if spec.attributes:
        print(f"Keys of {spec.label}")
    for attribute in spec.attributes:
        print_wrapped(line(attribute.key, attribute.label, _accepts(attribute)), indent="  ")
    print("Usual accessories, for included=NAME")
    for name in spec.accessories:
        print(f"  {name}")


def _accepted_text(name: str) -> str:
    if name in _CHOICES:
        return ", ".join(_CHOICES[name])
    if name in _LISTS:
        return f"{name}=NAME adds one, {name}= clears them"
    if name == "warranty_expires_on":
        return "YYYY-MM-DD"
    return "yes, no" if name == "warranty_transferable" else ""


def _accepts(attribute: AttributeSpec) -> str:
    """Say what an answer has to look like, in as few words as possible."""
    match attribute.kind:
        case AttributeKind.CHOICE:
            return ", ".join(attribute.choices)
        case AttributeKind.YES_NO:
            return "yes, no"
        case AttributeKind.CAPACITY:
            return "size, such as 16 GB or 2 TB"
        case AttributeKind.TEXT:
            return f"text, such as {attribute.suggestions[0]}" if attribute.suggestions else "text"
    number = "whole number" if attribute.kind is AttributeKind.INTEGER else "number"
    return f"{number} ({attribute.unit})" if attribute.unit else number


# Serial numbers


def _add_serial_commands(inventory) -> None:
    serial = add_group(inventory, "serial", "keep the serial numbers of an item", nested=True)
    how = (
        "Flipper asks for the number, or reads it from standard input. As an argument it would "
        "stay in the history of your shell."
    )
    add = add_command(serial, "add", _add_serial, "record a serial number", more=how)
    add.add_argument("inventory_id")
    add.add_argument("--label", default="", help="which part it belongs to, such as GPU")
    add.add_argument("typed_number", nargs="*", help=argparse.SUPPRESS)
    listed = add_command(serial, "list", _list_serials, "list serial numbers in masked form")
    listed.add_argument("inventory_id")
    for name, run, help_text in (
        ("reveal", _reveal_serial, "print one full serial number"),
        ("remove", _remove_serial, "erase one serial number for good"),
    ):
        one = add_command(serial, name, run, help_text)
        one.add_argument("inventory_id")
        one.add_argument("key", help="number in front of it in serial list")
    find = add_command(
        serial, "find", _find_serial, "find the item that has a serial number", more=how
    )
    find.add_argument("typed_number", nargs="*", help=argparse.SUPPRESS)
    inventory.choices["serial"].private = True


def _read_serial(args: argparse.Namespace) -> str:
    """Read one serial number without repeating it in any message."""
    if args.typed_number:
        raise InventoryValidationError(
            "leave the serial number out of the command, because your shell keeps commands in "
            "its history; Flipper asks for the number"
        )
    if sys.stdin.isatty():
        try:
            return input("Serial number: ")
        except EOFError:
            return ""
        except KeyboardInterrupt:
            print()
            raise InventoryValidationError("canceled; nothing was recorded") from None
    lines = [text for text in sys.stdin.read().splitlines() if text.strip()]
    if len(lines) > 1:
        raise InventoryValidationError("enter one serial number at a time")
    return lines[0] if lines else ""


def _serial_line(serial: SerialRecord) -> str:
    return line(serial.key, serial.masked, serial.label)


def _serial_key(text: str) -> int | None:
    # A number that is no key may be the serial number itself, so no message may repeat it.
    return int(text) if text.isascii() and text.isdecimal() and len(text) < 19 else None


def _add_serial(store: InventoryStore, args: argparse.Namespace) -> None:
    record = store.get(args.inventory_id)
    serial = ItemDetailsRepository(store).add_serial(
        record.inventory_id, _read_serial(args), label=args.label
    )
    print(f"Recorded for {record.inventory_id}: {_serial_line(serial)}")


def _list_serials(store: InventoryStore, args: argparse.Namespace) -> None:
    record = store.get(args.inventory_id)
    serials = ItemDetailsRepository(store).serials(record.inventory_id)
    if not serials:
        print(f"No serial numbers recorded for {record.inventory_id}.")
    for serial in serials:
        print(_serial_line(serial))


def _reveal_serial(store: InventoryStore, args: argparse.Namespace) -> None:
    print(ItemDetailsRepository(store).reveal_serial(args.inventory_id, _serial_key(args.key)))


def _remove_serial(store: InventoryStore, args: argparse.Namespace) -> None:
    record = store.get(args.inventory_id)
    ItemDetailsRepository(store).remove_serial(record.inventory_id, _serial_key(args.key))
    print(f"Erased serial number {args.key} of {record.inventory_id}. It cannot be restored.")


def _find_serial(store: InventoryStore, args: argparse.Namespace) -> None:
    found = ItemDetailsRepository(store).find_serial(_read_serial(args))
    if not found:
        print("No item has this serial number.")
    for inventory_id in found:
        record = store.get(inventory_id)
        print(line(record.inventory_id, record.status, record.title))


# Leaving stock and coming back


def _archive(store: InventoryStore, args: argparse.Namespace) -> None:
    record = archive_item(
        store,
        args.inventory_id,
        reason=args.reason,
        note=args.note,
        left_on=args.date or (None if _is_archived(store, args.inventory_id) else today()),
        refund=args.refund,
        return_shipping=args.return_shipping,
    )
    print(f"Archived {record.inventory_id}: {archive_reason_label(record.archive_reason)}")
    _print_what_it_had_cost(record)
    print_still_online(store, record)
    found = Prospects(store).bought_as(record.internal_id)
    if found is not None and found.bought_by_mistake:
        number = found.prospect_id
        print(f"If you still want to buy it, watch {number} again (prospects watch {number}).")


def _is_archived(store: InventoryStore, inventory_id: str) -> bool:
    return store.get(inventory_id).status == "archived"


def _print_what_it_had_cost(record: InventoryRecord) -> None:
    """Say whether the cost of an item that was archived counts as a loss."""
    basis, reason = record.cost_basis, record.archive_reason
    if reason in WRITE_OFF_REASONS:
        lost = basis.recorded
        bound = Bound.EXACT if basis.complete else Bound.HIGHEST
        if lost is None:
            print(f"Counted as a loss: {UNKNOWN}")
        else:
            word, amount = gain(-lost, bound)
            print(f"Counted as a {word}: {amount}")
        print_unknown_costs(basis, record.inventory_id)
    elif reason != "entered_in_error":
        print(f"Not a loss, but no longer in any total: {item_cost(basis)}")
        if reason == "split":
            print("Give its parts that cost when you add them.")


def _bring_back(store: InventoryStore, args: argparse.Namespace) -> None:
    record = bring_back(store, args.inventory_id)
    print(f"Brought back {record.inventory_id}: {record.status}")
    entered = entered_when_it_left(store, record.inventory_id)
    if entered:
        print("Still among its costs since it left. Void what no longer applies:")
        for expense in entered:
            print(f"  {expense_line(expense)}")
