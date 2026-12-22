"""Deterministic reporting calculations, independent of CLI presentation."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from enum import StrEnum
from statistics import median

from deals.categories import normalize_category
from hardware.catalog import UnknownCategoryError, category
from inventory.costs import CostBasis
from inventory.details import ItemDetails, ItemDetailsRepository
from inventory.store import (
    RECONCILIATION_CATEGORIES,
    InventoryRecord,
    InventoryStore,
    SaleCostRecord,
    SaleRecord,
    ValuationSnapshot,
)
from sales.economics import EconomicComponent, SaleEconomics, calculate_sale_economics
from valuations import ValuationComparison, compare_valuation_to_sale

ACTIVE_INVENTORY_STATUSES = frozenset({"acquired", "listed"})
# A returned item is back in stock at its full cost, so none of that cost belongs to the sale.
_NOT_CHARGED = CostBasis(Decimal(0))
UNKNOWN_CATEGORY = "Unknown"
# What an item is filed under while nobody has chosen a category for it.
_UNSPECIFIC_CATEGORY = ItemDetails().category
# What an unconfirmed reconciliation category means to the person reading a profit figure.
SELLING_COST_NAMES = {
    "fees": "marketplace fees",
    "shipping": "shipping you paid",
    "refunds": "refunds",
    "adjustments": "other costs and credits",
}


class ProfitState(StrEnum):
    """How far a recorded profit can be trusted."""

    REALIZED = "realized"
    PROVISIONAL = "provisional"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class InventoryReportRow:
    record: InventoryRecord
    linked_sale_id: str | None
    days_held: int | None
    listed_age_days: int | None


@dataclass(frozen=True)
class InventoryReport:
    rows: tuple[InventoryReportRow, ...]
    status_counts: dict[str, int]
    active_count: int
    active_capital_usd: Decimal | None
    average_active_acquisition_cost_usd: Decimal | None
    average_listed_age_days: Decimal | None
    oldest_active: InventoryReportRow | None


@dataclass(frozen=True)
class SaleReportRow:
    """One sale with what it earned.

    ``cost_basis`` is what the item cost, or zero for a returned sale: the item came back and its
    cost counts again when it is finally sold.
    """

    sale: SaleRecord
    acquisition_cost_usd: Decimal | None
    reducing_costs: Decimal
    increasing_credits: Decimal
    economics: SaleEconomics | None
    margin: Decimal | None
    reconciliation_state: str
    missing_categories: tuple[str, ...]
    days_held: int | None
    cost_basis: CostBasis

    @property
    def profit_state(self) -> ProfitState:
        """Realized only when every selling cost is reviewed and every item cost is known."""
        if self.economics is None:
            return ProfitState.UNAVAILABLE
        if self.missing_categories or not self.cost_basis.complete:
            return ProfitState.PROVISIONAL
        return ProfitState.REALIZED

    @property
    def unknown_costs(self) -> tuple[str, ...]:
        """Everything that still keeps this profit from being final, in plain words."""
        selling = tuple(SELLING_COST_NAMES[category] for category in self.missing_categories)
        return self.cost_basis.missing + selling

    @property
    def realized_profit(self) -> Decimal | None:
        if self.economics is None or self.profit_state is not ProfitState.REALIZED:
            return None
        return self.economics.recorded_profit

    @property
    def roi(self) -> Decimal | None:
        """Recorded profit over what the item cost. Undefined for an unknown or zero cost."""
        basis = self.cost_basis.recorded
        if self.economics is None or basis is None or basis <= 0:
            return None
        return self.economics.recorded_profit / basis


@dataclass(frozen=True)
class SalesReport:
    """Aggregates per currency.

    ``fully_reconciled_profit_by_currency`` holds realized profit and
    ``incomplete_recorded_profit_by_currency`` holds provisional profit, as defined by
    :attr:`SaleReportRow.profit_state`.
    """

    rows: tuple[SaleReportRow, ...]
    gross_by_currency: dict[str, Decimal]
    acquisition_cost_usd: Decimal | None
    reducing_by_currency: dict[str, Decimal]
    increasing_by_currency: dict[str, Decimal]
    recorded_profit_by_currency: dict[str, Decimal]
    fully_reconciled_profit_by_currency: dict[str, Decimal]
    incomplete_recorded_profit_by_currency: dict[str, Decimal]
    aggregate_margin_by_currency: dict[str, Decimal | None]
    reconciliation_counts: dict[str, int]
    average_days_held: Decimal | None
    median_days_held: Decimal | None
    other_item_costs_usd: Decimal


@dataclass(frozen=True)
class SalesTotals:
    """What the sales of one currency and one profit state add up to.

    Every state is a line of its own, because realized and provisional amounts must not be added
    up, and neither must two currencies. A sale that came back counts with what its buyer paid, and
    the money returned is part of its selling costs.
    """

    currency: str
    state: ProfitState
    sale_count: int
    gross: Decimal
    item_costs_usd: Decimal | None  # None when an item has no purchase price
    item_costs_known: bool
    selling_costs: Decimal
    selling_costs_known: bool
    credits: Decimal
    profit: Decimal | None  # None when a cost is missing altogether or in another currency

    @property
    def margin(self) -> Decimal | None:
        return self.profit / self.gross if self.profit is not None and self.gross > 0 else None


@dataclass(frozen=True)
class SummaryReport:
    inventory: InventoryReport
    sales: SalesReport


@dataclass(frozen=True)
class HistoricalInsightGroup:
    """Descriptive completed-sale facts for one source or category.

    A sale whose item came back is not a completed sale: it has no part in the counts, revenue,
    medians, or holding time. What it cost is real money, so it is part of the total profit and is
    also shown on its own.

    Medians and averages are exact here. Whoever shows one decides how to round it.
    """

    name: str
    completed_count: int
    revenue_by_currency: dict[str, Decimal]
    realized_profit_complete_count: int
    incomplete_accounting_count: int
    unavailable_profit_count: int
    total_realized_profit_usd: Decimal | None
    median_realized_profit_usd: Decimal | None
    median_realized_roi: Decimal | None
    realized_roi_count: int
    median_holding_days: Decimal | None
    holding_days_count: int
    returned_count: int = 0
    returned_result_usd: Decimal | None = None
    average_holding_days: Decimal | None = None


@dataclass(frozen=True)
class HistoricalInsights:
    """Historical outcomes derived from authoritative completed sale records."""

    start: date | None
    end: date | None
    overall: HistoricalInsightGroup
    by_source: tuple[HistoricalInsightGroup, ...]
    by_category: tuple[HistoricalInsightGroup, ...]
    by_currency: tuple[SalesTotals, ...]


@dataclass(frozen=True)
class ValuationReportRow:
    inventory: InventoryRecord
    baseline: ValuationSnapshot
    sale: SaleRecord | None
    reconciliation_state: str | None
    comparison: ValuationComparison | None


@dataclass(frozen=True)
class ValuationAccuracyReport:
    rows: tuple[ValuationReportRow, ...]
    comparable_count: int
    average_absolute_resale_error: Decimal | None
    median_resale_error: Decimal | None
    average_percentage_error: Decimal | None
    aggregate_currency: str | None


def utc_date(value: str) -> date:
    """The UTC calendar day of a stored timestamp. Every report groups and filters by it."""
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc).date()


def _days_between(start: date, end: date) -> int | None:
    days = (end - start).days
    return days if days >= 0 else None


def _in_date_range(value: date, start: date | None, end: date | None) -> bool:
    return (start is None or value >= start) and (end is None or value <= end)


def _mean(values: list[int | Decimal]) -> Decimal | None:
    if not values:
        return None
    return sum((Decimal(value) for value in values), Decimal(0)) / len(values)


def inventory_report(
    inventory: list[InventoryRecord],
    sales: list[SaleRecord],
    *,
    today: date,
    start: date | None = None,
    end: date | None = None,
) -> InventoryReport:
    """Build a current inventory report, optionally filtered by acquisition date.

    Capital is everything recorded about what active items cost: purchase price, tax, shipping,
    repairs, and sourcing travel.
    """
    sale_by_inventory = {sale.inventory_internal_id: sale.sale_id for sale in sales if sale.is_open}
    selected = [
        record
        for record in inventory
        if (start is None and end is None)
        or (
            record.acquired_at is not None
            and _in_date_range(date.fromisoformat(record.acquired_at), start, end)
        )
    ]
    rows: list[InventoryReportRow] = []
    for record in selected:
        acquired = date.fromisoformat(record.acquired_at) if record.acquired_at else None
        held_end = utc_date(record.sold_at) if record.sold_at else today
        days_held = (
            _days_between(acquired, held_end)
            if acquired is not None
            and (record.status in ACTIVE_INVENTORY_STATUSES or record.status == "sold")
            else None
        )
        listed_age = (
            _days_between(utc_date(record.listed_at), today)
            if record.status == "listed" and record.listed_at
            else None
        )
        rows.append(
            InventoryReportRow(
                record=record,
                linked_sale_id=sale_by_inventory.get(record.internal_id),
                days_held=days_held,
                listed_age_days=listed_age,
            )
        )

    active_rows = [row for row in rows if row.record.status in ACTIVE_INVENTORY_STATUSES]
    known_active_costs = [
        basis for row in active_rows if (basis := row.record.cost_basis.recorded) is not None
    ]
    active_capital = (
        sum(known_active_costs, Decimal(0)) if len(known_active_costs) == len(active_rows) else None
    )
    listed_ages = [row.listed_age_days for row in rows if row.listed_age_days is not None]
    oldest_active = min(
        (row for row in active_rows if row.record.acquired_at is not None),
        key=lambda row: (row.record.acquired_at, row.record.internal_id),
        default=None,
    )
    return InventoryReport(
        rows=tuple(rows),
        status_counts=dict(Counter(row.record.status for row in rows)),
        active_count=len(active_rows),
        active_capital_usd=active_capital,
        average_active_acquisition_cost_usd=(
            active_capital / len(active_rows)
            if active_rows and active_capital is not None
            else None
        ),
        average_listed_age_days=_mean(listed_ages),
        oldest_active=oldest_active,
    )


def _reconciliation_state(
    sale_internal_id: int, confirmations: dict[int, frozenset[str]]
) -> tuple[str, tuple[str, ...]]:
    confirmed = confirmations.get(sale_internal_id, frozenset())
    missing = tuple(category for category in RECONCILIATION_CATEGORIES if category not in confirmed)
    state = (
        "fully_reconciled"
        if not missing
        else ("partially_reconciled" if confirmed else "incomplete")
    )
    return state, missing


def _sale_economics(
    basis: CostBasis, sale: SaleRecord, components: list[SaleCostRecord]
) -> SaleEconomics | None:
    """The one place where a sale, its components, and the item's cost basis become a profit."""
    if sale.currency != "USD" or basis.purchase_price is None:
        return None
    return calculate_sale_economics(
        gross=sale.gross_amount,
        acquisition_cost=basis.purchase_price,
        currency=sale.currency,
        acquisition_currency="USD",
        sourcing_travel_cost=basis.travel,
        additional_cost=basis.additions,
        components=[
            EconomicComponent(
                component.category, component.amount, component.currency, component.effect
            )
            for component in components
        ],
    )


