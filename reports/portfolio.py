"""What the stock has cost, what it is worth, and what was really earned, month by month.

Three kinds of figures are kept apart everywhere:

- **Realized** results come from recorded sales whose every cost is known.
- **Provisional** results come from sales and write-offs with a cost that is still unknown.
- **Unrealized** results compare a recorded value, which is a dated estimate, with what an item in
  stock has cost. They are before selling costs and are never added to a realized figure.

An amount that is unknown is counted and named, never treated as zero.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, fields
from datetime import date
from decimal import Decimal
from typing import Protocol

from inventory.archive import ARCHIVE_REASONS, WRITE_OFF_REASONS
from inventory.costs import CostBasis
from inventory.store import InventoryRecord, InventoryStore
from reports.service import (
    ACTIVE_INVENTORY_STATUSES,
    ProfitState,
    SaleReportRow,
    SalesReport,
    load_sales_report,
    utc_date,
)
from sales.bounds import Bound

# A value older than this is still shown, and is called out as old.
STALE_VALUE_DAYS = 90
DEFAULT_MONTHS = 12
EVERYTHING = "all"  # the label of a result that belongs to no single month or year


class RecordedValue(Protocol):
    """The two facts needed from a value recorded for an item."""

    @property
    def value_cents(self) -> int: ...

    @property
    def valued_on(self) -> date: ...


def is_stale(value: RecordedValue, today: date) -> bool:
    """Whether a value is so old that it should be looked up again."""
    return (today - value.valued_on).days > STALE_VALUE_DAYS


@dataclass(frozen=True)
class StockValue:
    """Everything in stock today. Each total says how many items it does not cover.

    ``unrealized_usd`` compares only items that have both a price and a value, so it is usually not
    ``value_usd`` minus ``cost_usd``. The ``compared_`` figures are its two sides.
    """

    item_count: int
    listed_count: int
    cost_usd: Decimal
    without_price: int
    with_unknown_costs: int
    value_usd: Decimal | None
    valued_count: int
    stale_count: int
    unrealized_usd: Decimal | None
    compared_count: int
    compared_value_usd: Decimal | None
    compared_cost_usd: Decimal | None
    compared_with_unknown_costs: int  # their cost is at least, so the result is at most
    average_days_held: Decimal | None
    average_days_unlisted: Decimal | None  # of the items that are not listed yet
    without_date: int  # items that both averages leave out, because nobody knows when they came

    @property
    def unvalued_count(self) -> int:
        return self.item_count - self.valued_count


@dataclass(frozen=True)
class MonthResult:
    """What one calendar month brought in. What buyers paid is in :func:`paid_by_period`.

    A sale belongs to the month it was sold in. If it is returned later, that month's result
    changes, because the sale it counted did not last. A written-off item belongs to the month it
    was archived in. While a part of its cost is unknown, its loss is provisional.
    """

    month: str
    sold_count: int = 0
    realized_usd: Decimal = Decimal(0)
    realized_count: int = 0
    provisional_usd: Decimal = Decimal(0)
    provisional_count: int = 0
    provisional_open: int = 0  # how many of them can still turn out better as well
    unavailable_count: int = 0
    returned_count: int = 0
    written_off_usd: Decimal = Decimal(0)  # only of items whose every cost is known
    written_off_count: int = 0
    written_off_open: int = 0  # some costs are unknown, so the loss is in ``provisional_usd``
    written_off_unknown: int = 0  # not even the purchase price is known

    @property
    def result_usd(self) -> Decimal | None:
        """Realized profit minus write-offs, or ``None`` when nothing final happened."""
        if not self.realized_count and not self.written_off_final:
            return None
        return self.realized_usd - self.written_off_usd

    @property
    def written_off_final(self) -> int:
        return self.written_off_count - self.written_off_open - self.written_off_unknown

    @property
    def has_provisional(self) -> bool:
        """Whether ``provisional_usd`` stands for anything."""
        return bool(self.provisional_count or self.written_off_open)

    @property
    def provisional_bound(self) -> Bound:
        """What is certain about ``provisional_usd``."""
        return Bound.OPEN if self.provisional_open else Bound.HIGHEST

    @property
    def is_final(self) -> bool:
        """Whether nothing in this month is still waiting for an unknown amount."""
        return not (self.has_provisional or self.unavailable_count or self.written_off_unknown)


@dataclass(frozen=True)
class SetAside:
    """Items that left the stock for one reason, without a sale and without a loss.

    What they cost is in no result and not in the stock anymore, so it has to be named. An item
    that was entered by mistake never existed and is not among them.
    """

    reason: str | None  # an older version did not record it
    item_count: int
    cost_usd: Decimal
    with_unknown_costs: int
    without_price: int


@dataclass(frozen=True)
class Portfolio:
    as_of: date
    stock: StockValue
    months: tuple[MonthResult, ...]  # oldest first, without gaps
    total: MonthResult  # every month ever, not only the ones listed
    years: tuple[MonthResult, ...]  # oldest first, and only when there is more than one
    average_days_to_sell: Decimal | None
    median_days_to_sell: Decimal | None
    timed_sales: int  # how many sales those two figures rest on
    set_aside: tuple[SetAside, ...]


def _month(day: date) -> str:
    return f"{day:%Y-%m}"


def _month_range(first: str, last: str) -> list[str]:
    year, month = map(int, first.split("-"))
    months = []
    while (label := f"{year:04d}-{month:02d}") <= last:
        months.append(label)
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return months


def _months_back(day: date, count: int) -> str:
    index = day.year * 12 + day.month - 1 - (count - 1)
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def stock_value(
    inventory: Iterable[InventoryRecord], values: Mapping[int, RecordedValue], *, today: date
) -> StockValue:
    """Add up what is in stock. ``values`` maps an item's internal ID to its latest value."""
    items = [item for item in inventory if item.status in ACTIVE_INVENTORY_STATUSES]
    costs = {item.internal_id: item.cost_basis for item in items}
    valued = {
        item.internal_id: Decimal(values[item.internal_id].value_cents).scaleb(-2)
        for item in items
        if item.internal_id in values
    }
    compared = {key: value for key, value in valued.items() if costs[key].recorded is not None}
    compared_value = sum(compared.values(), Decimal(0)) if compared else None
    compared_cost = sum((costs[key].recorded for key in compared), Decimal(0)) if compared else None
    ages = {  # an item can be from tomorrow, by a calendar that is ahead of UTC
        item.internal_id: max(0, (today - date.fromisoformat(item.acquired_at)).days)
        for item in items
        if item.acquired_at is not None
    }
    unlisted = [
        ages[item.internal_id]
        for item in items
        if item.status == "acquired" and item.internal_id in ages
    ]
    return StockValue(
        item_count=len(items),
        listed_count=sum(item.status == "listed" for item in items),
        cost_usd=sum((basis.recorded or Decimal(0) for basis in costs.values()), Decimal(0)),
        without_price=sum(basis.recorded is None for basis in costs.values()),
        with_unknown_costs=sum(
            basis.recorded is not None and not basis.complete for basis in costs.values()
        ),
        value_usd=sum(valued.values(), Decimal(0)) if valued else None,
        valued_count=len(valued),
        stale_count=sum(is_stale(values[key], today) for key in valued),
        unrealized_usd=compared_value - compared_cost if compared else None,
        compared_count=len(compared),
        compared_value_usd=compared_value,
        compared_cost_usd=compared_cost,
        compared_with_unknown_costs=sum(not costs[key].complete for key in compared),
        average_days_held=_average(ages.values()),
        average_days_unlisted=_average(unlisted),
        without_date=len(items) - len(ages),
    )


