"""How close the estimates came to what buyers paid.

An item can be estimated more than once before it is sold. What was expected when it was bought
counts first, because that is what the money was spent on: the analysis saved with the purchase,
or the plan of the possible purchase that the item was. Without either, the last value noted on its
Research tab counts. None of them counts when it was made after the sale, because then it knew the
answer already, or when it was made for another condition than the one the item was sold in.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from statistics import median

from inventory.details import CONDITIONS, ItemDetailsRepository
from inventory.store import InventoryRecord, InventoryStore, SaleRecord
from reports.service import ProfitState, SaleReportRow, load_sales_report, utc_date
from research.buying_plan import BuyingPlans
from research.prospects import BOUGHT
from research.values import ItemValues, ValueRecord
from valuations import ValuationComparison, compare_valuation_to_sale

_RANKS = {condition: rank for rank, condition in enumerate(CONDITIONS)}  # the best one is first


class EstimateSource(StrEnum):
    ANALYSIS = "analysis"
    PLAN = "plan"
    RESEARCH = "research"


@dataclass(frozen=True)
class SaleEstimate:
    """What an item was expected to sell for, where that came from, and on which day."""

    source: EstimateSource
    amount: Decimal
    currency: str
    made_on: date
    label: str
    gross_profit: Decimal | None = None  # only an analysis expects one, before selling costs
    bought_as: str | None = None  # the condition that a possible purchase was found in


@dataclass(frozen=True)
class ValuationReportRow:
    """One item with its estimate. There is nothing to compare before it is sold."""

    inventory: InventoryRecord
    estimate: SaleEstimate
    sale: SaleRecord | None
    comparison: ValuationComparison | None  # also missing when the currencies differ


@dataclass(frozen=True)
class ValuationAccuracyReport:
    rows: tuple[ValuationReportRow, ...]
    comparable_count: int
    average_absolute_resale_error: Decimal | None
    median_resale_error: Decimal | None
    average_percentage_error: Decimal | None
    aggregate_currency: str | None


def compare_with_estimates(
    store: InventoryStore, items: Iterable[InventoryRecord], sales: Iterable[SaleReportRow]
) -> tuple[ValuationReportRow, ...]:
    """Put these items and their sales beside what they were expected to bring in.

    Items without an estimate are left out. One that is still in stock is only listed with an
    estimate from its purchase, because a noted value can still change until the sale.
    """
    analyses, plans, values = _analyses(store), _plans(store), ItemValues(store).by_item()
    details = ItemDetailsRepository(store).by_item()
    sold = {row.sale.inventory_id: row for row in sales}
    rows = []
    for item in items:
        number, sale = item.inventory_id, sold.get(item.inventory_id)
        known = [found[number] for found in (analyses, plans) if number in found]
        if sale is not None:
            sold_on = utc_date(sale.sale.sold_at)
            sold_as = details[item.internal_id].condition if item.internal_id in details else None
            known = [
                estimate
                for estimate in known
                if estimate.made_on <= sold_on and not _got_worse(estimate.bought_as, sold_as)
            ]
            known += _noted_before(sale.sale, values.get(item.internal_id, ()))
        if known:
            rows.append(_row(item, known, sale))
    return tuple(rows)


def _analyses(store: InventoryStore) -> dict[str, SaleEstimate]:
    return {
        saved.inventory_id: SaleEstimate(
            EstimateSource.ANALYSIS,
            saved.expected_resale_value,
            saved.currency,
            utc_date(saved.analyzed_at),
            "From its analysis",
            saved.estimated_gross_profit,
        )
        for saved in store.list_valuation_snapshots()
        if saved.is_baseline
    }


def _plans(store: InventoryStore) -> dict[str, SaleEstimate]:
    return {
        plan.prospect.inventory_id: SaleEstimate(
            EstimateSource.PLAN,
            _dollars(plan.expected_cents),
            plan.currency,
            utc_date(plan.prospect.decided_at),
            "When you bought it",
            bought_as=plan.prospect.fields["condition"],
        )
        for plan in BuyingPlans(store).list(status=BOUGHT)
        if plan.expected_cents is not None
    }


def _got_worse(bought_as: str | None, sold_as: str | None) -> bool:
    """Whether an item was sold in a worse condition than the one it was bought in.

    What was expected of an untested or a broken one still counts once it was tested or repaired,
    because that is what it was bought for. While nobody said what condition it was in, only a
    broken one is certainly worse.
    """
    return _RANKS.get(sold_as, 0) > _RANKS.get(bought_as, _RANKS["used_untested"])


def _noted_before(sale: SaleRecord, values: Iterable[ValueRecord]) -> list[SaleEstimate]:
    """The last value for the condition that the item was sold in."""
    fitting = (value for value in values if not value.is_outdated)
    last = next((value for value in fitting if _was_entered_before(sale, value)), None)
    if last is None:
        return []
    amount = _dollars(last.value_cents)
    return [SaleEstimate(EstimateSource.RESEARCH, amount, "USD", last.valued_on, last.label)]


def _was_entered_before(sale: SaleRecord, value: ValueRecord) -> bool:
    """The day that a value carries proves nothing, because any day can be entered at any time."""
    entered = _moment(value.created_at)
    if not sale.is_manual:
        return entered <= _moment(sale.sold_at)
    # Such a sale has no time, only a day on the calendar of the owner, whose evening can be the
    # next day in UTC already.
    is_in_time = entered.astimezone().date() <= utc_date(sale.sold_at)
    return is_in_time and entered <= _moment(sale.imported_at)


def _moment(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _dollars(cents: int) -> Decimal:
    return Decimal(cents).scaleb(-2)


def _row(
    item: InventoryRecord, known: list[SaleEstimate], row: SaleReportRow | None
) -> ValuationReportRow:
    """Compare a sale with the first estimate in its currency. Nothing is ever converted."""
    if row is None:
        return ValuationReportRow(item, known[0], None, None)
    sale = row.sale
    estimate = next((found for found in known if found.currency == sale.currency), known[0])
    comparison = compare_valuation_to_sale(
        estimated_resale=estimate.amount,
        estimated_profit=estimate.gross_profit,
        estimate_currency=estimate.currency,
        actual_gross=sale.gross_amount,
        sale_currency=sale.currency,
        recorded_actual_profit=row.economics.recorded_profit if row.economics else None,
        fully_reconciled=row.profit_state is ProfitState.REALIZED,
    )
    return ValuationReportRow(item, estimate, sale, comparison)


def valuation_accuracy_report(store: InventoryStore) -> ValuationAccuracyReport:
    """Compare what every item was expected to sell for with what its buyer paid."""
    sales = [row for row in load_sales_report(store).rows if row.sale.is_open]
    rows = compare_with_estimates(store, store.list(), sales)
    comparisons = [row.comparison for row in rows if row.comparison is not None]
    percentages = [
        value.resale_percentage_error
        for value in comparisons
        if value.resale_percentage_error is not None
    ]
    currencies = {value.currency for value in comparisons}
    aggregate_currency = next(iter(currencies)) if len(currencies) == 1 else None
    return ValuationAccuracyReport(
        rows=rows,
        comparable_count=len(comparisons),
        average_absolute_resale_error=(
            sum((value.absolute_resale_error for value in comparisons), Decimal(0))
            / len(comparisons)
            if aggregate_currency is not None
            else None
        ),
        median_resale_error=(
            Decimal(str(median([value.resale_error for value in comparisons])))
            if aggregate_currency is not None
            else None
        ),
        average_percentage_error=(
            sum(percentages, Decimal(0)) / len(percentages) if percentages else None
        ),
        aggregate_currency=aggregate_currency,
    )