def sales_report(
    inventory: list[InventoryRecord],
    sales: list[SaleRecord],
    costs: list[SaleCostRecord],
    confirmations: dict[int, frozenset[str]],
    *,
    start: date | None = None,
    end: date | None = None,
) -> SalesReport:
    """Build sale-level and aggregate economics using sale sold_at date filtering.

    What an item cost comes from its own record (:attr:`InventoryRecord.cost_basis`), so no caller
    can leave part of it out.
    """
    inventory_by_id = {record.internal_id: record for record in inventory}
    costs_by_sale: dict[int, list[SaleCostRecord]] = defaultdict(list)
    for cost in costs:
        costs_by_sale[cost.sale_internal_id].append(cost)
    selected = [sale for sale in sales if _in_date_range(utc_date(sale.sold_at), start, end)]

    rows: list[SaleReportRow] = []
    gross: dict[str, Decimal] = defaultdict(Decimal)
    reducing: dict[str, Decimal] = defaultdict(Decimal)
    increasing: dict[str, Decimal] = defaultdict(Decimal)
    recorded_profit: dict[str, Decimal] = defaultdict(Decimal)
    fully_reconciled_profit: dict[str, Decimal] = defaultdict(Decimal)
    incomplete_recorded_profit: dict[str, Decimal] = defaultdict(Decimal)
    reconciliation_counts = Counter(
        {"incomplete": 0, "partially_reconciled": 0, "fully_reconciled": 0}
    )
    held_days: list[int] = []
    acquisition_cost: Decimal | None = Decimal(0)
    other_item_costs = Decimal(0)

    for sale in selected:
        item = inventory_by_id[sale.inventory_internal_id]
        components = costs_by_sale.get(sale.internal_id, [])
        reducing_total = sum(
            (component.amount for component in components if component.effect == "reduce"),
            Decimal(0),
        )
        increasing_total = sum(
            (component.amount for component in components if component.effect == "increase"),
            Decimal(0),
        )
        state, missing = _reconciliation_state(sale.internal_id, confirmations)
        reconciliation_counts[state] += 1
        gross[sale.currency] += sale.gross_amount
        reducing[sale.currency] += reducing_total
        increasing[sale.currency] += increasing_total
        basis = _NOT_CHARGED if sale.returned else item.cost_basis
        if basis.purchase_price is None:
            acquisition_cost = None
        elif acquisition_cost is not None:
            acquisition_cost += basis.purchase_price
        economics = _sale_economics(basis, sale, components)
        margin = None
        if economics is not None:
            other_item_costs += economics.additional_cost + economics.sourcing_travel_cost
            if sale.gross_amount > 0:
                margin = economics.recorded_profit / sale.gross_amount
        days_held = (
            _days_between(date.fromisoformat(item.acquired_at), utc_date(sale.sold_at))
            if item.acquired_at is not None and not sale.returned
            else None
        )
        if days_held is not None:
            held_days.append(days_held)
        row = SaleReportRow(
            sale=sale,
            acquisition_cost_usd=basis.purchase_price,
            reducing_costs=reducing_total,
            increasing_credits=increasing_total,
            economics=economics,
            margin=margin,
            reconciliation_state=state,
            missing_categories=missing,
            days_held=days_held,
            cost_basis=basis,
        )
        rows.append(row)
        if economics is not None:
            recorded_profit[sale.currency] += economics.recorded_profit
            target = (
                fully_reconciled_profit
                if row.profit_state is ProfitState.REALIZED
                else incomplete_recorded_profit
            )
            target[sale.currency] += economics.recorded_profit

    margins: dict[str, Decimal | None] = {}
    for currency, profit in recorded_profit.items():
        margins[currency] = profit / gross[currency] if gross[currency] > 0 else None
    return SalesReport(
        rows=tuple(rows),
        gross_by_currency=dict(gross),
        acquisition_cost_usd=acquisition_cost,
        reducing_by_currency=dict(reducing),
        increasing_by_currency=dict(increasing),
        recorded_profit_by_currency=dict(recorded_profit),
        fully_reconciled_profit_by_currency=dict(fully_reconciled_profit),
        incomplete_recorded_profit_by_currency=dict(incomplete_recorded_profit),
        aggregate_margin_by_currency=margins,
        reconciliation_counts=dict(reconciliation_counts),
        average_days_held=_mean(held_days),
        median_days_held=Decimal(str(median(held_days))) if held_days else None,
        other_item_costs_usd=other_item_costs,
    )


