"""Commands for sales: recording one, what selling it cost, returns, and corrections.

Flipper never changes anything on a marketplace. These commands only note what happened there.
"""

from __future__ import annotations

import argparse
from decimal import Decimal

from cli.common import (
    DATE,
    MARKETPLACES,
    NOTHING_TO_CHANGE,
    UNKNOWN,
    add_asking_options,
    add_command,
    amount_text,
    asks_again,
    day_or_today,
    dollars,
    edited,
    exact_amount,
    gain,
    heading,
    line,
    moment,
    print_asking,
    print_given_up,
    print_unknown_costs,
    print_wrapped,
    so_far,
    typed,
)
from cli.selling import listing_behind, listing_line, print_still_online
from inventory.errors import InventoryValidationError
from inventory.never_known import ask_again_about_sale, stop_asking_about_sale
from inventory.store import (
    CATEGORY_OF_COST,
    RECONCILIATION_CATEGORIES,
    SALE_COST_TYPES,
    InventoryStore,
    SaleCostRecord,
    SaleRecord,
)
from marketplace.fee_profiles import FeeProfiles
from marketplace.listings import MarketplaceListings
from marketplace.price_ladder import expected_costs
from marketplace.pricing import ItemPricing
from reports.sale_receipt import sale_receipt
from reports.service import SELLING_COST_NAMES, ProfitState, SaleReportRow, load_sale_row
from sales.bounds import Bound, share_with_limit
from sales.corrections import SaleCorrections, parse_return_facts, refund_in_words
from sales.recording import (
    CostRecordedError,
    ManualSales,
    SellingCosts,
    add_selling_costs,
    facts_of,
    parse_sale_facts,
    parse_selling_costs,
)
from utils.wording import capital

_COST_OPTIONS = ("fees", "fee_credit", "shipping_cost", "refund", "other_costs")
_NOTE_ON_A_SALE = "about the sale, without names, contact details, or addresses"


def add_sale_commands(sales) -> None:
    listed = add_command(sales, "list", _list_sales, "list sales")
    listed.add_argument("--all", action="store_true", help="also show voided sales")

    show = add_command(sales, "show", _show_sale, "show one sale and how its result adds up")
    show.add_argument("sale_id")

    record = add_command(
        sales,
        "record",
        _record_sale,
        "record a completed sale by hand",
        more="Costs that you leave out stay unknown, and the profit stays provisional.",
    )
    record.add_argument("inventory_id")
    record.add_argument("--price", required=True, help="what the buyer paid for the item")
    record.add_argument(
        "--buyer-shipping", required=True, help="what the buyer paid for shipping, 0 for none"
    )
    where = record.add_mutually_exclusive_group()
    where.add_argument("--listing", help="L-number, default the only active listing of the item")
    where.add_argument("--marketplace", help=MARKETPLACES)
    record.add_argument("--date", help=f"day it was sold ({DATE})")
    _add_cost_options(record)
    record.add_argument("--note", default="", help=_NOTE_ON_A_SALE)

    costs = add_command(
        sales,
        "costs",
        _costs,
        "enter what selling it cost, in one step",
        more="An amount is added to what is recorded already and completes that kind of cost. 0 "
        "says that there was nothing more, and what you leave out stays unknown. Without options "
        "it shows what is still unknown. To correct an amount, use sales change-cost.",
    )
    costs.add_argument("sale_id")
    _add_cost_options(costs)
    add_asking_options(costs)

    edit = add_command(
        sales,
        "edit",
        _edit_sale,
        "correct a sale that was recorded by hand",
        more="What you do not name stays as it is. The word unknown clears the note.",
    )
    edit.add_argument("sale_id")
    edit.add_argument("--price", help="what the buyer paid for the item")
    edit.add_argument("--buyer-shipping", help="what the buyer paid for shipping, 0 for none")
    edit.add_argument("--marketplace", help=MARKETPLACES)
    edit.add_argument("--date", dest="sold_on", help="day it was sold (YYYY-MM-DD)")
    edit.add_argument("--note", help=_NOTE_ON_A_SALE)

    void = add_command(
        sales, "void", _void_sale, "take a sale that never happened out of the books"
    )
    void.add_argument("sale_id")
    void.add_argument("--reason", default="", help="why it does not count")
    restore = add_command(sales, "restore", _restore_sale, "bring a voided sale back")
    restore.add_argument("sale_id")

    returned = add_command(
        sales,
        "return",
        _return_sale,
        "record that a buyer sent an item back",
        more="Amounts that you leave out stay unknown. There is no result without the refund.",
    )
    returned.add_argument("sale_id")
    returned.add_argument("--date", help=f"day it came back ({DATE})")
    returned.add_argument("--refund", help="what you paid back, 0 for nothing")
    returned.add_argument("--fee-credit", help="fees you got back, 0 for nothing")
    returned.add_argument("--return-shipping", help="what the return cost you, 0 for nothing")
    returned.add_argument(
        "--reason",
        default="",
        help="why it came back, without names, contact details, or addresses",
    )
    cancel = add_command(sales, "cancel-return", _cancel_return, "take back a return")
    cancel.add_argument("return_id")

    add = add_command(
        sales,
        "add-cost",
        _add_cost,
        "record one selling cost, or money you got back",
        more="It does not say that the amount is the last one of its kind: sales confirm does.",
    )
    add.add_argument("sale_id")
    add.add_argument(
        "--type",
        dest="category",
        choices=SALE_COST_TYPES,
        required=True,
        help="what kind of cost it is",
    )
    add.add_argument("--amount", type=exact_amount, required=True, help="how much, without a minus")
    add.add_argument("--currency", help="has to be the currency of the sale, which is the default")
    add.add_argument("--note", default="", help="what it was for")
    add.add_argument(
        "--effect",
        choices=("reduce", "increase"),
        default="reduce",
        help="whether it lowers the profit (default) or raises it",
    )
    change = add_command(
        sales,
        "change-cost",
        _change_cost,
        "correct a selling cost that you entered",
        more="What you do not name stays as it is. sales show lists the C-numbers. The history of "
        "the item keeps the old amount.",
    )
    change.add_argument("cost_id")
    change.add_argument("--amount", type=exact_amount, help="how much, without a minus")
    change.add_argument("--effect", choices=("reduce", "increase"), help="as for sales add-cost")
    change.add_argument("--note", help="what it was for, --note= for nothing")
    remove = add_command(sales, "remove-cost", _remove_cost, "remove a selling cost")
    remove.add_argument("cost_id")
    for name, run, help_text in (
        ("confirm", _confirm, "confirm that every cost of a kind is recorded, or that none was"),
        ("unconfirm", _confirm, "take back such a confirmation"),
    ):
        one = add_command(sales, name, run, help_text)
        one.set_defaults(confirmed=name == "confirm")
        one.add_argument("sale_id")
        one.add_argument(
            "--category",
            choices=RECONCILIATION_CATEGORIES,
            required=True,
            help="the kind of cost",
        )


