from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from inventory.archive import archive_item
from inventory.costs import CostLedger, PurchaseCosts
from inventory.store import InventoryStore
from reports.portfolio import load_portfolio
from sales.corrections import ReturnFacts, SaleCorrections
from sales.recording import ManualSales, SaleFacts, SellingCosts

TODAY = date(2026, 12, 22)
KNOWN = SellingCosts(0, 0, True)


@dataclass(frozen=True)
class Value:
    value_cents: int
    valued_on: str


@pytest.fixture
def store(tmp_path):
    at = ["2026-12-05T10:00:00Z"]
    store = InventoryStore(tmp_path / "inventory.db", clock=lambda: _moment(at[0]))
    store.set_clock = lambda text: at.__setitem__(0, text)
    return store


def _moment(text):
    return datetime.fromisoformat(text).astimezone(timezone.utc)


def add(store, title, cost, acquired="2026-10-01"):
    return store.add(
        title=title, source="Example seller", acquired_at=acquired, acquisition_cost=cost
    ).inventory_id


def sell(store, inventory_id, day, cents, costs=KNOWN):
    return ManualSales(store).record(inventory_id, SaleFacts("Local sale", day, cents, 0), costs)


def test_an_empty_inventory_has_no_figures_instead_of_zeros(store):
    result = load_portfolio(store, {}, today=TODAY)
    assert result.months == ()
    assert (result.stock.item_count, result.stock.cost_usd) == (0, Decimal(0))
    assert result.stock.value_usd is result.stock.unrealized_usd is None
    assert result.stock.average_days_held is result.average_days_to_sell is None
    assert result.total.result_usd is None


def test_unrealized_results_only_compare_items_with_a_value_and_a_price(store):
    known = add(store, "RTX 4080", "500.00")
    unvalued = add(store, "Case", "40.00", acquired="2026-12-12")
    unpriced = add(store, "Mystery box", "0")
    CostLedger(store).set_purchase_costs(unpriced, PurchaseCosts(None))
    CostLedger(store).add_expense(known, category="repair", amount="25", incurred_on="2026-10-03")
    store.transition_status(known, "listed")
    values = {
        store.get(known).internal_id: Value(60000, "2026-12-01"),
        store.get(unpriced).internal_id: Value(9900, "2026-08-01"),
    }

    stock = load_portfolio(store, values, today=TODAY).stock

    assert (stock.item_count, stock.listed_count) == (3, 1)
    assert (stock.cost_usd, stock.without_price) == (Decimal("565"), 1)
    assert (stock.value_usd, stock.valued_count, stock.unvalued_count) == (Decimal("699"), 2, 1)
    # Only the RTX 4080 has both: 600 worth against 525 paid.
    assert (stock.unrealized_usd, stock.compared_count) == (Decimal("75"), 1)
    assert stock.stale_count == 1
    assert stock.average_days_held == Decimal(82 + 10 + 82) / 3
    assert store.get(unvalued).status == "acquired"


def test_a_cost_with_unknown_parts_is_counted_as_incomplete(store):
    item = add(store, "RTX 4080", "500.00")
    CostLedger(store).set_purchase_costs(item, PurchaseCosts(50000, True, None, 0))
    stock = load_portfolio(store, {}, today=TODAY).stock
    assert (stock.cost_usd, stock.with_unknown_costs) == (Decimal("500"), 1)


def test_months_keep_final_and_unfinished_results_apart(store):
    first, second, third = (add(store, name, "100.00") for name in ("A", "B", "C"))
    sell(store, first, "2026-10-20", 15000)
    sell(store, second, "2026-12-02", 13000, SellingCosts(1500))
    sell(store, third, "2026-12-03", 9000)

    result = load_portfolio(store, {}, today=TODAY)

    october, november, december = result.months
    assert [month.month for month in result.months] == ["2026-10", "2026-11", "2026-12"]
    assert (october.sold_count, october.result_usd, october.is_final) == (1, Decimal("50"), True)
    assert (november.sold_count, november.result_usd, november.is_final) == (0, None, True)
    assert (december.revenue_usd, december.sold_count) == (Decimal("220"), 2)
    assert (december.realized_usd, december.realized_count) == (Decimal("-10"), 1)
    assert (december.provisional_usd, december.provisional_count) == (Decimal("15"), 1)
    assert december.is_final is False
    assert result.total.result_usd == Decimal("40")
    assert (result.average_days_to_sell, result.timed_sales) == (Decimal(19 + 62 + 63) / 3, 3)


def test_a_return_changes_the_month_of_its_sale(store):
    item = add(store, "A", "100.00")
    sale = sell(store, item, "2026-11-20", 15000)
    SaleCorrections(store).record_return(sale.sale_id, ReturnFacts("2026-12-02", 15000, 0, 1200))

    november, december = load_portfolio(store, {}, today=TODAY).months

    assert (november.sold_count, november.returned_count) == (0, 1)
    assert (november.revenue_usd, november.result_usd) == (Decimal(0), Decimal("-12"))
    assert (december.returned_count, december.result_usd) == (0, None)


@pytest.mark.parametrize(
    ("reason", "written_off"), [("lost", 1), ("disposed", 1), ("kept", 0), ("split", 0)]
)
def test_only_items_that_are_gone_are_written_off(store, reason, written_off):
    store.set_clock("2026-11-30T23:59:59Z")
    archive_item(store, add(store, "A", "80.00"), reason=reason)

    result = load_portfolio(store, {}, today=TODAY)

    assert result.stock.item_count == 0
    if not written_off:
        assert result.months == ()
        return
    november = result.months[0]
    assert (november.month, november.written_off_count) == ("2026-11", 1)
    assert november.result_usd == result.total.result_usd == Decimal("-80")


def test_writing_off_an_item_without_a_price_is_not_a_loss_of_zero(store):
    item = add(store, "A", "80.00")
    CostLedger(store).set_purchase_costs(item, PurchaseCosts(None))
    archive_item(store, item, reason="lost")
    (december,) = load_portfolio(store, {}, today=TODAY).months
    assert (december.written_off_count, december.written_off_unknown) == (1, 1)
    assert (december.result_usd, december.is_final) == (None, False)


def test_a_sale_in_another_currency_is_counted_but_never_converted(store):
    item = add(store, "A", "80.00")
    store.import_sale(
        inventory_id=item,
        marketplace="eBay",
        external_order_id="1",
        external_line_item_id="1",
        marketplace_sku=item,
        quantity=1,
        gross_amount=Decimal("90"),
        currency="EUR",
        sold_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
    )
    (december,) = load_portfolio(store, {}, today=TODAY).months
    assert (december.sold_count, december.unavailable_count) == (1, 1)
    assert (december.revenue_usd, december.result_usd) == (Decimal(0), None)


def test_only_recent_months_are_listed_but_the_total_covers_everything(store):
    old = add(store, "A", "10.00", acquired="2024-01-01")
    sell(store, old, "2024-02-10", 3000)
    recent = add(store, "B", "10.00")
    sell(store, recent, "2026-12-01", 1500)

    result = load_portfolio(store, {}, today=TODAY, months=3)

    assert [month.month for month in result.months] == ["2026-10", "2026-11", "2026-12"]
    assert result.total.result_usd == Decimal("25")