def sales_totals(rows: Iterable[SaleReportRow]) -> tuple[SalesTotals, ...]:
    """Add up what buyers paid, what it cost, and what was left. US dollars come first."""
    groups: dict[tuple[str, ProfitState], list[SaleReportRow]] = defaultdict(list)
    for row in rows:
        groups[row.sale.currency, row.profit_state].append(row)
    states = list(ProfitState)
    order = sorted(groups, key=lambda key: (key[0] != "USD", key[0], states.index(key[1])))
    return tuple(_totals(currency, state, groups[currency, state]) for currency, state in order)


def _totals(currency: str, state: ProfitState, rows: list[SaleReportRow]) -> SalesTotals:
    item_costs = [row.cost_basis.recorded for row in rows]
    profits = [row.economics.recorded_profit for row in rows if row.economics is not None]
    return SalesTotals(
        currency=currency,
        state=state,
        sale_count=len(rows),
        gross=sum((row.sale.gross_amount for row in rows), Decimal(0)),
        item_costs_usd=None if None in item_costs else sum(item_costs, Decimal(0)),
        item_costs_known=all(row.cost_basis.complete for row in rows),
        selling_costs=sum((row.reducing_costs for row in rows), Decimal(0)),
        selling_costs_known=not any(row.missing_categories for row in rows),
        credits=sum((row.increasing_credits for row in rows), Decimal(0)),
        profit=sum(profits, Decimal(0)) if profits else None,
    )