def _add_cost_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--fees", help="what the marketplace charged, 0 for nothing")
    parser.add_argument("--fee-credit", help="fees you got back, 0 for nothing")
    parser.add_argument("--shipping-cost", help="what shipping cost you, 0 for nothing")
    parser.add_argument(
        "--refund", help="what you paid back while the buyer kept the item, 0 for nothing"
    )
    parser.add_argument("--other-costs", help="any other cost of selling it, 0 for nothing")
    parser.add_argument(
        "--nothing-else",
        action="store_true",
        help="confirm that there was no refund and no other cost that you do not name",
    )


def _selling_costs(args: argparse.Namespace) -> SellingCosts:
    fields = {name: typed(getattr(args, name)) for name in _COST_OPTIONS}
    return parse_selling_costs({**fields, "nothing_else": "yes" if args.nothing_else else ""})


# What a sale earned


def result_text(row: SaleReportRow) -> str:
    """Say what a sale earned, and how far the amount can be trusted."""
    if row.sale.currency != "USD":
        return f"profit: {UNKNOWN}, because Flipper converts no currency"
    if row.awaits_refund:
        return f"profit: {UNKNOWN} until the refund is entered"
    if row.economics is None:
        return f"profit: {UNKNOWN}"
    return profit_text(row.economics.recorded_profit, row.bound)


def profit_text(profit: Decimal, bound: Bound) -> str:
    """Say a recorded profit, and whether it is final."""
    name, amount = gain(profit, bound)
    state = ProfitState.REALIZED if bound is Bound.EXACT else ProfitState.PROVISIONAL
    return f"{state} {name}: {amount}"


def _print_result(row: SaleReportRow) -> None:
    """Print what a sale earned, what is still unknown, and where to enter that."""
    sale = row.sale
    print(capital(result_text(row)))
    selling = [SELLING_COST_NAMES[category] for category in row.missing_categories]
    if names := [name for name in selling if name in row.to_enter]:
        # Only a sale in dollars has the short way.
        command = "costs" if sale.currency == "USD" else "add-cost"
        print_wrapped(f"Still unknown: {', '.join(names)} (sales {command} {sale.sale_id})")
    given_up = [name for name in selling if name in row.given_up]
    print_given_up(given_up, f"sales costs {sale.sale_id}")
    print_unknown_costs(row.cost_basis, sale.inventory_id)


