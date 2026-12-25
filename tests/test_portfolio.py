from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from inventory.archive import archive_item
from inventory.costs import CostLedger, PurchaseCosts
from inventory.intake import add_item, parse_new_item
from inventory.store import InventoryStore
from reports.portfolio import is_stale, load_portfolio, paid_by_period
from reports.service import load_sales_report
from research.values import ItemValues
from sales.corrections import ReturnFacts, SaleCorrections
from sales.recording import ManualSales, SaleFacts, SellingCosts

TODAY = date(2026, 12, 22)
KNOWN = SellingCosts(0, 0, True)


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
    store.set_clock("2026-12-22T10:00:00Z")
    known = add(store, "RTX 4080", "500.00")
    unvalued = add(store, "Case", "40.00", acquired="2026-12-12")
    unpriced = add(store, "Mystery box", "0")
    CostLedger(store).set_purchase_costs(unpriced, PurchaseCosts(None))
    CostLedger(store).add_expense(known, category="repair", amount="25", incurred_on="2026-10-03")
    store.transition_status(known, "listed")
    values = ItemValues(store)
    values.set_own(known, value="600", valued_on="2026-12-01")
    values.set_own(unpriced, value="99", valued_on="2026-08-01")

    stock = load_portfolio(store, values.current_by_item(), today=TODAY).stock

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


def test_the_unrealized_result_names_both_of_its_sides(store):
    known, untaxed = add(store, "RTX 4080", "500"), add(store, "SSD", "0")
    CostLedger(store).set_purchase_costs(untaxed, PurchaseCosts(10000, True, None, 0))
    values = ItemValues(store)
    values.set_own(known, value="600", valued_on="2026-12-01")
    assert values.current_by_item().keys() == {store.get(known).internal_id}
    stock = load_portfolio(store, values.current_by_item(), today=TODAY).stock
    assert (stock.compared_value_usd, stock.compared_cost_usd) == (Decimal("600"), Decimal("500"))
    assert stock.compared_with_unknown_costs == 0

    values.set_own(untaxed, value="90", valued_on="2026-12-01")
    stock = load_portfolio(store, values.current_by_item(), today=TODAY).stock
    assert (stock.compared_value_usd, stock.compared_cost_usd) == (Decimal("690"), Decimal("600"))
    assert (stock.unrealized_usd, stock.compared_with_unknown_costs) == (Decimal("90"), 1)


def test_nothing_to_compare_has_no_sides_either(store):
    add(store, "RTX 4080", "500")
    stock = load_portfolio(store, {}, today=TODAY).stock
    assert stock.compared_value_usd is stock.compared_cost_usd is stock.unrealized_usd is None


@pytest.mark.parametrize(("valued_on", "old"), [("2026-09-23", 0), ("2026-09-22", 1)])
def test_a_value_is_old_after_ninety_days(store, valued_on, old):
    values = ItemValues(store)
    values.set_own(add(store, "SSD", "10", "2026-09-01"), value="90", valued_on=valued_on)
    current = values.current_by_item()
    assert load_portfolio(store, current, today=TODAY).stock.stale_count == old
    assert [is_stale(value, TODAY) for value in current.values()] == [bool(old)]


def test_waiting_times_leave_out_and_count_what_has_no_date(store):
    store.set_clock("2026-12-22T10:00:00Z")
    listed = add(store, "A", "10", acquired="2026-11-22")
    store.transition_status(listed, "listed")
    add(store, "B", "10", acquired="2026-12-12")
    add(store, "C", "10", acquired="2026-12-17")
    add_item(store, parse_new_item({"title": "D"}, now=store.now()))
    stock = load_portfolio(store, {}, today=TODAY).stock
    assert stock.average_days_held == 15  # 30, 10, and 5 days
    assert stock.average_days_unlisted == Decimal("7.5")
    assert stock.without_date == 1


def test_an_item_bought_today_has_waited_for_no_days(store):
    store.set_clock("2026-12-22T20:00:00Z")
    add(store, "A", "10", acquired="2026-12-22")
    add(store, "B", "10", acquired="2026-12-23")  # by a calendar that is ahead of UTC
    stock = load_portfolio(store, {}, today=TODAY).stock
    assert (stock.average_days_held, stock.average_days_unlisted) == (0, 0)
    assert stock.without_date == 0


def test_months_keep_final_and_unfinished_results_apart(store):
    first, second, third = (add(store, name, "100.00") for name in ("A", "B", "C"))
    sell(store, first, "2026-10-20", 15000)
    sell(store, second, "2026-12-02", 13000, SellingCosts(1500))
    sell(store, third, "2026-12-03", 9000)

    result = load_portfolio(store, {}, today=TODAY)

    october, november, december = result.months
    assert [month.month for month in result.months] == ["2026-10", "2026-11", "2026-12"]
    assert (october.sold_count, october.result_usd) == (1, Decimal("50"))
    assert (november.sold_count, november.result_usd) == (0, None)
    assert not october.has_provisional and not november.has_provisional
    assert december.sold_count == 2
    assert (december.realized_usd, december.realized_count) == (Decimal("-10"), 1)
    assert (december.provisional_usd, december.provisional_count) == (Decimal("15"), 1)
    assert december.has_provisional
    assert result.total.result_usd == Decimal("40")
    assert (result.average_days_to_sell, result.timed_sales) == (Decimal(19 + 62 + 63) / 3, 3)