def load_sales_report(
    store: InventoryStore, *, start: date | None = None, end: date | None = None
) -> SalesReport:
    """Load every recorded sale and build the shared report from it."""
    return sales_report(
        store.list(),
        store.list_sales(),
        store.list_all_sale_costs(),
        store.list_reconciliation_confirmations(),
        start=start,
        end=end,
    )


def load_sale_row(store: InventoryStore, sale: SaleRecord) -> SaleReportRow:
    """Build one sale's row with exactly the calculation every report uses."""
    return sales_report(
        [store.get(sale.inventory_id)],
        [sale],
        store.list_sale_costs(sale.sale_id),
        store.list_reconciliation_confirmations(),
    ).rows[0]


def build_summary_report(
    store: InventoryStore,
    *,
    today: date,
    start: date | None = None,
    end: date | None = None,
) -> SummaryReport:
    """Load reporting records in bounded bulk queries and build the business summary."""
    inventory = store.list()
    sales = store.list_sales()
    return SummaryReport(
        inventory=inventory_report(inventory, sales, today=today),
        sales=sales_report(
            inventory,
            sales,
            store.list_all_sale_costs(),
            store.list_reconciliation_confirmations(),
            start=start,
            end=end,
        ),
    )


def _insight_group(name: str, all_rows: list[SaleReportRow]) -> HistoricalInsightGroup:
    rows = [row for row in all_rows if not row.sale.returned]
    returned = [row for row in all_rows if row.sale.returned]
    returned_results = [row.realized_profit for row in returned if row.realized_profit is not None]
    revenue: dict[str, Decimal] = defaultdict(Decimal)
    profits: list[Decimal] = []
    rois: list[Decimal] = []
    holding_days: list[int] = []
    incomplete = 0
    unavailable = 0
    for row in rows:
        revenue[row.sale.currency] += row.sale.gross_amount
        if row.days_held is not None:
            holding_days.append(row.days_held)
        if row.missing_categories or row.profit_state is ProfitState.PROVISIONAL:
            incomplete += 1
            continue
        if row.economics is None:
            unavailable += 1
            continue
        profits.append(row.economics.recorded_profit)
        if row.roi is not None:
            rois.append(row.roi)
    return HistoricalInsightGroup(
        name=name,
        completed_count=len(rows),
        revenue_by_currency=dict(revenue),
        realized_profit_complete_count=len(profits),
        incomplete_accounting_count=incomplete,
        unavailable_profit_count=unavailable,
        total_realized_profit_usd=(
            sum(profits + returned_results, Decimal(0)) if profits or returned_results else None
        ),
        median_realized_profit_usd=Decimal(median(profits)) if profits else None,
        median_realized_roi=Decimal(median(rois)) if rois else None,
        realized_roi_count=len(rois),
        median_holding_days=Decimal(median(holding_days)) if holding_days else None,
        holding_days_count=len(holding_days),
        returned_count=len(returned),
        returned_result_usd=sum(returned_results, Decimal(0)) if returned_results else None,
        average_holding_days=_mean(holding_days),
    )


