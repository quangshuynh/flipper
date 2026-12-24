"""The figures over everything: what the stock cost, what it is worth, and what was earned.

They ask the questions of a single item (``web/item_summary.py``) for all of them at once. Three
kinds of results stay apart and keep their names: realized profit has every cost known, provisional
profit has not, and unrealized profit only compares an estimate with a cost. No figure adds up two
of them, and every figure says what it leaves out.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from reports.estimates import ValuationAccuracyReport
from reports.portfolio import (
    DEFAULT_MONTHS,
    STALE_VALUE_DAYS,
    MonthResult,
    Portfolio,
    SetAside,
    StockValue,
    paid_by_period,
)
from reports.service import HistoricalInsightGroup, SaleReportRow
from sales.bounds import Bound
from web.context import limited, money, percent
from web.item_summary import Figure

MONTH_NAMES = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)

FINAL_ONCE = "A result is final once every cost is known"


def to_cents(amount: Decimal | None) -> Decimal | None:
    """Round an average or a median for display to the nearest cent, half a cent away from zero.

    The median of two amounts can end in half a cent, which nobody has ever paid. Sums of recorded
    amounts are exact and need no rounding.
    """
    return None if amount is None else amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def days(count: Decimal | int) -> str:
    """Say an average or a median of days in whole days, because dates are no more exact."""
    whole = int(Decimal(count).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    return counted(whole, "day", "days")


def counted(number: int, one: str, many: str) -> str:
    return f"{number:,} {one if number == 1 else many}"


def month_name(month: str) -> str:
    """Turn ``2026-08`` into August 2026."""
    year, number = month.split("-")
    return f"{MONTH_NAMES[int(number) - 1]} {year}"


def signed(amount: Decimal) -> str:
    """A loss is said with a word, so that neither a color nor a small minus has to carry it."""
    return f"{money(-amount)} loss" if amount < 0 else money(amount)


def in_currencies(amounts: Mapping[str, Decimal]) -> tuple[str, ...]:
    """What was paid in each currency, US dollars first. They are never converted or added up."""
    order = sorted(amounts, key=lambda currency: (currency != "USD", currency))
    return tuple(money(amounts[currency], currency) for currency in order)


# What is in stock


def stock_figures(stock: StockValue, why_no_value: Mapping[int, str]) -> tuple[Figure, ...]:
    """What the items in stock cost, what they are worth, and the difference.

    ``why_no_value`` has the reason for each of them that somebody looked into without a result.
    """
    return _cost(stock), _worth(stock, why_no_value), _unrealized(stock)


def _cost(stock: StockValue) -> Figure:
    question = "It cost you" if stock.item_count == 1 else "They cost you"
    if stock.without_price == stock.item_count:
        note = "Add what you paid to see any profit"
        return Figure(question, "", note, "/inventory?needs=price", "Unknown")
    gaps = []
    if stock.without_price:
        gaps.append(f"{counted(stock.without_price, 'item has', 'items have')} no purchase price")
    if stock.with_unknown_costs:
        gaps.append(
            f"{counted(stock.with_unknown_costs, 'item has', 'items have')} other unknown costs"
        )
    if gaps:
        note = f"At least. {' and '.join(gaps)}"
        return Figure(question, money(stock.cost_usd), note, "/inventory?needs=costs")
    return Figure(question, money(stock.cost_usd), "Every cost is known", "/inventory")


def _worth(stock: StockValue, why_no_value: Mapping[int, str]) -> Figure:
    one = stock.item_count == 1
    if stock.value_usd is None:
        question = "It is worth" if one else "They are worth"
        note = "Compare it with sold ones" if one else "No item has a value yet"
        missing = "Not researched"
        if why_no_value:
            (reason, *_) = why_no_value.values()
            note = reason if one else "No item has a value that counts now"
            missing = "Not known yet"
        return Figure(question, "", note, "/inventory?needs=value", missing)
    if one:
        note = "Your latest value for it"
    elif stock.unvalued_count:
        note = f"{stock.valued_count} of {stock.item_count} items have a value"
    else:
        note = f"All {stock.item_count} items have a value"
    if stock.stale_count:
        note += (
            f". {counted(stock.stale_count, 'value is', 'values are')} older than "
            f"{STALE_VALUE_DAYS} days"
        )
    return Figure(
        "It is worth about" if one else "They are worth about",
        money(stock.value_usd),
        note,
        "/inventory?needs=value" if stock.unvalued_count or stock.stale_count else "/inventory",
    )


def _unrealized(stock: StockValue) -> Figure:
    path = "/insights#stock"
    if stock.unrealized_usd is None:
        note = "Needs an item with a purchase price and a value"
        return Figure("Unrealized profit", "", note, path, "Not known yet")
    loss = stock.unrealized_usd < 0
    note = "Before selling costs"
    if stock.compared_with_unknown_costs:
        note = f"{'At least' if loss else 'At most'}, and before selling costs"
    if stock.compared_count < stock.item_count:
        # Without this, the figure would look like a mistake: it is not the difference of the two
        # figures before it, because those also count items that lack the other half.
        note += (
            f". For {counted(stock.compared_count, 'item', 'items')} with a price and a value: "
            f"worth {money(stock.compared_value_usd)}, cost {money(stock.compared_cost_usd)}"
        )
    if loss:
        return Figure("Unrealized loss", money(-stock.unrealized_usd), note, path, tone="loss")
    return Figure("Unrealized profit", money(stock.unrealized_usd), note, path)


# What was earned


def earned_figures(month: MonthResult, total: MonthResult) -> tuple[Figure, ...]:
    """What was realized this month and in total, and what is still provisional."""
    return _this_month(month), _in_total(total), _provisional(total)


def _this_month(month: MonthResult) -> Figure:
    question = f"Realized in {MONTH_NAMES[int(month.month[5:]) - 1]}"
    path = "/insights#months"
    notes = []
    if month.has_provisional:
        one = month.provisional_count + month.written_off_open == 1
        notes.append(
            f"{what_waits(month)} {'is' if one else 'are'} provisional, "
            f"{limited(month.provisional_usd, month.provisional_bound)}"
        )
    notes += _left_out(month)
    if month.result_usd is None:
        amount = "Nothing final yet" if notes else "Nothing yet"
        return Figure(question, amount, ". ".join(notes) or "No sale so far", path, tone="none")
    return _result(question, month.result_usd, ". ".join([_origin(month), *notes]), path)


def _in_total(total: MonthResult) -> Figure:
    path = "/insights#months"
    question = "Realized in total"
    if total.result_usd is None:
        note = ". ".join([FINAL_ONCE, *_left_out(total)])
        return Figure(question, "Nothing final yet", note, path, tone="none")
    note = ". ".join([_origin(total), *_left_out(total)])
    return _result(question, total.result_usd, note, path)


def _provisional(total: MonthResult) -> Figure:
    if not total.has_provisional:
        note = "No sale is waiting for an unknown cost"
        if total.unavailable_count:
            note = "No other sale is waiting for an unknown cost"
        return Figure("Provisional", "Nothing", note, "/sales", tone="none")
    if total.provisional_bound is Bound.OPEN:
        limit = "So far"
    else:
        limit = "At least" if total.provisional_usd < 0 else "At most"
    return Figure(
        "Provisional",
        signed(total.provisional_usd),
        f"{limit}, from {what_waits(total)} with unknown costs. Not part of what you realized",
        "/sales?state=unknown_costs" if total.provisional_count else "/inventory?status=archived",
        tone="provisional",
    )


def what_waits(result: MonthResult) -> str:
    """What a provisional amount is made of."""
    parts = []
    if result.provisional_count:
        parts.append(counted(result.provisional_count, "sale", "sales"))
    if result.written_off_open:
        parts.append(counted(result.written_off_open, "write-off", "write-offs"))
    return " and ".join(parts)


def wrote_off(result: MonthResult) -> str:
    """What the final write-offs come to. A seller can refund more than something had cost."""
    if result.written_off_usd < 0:
        return f"{money(-result.written_off_usd)} gained on refunds"
    return f"{money(result.written_off_usd)} written off"


def _origin(result: MonthResult) -> str:
    """Where a final result comes from, including what was taken off it."""
    if not result.realized_count:
        return f"{wrote_off(result)}, and no final sale"
    sales = f"From {counted(result.realized_count, 'sale', 'sales')} with every cost known"
    if not result.written_off_usd:
        return sales
    return f"{sales}, {'plus' if result.written_off_usd < 0 else 'less'} {wrote_off(result)}"


def _left_out(result: MonthResult) -> list[str]:
    """What has no amount at all, so that no figure covers it."""
    notes = []
    if result.unavailable_count:
        # Its purchase price or its refund is unknown, or it was paid in another currency.
        notes.append(f"{counted(result.unavailable_count, 'sale has', 'sales have')} no result")
    if result.written_off_unknown:
        items = counted(result.written_off_unknown, "item was", "items were")
        notes.append(f"{items} written off at an unknown cost")
    return notes


def _result(question: str, amount: Decimal, note: str, path: str) -> Figure:
    tone = "" if amount == 0 else "loss" if amount < 0 else "profit"
    return Figure(question, signed(amount), note, path, tone=tone)


def typical_figures(sold: HistoricalInsightGroup) -> tuple[Figure, ...]:
    """The sale in the middle: what it earned, and how long it took. Outliers do not move it."""
    return _middle_profit(sold), _middle_return(sold), *_time_to_sell(sold)


def _middle_profit(sold: HistoricalInsightGroup) -> Figure:
    question = "Median profit"
    if sold.median_realized_profit_usd is None:
        return Figure(question, "Nothing final yet", FINAL_ONCE, "", tone="none")
    final, every = sold.realized_profit_complete_count, sold.completed_count
    note = (
        f"From {final} of {every} sales with a final result"
        if final < every
        else f"From {counted(final, 'sale', 'sales')} with a final result"
    )
    return _result(question, to_cents(sold.median_realized_profit_usd), note, "")


def _middle_return(sold: HistoricalInsightGroup) -> Figure:
    question, note = "Median return", "Profit compared with what the item cost"
    if sold.median_realized_roi is not None:
        return Figure(question, percent(sold.median_realized_roi), note, "")
    if sold.realized_profit_complete_count:
        return Figure(question, "None", "An item that cost nothing has no return", "", tone="none")
    return Figure(question, "Nothing final yet", note, "", tone="none")


def _time_to_sell(sold: HistoricalInsightGroup) -> tuple[Figure, Figure]:
    middle, average = "Median time to sell", "Average time to sell"
    if sold.median_holding_days is None:
        note = "No purchase date is known" if sold.completed_count else "Nothing stayed sold"
        return Figure(middle, "", note, "", "Unknown"), Figure(average, "", note, "", "Unknown")
    timed = counted(sold.holding_days_count, "sale", "sales")
    return (
        Figure(middle, days(sold.median_holding_days), f"From the day you bought it, {timed}", ""),
        Figure(
            average,
            days(sold.average_holding_days),
            "One slow sale can pull it up" if sold.holding_days_count > 1 else "The same sale",
            "",
        ),
    )


# How good the estimates were


def estimate_figures(found: ValuationAccuracyReport) -> tuple[Figure, ...]:
    """How far the estimates from before a sale were off, for two sales or more."""
    mixed = "More than one currency"
    off, middle, average = (
        found.average_absolute_resale_error,
        found.median_resale_error,
        found.average_percentage_error,
    )

    def amount(value: Decimal) -> str:
        return money(to_cents(value), found.aggregate_currency)

    return (
        Figure("Compared", counted(found.comparable_count, "sale", "sales"), "", ""),
        Figure("Off by, on average", "" if off is None else amount(off), "", "", mixed),
        Figure("In the middle", "" if middle is None else _leaning(middle, amount), "", "", mixed),
        Figure(
            "On average",
            "" if average is None else _leaning(average, lambda value: f"{value * 100:,.1f}%"),
            "",
            "",
            "No percentage",
        ),
    )


def _leaning(error: Decimal, show: Callable[[Decimal], str]) -> str:
    """Say whether the estimates were too high or too low.

    Errors in both directions cancel out, so nothing in the middle does not mean that they were
    right, and neither does an amount that is too small to be shown.
    """
    size = show(abs(error))
    if size == show(Decimal(0)):
        return "Neither too high nor too low"
    return f"{size} too {'high' if error < 0 else 'low'}"


# What left the stock without a sale and without a loss


def without_a_loss(items: Sequence[SetAside]) -> str:
    """What such items had cost, for each reason, in the words of a sentence."""
    named = [f"{_set_aside_cost(found)} for {_set_aside_items(found)}" for found in items]
    if len(named) < 2:
        return "".join(named)
    comma = "," if len(named) > 2 else ""
    return f"{', '.join(named[:-1])}{comma} and {named[-1]}"


def _set_aside_cost(found: SetAside) -> str:
    if found.without_price == found.item_count:
        return "an unknown amount"
    unknown = found.with_unknown_costs or found.without_price
    return f"{'at least ' if unknown else ''}{money(found.cost_usd)}"


def _set_aside_items(found: SetAside) -> str:
    if found.reason == "other":
        return counted(found.item_count, "other item", "other items")
    items = counted(found.item_count, "item", "items")
    match found.reason:
        case "kept":
            return f"{items} you kept"
        case "split":
            return f"{items} you split"
    return f"{items} without a reason"


# The table of months


@dataclass(frozen=True)
class MonthRow:
    """A month, a year, or all of them. Buyers may have paid in more than one currency."""

    name: str
    result: MonthResult
    paid: tuple[str, ...]
    is_now: bool = False

    @property
    def is_empty(self) -> bool:
        result = self.result
        return not (result.sold_count or result.returned_count or result.written_off_count)


@dataclass(frozen=True)
class MonthTable:
    """The months of the drawing and the ones before it, newest first, and what they add up to."""

    recent: tuple[MonthRow, ...]
    earlier: tuple[MonthRow, ...]  # only months in which something happened
    years: tuple[MonthRow, ...]  # only when there is more than one
    total: MonthRow


def month_table(portfolio: Portfolio, sales: Iterable[SaleReportRow], *, now: str) -> MonthTable:
    """List every month. ``portfolio`` has to hold all of them, not only the latest twelve."""
    paid = paid_by_period(sales)

    def line(name: str, result: MonthResult) -> MonthRow:
        return MonthRow(
            name=name,
            result=result,
            paid=in_currencies(paid.get(result.month, {})),
            is_now=result.month in (now, now[:4]),
        )

    rows = [line(month_name(month.month), month) for month in reversed(portfolio.months)]
    return MonthTable(
        recent=tuple(rows[:DEFAULT_MONTHS]),
        earlier=tuple(row for row in rows[DEFAULT_MONTHS:] if not row.is_empty),
        years=tuple(line(year.month, year) for year in reversed(portfolio.years)),
        total=line("In total", portfolio.total),
    )
