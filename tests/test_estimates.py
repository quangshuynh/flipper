"""What items were expected to sell for, beside what their buyers paid."""

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from inventory.costs import PurchaseCosts
from inventory.intake import NewItem, add_item
from inventory.store import InventoryStore
from reports.estimates import EstimateSource, valuation_accuracy_report
from research.buying_plan import BuyingPlans, parse_buying
from research.evidence import Comparables
from research.prospects import Prospects
from research.values import ItemValues
from sales.corrections import ReturnFacts, SaleCorrections
from tests.test_buying_plan import FORM, PROSPECT
from tests.test_item_pages import _text
from tests.test_portfolio import add, sell
from tests.test_research_library import describe, sold
from tests.test_valuations import _valuation
from tests.web_client import local_client
from web.app import app


@pytest.fixture
def store(tmp_path, monkeypatch):
    path = tmp_path / "estimates.db"
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(path))
    now = []
    store = InventoryStore(path, clock=lambda: now[-1])
    store.set_clock = now.append
    store.set_day = lambda day: now.append(datetime.fromisoformat(f"{day}T12:00:00+00:00"))
    store.set_day("2026-12-22")
    return store


@pytest.fixture
def browser(store):
    return local_client(app)


def _note(store, item, value, day, *, entered=None, at="12:00"):
    """Note a value on the day that it is for, or on another one. The owner's clock says when."""
    store.set_clock(datetime.fromisoformat(f"{entered or day}T{at}").astimezone())
    ItemValues(store).set_own(item, value=value, valued_on=day)
    store.set_day("2026-12-22")


def _bought(store, expected, *, on="2026-10-01", **fields):
    """Buy something that was a possible purchase with an expected selling price."""
    store.set_day(on)
    prospect = Prospects(store).create(PROSPECT | fields).prospect_id
    form = FORM | {"expected_resale": expected}
    currency = fields.get("currency", "USD")
    BuyingPlans(store).save(prospect, parse_buying(form, currency=currency))
    item = NewItem("RTX 4080", "eBay", "2026-10-01", PurchaseCosts(60000))
    number = add_item(store, item, prospect_id=prospect).inventory_id
    store.set_day("2026-12-22")
    return number


def _only(store):
    [row] = valuation_accuracy_report(store).rows
    return row


# Which estimate counts


def test_the_last_value_noted_before_the_sale_counts(store):
    item = add(store, "RTX 4080", "500")
    _note(store, item, "640", "2026-11-01")
    _note(store, item, "700", "2026-11-20")
    _note(store, item, "655", "2026-11-22")
    assert valuation_accuracy_report(store).rows == ()
    sell(store, item, "2026-11-21", 68000)

    row = _only(store)
    assert (row.estimate.source, row.estimate.amount) == (EstimateSource.RESEARCH, Decimal("700"))
    assert (row.estimate.made_on, row.estimate.label) == (date(2026, 11, 20), "Your own judgment")
    assert row.comparison.resale_error == Decimal("-20")
    # Nothing was said about the profit, and none is made up.
    assert row.comparison.estimated_profit is None


def test_a_value_of_the_same_day_was_noted_before_the_sale(store):
    item = add(store, "RTX 4080", "500")
    _note(store, item, "700", "2026-11-20")
    _note(store, item, "690", "2026-11-21")
    sell(store, item, "2026-11-21", 68000)
    assert _only(store).estimate.amount == Decimal("690")


def test_a_value_noted_after_the_sale_knew_the_answer_already(store):
    item = add(store, "RTX 4080", "500")
    sell(store, item, "2026-11-21", 68000)
    _note(store, item, "680", "2026-11-22")
    report = valuation_accuracy_report(store)
    assert (report.rows, report.comparable_count) == ((), 0)


@pytest.mark.parametrize("day", ["2026-11-20", "2026-11-21"])
def test_a_value_entered_after_the_sale_is_no_forecast_whatever_day_it_carries(store, day):
    item = add(store, "RTX 4080", "500")
    _note(store, item, "640", "2026-11-01")
    _note(store, item, "680", day, entered="2026-11-22")
    sell(store, item, "2026-11-21", 68000)
    assert _only(store).estimate.amount == Decimal("640")