def _print_receipt(store: InventoryStore, sale: SaleRecord) -> SaleReportRow:
    """Print how a sale adds up, in the order and with the words of its page."""
    row = load_sale_row(store, sale)
    receipt = sale_receipt(row, store.list_sale_costs(sale.sale_id))
    for entry in receipt.paid:
        print(f"  {entry.label}: {dollars(entry.amount, sale.currency)}")
    for entry in receipt.selling:
        amount = so_far(entry.amount, sale.currency, complete=entry.confirmed)
        print(f"  {entry.label}: {amount}")
    known = "known " if receipt.is_open else ""
    print(f"  Left after {known}selling costs: {dollars(receipt.received, sale.currency)}")
    if sale.voided:
        print("A voided sale has no result.")
        return row
    for entry in receipt.item:
        print(f"  {entry.label}: {dollars(entry.amount)}")
    _print_result(row)
    final = row.profit_state is ProfitState.REALIZED
    if row.margin is not None:
        print(f"Margin: {share_with_limit(row.margin, row.bound)}")
    if row.roi is not None:
        print(f"Return on its cost: {share_with_limit(row.roi, row.roi_bound)}")
    if sale.returned:
        print_wrapped(
            "The item came back, so what it cost you is not counted here. It counts when you sell "
            "it again."
        )
    elif final:
        print("Every cost is confirmed, so this result is final.")
    return row


def _print_expected(store: InventoryStore, row: SaleReportRow) -> None:
    """Print what the plan of the item expected for the costs that are still to be entered."""
    sale = row.sale
    plan = ItemPricing(store).plan(sale.inventory_id)
    recorded = {CATEGORY_OF_COST[cost.category] for cost in store.list_sale_costs(sale.sale_id)}
    expected = expected_costs(plan, sale, FeeProfiles(store).list(), recorded)
    for category in row.missing_categories:
        if SELLING_COST_NAMES[category] in row.to_enter and category in expected:
            print_wrapped(expected[category])


def _sale_line(sale: SaleRecord) -> str:
    paid = dollars(sale.gross_amount, sale.currency)
    if sale.buyer_shipping:
        paid += f" with {dollars(sale.buyer_shipping, sale.currency)} shipping"
    return line(sale.sale_id, sale.inventory_id, sale.marketplace, paid, sale.sold_on)


def _list_sales(store: InventoryStore, args: argparse.Namespace) -> None:
    sales = store.list_sales(include_voided=args.all)
    if not sales:
        print("No sales found.")
    for sale in sales:
        returned = f"returned as {sale.return_id}" if sale.returned else ""
        print(line(_sale_line(sale), "voided" if sale.voided else "", returned))


def _show_sale(store: InventoryStore, args: argparse.Namespace) -> None:
    sale = store.get_sale(args.sale_id)
    print(f"Sale {sale.sale_id}")
    print(f"  Item: {heading(store.get(sale.inventory_id))}")
    print(f"  Marketplace: {sale.marketplace}")
    print(f"  Sold on: {sale.sold_on}")
    if sale.is_manual:
        print(f"  Recorded by you: {moment(sale.imported_at)}")
    else:
        print(f"  Imported: {moment(sale.imported_at)}")
        print(f"  Order: {sale.external_order_id}")
        print(f"  Order line: {sale.external_line_item_id}")
        print(f"  SKU: {sale.marketplace_sku}")
        print(f"  Quantity: {sale.quantity}")
        tax = dollars(sale.marketplace_tax, sale.currency)
        print(f"  Sales tax collected by {sale.marketplace}, not part of the sale: {tax}")
    if sale.manual_note:
        print(f"  Note: {sale.manual_note}")
    if sale.voided_at:
        print(f"  Voided: {line(moment(sale.voided_at), sale.void_reason)}")
    if sale.returned:
        print(f"  Returned: {line(sale.return_id, sale.returned_on, sale.return_reason)}")
    print("How it adds up")
    _print_receipt(store, sale)
    if costs := store.list_sale_costs(sale.sale_id):
        print("Recorded selling costs")
        for cost in costs:
            print(f"  {_cost_line(cost)}")


# Recording a sale


