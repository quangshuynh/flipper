"""Descriptive comparison of saved deal research with authoritative outcomes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from inventory.store import InventoryRecord, InventoryStore, ResearchSnapshotRecord
from reports.item_sales import Result, is_written_off, load_item_sales, write_off
from reports.service import SaleReportRow, inventory_report


@dataclass(frozen=True)
class OutcomeMetric:
    expected: Decimal | None
    actual: Decimal | None
    difference: Decimal | None
    currency: str | None = None


@dataclass(frozen=True)
class DecisionOutcome:
    """What became of a purchase.

    ``sale`` is the one that stands, and ``returned`` are earlier ones that came back. ``result`` is
    what buying the item came to: all of its sales together, or its cost when it was lost.
    """

    state: str
    inventory: InventoryRecord | None
    sale: SaleReportRow | None
    returned: tuple[SaleReportRow, ...]
    result: Result | None
    acquisition_cost: OutcomeMetric
    resale: OutcomeMetric
    profit: OutcomeMetric
    roi: OutcomeMetric
    travel_miles: OutcomeMetric
    travel_fuel: OutcomeMetric
    travel_additional: OutcomeMetric
    travel_total: OutcomeMetric
    travel_minutes: OutcomeMetric
    expected_minimum_days: int | None
    expected_maximum_days: int | None
    actual_holding_days: int | None
    holding_range_position: str | None

    @property
    def is_over(self) -> bool:
        """Whether the item is gone in a way that has a result, even if nobody knows it yet."""
        return self.sale is not None or (
            self.inventory is not None and is_written_off(self.inventory)
        )


def _decimal(value) -> Decimal | None:
    if value is None:
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return result if result.is_finite() else None


def _money(payload: dict, name: str) -> tuple[Decimal | None, str | None]:
    value = payload.get("derived", {}).get(name)
    if not isinstance(value, dict):
        return None, None
    currency = value.get("currency")
    amount = _decimal(value.get("amount"))
    return (amount, currency) if isinstance(currency, str) else (None, None)


def _assumption_money(payload: dict, name: str) -> tuple[Decimal | None, str | None]:
    component = payload.get("assumptions", {}).get(name)
    if not isinstance(component, dict):
        return None, None
    money = component.get("money")
    if not isinstance(money, dict):
        return None, None
    currency = money.get("currency")
    amount = _decimal(money.get("amount"))
    return (amount, currency) if isinstance(currency, str) else (None, None)


def _metric(expected, actual, *, currency=None) -> OutcomeMetric:
    difference = actual - expected if expected is not None and actual is not None else None
    return OutcomeMetric(expected, actual, difference, currency)


def _trip_decimal(payload: dict, name: str) -> Decimal | None:
    trip = payload.get("trip")
    return _decimal(trip.get(name)) if isinstance(trip, dict) else None


def _trip_money(payload: dict, name: str) -> tuple[Decimal | None, str | None]:
    trip = payload.get("trip")
    value = trip.get(name) if isinstance(trip, dict) else None
    if name == "total_travel_cost" and isinstance(value, dict):
        value = value.get("money")
    if not isinstance(value, dict):
        return None, None
    return _decimal(value.get("amount")), value.get("currency")


def build_decision_outcome(
    store: InventoryStore, snapshot: ResearchSnapshotRecord, *, today: date
) -> DecisionOutcome:
    """Build a read-only outcome from captured expectations and current local records."""
    payload = snapshot.payload or {}
    expected_landed, landed_currency = _money(payload, "landed_cost")
    expected_resale, resale_currency = _assumption_money(payload, "expected_resale")
    expected_profit, profit_currency = _money(payload, "expected_net_profit")
    landed_currency = landed_currency or snapshot.currency
    resale_currency = resale_currency or snapshot.currency
    profit_currency = profit_currency or snapshot.currency
    expected_roi = _decimal(payload.get("derived", {}).get("roi"))
    expected_fuel, fuel_currency = _trip_money(payload, "estimated_fuel_cost")
    expected_additional, additional_currency = _trip_money(payload, "additional_travel_cost")
    expected_total, total_currency = _trip_money(payload, "total_travel_cost")
    time_range = payload.get("time_to_sale")
    minimum_days = time_range.get("minimum_days") if isinstance(time_range, dict) else None
    maximum_days = time_range.get("maximum_days") if isinstance(time_range, dict) else None
    empty = dict(
        acquisition_cost=_metric(expected_landed, None, currency=landed_currency),
        resale=_metric(expected_resale, None, currency=resale_currency),
        profit=_metric(expected_profit, None, currency=profit_currency),
        roi=_metric(expected_roi, None),
        travel_miles=_metric(_trip_decimal(payload, "round_trip_miles"), None),
        travel_fuel=_metric(expected_fuel, None, currency=fuel_currency or snapshot.currency),
        travel_additional=_metric(
            expected_additional, None, currency=additional_currency or snapshot.currency
        ),
        travel_total=_metric(expected_total, None, currency=total_currency or snapshot.currency),
        travel_minutes=_metric(_trip_decimal(payload, "round_trip_minutes"), None),
        expected_minimum_days=minimum_days,
        expected_maximum_days=maximum_days,
        actual_holding_days=None,
        holding_range_position=None,
    )
    if not snapshot.inventory_id:
        return DecisionOutcome("not_linked", None, None, (), None, **empty)

    inventory = store.get(snapshot.inventory_id)
    travel = store.get_sourcing_travel(inventory.inventory_id)
    held = inventory_report([inventory], store.list_sales(), today=today).rows[0].days_held
    sales = load_item_sales(store, inventory)
    sale = sales.current
    last = write_off(inventory) if sale is None else Result.of(sale)
    result = Result.total([*(Result.of(row) for row in sales.returned), last])
    paid = inventory.cost_basis.recorded
    acquisition_actual = paid if landed_currency == "USD" else None
    resale_actual = (
        sale.sale.gross_amount if sale and resale_currency == sale.sale.currency else None
    )
    # Only sales in dollars have a result, because every item was bought in dollars.
    profit_actual = result.profit if result and profit_currency == "USD" else None
    roi_actual = result.profit / paid if result and paid is not None and paid > 0 else None
    range_position = None
    if sale and held is not None and minimum_days is not None and maximum_days is not None:
        range_position = (
            "below range"
            if held < minimum_days
            else "above range"
            if held > maximum_days
            else "within range"
        )
    return DecisionOutcome(
        "realized" if sale else "in_progress",
        inventory,
        sale,
        sales.returned,
        result,
        _metric(expected_landed, acquisition_actual, currency=landed_currency),
        _metric(expected_resale, resale_actual, currency=resale_currency),
        _metric(expected_profit, profit_actual, currency=profit_currency),
        _metric(expected_roi, roi_actual),
        _metric(
            _trip_decimal(payload, "round_trip_miles"),
            travel.round_trip_miles if travel else None,
        ),
        _metric(
            expected_fuel, travel.fuel_cost if travel else None, currency=fuel_currency or "USD"
        ),
        _metric(
            expected_additional,
            travel.additional_expense if travel else None,
            currency=additional_currency or "USD",
        ),
        _metric(
            expected_total,
            travel.total_expense if travel else None,
            currency=total_currency or "USD",
        ),
        _metric(
            _trip_decimal(payload, "round_trip_minutes"),
            Decimal(travel.travel_minutes)
            if travel and travel.travel_minutes is not None
            else None,
        ),
        minimum_days,
        maximum_days,
        held if sale else None,
        range_position,
    )