def test_a_return_changes_the_month_of_its_sale(store):
    item = add(store, "A", "100.00")
    sale = sell(store, item, "2026-11-20", 15000)
    SaleCorrections(store).record_return(sale.sale_id, ReturnFacts("2026-12-02", 15000, 0, 1200))

    november, december = load_portfolio(store, {}, today=TODAY).months

    assert (november.sold_count, november.returned_count) == (0, 1)
    assert november.result_usd == Decimal("-12")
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
    assert (december.result_usd, december.has_provisional) == (None, False)


def test_a_write_off_with_an_unknown_cost_waits_like_a_sale(store):
    item = add(store, "A", "0")
    costs = CostLedger(store)
    costs.set_purchase_costs(item, PurchaseCosts(1000, True, None, 500))
    archive_item(store, item, reason="disposed")

    (december,) = load_portfolio(store, {}, today=TODAY).months
    assert (december.written_off_count, december.written_off_open) == (1, 1)
    assert (december.written_off_usd, december.provisional_usd) == (Decimal(0), Decimal("-15"))
    assert (december.result_usd, december.has_provisional) == (None, True)

    costs.set_purchase_costs(item, PurchaseCosts(1000, True, 100, 500))
    (december,) = load_portfolio(store, {}, today=TODAY).months
    assert (december.written_off_usd, december.provisional_usd) == (Decimal("16"), Decimal(0))
    assert (december.result_usd, december.has_provisional) == (Decimal("-16"), False)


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
    assert december.result_usd is None


def test_what_buyers_paid_is_added_up_for_every_currency_on_its_own(store):
    sell(store, add(store, "A", "10.00", acquired="2025-01-01"), "2025-12-31", 2000)
    sell(store, add(store, "B", "10.00"), "2026-12-01", 3000)
    came_back = sell(store, add(store, "C", "10.00"), "2026-12-02", 4000)
    SaleCorrections(store).record_return(came_back.sale_id, ReturnFacts("2026-12-03", 4000, 0, 0))
    euros = add(store, "D", "10.00")
    store.import_sale(
        inventory_id=euros,
        marketplace="eBay",
        external_order_id="1",
        external_line_item_id="1",
        marketplace_sku=euros,
        quantity=1,
        gross_amount=Decimal("90.50"),
        currency="EUR",
        sold_at=datetime(2026, 11, 30, 23, 59, tzinfo=timezone.utc),
    )
    canadian = add(store, "E", "10.00")
    store.import_sale(
        inventory_id=canadian,
        marketplace="eBay",
        external_order_id="2",
        external_line_item_id="1",
        marketplace_sku=canadian,
        quantity=1,
        gross_amount=Decimal("500"),
        currency="CAD",
        sold_at=datetime(2025, 1, 2, tzinfo=timezone.utc),
    )
    paid = paid_by_period(load_sales_report(store).rows)
    dollars, euros = Decimal("50"), Decimal("90.50")
    assert paid == {
        "2025-01": {"CAD": Decimal("500")},
        "2025-12": {"USD": Decimal("20")},
        "2025": {"USD": Decimal("20"), "CAD": Decimal("500")},
        "2026-11": {"EUR": euros},
        "2026-12": {"USD": Decimal("30")},
        "2026": {"USD": Decimal("30"), "EUR": euros},
        "all": {"USD": dollars, "CAD": Decimal("500"), "EUR": euros},
    }
    assert list(paid["all"]) == ["USD", "CAD", "EUR"]  # ours first, the others by name


def test_only_recent_months_are_listed_but_the_total_covers_everything(store):
    old = add(store, "A", "10.00", acquired="2024-01-01")
    sell(store, old, "2024-02-10", 3000)
    recent = add(store, "B", "10.00")
    sell(store, recent, "2026-12-01", 1500)

    result = load_portfolio(store, {}, today=TODAY, months=3)

    assert [month.month for month in result.months] == ["2026-10", "2026-11", "2026-12"]
    assert result.total.result_usd == Decimal("25")

    every = load_portfolio(store, {}, today=TODAY, months=None)
    assert (every.months[0].month, every.months[-1].month) == ("2024-02", "2026-12")
    assert len(every.months) == 11 + 12 + 12
    assert every.total == result.total


def test_each_year_adds_up_its_months_once_there_is_more_than_one(store):
    sell(store, add(store, "A", "10.00", acquired="2026-01-01"), "2026-01-31", 3000)
    lost = add(store, "B", "4.00")
    archive_item(store, lost, reason="lost", left_on="2026-12-01")
    assert load_portfolio(store, {}, today=TODAY).years == ()

    sell(store, add(store, "C", "10.00", acquired="2024-01-01"), "2024-02-10", 1200)
    result = load_portfolio(store, {}, today=TODAY, months=3)
    # Nothing happened in 2025. The years cover every month, not only the ones that are listed.
    assert [(year.month, year.sold_count, year.result_usd) for year in result.years] == [
        ("2024", 1, Decimal("2")),
        ("2026", 1, Decimal("16")),
    ]
    assert result.total.result_usd == Decimal("18")