def _average(days: Collection[int]) -> Decimal | None:
    return Decimal(sum(days)) / len(days) if days else None


def month_results(
    sales: Iterable[SaleReportRow], inventory: Iterable[InventoryRecord]
) -> dict[str, MonthResult]:
    """Group every sale and write-off by calendar month (UTC), without filling gaps."""
    totals: dict[str, dict[str, Decimal | int]] = {}

    def add(month: str, **amounts: Decimal | int) -> None:
        bucket = totals.setdefault(month, {})
        for name, amount in amounts.items():
            bucket[name] = bucket.get(name, 0) + amount

    for row in sales:
        month = _month(utc_date(row.sale.sold_at))
        if row.sale.returned:
            add(month, returned_count=1)
        else:
            add(month, sold_count=1)
        if row.economics is None:
            add(month, unavailable_count=1)
        elif row.profit_state is ProfitState.REALIZED:
            add(month, realized_count=1, realized_usd=row.economics.recorded_profit)
        else:
            add(
                month,
                provisional_count=1,
                provisional_usd=row.economics.recorded_profit,
                provisional_open=int(row.bound is Bound.OPEN),
            )
    for item in inventory:
        if item.status != "archived" or item.archive_reason not in WRITE_OFF_REASONS:
            continue
        assert item.archived_at is not None  # stored together with the reason
        month, cost = _month(utc_date(item.archived_at)), item.cost_basis.recorded
        if cost is None:
            add(month, written_off_count=1, written_off_unknown=1)
        elif item.cost_basis.complete:
            add(month, written_off_count=1, written_off_usd=cost)
        else:
            add(month, written_off_count=1, written_off_open=1, provisional_usd=-cost)
    return {
        month: MonthResult(month, **amounts)  # type: ignore[arg-type]
        for month, amounts in totals.items()
    }