def test_the_day_of_a_sale_ends_at_midnight_where_the_owner_is(store):
    # By then it is another day in UTC already, or still, unless the owner lives there.
    item = add(store, "RTX 4080", "500")
    _note(store, item, "700", "2026-11-21", at="23:30")
    _note(store, item, "680", "2026-11-21", entered="2026-11-22", at="00:30")
    sell(store, item, "2026-11-21", 68000)
    assert _only(store).estimate.amount == Decimal("700")


def test_a_value_entered_when_the_sale_was_recorded_already_is_no_forecast(store):
    item = add(store, "RTX 4080", "500")
    _note(store, item, "700", "2026-11-21", at="10:00")
    store.set_clock(datetime.fromisoformat("2026-11-21T14:00").astimezone())
    sell(store, item, "2026-11-21", 68000)
    _note(store, item, "680", "2026-11-21", at="15:00")
    assert _only(store).estimate.amount == Decimal("700")


def test_an_order_from_ebay_says_to_the_minute_when_it_was_sold(store):
    item = add(store, "RTX 4080", "500")
    _note(store, item, "700", "2026-11-21", at="09:59")
    _note(store, item, "680", "2026-11-21", at="10:01")
    store.import_sale(
        inventory_id=item,
        marketplace="eBay",
        external_order_id="1",
        external_line_item_id="1",
        marketplace_sku=item,
        quantity=1,
        gross_amount=Decimal("680"),
        currency="USD",
        sold_at=datetime.fromisoformat("2026-11-21T10:00").astimezone(),
    )
    assert _only(store).estimate.amount == Decimal("700")


def test_what_was_expected_when_it_was_bought_counts_first(store):
    item = _bought(store, "735")
    _note(store, item, "700", "2026-11-20")
    sell(store, item, "2026-12-01", 71000)
    planned = _only(store).estimate
    assert (planned.source, planned.amount) == (EstimateSource.PLAN, Decimal("735"))
    assert (planned.made_on, planned.label) == (date(2026, 10, 1), "When you bought it")

    _valuation(store, item, expected_resale_value=Decimal("760"))
    saved = _only(store).estimate
    assert (saved.source, saved.amount) == (EstimateSource.ANALYSIS, Decimal("760"))
    assert (saved.made_on, saved.label) == (date(2026, 8, 1), "From its analysis")


def test_an_analysis_or_a_plan_from_after_the_sale_knew_the_answer_too(store):
    analyzed, planned = add(store, "PC", "400"), _bought(store, "735", on="2026-12-02")
    for item in (analyzed, planned):
        sell(store, item, "2026-12-01", 71000)
    after = datetime(2026, 12, 2, tzinfo=timezone.utc)
    _valuation(store, analyzed, analyzed_at=after, expected_resale_value=Decimal("710"))
    report = valuation_accuracy_report(store)
    assert (report.rows, report.comparable_count) == ((), 0)

    # A value noted before the sale takes its place.
    _note(store, planned, "700", "2026-11-20")
    assert _only(store).estimate.source is EstimateSource.RESEARCH


def test_an_analysis_of_the_day_of_the_sale_was_made_before_it(store):
    item = add(store, "PC", "400")
    _valuation(store, item, analyzed_at=datetime(2026, 12, 1, 23, 59, tzinfo=timezone.utc))
    sell(store, item, "2026-12-01", 71000)
    assert _only(store).estimate.source is EstimateSource.ANALYSIS


def test_a_plan_without_an_expected_price_says_nothing(store):
    item = _bought(store, "")
    sell(store, item, "2026-12-01", 71000)
    assert valuation_accuracy_report(store).rows == ()
    _note(store, item, "700", "2026-11-20")
    assert _only(store).estimate.source is EstimateSource.RESEARCH


