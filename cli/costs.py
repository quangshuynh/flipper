"""Commands for what an item cost: the purchase, repairs and other expenses, and the trip."""

from __future__ import annotations

import argparse
from decimal import Decimal

from cli.common import (
    UNKNOWN,
    add_asking_options,
    add_command,
    add_group,
    asks_again,
    day_or_today,
    dollars,
    edited,
    exact_number,
    heading,
    line,
    or_unknown,
    print_asking,
    print_cost_so_far,
    whole_number,
)
from inventory.amounts import format_money
from inventory.costs import (
    EXPENSE_CATEGORIES,
    CostLedger,
    ExpenseRecord,
    parse_purchase_costs,
)
from inventory.errors import InventoryValidationError
from inventory.never_known import ask_again, stop_asking
from inventory.store import InventoryRecord, InventoryStore, SourcingTravelRecord


def add_cost_commands(inventory) -> None:
    costs = add_command(inventory, "costs", _costs, "show what an item cost, part by part")
    costs.add_argument("inventory_id")

    change = add_command(
        inventory,
        "set-costs",
        _set_costs,
        "correct what you paid for an item",
        more="What you do not name stays as it is. The word unknown clears an amount.",
    )
    change.add_argument("inventory_id")
    change.add_argument("--price", "--cost", dest="price", help="what you paid for the item")
    change.add_argument("--tax", help="purchase tax on top of the price, 0 for none")
    change.add_argument(
        "--inbound-shipping", dest="shipping", help="shipping on top of the price, 0 for none"
    )
    change.add_argument(
        "--all-in", action="store_true", help="the price is everything, tax and shipping included"
    )
    add_asking_options(change)

    expense = add_group(
        inventory, "expense", "keep repairs and other costs of an item", nested=True
    )
    add = add_command(expense, "add", _add_expense, "record a cost, or money you got back")
    add.add_argument("inventory_id")
    add.add_argument("--category", required=True, help=", ".join(EXPENSE_CATEGORIES))
    add.add_argument(
        "--amount", required=True, help="how much in USD, without a minus for money you got back"
    )
    add.add_argument("--date", help="day of the cost (YYYY-MM-DD, default today)")
    add.add_argument("--note", default="", help="what it was for")
    void = add_command(expense, "void", _void_expense, "stop counting a cost, but keep it")
    void.add_argument("expense_id")
    void.add_argument("--reason", default="", help="why it does not count")
    restore = add_command(expense, "restore", _restore_expense, "count a voided cost again")
    restore.add_argument("expense_id")

    travel = add_command(
        inventory,
        "travel",
        _travel,
        "show or record the trip to pick an item up",
        more="Without options it shows the trip. What you do not name stays as it is. A sale stays "
        "provisional while the fuel or the other expenses are unknown, so enter 0 where there was "
        "none.",
    )
    travel.add_argument("inventory_id")
    number, minutes = or_unknown(exact_number), or_unknown(whole_number)
    for option, name, read, help_text in (
        ("--miles", "round_trip_miles", number, "miles there and back"),
        ("--fuel", "fuel_cost", number, "what the fuel cost"),
        ("--other", "additional_expense", number, "tolls, parking, and so on"),
        ("--minutes", "travel_minutes", minutes, "minutes there and back"),
    ):
        travel.add_argument(option, dest=name, type=read, help=help_text)
    travel.add_argument("--note", help="a note for yourself")
    travel.add_argument("--clear", action="store_true", help="erase everything about the trip")


def _costs(store: InventoryStore, args: argparse.Namespace) -> None:
    _print_costs(store, store.get(args.inventory_id))


def _print_costs(store: InventoryStore, record: InventoryRecord) -> None:
    basis = record.cost_basis
    print(heading(record))
    covers = "without tax and shipping" if basis.itemized else "tax and shipping included"
    price = basis.purchase_price
    print(f"Purchase price: {UNKNOWN if price is None else f'{dollars(price)}, {covers}'}")
    if basis.itemized:
        print(f"Purchase tax: {dollars(basis.purchase_tax)}")
        print(f"Shipping to you: {dollars(basis.inbound_shipping)}")
    for expense in CostLedger(store).list_expenses(record.inventory_id):
        print(f"Expense: {expense_line(expense)}")
    if travel := store.get_sourcing_travel(record.inventory_id):
        print(f"Sourcing travel: {_travel_cost(travel)}")
    print_cost_so_far(record)


