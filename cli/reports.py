"""Commands that show how the business is doing, and check the books.

Realized, provisional, and unrealized amounts are never added up, and every total says what it
leaves out.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from cli.common import (
    UNKNOWN,
    add_command,
    counted,
    dollars,
    gain,
    item_cost,
    line,
    print_wrapped,
    reads_everything,
    report_day,
    so_far,
    whole_number,
)
from cli.sales import profit_text, result_text
from inventory.amounts import parse_day
from inventory.archive import WRITE_OFF_REASONS, archive_reason_label
from inventory.errors import InventoryValidationError
from inventory.store import InventoryStore
from reports.csv_export import EXPORTS
from reports.estimates import ValuationReportRow, valuation_accuracy_report
from reports.portfolio import (
    DEFAULT_MONTHS,
    STALE_VALUE_DAYS,
    MonthResult,
    SetAside,
    StockValue,
    load_portfolio,
    paid_by_period,
    period_result,
    stock_value,
)
from reports.records_check import check_records
from reports.service import (
    ACTIVE_INVENTORY_STATUSES,
    ProfitState,
    SaleReportRow,
    SalesTotals,
    build_summary_report,
    inventory_report,
    load_sales_report,
    sales_totals,
    utc_date,
)
from sales.bounds import Bound, share_with_limit
from research.values import ItemValues
from utils.wording import capital


def add_report_commands(reports) -> None:
    for name, run, help_text, done in (
        ("summary", _summary, "show the stock, and what the sales brought in", "sold"),
        ("inventory", _inventory, "list every item with its cost and its dates", "bought"),
        ("sales", _sales, "list every sale with what it earned", "sold"),
    ):
        report = add_command(reports, name, run, help_text)
        report.add_argument(
            "--from", dest="start", help=f"first day {done} (YYYY-MM-DD, default no limit)"
        )
        report.add_argument(
            "--to", dest="end", help=f"last day {done} (YYYY-MM-DD, default no limit)"
        )
    add_command(
        reports, "portfolio", _portfolio, "show what is in stock, what it cost, and its value"
    )
    monthly = add_command(reports, "monthly", _monthly, "show what every month brought in")
    monthly.add_argument(
        "--months",
        type=whole_number,
        default=DEFAULT_MONTHS,
        help=f"how many (default {DEFAULT_MONTHS})",
    )
    add_command(
        reports, "valuation", _valuation, "compare estimates from before a sale with its result"
    )
    add_command(
        reports,
        "check",
        _check,
        "check the books for contradictions",
        more="The exit status is 1 when a problem was found. Nothing is ever corrected.",
    )
    export = add_command(
        reports,
        "export",
        _export,
        "write all items or all sales as one CSV table",
        more="For everything that Flipper has recorded: export create",
    )
    export.add_argument("dataset", choices=sorted(EXPORTS))
    export.add_argument("--output", type=Path, help="file to write (default: print the table)")


def _dates(args: argparse.Namespace) -> tuple[date | None, date | None]:
    start = parse_day(args.start, "--from", required=False)
    end = parse_day(args.end, "--to", required=False)
    if start and end and start > end:
        raise InventoryValidationError("report start date must be on or before end date")
    return start and date.fromisoformat(start), end and date.fromisoformat(end)


def _period(start: date | None, end: date | None) -> str:
    if start and end:
        return f" from {start} to {end}"
    return f" since {start}" if start else f" until {end}" if end else ""


def _selling_costs(amount: Decimal, currency: str, *, complete: bool) -> str:
    """What selling cost. As long as nothing is recorded, that is unknown and not zero."""
    return so_far(amount if amount or complete else None, currency, complete=complete)


def _average(amount: Decimal | None, currency: str | None = "USD") -> str:
    """An average in whole cents. What was really paid is never rounded."""
    if amount is None or currency is None:
        return UNKNOWN
    return dollars(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), currency)


def _days(count: Decimal) -> str:
    """An average or a median in whole days, because dates are no more exact."""
    return str(count.quantize(Decimal(1), rounding=ROUND_HALF_UP))


# Stock and sales together


@reads_everything
def _summary(store: InventoryStore, args: argparse.Namespace) -> None:
    start, end = _dates(args)
    today = report_day()
    report = build_summary_report(store, today=today, start=start, end=end)
    inventory = report.inventory
    print("Reseller Business Summary")
    chosen = ", whatever dates were chosen" if start or end else ""
    print(f"Stock on {today}{chosen}")
    _print_stock_cost(
        stock_value([row.record for row in inventory.rows], {}, today=today), indent="  "
    )
    if inventory.active_count:
        average = _average(inventory.average_active_acquisition_cost_usd)
        unknown = any(
            row.record.status in ACTIVE_INVENTORY_STATUSES and row.record.cost_basis.missing
            for row in inventory.rows
        )
        print(f"  Average cost: {average}{' so far' if unknown and average != UNKNOWN else ''}")
    if (age := inventory.average_listed_age_days) is not None:
        print(f"  Average days listed: {_days(age)}")
    if (oldest := inventory.oldest_active) is not None and oldest.days_held is not None:
        days = counted(oldest.days_held, "day")
        print(f"  Oldest item: {oldest.record.inventory_id}, in stock for {days}")
    counts = inventory.status_counts
    gone = f"{counts.get('sold', 0)} sold, {counts.get('archived', 0)} archived"
    print(f"  No longer in stock: {gone}")

    sales = report.sales
    print(f"Sales{_period(start, end)}: {len(sales.rows) or 'none'}")
    for totals in sales_totals(sales.rows):
        _print_total(totals)
    if returned := sum(row.sale.returned for row in sales.rows):
        came_back = counted(returned, "sale")
        print(f"  Returned: {came_back}, counted in the revenue. A refund is a selling cost.")
    _print_unknown_refunds(sales.rows, indent="  ")
    timed = sum(row.days_held is not None for row in sales.rows)
    _print_days_until_sold(sales.average_days_held, sales.median_days_held, timed, indent="  ")

    items = [row.record for row in inventory.rows]
    _print_write_offs(period_result((), items, start=start, end=end), _period(start, end))
    together = period_result(sales.rows, items, start=start, end=end)
    if together.written_off_final:
        result = dollars(together.result_usd)
        print(f"Realized result: {result}, sales and write-offs together")


def _print_write_offs(lost: MonthResult, period: str) -> None:
    """What was lost without a sale. ``lost`` adds up the write-offs and no sale."""
    if not lost.written_off_count:
        return
    print(f"Written off{period}: {counted(lost.written_off_count, 'item')}")
    if lost.written_off_final:
        name, amount = _written_off(lost.written_off_usd)
        print(f"  {name}: {amount} ({counted(lost.written_off_final, 'item')})")
    if lost.written_off_open:
        name, amount = gain(lost.provisional_usd, lost.provisional_bound)
        items = counted(lost.written_off_open, "item")
        print(f"  {capital(name)}: {amount} ({items}), some cost is still unknown")
    if lost.written_off_unknown:
        print(f"  Loss: {UNKNOWN} ({counted(lost.written_off_unknown, 'item')})")


def _written_off(amount: Decimal) -> tuple[str, str]:
    """Name what final write-offs come to. A seller can refund more than something had cost."""
    return ("Gained on refunds" if amount < 0 else "Loss"), dollars(abs(amount))


def _print_set_aside(items: Sequence[SetAside]) -> None:
    """Name what left the stock without a sale and without a loss, because no total has it."""
    if not items:
        return
    print("Archived without a loss, so in no result:")
    for found in items:
        priced = found.without_price < found.item_count
        complete = not (found.with_unknown_costs or found.without_price)
        cost = so_far(found.cost_usd if priced else None, complete=complete)
        name = archive_reason_label(found.reason)
        print(f"  {name}: {cost} ({counted(found.item_count, 'item')})")


def _print_stock_cost(stock: StockValue, *, indent: str = "") -> None:
    items = counted(stock.item_count, "item")
    print(f"{indent}In stock: {items}, {stock.listed_count} of them listed")
    if not stock.item_count:
        return
    priced = stock.item_count - stock.without_price
    print(f"{indent}Cost so far: {dollars(stock.cost_usd) if priced else UNKNOWN}")
    if priced and stock.without_price:
        without = counted(stock.without_price, "item")
        print(f"{indent}  not counted: {without} without a purchase price")
    if stock.with_unknown_costs:
        print(f"{indent}  other costs unknown: {counted(stock.with_unknown_costs, 'item')}")


def _print_total(totals: SalesTotals) -> None:
    """Print one kind of result in one currency."""
    state, currency = totals.state, totals.currency
    sales = counted(totals.sale_count, "sale")
    match state:
        case ProfitState.REALIZED:
            print(f"  Realized: {sales}, every cost is known")
        case ProfitState.PROVISIONAL:
            print(f"  Provisional: {sales}, some cost is still unknown")
        case _ if currency == "USD":
            unknown = " or the ".join(totals.not_entered)
            print(f"  Without a result: {sales}, the {unknown} is unknown")
        case _:
            print(f"  Without a result: {sales} in {currency}, which Flipper does not convert")
    print(f"    Revenue: {dollars(totals.gross, currency)}")
    print(f"    Item costs: {so_far(totals.item_costs_usd, complete=totals.item_costs_known)}")
    selling = _selling_costs(totals.selling_costs, currency, complete=totals.selling_costs_known)
    if totals.credits:
        selling += f", and {dollars(totals.credits, currency)} credited back"
    print(f"    Selling costs: {selling}")
    if totals.profit is not None:
        name, amount = gain(totals.profit, totals.bound)
        margin = totals.margin
        share = "" if margin is None else f", a margin of {share_with_limit(margin, totals.bound)}"
        print(f"    {capital(name)}: {amount}{share}")


def _print_unknown_refunds(rows: Sequence[SaleReportRow], *, indent: str = "") -> None:
    """Name the returned sales that have no result, because the refund decides it."""
    if waiting := [row.sale.sale_id for row in rows if row.awaits_refund]:
        print_wrapped("No result until the refund is entered: " + ", ".join(waiting), indent=indent)


def _print_days_until_sold(
    average: Decimal | None, median: Decimal | None, timed: int, *, indent: str = ""
) -> None:
    if average is not None and median is not None:
        print(
            f"{indent}Days until sold: {_days(average)} on average, {_days(median)} median "
            f"({counted(timed, 'sale')})"
        )


# Every item or sale


@reads_everything
def _inventory(store: InventoryStore, args: argparse.Namespace) -> None:
    start, end = _dates(args)
    items = store.list()
    report = inventory_report(items, store.list_sales(), today=report_day(), start=start, end=end)
    print(f"Inventory Report{_period(start, end)}")
    if not report.rows:
        print("No inventory items found.")
    for row in report.rows:
        record = row.record
        print(
            line(
                record.inventory_id,
                record.status,
                f"cost: {item_cost(record.cost_basis)}",
                f"marketplace: {record.marketplace or 'none'}",
                f"SKU: {record.marketplace_sku or 'none'}",
                record.title,
            )
        )
        dates = line(
            f"acquired: {record.acquired_at or UNKNOWN}",
            f"listed: {utc_date(record.listed_at) if record.listed_at else 'none'}",
            f"sold: {utc_date(record.sold_at) if record.sold_at else 'none'}",
            f"days held: {UNKNOWN if row.days_held is None else row.days_held}",
            f"sale: {row.linked_sale_id or 'none'}",
        )
        print(f"  {dates}")
    undated = sum(record.acquired_at is None for record in items)
    if undated and (start or end):
        print(f"Left out: {counted(undated, 'item')} without a purchase date")


@reads_everything
def _sales(store: InventoryStore, args: argparse.Namespace) -> None:
    start, end = _dates(args)
    rows = load_sales_report(store, start=start, end=end).rows
    print(f"Sales Report{_period(start, end)}")
    if not rows:
        print("No sales found.")
    for row in rows:
        sale = row.sale
        cost = "not counted, it came back" if sale.returned else item_cost(row.cost_basis)
        print(
            line(
                sale.sale_id,
                sale.inventory_id,
                sale.marketplace,
                sale.sold_on,
                f"revenue: {dollars(sale.gross_amount, sale.currency)}",
                f"item cost: {cost}",
            )
        )
        selling = _selling_costs(
            row.reducing_costs - row.increasing_credits,
            sale.currency,
            complete=not row.missing_categories,
        )
        margin = ""
        if row.margin is not None:
            margin = f"margin: {share_with_limit(row.margin, row.bound)}"
        print(f"  {line(f'selling costs: {selling}', result_text(row), margin)}")
        if row.unknown_costs:
            print_wrapped(f"still unknown: {', '.join(row.unknown_costs)}", indent="  ")


def _outcome(row: ValuationReportRow) -> tuple[str, ...]:
    """What the buyer paid, and how far that was from the estimate."""
    if row.sale is None:
        return ("not sold yet",)
    error = f"{UNKNOWN}, because Flipper converts no currency"
    if row.comparison is not None:
        error = dollars(row.comparison.resale_error, row.comparison.currency)
    paid = dollars(row.sale.gross_amount, row.sale.currency)
    return f"actual gross: {paid}", f"resale error: {error}"


@reads_everything
def _valuation(store: InventoryStore, args: argparse.Namespace) -> None:
    report = valuation_accuracy_report(store)
    print("Valuation Accuracy Report")
    if not report.rows:
        print_wrapped(
            "No sold item had an estimate from before its sale yet that was for the same condition."
        )
    for row in report.rows:
        estimate, compared = row.estimate, row.comparison
        expected = f"estimated resale: {dollars(estimate.amount, estimate.currency)}"
        print(line(row.inventory.inventory_id, expected, *_outcome(row)))
        profit = ""
        if compared is not None and compared.recorded_actual_profit is not None:
            # A sale that came back is not compared, so what is unknown can only be a cost.
            final = compared.fully_reconciled_actual_profit is not None
            bound = Bound.EXACT if final else Bound.HIGHEST
            profit = profit_text(compared.recorded_actual_profit, bound)
        print(f"  {line(f'{estimate.label}, {estimate.made_on}', profit)}")
    print(f"Comparable sales: {report.comparable_count}")
    error = _average(report.average_absolute_resale_error, report.aggregate_currency)
    print(f"Average absolute resale error: {error}")


# What is in stock, and every month


@reads_everything
def _portfolio(store: InventoryStore, args: argparse.Namespace) -> None:
    portfolio = load_portfolio(store, ItemValues(store).current_by_item(), today=report_day())
    stock = portfolio.stock
    print(f"Stock on {portfolio.as_of}")
    _print_stock_cost(stock)
    if stock.item_count:
        _print_stock_value(stock)
    _print_set_aside(portfolio.set_aside)


def _print_stock_value(stock: StockValue) -> None:
    print(f"Estimated value: {dollars(stock.value_usd)}")
    if stock.valued_count and stock.unvalued_count:
        print(f"  not counted: {counted(stock.unvalued_count, 'item')} without a value")
    if stock.stale_count:
        print(f"  older than {STALE_VALUE_DAYS} days: {counted(stock.stale_count, 'value')}")
    if stock.unrealized_usd is None:
        print(f"Unrealized profit: {UNKNOWN}")
    else:
        bound = Bound.HIGHEST if stock.compared_with_unknown_costs else Bound.EXACT
        name, amount = gain(stock.unrealized_usd, bound)
        print(f"Unrealized {name}: {amount}")
        worth, cost = dollars(stock.compared_value_usd), dollars(stock.compared_cost_usd)
        items = counted(stock.compared_count, "item")
        print(f"  {items} with a price and a value: worth {worth}, cost {cost}")
        print("  an estimate before selling costs, not income")
    held, unlisted = stock.average_days_held, stock.average_days_unlisted
    print(f"Average days held: {UNKNOWN if held is None else _days(held)}")
    if held is not None and stock.without_date:
        print(f"  not counted: {counted(stock.without_date, 'item')} without a purchase date")
    if unlisted is not None:
        print(f"Average days held without a listing: {_days(unlisted)}")


@reads_everything
def _monthly(store: InventoryStore, args: argparse.Namespace) -> None:
    if args.months < 1:
        raise InventoryValidationError("--months must be 1 or more")
    portfolio = load_portfolio(
        store, ItemValues(store).current_by_item(), today=report_day(), months=args.months
    )
    if not portfolio.months:
        print("No sales and no write-offs recorded.")
        _print_set_aside(portfolio.set_aside)
        return
    rows = load_sales_report(store).rows
    paid = paid_by_period(rows)
    for result in (*portfolio.months, *portfolio.years):
        print(_month_line(result.month, result, paid.get(result.month, {})))
    print(_month_line("All time", portfolio.total, paid.get(portfolio.total.month, {})))
    _print_days_until_sold(
        portfolio.average_days_to_sell, portfolio.median_days_to_sell, portfolio.timed_sales
    )
    if portfolio.total.returned_count:
        print("Revenue leaves out sales that came back.")
    if portfolio.total.has_provisional:
        worse = "Provisional means that a cost is still unknown, which can only make it worse."
        if portfolio.total.provisional_bound is Bound.OPEN:
            worse += " After a return, fees that come back can also make it better."
        print_wrapped(worse)
    _print_unknown_refunds(rows)
    incomplete = [
        item.inventory_id
        for item in store.list()
        if item.status == "archived"
        and item.archive_reason in WRITE_OFF_REASONS
        and item.cost_basis.missing
        and item.cost_basis.recorded is not None
    ]
    if incomplete:
        print_wrapped("Written off with a cost still unknown: " + ", ".join(incomplete))
    _print_set_aside(portfolio.set_aside)


def _month_line(label: str, month: MonthResult, paid: Mapping[str, Decimal]) -> str:
    revenue = " and ".join(dollars(amount, currency) for currency, amount in paid.items())
    gained = month.written_off_usd < 0
    lost = (
        f"{'gained on refunds' if gained else 'written off'}: {dollars(abs(month.written_off_usd))}"
    )
    return line(
        label,
        f"{month.sold_count} sold",
        f"revenue: {revenue}" if revenue else "",
        _part(profit_text(month.realized_usd, Bound.EXACT), month.realized_count),
        _provisional(month),
        _part(f"profit: {UNKNOWN}", month.unavailable_count),
        f"{month.returned_count} returned" if month.returned_count else "",
        _part(lost, month.written_off_final, "item"),
        _part(f"written off: {UNKNOWN}", month.written_off_unknown, "item"),
        f"realized result: {dollars(month.result_usd)}" if month.written_off_usd else "",
    )


def _provisional(month: MonthResult) -> str:
    """The amount that unknown costs can still change, of sales and of items written off."""
    parts = [
        counted(count, noun)
        for count, noun in (
            (month.provisional_count, "sale"),
            (month.written_off_open, "write-off"),
        )
        if count
    ]
    text = profit_text(month.provisional_usd, month.provisional_bound)
    return f"{text} ({', '.join(parts)})" if parts else ""


def _part(text: str, count: int, noun: str = "sale") -> str:
    """One amount of a month with what it is made of, or nothing when it has no part in it."""
    return f"{text} ({counted(count, noun)})" if count else ""


# Checking the books


def _check(store: InventoryStore, args: argparse.Namespace) -> int:
    try:
        result = check_records(store)
    except (ArithmeticError, LookupError, TypeError, ValueError) as exc:
        # Damage that stops the calculation, such as text where an amount belongs.
        missing = "a record refers to one that does not exist"
        raise InventoryValidationError(
            "the check did not finish, because something in the database cannot be read "
            f"({missing if isinstance(exc, LookupError) else exc}); if this happens every time, "
            "go back to your newest backup"
        ) from exc
    for found in result.findings:
        # The text about a numbered record goes on from its number. Any other text is complete.
        numbered = found.subject[1:].isdecimal()
        text = f"{found.subject} {found.text}" if numbered else found.text
        print_wrapped(f"{found.severity.capitalize()}: {text}")
    checked = ", ".join(
        (
            counted(result.items, "item"),
            counted(result.sales, "sale"),
            counted(result.costs, "selling cost"),
        )
    )
    outcome = counted(len(result.problems), "problem") if result.problems else "no problems"
    if result.notices:
        outcome += f" and {counted(len(result.notices), 'notice')}"
    print(f"Checked {checked}: {outcome}")
    return 0 if result.ok else 1


# One table as CSV


def _export(store: InventoryStore, args: argparse.Namespace) -> None:
    if args.output is not None and args.output.is_dir():
        file = args.output / f"{args.dataset}.csv"
        raise InventoryValidationError(
            f"{args.output} is a folder; name a file in it, such as {file}"
        )
    content = EXPORTS[args.dataset](store)
    if args.output is None:
        sys.stdout.buffer.write(content)
        sys.stdout.flush()
        return
    _replace(args.output, content)
    print(f"Wrote {args.output}", file=sys.stderr)


def _replace(path: Path, content: bytes) -> None:
    """Write a file completely, or leave the one that was there as it is."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(content)
        try:
            os.replace(temporary, path)
        except PermissionError as exc:
            raise InventoryValidationError(
                f"{path} cannot be replaced; close it if another program has it open, such as a "
                "spreadsheet, or name another file"
            ) from exc
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