def test_the_first_estimate_in_the_currency_of_the_sale_counts(store):
    item = _bought(store, "650", currency="EUR")
    sell(store, item, "2026-12-01", 71000)
    row = _only(store)
    assert (row.estimate.currency, row.comparison) == ("EUR", None)

    _note(store, item, "700", "2026-11-20")
    row = _only(store)
    assert (row.estimate.source, row.comparison.resale_error) == ("research", Decimal("10"))


def test_only_an_estimate_from_its_purchase_waits_for_the_sale(store):
    analyzed, noted = add(store, "PC", "400"), add(store, "RTX 4080", "500")
    planned = _bought(store, "735")
    _valuation(store, analyzed)
    _note(store, noted, "700", "2026-11-20")
    rows = valuation_accuracy_report(store).rows
    assert [(row.inventory.inventory_id, row.sale, row.comparison) for row in rows] == [
        (analyzed, None, None),
        (planned, None, None),
    ]


def test_a_returned_item_is_compared_with_its_next_sale(store):
    item = add(store, "RTX 4080", "500")
    _note(store, item, "700", "2026-11-10")
    first = sell(store, item, "2026-11-21", 68000)
    SaleCorrections(store).record_return(first.sale_id, ReturnFacts("2026-11-25"))
    assert valuation_accuracy_report(store).rows == ()

    _note(store, item, "660", "2026-11-26")
    sell(store, item, "2026-12-01", 65000)
    row = _only(store)
    assert (row.sale.sale_id, row.estimate.amount) == ("S000002", Decimal("660"))
    assert row.comparison.resale_error == Decimal("-10")


# In what condition it was


def test_what_was_planned_for_a_working_one_says_nothing_about_a_broken_one(store):
    item = _bought(store, "340", condition="used_tested")
    describe(store, "used_tested")
    _note(store, item, "330", "2026-11-01")
    describe(store, "for_parts")
    sell(store, item, "2026-12-01", 9200)
    report = valuation_accuracy_report(store)
    assert (report.rows, report.comparable_count) == ((), 0)

    _note(store, item, "95", "2026-11-20")
    row = _only(store)
    assert (row.estimate.source, row.estimate.amount) == (EstimateSource.RESEARCH, Decimal("95"))
    assert row.comparison.resale_error == Decimal("-3")


def test_the_last_value_for_the_condition_it_was_sold_in_counts(store):
    item = add(store, "RTX 4080", "500")
    describe(store, "used_tested")
    _note(store, item, "700", "2026-11-01")
    describe(store, "for_parts")
    _note(store, item, "150", "2026-11-20")
    describe(store, "used_tested")  # it only needed a new fan
    sell(store, item, "2026-12-01", 68000)
    assert _only(store).estimate.amount == Decimal("700")


@pytest.mark.parametrize(
    ("bought_as", "sold_as", "counts"),
    [
        ("used_tested", "used_tested", True),
        # Such things are bought to be tested or repaired, and the plan is about what follows.
        ("used_untested", "used_tested", True),
        ("for_parts", "used_tested", True),
        ("for_parts", "for_parts", True),
        ("new", "open_box", False),
        ("used_tested", "used_untested", False),
        ("used_untested", "for_parts", False),
        # While nobody said what it was, only a broken one is certainly another one.
        ("unknown", "used_untested", True),
        ("unknown", "for_parts", False),
        ("used_tested", "", True),
        ("new", "", True),
    ],
)
def test_a_plan_counts_unless_the_item_got_worse(store, bought_as, sold_as, counts):
    item = _bought(store, "735", condition=bought_as)
    describe(store, sold_as)
    sell(store, item, "2026-12-01", 71000)
    assert len(valuation_accuracy_report(store).rows) == counts


def test_an_analysis_is_about_a_working_one(store):
    item = add(store, "PC", "400")
    _valuation(store, item)
    describe(store, "for_parts")
    _note(store, item, "60", "2026-11-20")
    sell(store, item, "2026-12-01", 5500)
    assert _only(store).estimate.source is EstimateSource.RESEARCH


# The pages