def _item_categories(store: InventoryStore, inventory: list[InventoryRecord]) -> dict[int, str]:
    """Name the category of every item where one is recorded, keyed by its internal ID.

    What the owner recorded for the item comes first. Only an item that is still filed as a general
    item, which is what a choice left open means, takes the category of research linked to it, and
    only when all of that research agrees.
    """
    researched: dict[str, set[str]] = defaultdict(set)
    for snapshot in store.list_research_snapshots():
        if snapshot.inventory_id:
            try:
                researched[snapshot.inventory_id].add(normalize_category(snapshot.category).label)
            except ValueError:
                # Old or otherwise unrecognized research remains explicitly unknown.
                pass
    described = ItemDetailsRepository(store).by_item()
    names: dict[int, str] = {}
    for item in inventory:
        details = described.get(item.internal_id)
        found = researched.get(item.inventory_id, set())
        if details is not None and details.category != _UNSPECIFIC_CATEGORY:
            names[item.internal_id] = _category_label(details.category)
        elif len(found) == 1:
            names[item.internal_id] = next(iter(found))
        elif details is not None:
            names[item.internal_id] = _category_label(details.category)
    return names


def _category_label(key: str) -> str:
    try:
        return category(key).label
    except UnknownCategoryError:  # recorded with a catalog that knew it
        return key