def expense_line(expense: ExpenseRecord) -> str:
    voided = ""
    if expense.voided_at is not None:
        voided = f"voided: {expense.void_reason}" if expense.void_reason else "voided"
    return line(
        expense.expense_id,
        expense.incurred_on,
        expense.label,
        format_money(expense.signed_cents),
        expense.note,
        voided,
    )


def _text(amount: Decimal | None) -> str:
    """The text of a stored amount in a form field, blank while it is unknown."""
    return "" if amount is None else f"{amount:f}"


def _set_costs(store: InventoryStore, args: argparse.Namespace) -> None:
    record = store.get(args.inventory_id)
    again = asks_again(args, others=(args.price, args.tax, args.shipping, args.all_in))
    if again is not None:
        change = ask_again if again else stop_asking
        print_asking(change(store, record.inventory_id), again=again)
        _print_costs(store, store.get(record.inventory_id))
        return
    basis = record.cost_basis
    stored = {
        "price": _text(basis.purchase_price),
        "tax": _text(basis.purchase_tax),
        "shipping": _text(basis.inbound_shipping),
    }
    if args.all_in:
        stored |= {"tax": "", "shipping": ""}
        given = [getattr(args, name) for name in stored]
        fields = stored if given == [None] * len(given) else edited(stored, args)
    else:
        fields = edited(stored, args)
    itemized = basis.itemized or args.tax is not None or args.shipping is not None
    costs = parse_purchase_costs(**fields, all_in=args.all_in or not itemized)
    if not CostLedger(store).set_purchase_costs(record.inventory_id, costs):
        print("Nothing changed")
    _print_costs(store, store.get(record.inventory_id))


def _add_expense(store: InventoryStore, args: argparse.Namespace) -> None:
    expense = CostLedger(store).add_expense(
        args.inventory_id,
        category=args.category,
        amount=args.amount,
        incurred_on=day_or_today(args.date),
        note=args.note,
    )
    _print_expense(store, "Recorded", expense)


def _void_expense(store: InventoryStore, args: argparse.Namespace) -> None:
    expense = CostLedger(store).void_expense(args.expense_id, reason=args.reason)
    _print_expense(store, "Voided", expense)


def _restore_expense(store: InventoryStore, args: argparse.Namespace) -> None:
    _print_expense(store, "Restored", CostLedger(store).restore_expense(args.expense_id))


def _print_expense(store: InventoryStore, done: str, expense: ExpenseRecord) -> None:
    print(f"{done} for {expense.inventory_id}: {expense_line(expense)}")
    print_cost_so_far(store.get(expense.inventory_id))


def _travel(store: InventoryStore, args: argparse.Namespace) -> None:
    record = store.get(args.inventory_id)
    travel = store.get_sourcing_travel(record.inventory_id)
    minutes = travel.travel_minutes if travel else None
    stored = {
        "round_trip_miles": _text(travel.round_trip_miles) if travel else "",
        "fuel_cost": _text(travel.fuel_cost) if travel else "",
        "additional_expense": _text(travel.additional_expense) if travel else "",
        "travel_minutes": "" if minutes is None else str(minutes),
        "note": travel.note if travel else "",
    }
    changes = any(getattr(args, name) is not None for name in stored)
    if args.clear:
        if changes:
            raise InventoryValidationError("use --clear without other options")
        store.clear_sourcing_travel(record.inventory_id)
        travel = None
    elif changes:
        travel = store.set_sourcing_travel(record.inventory_id, **edited(stored, args))
    print(heading(record))
    if travel is None:
        print("No trip recorded")
    else:
        miles, minutes = travel.round_trip_miles, travel.travel_minutes
        print(f"Miles there and back: {UNKNOWN if miles is None else f'{miles:f}'}")
        print(f"Minutes there and back: {UNKNOWN if minutes is None else minutes}")
        print(f"Fuel: {dollars(travel.fuel_cost)}")
        print(f"Other expenses: {dollars(travel.additional_expense)}")
        if travel.note:
            print(f"Note: {travel.note}")
    print_cost_so_far(store.get(record.inventory_id))


def _travel_cost(travel: SourcingTravelRecord) -> str:
    """What the trip cost as far as it is known, and which part is not."""
    parts = {"fuel": travel.fuel_cost, "other expenses": travel.additional_expense}
    missing = [name for name, amount in parts.items() if amount is None]
    if len(missing) == len(parts):
        return UNKNOWN
    return dollars(travel.recorded_expense) + (f", {missing[0]} unknown" if missing else "")