def test_the_sale_page_says_where_its_estimate_comes_from(browser, store):
    item = add(store, "RTX 4080", "500")
    _note(store, item, "700", "2026-11-20")
    sale = sell(store, item, "2026-11-21", 68000)
    shown = _text(browser.get(f"/sales/{sale.sale_id}"))
    assert (
        "Estimate vs actual You expected USD 700.00 Your own judgment, 2026-11-20 "
        "The buyer paid USD 680.00 Difference USD 20.00 less 2.9%" in shown
    )
    assert "Profit you expected" not in shown


def test_the_expected_profit_of_an_analysis_is_shown_as_what_it_was(browser, store):
    item = add(store, "PC", "400")
    _valuation(store, item)
    sale = sell(store, item, "2026-11-21", 10010)
    shown = _text(browser.get(f"/sales/{sale.sale_id}"))
    assert "The buyer paid USD 100.10 Difference The same" in shown
    assert (
        "Profit you expected USD 54.55 Before selling costs, so it cannot be compared with what "
        "you earned" in shown
    )


def test_a_sale_page_leaves_out_what_cannot_be_compared(browser, store):
    item = _bought(store, "650", currency="EUR")
    sale = sell(store, item, "2026-12-01", 71000)
    shown = _text(browser.get(f"/sales/{sale.sale_id}"))
    assert "You expected EUR 650.00 When you bought it, 2026-10-01" in shown
    assert "Difference Unknown Different currencies" in shown


def test_a_returned_sale_has_no_estimate_beside_it(browser, store):
    item = add(store, "RTX 4080", "500")
    _note(store, item, "700", "2026-11-10")
    first = sell(store, item, "2026-11-21", 68000)
    assert "Estimate vs actual" in browser.get(f"/sales/{first.sale_id}").text
    SaleCorrections(store).record_return(first.sale_id, ReturnFacts("2026-11-25"))
    sell(store, item, "2026-12-01", 65000)
    assert "Estimate vs actual" not in browser.get(f"/sales/{first.sale_id}").text
    assert "Estimate vs actual" in browser.get("/sales/S000002").text


def test_insights_lists_every_estimate_with_its_sale(browser, store):
    noted, planned = add(store, "Crucial T700", "300"), _bought(store, "735")
    _note(store, noted, "360", "2026-11-10")
    sell(store, noted, "2026-11-21", 36000)
    sell(store, planned, "2026-12-01", 71000)

    page = _text(browser.get("/insights"))
    assert "Compared 2 sales" in page
    assert (
        "Q0002 RTX 4080 USD 735.00 When you bought it, 2026-10-01 USD 710.00 2026-12-01 "
        "USD 25.00 less 3.4%" in page
    )
    assert (
        "Q0001 Crucial T700 USD 360.00 Your own judgment, 2026-11-10 USD 360.00 2026-11-21 "
        "The same" in page
    )
    # The latest sale comes first.
    assert page.index("Q0002 RTX 4080 USD 735.00") < page.index("Q0001 Crucial T700 USD 360.00")


def test_insights_says_how_to_get_an_estimate(browser, store):
    sell(store, add(store, "RTX 4080", "500"), "2026-11-21", 68000)
    page = _text(browser.get("/insights"))
    assert "No sold item had an estimate from before its sale yet that was for the same" in page
    assert "Note what an item is worth on its Research tab before you sell it" in page


def test_an_estimate_from_sold_prices_is_called_one(store):
    item = add(store, "RTX 4080", "500")
    comparables = Comparables(store)
    for price in ("690", "700", "710"):
        comparables.add(item, sold(price, event_date="2026-11-10", observed_date="2026-11-15"))
    store.set_day("2026-11-20")
    estimate = comparables.estimate(item, condition=None, today=date(2026, 11, 20))
    ItemValues(store).adopt(item, estimate, valued_on="2026-11-20")
    sell(store, item, "2026-11-21", 68000)
    found = _only(store).estimate
    assert (found.label, found.amount) == ("Estimated from sold prices", Decimal("700"))