def historical_insights(
    store: InventoryStore,
    *,
    start: date | None = None,
    end: date | None = None,
) -> HistoricalInsights:
    """Aggregate completed outcomes, filtering inclusively by the UTC sale date."""
    inventory = store.list()
    inventory_by_id = {item.internal_id: item for item in inventory}
    categories = _item_categories(store, inventory)
    report = sales_report(
        inventory,
        store.list_sales(),
        store.list_all_sale_costs(),
        store.list_reconciliation_confirmations(),
        start=start,
        end=end,
    )

    source_rows: dict[str, list[SaleReportRow]] = defaultdict(list)
    category_rows: dict[str, list[SaleReportRow]] = defaultdict(list)
    for row in report.rows:
        item = inventory_by_id[row.sale.inventory_internal_id]
        source_rows[item.source or "Unknown"].append(row)
        category_rows[categories.get(item.internal_id, UNKNOWN_CATEGORY)].append(row)

    def grouped(values: dict[str, list[SaleReportRow]]) -> tuple[HistoricalInsightGroup, ...]:
        groups = (_insight_group(name, rows) for name, rows in values.items())
        return tuple(
            sorted(groups, key=lambda group: (-group.completed_count, group.name.casefold()))
        )

    return HistoricalInsights(
        start=start,
        end=end,
        overall=_insight_group("All completed sales", list(report.rows)),
        by_source=grouped(source_rows),
        by_category=grouped(category_rows),
        by_currency=sales_totals(report.rows),
    )


def valuation_accuracy_report(store: InventoryStore) -> ValuationAccuracyReport:
    """Compare immutable baseline valuations with compatible durable sale results."""
    inventory = store.list()
    inventory_by_internal = {item.internal_id: item for item in inventory}
    sale_rows = {
        row.sale.inventory_internal_id: row
        for row in load_sales_report(store).rows
        if row.sale.is_open
    }
    rows: list[ValuationReportRow] = []
    for baseline in (item for item in store.list_valuation_snapshots() if item.is_baseline):
        item = inventory_by_internal[baseline.inventory_internal_id]
        sale_row = sale_rows.get(item.internal_id)
        sale = sale_row.sale if sale_row else None
        state = sale_row.reconciliation_state if sale_row else None
        comparison = None
        if sale_row is not None:
            economics = sale_row.economics
            comparison = compare_valuation_to_sale(
                estimated_resale=baseline.expected_resale_value,
                estimated_profit=baseline.estimated_gross_profit,
                estimate_currency=baseline.currency,
                actual_gross=sale_row.sale.gross_amount,
                sale_currency=sale_row.sale.currency,
                recorded_actual_profit=(economics.recorded_profit if economics else None),
                fully_reconciled=sale_row.profit_state is ProfitState.REALIZED,
            )
        rows.append(ValuationReportRow(item, baseline, sale, state, comparison))
    comparisons = [row.comparison for row in rows if row.comparison is not None]
    percentages = [
        value.resale_percentage_error
        for value in comparisons
        if value.resale_percentage_error is not None
    ]
    currencies = {value.currency for value in comparisons}
    aggregate_currency = next(iter(currencies)) if len(currencies) == 1 else None
    return ValuationAccuracyReport(
        rows=tuple(rows),
        comparable_count=len(comparisons),
        average_absolute_resale_error=(
            sum((value.absolute_resale_error for value in comparisons), Decimal(0))
            / len(comparisons)
            if comparisons and aggregate_currency is not None
            else None
        ),
        median_resale_error=(
            Decimal(str(median([value.resale_error for value in comparisons])))
            if comparisons and aggregate_currency is not None
            else None
        ),
        average_percentage_error=(
            sum(percentages, Decimal(0)) / len(percentages) if percentages else None
        ),
        aggregate_currency=aggregate_currency,
    )