def _record_sale(store: InventoryStore, args: argparse.Namespace) -> None:
    sales = ManualSales(store)
    sales.require_sellable(args.inventory_id)
    listing = listing_behind(store, args, asks="say where it was sold")
    sale = sales.record(
        args.inventory_id,
        parse_sale_facts(
            {
                "marketplace": listing.platform if listing else args.marketplace or "",
                "sold_on": day_or_today(args.date),
                "price": args.price,
                "buyer_shipping": typed(args.buyer_shipping),
                "note": args.note,
            },
            now=store.now(),
        ),
        _selling_costs(args),
        listing_id=listing.listing_id if listing else None,
    )
    print(f"Recorded {_sale_line(sale)}")
    if listing:
        print(f"Closed as sold: {listing.listing_id} on {listing.label}")
    row = load_sale_row(store, sale)
    _print_result(row)
    _print_expected(store, row)
    print_still_online(store, store.get(sale.inventory_id))


def _edit_sale(store: InventoryStore, args: argparse.Namespace) -> None:
    sale = store.get_sale(args.sale_id)
    facts = facts_of(sale)
    fields = {
        "marketplace": facts.marketplace,
        "sold_on": facts.sold_on,
        "price": amount_text(facts.price_cents),
        "buyer_shipping": amount_text(facts.buyer_shipping_cents),
        "note": facts.note,
    }
    # An imported sale can lack an amount, and is refused by ManualSales with the real reason.
    if sale.is_manual:
        facts = parse_sale_facts(edited(fields, args), now=store.now())
    sale = ManualSales(store).edit(sale.sale_id, facts)
    print(_sale_line(sale))
    _print_result(load_sale_row(store, sale))


# What selling it cost


def _costs(store: InventoryStore, args: argparse.Namespace) -> None:
    sale = store.get_sale(args.sale_id)
    amounts = [getattr(args, name) for name in _COST_OPTIONS]
    again = asks_again(args, others=(*amounts, args.nothing_else))
    if again is not None:
        change = ask_again_about_sale if again else stop_asking_about_sale
        print_asking(change(store, sale.sale_id), again=again)
        sale = store.get_sale(sale.sale_id)
    entered = args.nothing_else or any(amount is not None for amount in amounts)
    if entered:
        costs = _selling_costs(args)
        try:
            sale = add_selling_costs(store, sale.sale_id, costs)
        except CostRecordedError as error:
            amount = amount_text(costs.amounts[error.kind])
            raise InventoryValidationError(_ways_out(error, sale.sale_id, amount)) from error
    print(_sale_line(sale))
    row = _print_receipt(store, sale)
    if not entered and not sale.voided:
        _print_expected(store, row)


def _ways_out(error: CostRecordedError, sale_id: str, amount: str) -> str:
    """Name the commands that correct an amount or add another one."""
    yours = [cost.cost_id for cost in error.recorded if cost.source == "manual"]
    ways = []
    if error.recorded and not error.confirmed:
        ways.append("enter 0 if that was all")
    if len(yours) == 1:
        ways.append(f"correct it (sales change-cost {yours[0]} --amount {amount})")
    elif yours:
        ways.append(f"correct {' or '.join(yours)} (sales change-cost)")
    kind, effect = error.kind
    back = " --effect increase" if effect == "increase" else ""
    ways.append(
        f"{'add another amount' if error.recorded else 'add it'} "
        f"(sales add-cost {sale_id} --type {kind} --amount {amount}{back})"
    )
    *first, last = ways
    ways_out = f"{', '.join(first)}, or {last}" if first else last
    return f"{error.fact}{', so nothing was changed' if error.confirmed else ''}; {ways_out}"


def _cost_line(cost: SaleCostRecord) -> str:
    amount = cost.amount if cost.effect == "increase" else -cost.amount
    return line(
        cost.cost_id,
        SELLING_COST_NAMES[CATEGORY_OF_COST[cost.category]],
        dollars(amount, cost.currency),
        "recorded by you" if cost.source == "manual" else "from eBay",
        cost.external_transaction_id and f"transaction {cost.external_transaction_id}",
        cost.related_cost_id and f"reverses {cost.related_cost_id}",
        cost.note,
    )


def _require_no_minus(amount: Decimal | None) -> None:
    if amount is not None and amount < 0:
        raise InventoryValidationError(
            "--amount cannot be negative; for money you got back, add --effect increase"
        )