def period_result(
    sales: Iterable[SaleReportRow],
    inventory: Iterable[InventoryRecord],
    *,
    start: date | None = None,
    end: date | None = None,
) -> MonthResult:
    """Add up ``sales`` and whatever was written off between two days, like one long month."""
    gone = [
        item
        for item in inventory
        if item.archived_at is not None
        and (start is None or start <= utc_date(item.archived_at))
        and (end is None or utc_date(item.archived_at) <= end)
    ]
    return _add_up(EVERYTHING, month_results(sales, gone).values())


def paid_by_period(sales: Iterable[SaleReportRow]) -> dict[str, dict[str, Decimal]]:
    """What buyers paid in every month, every year, and ever, under the labels of those results.

    No currency is converted, so each has an amount of its own, US dollars first. A sale that came
    back brought nothing in.
    """
    paid: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    for row in sales:
        if row.sale.returned:
            continue
        month = _month(utc_date(row.sale.sold_at))
        for label in (month, month[:4], EVERYTHING):
            paid[label][row.sale.currency] += row.sale.gross_amount
    return {
        label: dict(sorted(amounts.items(), key=lambda paid: (paid[0] != "USD", paid[0])))
        for label, amounts in paid.items()
    }


def left_without_result(inventory: Iterable[InventoryRecord]) -> tuple[SetAside, ...]:
    """What the items had cost that left the stock without a sale or a loss, by reason."""
    costs: dict[str | None, list[CostBasis]] = {}
    for item in inventory:
        reason = item.archive_reason
        if item.status == "archived" and reason not in {*WRITE_OFF_REASONS, "entered_in_error"}:
            costs.setdefault(reason, []).append(item.cost_basis)
    return tuple(
        SetAside(
            reason=reason,
            item_count=len(costs[reason]),
            cost_usd=sum((basis.recorded or Decimal(0) for basis in costs[reason]), Decimal(0)),
            with_unknown_costs=sum(
                basis.recorded is not None and not basis.complete for basis in costs[reason]
            ),
            without_price=sum(basis.recorded is None for basis in costs[reason]),
        )
        for reason in (*ARCHIVE_REASONS, None)
        if reason in costs
    )


def _add_up(label: str, months: Iterable[MonthResult]) -> MonthResult:
    listed = list(months)
    amounts = [entry for entry in fields(MonthResult) if entry.name != "month"]
    return MonthResult(
        label,
        **{
            entry.name: sum((getattr(month, entry.name) for month in listed), entry.default)
            for entry in amounts
        },
    )


def _years(results: Mapping[str, MonthResult]) -> tuple[MonthResult, ...]:
    """Every calendar year in which something happened. One year alone would repeat the total."""
    labels = sorted({month[:4] for month in results})
    if len(labels) < 2:
        return ()
    return tuple(
        _add_up(label, (result for month, result in results.items() if month[:4] == label))
        for label in labels
    )


def build_portfolio(
    inventory: list[InventoryRecord],
    sales: SalesReport,
    values: Mapping[int, RecordedValue],
    *,
    today: date,
    months: int | None = DEFAULT_MONTHS,
) -> Portfolio:
    """Work out every figure. ``months`` limits the list of months, and ``None`` lists them all."""
    results = month_results(sales.rows, inventory)
    listed: list[MonthResult] = []
    if results:
        last = max(_month(today), max(results))
        first = min(results)
        if months is not None:
            first = max(first, _months_back(today, months))
        listed = [results.get(label, MonthResult(label)) for label in _month_range(first, last)]
    return Portfolio(
        as_of=today,
        stock=stock_value(inventory, values, today=today),
        months=tuple(listed),
        total=_add_up(EVERYTHING, results.values()),
        years=_years(results),
        average_days_to_sell=sales.average_days_held,
        median_days_to_sell=sales.median_days_held,
        timed_sales=sum(row.days_held is not None for row in sales.rows),
        set_aside=left_without_result(inventory),
    )


def load_portfolio(
    store: InventoryStore,
    values: Mapping[int, RecordedValue],
    *,
    today: date,
    months: int | None = DEFAULT_MONTHS,
) -> Portfolio:
    return build_portfolio(
        store.list(), load_sales_report(store), values, today=today, months=months
    )