def _add_cost(store: InventoryStore, args: argparse.Namespace) -> None:
    _require_no_minus(args.amount)
    cost = store.add_sale_cost(
        args.sale_id,
        category=args.category,
        amount=args.amount,
        currency=args.currency,
        note=args.note,
        effect=args.effect,
    )
    print(f"Recorded for {cost.sale_id}: {_cost_line(cost)}")
    _print_result(load_sale_row(store, store.get_sale(cost.sale_id)))


def _change_cost(store: InventoryStore, args: argparse.Namespace) -> None:
    given = (args.amount, args.effect, args.note)
    if all(value is None for value in given):
        raise InventoryValidationError(NOTHING_TO_CHANGE)
    _require_no_minus(args.amount)
    note = None if args.note is None else typed(args.note)
    cost = store.change_sale_cost(args.cost_id, amount=args.amount, effect=args.effect, note=note)
    print(f"Changed on {cost.sale_id}: {_cost_line(cost)}")
    _print_result(load_sale_row(store, store.get_sale(cost.sale_id)))


def _remove_cost(store: InventoryStore, args: argparse.Namespace) -> None:
    cost = store.remove_sale_cost(args.cost_id)
    print(f"Removed from {cost.sale_id}: {_cost_line(cost)}")
    _print_result(load_sale_row(store, store.get_sale(cost.sale_id)))


def _confirm(store: InventoryStore, args: argparse.Namespace) -> None:
    store.set_reconciliation_confirmation(args.sale_id, args.category, confirmed=args.confirmed)
    sale = store.get_sale(args.sale_id)
    done = "Confirmed" if args.confirmed else "Not confirmed any more"
    print(f"{done} for {sale.sale_id}: {SELLING_COST_NAMES[args.category]}")
    _print_result(load_sale_row(store, sale))


# Corrections


def _void_sale(store: InventoryStore, args: argparse.Namespace) -> None:
    sale = SaleCorrections(store).void(args.sale_id, reason=args.reason)
    print(f"Voided {_sale_line(sale)}")
    _print_item_status(store, sale)


def _print_item_status(store: InventoryStore, sale: SaleRecord) -> None:
    """Say where the item is now that ``sale`` does not hold it any more."""
    status = store.get(sale.inventory_id).status
    if status == "sold":
        other = SaleCorrections(store).stays_sold_as(sale)
        print(f"{sale.inventory_id} stays sold, because {other} still counts")
    else:
        print(f"{sale.inventory_id} is now {status}")
    for listing in MarketplaceListings(store).list(sale.inventory_id, active_only=True):
        print(f"Active listing: {listing_line(listing)}")


def _restore_sale(store: InventoryStore, args: argparse.Namespace) -> None:
    sale = SaleCorrections(store).restore(args.sale_id)
    print(f"Restored {_sale_line(sale)}")
    _print_result(load_sale_row(store, sale))


def _return_sale(store: InventoryStore, args: argparse.Namespace) -> None:
    facts = parse_return_facts(
        {
            "returned_on": day_or_today(args.date),
            "refund": typed(args.refund),
            "fee_credit": typed(args.fee_credit),
            "return_shipping": typed(args.return_shipping),
            "reason": args.reason,
        },
        now=store.now(),
    )
    record = SaleCorrections(store).record_return(args.sale_id, facts)
    print(f"Recorded {line(record.return_id, record.sale_id, record.returned_on)}")
    sale = store.get_sale(record.sale_id)
    before = sum(
        (
            cost.amount if cost.effect == "reduce" else -cost.amount
            for cost in store.list_sale_costs(sale.sale_id)
            if cost.category == "refund" and cost.cost_id not in record.sale_cost_ids
        ),
        Decimal(0),
    )
    print(f"Refund: {refund_in_words(facts.refund_cents, before, sale.currency) or UNKNOWN}")
    _print_result(load_sale_row(store, sale))
    _print_item_status(store, sale)


def _cancel_return(store: InventoryStore, args: argparse.Namespace) -> None:
    canceled = SaleCorrections(store).cancel_return(args.return_id)
    print(f"Canceled {args.return_id.upper()}. The sale stands again: {_sale_line(canceled.sale)}")
    for cost in canceled.still_counted:
        print(f"Entered after the return and still counted: {_cost_line(cost)}")
        if cost.source == "manual":
            print(f"  Take it out if it belonged to the return: sales remove-cost {cost.cost_id}")
    if canceled.changed:
        names = ", ".join(SELLING_COST_NAMES[category] for category in canceled.changed)
        print(f"Changed after the return, so check and confirm: {names}")
    _print_result(load_sale_row(store, canceled.sale))
