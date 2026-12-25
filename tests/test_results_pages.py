"""The dashboard and Insights: what the stock is worth, and what was earned."""

import re
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

import web.routes.results as results_pages
from inventory.archive import archive_item
from inventory.costs import CostLedger, PurchaseCosts
from inventory.details import ItemDetailsRepository, parse_details
from inventory.store import InventoryStore
from research.evidence import Comparables, parse_comparable
from research.values import ItemValues
from sales.corrections import ReturnFacts, SaleCorrections
from sales.recording import SellingCosts
from tests.test_item_pages import _add, _text
from tests.test_portfolio import add, sell
from tests.test_valuations import _valuation
from tests.web_client import local_client
from web.app import app

UNFINISHED = SellingCosts(1500)  # fees of USD 15.00, and nothing else is known


@pytest.fixture
def opened_on(monkeypatch):
    """Choose the day on which the pages are opened, in UTC and on the owner's calendar."""

    def choose(day, local=None):
        monkeypatch.setattr(results_pages, "today", lambda: date.fromisoformat(day))
        monkeypatch.setattr(results_pages, "local_today", lambda: date.fromisoformat(local or day))

    choose("2026-12-22")
    return choose


@pytest.fixture
def browser(monkeypatch, tmp_path, opened_on):
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "results.db"))
    return local_client(app, follow_redirects=False)


@pytest.fixture
def store(browser, tmp_path):
    at = ["2027-01-20T12:00:00+00:00"]
    clock = lambda: datetime.fromisoformat(at[0]).astimezone(timezone.utc)  # noqa: E731
    store = InventoryStore(tmp_path / "results.db", clock=clock)
    store.set_clock = lambda text: at.__setitem__(0, text)
    return store


def _describe(store, number, condition):
    details = parse_details({"category": "cpu", "condition": condition})
    ItemDetailsRepository(store).save(number, details)


def _figures(page):
    """The figures of a page: each question with its answer and its note."""
    cells = re.findall(r"<span>([^<]+)</span><strong>(.*?)</strong><small>(.*?)</small>", page.text)
    return {question: (_plain(answer), _plain(note)) for question, answer, note in cells}


def _tone(page, question):
    """How one figure is marked: as a profit, a loss, provisional, or not at all."""
    found = re.search(rf'<\w+(?: href="[^"]*")?([^>]*)><span>{question}</span><strong>', page.text)
    return found[1].strip().removeprefix('class="is-').removesuffix('"')


def _plain(markup):
    return " ".join(re.sub(r"<[^>]+>", "", markup).split())


def _table(page, name):
    """The rows of one table as text, with a bar between the cells."""
    body = page.text.partition(name)[2].partition("<tbody>")[2].partition("</tbody>")[0]
    cells = re.compile(r"<t[hd][^>]*>(.*?)</t[hd]>", re.S)
    return [
        " | ".join(_cell(cell) for cell in cells.findall(row)).strip()
        for row in body.split("<tr>")[1:]
    ]


def _totals(page):
    """The rows below the months: every year, if there is more than one, and the total."""
    feet = page.text.partition("<tfoot>")[2].partition("</tfoot>")[0]
    cells = re.compile(r"<t[hd][^>]*>(.*?)</t[hd]>", re.S)
    return [
        " | ".join(_cell(cell) for cell in cells.findall(row)).strip()
        for row in feet.split("<tr>")[1:]
    ]


def _cell(markup):
    return " ".join(re.sub(r"<[^>]+>", " ", markup).split())


# The first visit


def test_the_first_visit_says_what_to_do_first_and_shows_no_figures(browser):
    dashboard, insights = browser.get("/"), browser.get("/insights")

    assert "Start with one thing you want to sell" in dashboard.text
    assert 'href="/inventory/new">Add an item you own</a>' in dashboard.text
    assert 'href="/deals/opportunities/new">Research a purchase first</a>' in dashboard.text
    assert "<code>python main.py demo serve</code>" in dashboard.text
    assert "What needs doing" not in dashboard.text
    assert "Nothing to look back on yet" in insights.text
    for page in (dashboard, insights):
        assert "USD" not in page.text and "None" not in page.text


# What is in stock


def test_stock_figures_are_the_same_on_both_pages_and_say_what_they_leave_out(browser, store):
    known, unpriced, untaxed = (add(store, name, "500") for name in ("RTX 4080", "Box", "SSD"))
    CostLedger(store).set_purchase_costs(unpriced, PurchaseCosts(None))
    CostLedger(store).set_purchase_costs(untaxed, PurchaseCosts(10000, True, None, 0))
    ItemValues(store).set_own(known, value="600", valued_on="2026-12-01")
    ItemValues(store).set_own(unpriced, value="99", valued_on="2026-08-01")

    for path in ("/", "/insights"):
        figures = _figures(browser.get(path))
        assert figures["They cost you"] == (
            "USD 600.00",
            "At least. 1 item has no purchase price and 1 item has other unknown costs",
        )
        assert figures["They are worth about"] == (
            "USD 699.00",
            "2 of 3 items have a value. 1 value is older than 90 days",
        )
        # It is not 699 less 600, so the page says which items it compares.
        assert figures["Unrealized profit"] == (
            "USD 100.00",
            "Before selling costs. For 1 item with a price and a value: worth USD 600.00, "
            "cost USD 500.00",
        )


def test_what_the_stock_is_worth_leads_to_the_items_that_still_need_a_value(browser, store):
    def leads_to(dashboard):
        return re.search(r'<a href="([^"]+)"><span>They are worth about', dashboard.text)[1]

    first, second = (add(store, name, "500") for name in ("RTX 4080", "SSD"))
    ItemValues(store).set_own(first, value="600", valued_on="2026-12-01")
    page = browser.get("/")
    assert _figures(page)["They are worth about"] == ("USD 600.00", "1 of 2 items have a value")
    assert leads_to(page) == "/inventory?needs=value"

    ItemValues(store).set_own(second, value="150", valued_on="2026-09-01")
    page = browser.get("/")
    note = "All 2 items have a value. 1 value is older than 90 days"
    assert _figures(page)["They are worth about"] == ("USD 750.00", note)
    assert leads_to(page) == "/inventory?needs=value"

    ItemValues(store).set_own(second, value="150", valued_on="2026-12-01")
    page = browser.get("/")
    assert _figures(page)["They are worth about"] == ("USD 750.00", "All 2 items have a value")
    assert leads_to(page) == "/inventory"


def test_an_unknown_part_of_the_cost_makes_the_unrealized_profit_an_upper_limit(browser, store):
    item = add(store, "SSD", "100")
    CostLedger(store).set_purchase_costs(item, PurchaseCosts(10000, True, None, 0))
    ItemValues(store).set_own(item, value="140", valued_on="2026-12-01")
    figures = _figures(browser.get("/"))
    assert figures["It cost you"] == ("USD 100.00", "At least. 1 item has other unknown costs")
    assert figures["Unrealized profit"] == ("USD 40.00", "At most, and before selling costs")

    # The unknown tax can only make a loss bigger, so that one is a lower limit.
    ItemValues(store).set_own(item, value="60", valued_on="2026-12-02")
    assert _figures(browser.get("/"))["Unrealized loss"] == (
        "USD 40.00",
        "At least, and before selling costs",
    )


def test_nothing_that_is_unknown_is_shown_as_zero(browser, store):
    _add(store, "Mystery box")
    sold = add(store, "Sold without a price", "10")
    CostLedger(store).set_purchase_costs(sold, PurchaseCosts(None))
    sell(store, sold, "2026-12-02", 9000, SellingCosts())

    for path in ("/", "/insights", "/insights?range=30"):
        page = browser.get(path)
        figures = _figures(page)
        assert "USD 0.00" not in page.text, path
        assert figures["It cost you"] == ("Unknown", "Add what you paid to see any profit")
        assert figures["It is worth"][0] == "Not researched"
        assert figures["Unrealized profit"][0] == "Not known yet"
    dashboard, insights = _figures(browser.get("/")), browser.get("/insights")
    assert dashboard["Realized in December"] == ("Nothing final yet", "1 sale has no result")
    assert dashboard["Realized in total"] == (
        "Nothing final yet",
        "A result is final once every cost is known. 1 sale has no result",
    )
    assert _figures(insights)["Median profit"][0] == "Nothing final yet"
    assert _table(insights, 'id="money-title"') == [
        "No result | 1 | USD 90.00 | Unknown | Unknown | Unknown purchase price not entered |"
    ]


def test_a_value_for_another_condition_is_not_added_up(browser, store):
    store.set_clock("2026-12-20T12:00:00+00:00")
    broken = add(store, "CPU", "230")
    _describe(store, broken, "used_tested")
    ItemValues(store).set_own(broken, value="340", valued_on="2026-12-19")
    _describe(store, broken, "for_parts")

    for path in ("/", "/insights"):
        figures = _figures(browser.get(path))
        assert figures["It is worth"] == ("Not known yet", "USD 340.00 was for a tested one")
        assert figures["Unrealized profit"][0] == "Not known yet"

    working = add(store, "GPU", "400")
    for path in ("/", "/insights"):
        assert _figures(browser.get(path))["They are worth"] == (
            "Not known yet",
            "No item has a value that counts now",
        )
    ItemValues(store).set_own(working, value="450", valued_on="2026-12-19")
    figures = _figures(browser.get("/"))
    assert figures["They are worth about"] == ("USD 450.00", "1 of 2 items have a value")
    assert figures["Unrealized profit"][0] == "USD 50.00"


def test_sold_prices_without_a_value_are_named_and_nothing_else_is_unresearched(browser, store):
    first, second = add(store, "CPU", "230"), add(store, "GPU", "400")
    assert _figures(browser.get("/"))["They are worth"] == (
        "Not researched",
        "No item has a value yet",
    )
    form = {"evidence_type": "sold", "price": "250", "observed_date": "2026-12-20"}
    Comparables(store).add(first, parse_comparable(form, today=date(2026, 12, 20)))
    assert _figures(browser.get("/"))["They are worth"][0] == "Not known yet"
    archive_item(store, second, reason="lost")
    assert _figures(browser.get("/"))["It is worth"] == (
        "Not known yet",
        "1 sold price found, no value chosen yet",
    )


def test_an_empty_shelf_with_sales_still_shows_what_was_earned(browser, store):
    sell(store, add(store, "RTX 4080", "100"), "2026-12-02", 15000)
    dashboard, insights = browser.get("/"), browser.get("/insights")

    assert "Nothing. Everything you added is sold or put away." in dashboard.text
    assert "They cost you" not in dashboard.text
    assert _figures(dashboard)["Realized in total"][0] == "USD 50.00"
    assert "Nothing in stock today" in insights.text


def test_how_long_items_wait_is_said_in_whole_days(browser, store):
    first = add(store, "A", "10", acquired="2026-12-01")
    add(store, "B", "10", acquired="2026-12-16")
    add(store, "C", "10", acquired="2026-12-19")
    _add(store, "Nobody knows since when")
    store.transition_status(first, "listed")

    stock = _text(browser.get("/insights")).partition("Earned by month")[0]

    # 21, 6, and 3 days in stock. The two that are not listed waited 4.5 days on average.
    assert "4 items in stock today" in stock
    assert "Held on average 10 days 1 without a purchase date" in stock
    assert "Not listed yet 3 here for 5 days on average" in stock


# What was earned


def test_a_provisional_sale_stands_beside_a_final_one_of_the_same_month(browser, store):
    sell(store, add(store, "A", "100"), "2026-12-03", 15000)
    sell(store, add(store, "B", "100"), "2026-12-04", 13000, UNFINISHED)
    dashboard, insights = browser.get("/"), browser.get("/insights")

    figures = _figures(dashboard)
    assert figures["Realized in December"] == (
        "USD 50.00",
        "From 1 sale with every cost known. 1 sale is provisional, at most USD 15.00",
    )
    assert figures["Realized in total"] == ("USD 50.00", "From 1 sale with every cost known")
    assert figures["Provisional"] == (
        "USD 15.00",
        "At most, from 1 sale with unknown costs. Not part of what you realized",
    )
    assert _table(insights, 'id="months-title"')[0] == (
        "December 2026 so far | USD 280.00 from 2 sales | USD 50.00 | at most USD 15.00 from 1 sale"
    )
    assert _table(insights, 'id="money-title"') == [
        "Realized | 1 | USD 150.00 | USD 100.00 | USD 0.00 | USD 50.00 | 33.3%",
        "Provisional | 1 | USD 130.00 | USD 100.00 | USD 15.00 at least | at most USD 15.00 | "
        "at most 11.5%",
    ]
    # Nowhere do the two become one amount.
    assert "65.00" not in dashboard.text and "65.00" not in insights.text


def test_an_unknown_cost_can_only_make_a_loss_bigger(browser, store):
    sell(store, add(store, "A", "100"), "2026-12-04", 9500, UNFINISHED)
    dashboard, insights = browser.get("/"), browser.get("/insights")

    figures = _figures(dashboard)
    assert figures["Realized in December"] == (
        "Nothing final yet",
        "1 sale is provisional, a loss of at least USD 20.00",
    )
    assert figures["Provisional"] == (
        "USD 20.00 loss",
        "At least, from 1 sale with unknown costs. Not part of what you realized",
    )
    assert _table(insights, 'id="months-title"') == [
        "December 2026 so far | USD 95.00 from 1 sale | Nothing final | "
        "a loss of at least USD 20.00 from 1 sale"
    ]
    assert "Provisional: a loss of at least USD 20.00" in insights.text
    assert _table(insights, 'id="money-title"') == [
        "Provisional | 1 | USD 95.00 | USD 100.00 | USD 15.00 at least | "
        "a loss of at least USD 20.00 | -21.1% or lower"
    ]
    for page in (dashboard, insights):
        assert "at most a loss" not in page.text


def test_fees_that_can_still_come_back_leave_a_result_without_a_limit(browser, store):
    """After a return, what is unknown can also be money back."""
    costs = SellingCosts(1900, 600, nothing_else=True)
    sale = sell(store, add(store, "A", "100"), "2026-12-04", 14000, costs)
    SaleCorrections(store).record_return(sale.sale_id, ReturnFacts("2026-12-06", 14000, None, 900))
    dashboard, insights = browser.get("/"), browser.get("/insights")

    figures = _figures(dashboard)
    assert figures["Realized in December"] == (
        "Nothing final yet",
        "1 sale is provisional, a loss of USD 34.00 so far",
    )
    assert figures["Provisional"] == (
        "USD 34.00 loss",
        "So far, from 1 sale with unknown costs. Not part of what you realized",
    )
    assert _table(insights, 'id="months-title"') == [
        "December 2026 so far | 1 sale came back | Nothing final | "
        "a loss of USD 34.00 so far from 1 sale"
    ]
    assert "Provisional: a loss of USD 34.00 so far" in insights.text
    assert _table(insights, 'id="money-title"') == [
        "Provisional | 1 | USD 140.00 | USD 0.00 | USD 174.00 at least | "
        "a loss of USD 34.00 so far | -24.3% so far"
    ]
    # One such sale also takes the limit from the month and from everything it is added to.
    sell(store, add(store, "B", "100"), "2026-12-10", 15000, UNFINISHED)
    figures = _figures(browser.get("/"))
    assert figures["Provisional"] == (
        "USD 1.00",
        "So far, from 2 sales with unknown costs. Not part of what you realized",
    )


def test_a_write_off_with_an_unknown_cost_is_provisional(browser, store):
    store.set_clock("2026-12-10T12:00:00+00:00")
    broken = add(store, "Broken", "0")
    CostLedger(store).set_purchase_costs(broken, PurchaseCosts(1000, True, None, 500))
    archive_item(store, broken, reason="disposed")
    dashboard, insights = browser.get("/"), browser.get("/insights")

    figures = _figures(dashboard)
    assert figures["Realized in December"] == (
        "Nothing final yet",
        "1 write-off is provisional, a loss of at least USD 15.00",
    )
    assert figures["Realized in total"] == (
        "Nothing final yet",
        "A result is final once every cost is known",
    )
    assert figures["Provisional"] == (
        "USD 15.00 loss",
        "At least, from 1 write-off with unknown costs. Not part of what you realized",
    )
    assert '<a href="/inventory?status=archived" class="is-provisional">' in dashboard.text
    assert _table(insights, 'id="months-title"') == [
        "December 2026 so far |  | Nothing final | a loss of at least USD 15.00 from 1 write-off"
    ]

    sell(store, add(store, "A", "100"), "2026-12-04", 14000, UNFINISHED)  # at most USD 25.00
    dashboard, insights = browser.get("/"), browser.get("/insights")
    figures = _figures(dashboard)
    assert figures["Realized in December"][1] == (
        "1 sale and 1 write-off are provisional, at most USD 10.00"
    )
    assert figures["Provisional"] == (
        "USD 10.00",
        "At most, from 1 sale and 1 write-off with unknown costs. Not part of what you realized",
    )
    assert '<a href="/sales?state=unknown_costs" class="is-provisional">' in dashboard.text
    assert _table(insights, 'id="months-title"')[0].endswith(
        "| Nothing final | at most USD 10.00 from 1 sale and 1 write-off"
    )


def test_a_return_without_its_refund_is_no_profit(browser, store):
    sale = sell(store, add(store, "A", "100"), "2026-12-04", 9000)
    SaleCorrections(store).record_return(sale.sale_id, ReturnFacts("2026-12-06"))
    dashboard, insights = browser.get("/"), browser.get("/insights")

    figures = _figures(dashboard)
    assert figures["Provisional"][0] == "Nothing"
    assert figures["Realized in total"] == (
        "Nothing final yet",
        "A result is final once every cost is known. 1 sale has no result",
    )
    assert _table(insights, 'id="months-title"') == [
        "December 2026 so far | 1 sale came back | Nothing final 1 sale without a result |"
    ]
    assert _table(insights, 'id="money-title"') == [
        "No result | 1 | USD 90.00 | USD 0.00 | Unknown | Unknown refund not entered |"
    ]
    # An unknown refund and an unknown purchase price share one line of the table.
    unpriced = add(store, "B", "0")
    CostLedger(store).set_purchase_costs(unpriced, PurchaseCosts(None))
    sell(store, unpriced, "2026-12-05", 2000)
    assert _table(browser.get("/insights"), 'id="money-title"')[0].endswith(
        "| Unknown purchase price or refund not entered |"
    )


def test_with_every_cost_known_nothing_is_provisional(browser, store):
    sell(store, add(store, "A", "100"), "2026-12-01", 15000)
    dashboard, insights = browser.get("/"), browser.get("/insights")
    assert _figures(dashboard)["Provisional"] == (
        "Nothing",
        "No sale is waiting for an unknown cost",
    )
    # The drawing explains only what it shows, and no sale is named as unfinished.
    assert "is-result" in insights.text and "is-provisional" not in insights.text
    assert "not final" not in insights.text


def test_each_month_says_what_happened_in_it(browser, store):
    sell(store, add(store, "Gain", "100", acquired="2026-08-01"), "2026-09-10", 15000)
    sell(store, add(store, "Loss", "100"), "2026-11-10", 9000)
    store.set_clock("2026-11-30T12:00:00+00:00")
    archive_item(store, add(store, "Lost", "80"), reason="lost")
    store.set_clock("2026-12-20T12:00:00+00:00")
    returned = sell(store, add(store, "Back", "100"), "2026-12-01", 15000)
    SaleCorrections(store).record_return(
        returned.sale_id, ReturnFacts("2026-12-05", 15000, 0, 1200)
    )
    page = browser.get("/insights")

    assert _table(page, 'id="months-title"') == [
        "December 2026 so far | 1 sale came back | USD 12.00 loss |",
        "November 2026 | USD 90.00 from 1 sale | USD 90.00 loss after USD 80.00 written off |",
        "October 2026 | Nothing sold",
        "September 2026 | USD 150.00 from 1 sale | USD 50.00 |",
    ]
    assert _totals(page) == [
        "In total | USD 240.00 from 2 sales, 1 came back | "
        "USD 52.00 loss after USD 80.00 written off |"
    ]
    # The drawing says the same. October is a gap, and no month is a bar of zero height.
    drawing = page.text.partition('class="month-plot"')[2].partition("</figure>")[0]
    assert drawing.count("month-bar is-result") == 3
    assert "October 2026: Nothing sold" in drawing
    assert "November 2026: Lost USD 90.00, after USD 80.00 written off" in drawing
    figures = _figures(browser.get("/"))
    assert figures["Realized in December"] == (
        "USD 12.00 loss",
        "From 1 sale with every cost known",
    )
    assert figures["Realized in total"][0] == "USD 52.00 loss"


def test_december_and_january_belong_to_different_years(browser, store, opened_on):
    sell(store, add(store, "A", "100"), "2026-12-31", 15000)
    sell(store, add(store, "B", "100"), "2027-01-01", 13000)
    opened_on("2027-01-15")

    page = browser.get("/insights")
    assert _table(page, 'id="months-title"') == [
        "January 2027 so far | USD 130.00 from 1 sale | USD 30.00 |",
        "December 2026 | USD 150.00 from 1 sale | USD 50.00 |",
    ]
    assert re.findall(r'text-anchor="middle">(20\d\d)<', page.text) == ["2026", "2027"]
    assert _figures(browser.get("/"))["Realized in January"][0] == "USD 30.00"


def test_this_month_is_the_month_on_the_owners_calendar(browser, store, opened_on):
    sell(store, add(store, "A", "100"), "2026-12-30", 15000)
    # In New York it is still the last evening of December when the UTC day already changed.
    opened_on("2027-01-01", local="2026-12-31")

    assert _figures(browser.get("/"))["Realized in December"][0] == "USD 50.00"


def test_older_months_stay_in_the_table_but_not_in_the_drawing(browser, store):
    sell(store, add(store, "Old", "100", acquired="2025-01-02"), "2025-02-10", 14000)
    sell(store, add(store, "Older", "100", acquired="2025-01-02"), "2025-05-10", 12000)
    sell(store, add(store, "New", "100"), "2026-12-01", 15000)
    page = browser.get("/insights")

    recent = _table(page, 'id="months-title"')
    assert [row.split(" | ")[0] for row in recent] == [
        "December 2026 so far",
        *(f"{name} 2026" for name in "November October September August July June".split()),
        *(f"{name} 2026" for name in "May April March February January".split()),
    ]
    # Earlier months are listed only when something happened in them.
    assert _table(page, "<summary>Earlier months</summary>") == [
        "May 2025 | USD 120.00 from 1 sale | USD 20.00 |",
        "February 2025 | USD 140.00 from 1 sale | USD 40.00 |",
    ]
    assert page.text.count('<g class="month') == 12
    assert "2025" not in page.text.partition('class="month-plot"')[2].partition("</figure>")[0]
    # Below them, each year has a line of its own, which is what a tax return asks for.
    assert _totals(page) == [
        "2026 so far | USD 150.00 from 1 sale | USD 50.00 |",
        "2025 | USD 260.00 from 2 sales | USD 60.00 |",
        "In total | USD 410.00 from 3 sales | USD 110.00 |",
    ]


def test_a_sale_in_another_currency_is_listed_but_never_converted(browser, store):
    item = add(store, "A", "80")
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
    sell(store, add(store, "B", "100"), "2026-12-02", 15000)
    page = browser.get("/insights")

    assert _table(page, 'id="months-title"')[0] == (
        "December 2026 so far | USD 150.00 and EUR 90.00 from 2 sales | "
        "USD 50.00 1 sale without a result |"
    )
    assert _table(page, 'id="money-title"') == [
        "Realized | 1 | USD 150.00 | USD 100.00 | USD 0.00 | USD 50.00 | 33.3%",
        "No result | 1 | EUR 90.00 | USD 80.00 | Unknown | Unknown other currency than the cost |",
    ]
    # Both were bought at the same place. US dollars come first wherever two currencies meet.
    assert _table(page, 'id="source-title"')[0].split(" | ")[2] == "USD 150.00 EUR 90.00"
    assert _figures(browser.get("/"))["Realized in total"] == (
        "USD 50.00",
        "From 1 sale with every cost known. 1 sale has no result",
    )


def test_only_losing_something_is_a_result_too(browser, store):
    store.set_clock("2026-12-10T12:00:00+00:00")
    archive_item(store, add(store, "A", "80"), reason="lost")
    unknown = add(store, "B", "80")
    CostLedger(store).set_purchase_costs(unknown, PurchaseCosts(None))
    archive_item(store, unknown, reason="disposed")
    dashboard, insights = browser.get("/"), browser.get("/insights")

    assert _figures(dashboard)["Realized in total"] == (
        "USD 80.00 loss",
        "USD 80.00 written off, and no final sale. 1 item was written off at an unknown cost",
    )
    assert "Nothing sold" in _text(dashboard)
    assert _table(insights, 'id="months-title"') == [
        "December 2026 so far |  | USD 80.00 loss after USD 80.00 written off "
        "1 written off at an unknown cost |"
    ]
    # Nothing was ever sold, so there is no sale to look at and no time to choose.
    assert "Completed sales" not in insights.text and 'name="range"' not in insights.text


def test_a_refund_above_the_cost_is_a_gain_and_not_a_negative_loss(browser, store):
    sell(store, add(store, "A", "100"), "2026-12-01", 13000)
    returned = add(store, "B", "40", acquired="2026-12-02")
    archive_item(store, returned, reason="sent_back", refund="45", left_on="2026-12-09")
    dashboard, insights = browser.get("/"), browser.get("/insights")

    gained = "USD 5.00 gained on refunds"
    assert _figures(dashboard)["Realized in total"] == (
        "USD 35.00",
        f"From 1 sale with every cost known, plus {gained}",
    )
    assert _table(insights, 'id="months-title"') == [
        f"December 2026 so far | USD 130.00 from 1 sale | USD 35.00 with {gained} |"
    ]
    assert f"December 2026: Earned USD 35.00, with {gained}" in insights.text
    assert "USD -5" not in dashboard.text + insights.text
    assert "less what was written off" not in insights.text


def test_a_gain_on_refunds_can_be_the_only_result(browser, store):
    returned = add(store, "B", "40", acquired="2026-12-02")
    archive_item(store, returned, reason="sent_back", refund="45", left_on="2026-12-09")
    assert _figures(browser.get("/"))["Realized in total"] == (
        "USD 5.00",
        "USD 5.00 gained on refunds, and no final sale",
    )


def test_what_was_archived_without_a_loss_says_what_it_does_not_know(browser, store):
    said = "What you archived without a loss is in none of the figures here:"
    untaxed = add(store, "SSD", "50")
    CostLedger(store).set_purchase_costs(untaxed, PurchaseCosts(5000, True, None, 0))
    archive_item(store, untaxed, reason="kept")
    assert f"{said} at least USD 50.00 for 1 item you kept." in _text(browser.get("/insights"))

    archive_item(store, add(store, "Lot", "300"), reason="split")
    both = "at least USD 50.00 for 1 item you kept and USD 300.00 for 1 item you split."
    assert f"{said} {both}" in _text(browser.get("/insights"))


def test_what_was_archived_without_a_loss_is_named(browser, store):
    assert "archived without a loss" not in browser.get("/insights").text
    for reason, cost in (("kept", "25"), ("kept", "10.50"), ("split", "300"), ("other", "7")):
        archive_item(store, add(store, "Part", cost), reason=reason)
    unknown = add(store, "Mystery box", "0")
    CostLedger(store).set_purchase_costs(unknown, PurchaseCosts(None))
    archive_item(store, unknown, reason="other")
    assert (
        "What you archived without a loss is in none of the figures here: USD 35.50 for 2 items "
        "you kept, USD 300.00 for 1 item you split, and at least USD 7.00 for 2 other items."
    ) in _text(browser.get("/insights"))


def test_only_an_unknown_cost_was_archived_without_a_loss(browser, store):
    _add(store, "Mystery box")
    archive_item(store, "Q0001", reason="kept")
    assert (
        "What you archived without a loss is in none of the figures here: an unknown amount for 1 "
        "item you kept."
    ) in _text(browser.get("/insights"))


# A typical sale


def test_half_a_cent_is_rounded_and_never_shown(browser, store):
    for number, cents in enumerate((13220, 13221)):
        sell(store, add(store, f"Gain {number}", "100"), f"2026-12-0{number + 1}", cents)
    for number, cents in enumerate((9405, 9404)):
        item = store.add(
            title="Loss", source="Outlet", acquired_at="2026-10-01", acquisition_cost="100"
        )
        sell(store, item.inventory_id, f"2026-11-0{number + 1}", cents)
    page = browser.get("/insights")

    # In the middle of 32.20 and 32.21, and of a loss of 5.95 and one of 5.96.
    rows = dict(row.split(" | ", 1) for row in _table(page, 'id="source-title"'))
    assert rows["Example seller Small sample"].split(" | ")[3] == "USD 32.21"
    assert rows["Outlet Small sample"].split(" | ")[3] == "USD 5.96 loss"
    assert re.search(r"\d\.\d{3}", _text(page)) is None


def test_the_typical_sale_says_how_many_sales_it_rests_on(browser, store):
    for day, cents in (("2026-10-11", 12000), ("2026-10-31", 13000), ("2026-12-10", 19000)):
        sell(store, add(store, "A", "100", acquired="2026-10-01"), day, cents)
    sell(store, add(store, "B", "100"), "2026-12-11", 19000, UNFINISHED)
    figures = _figures(browser.get("/insights"))

    assert figures["Median profit"] == ("USD 30.00", "From 3 of 4 sales with a final result")
    assert figures["Median return"][0] == "30.0%"
    # 10, 30, 70, and 71 days
    assert figures["Median time to sell"] == ("50 days", "From the day you bought it, 4 sales")
    assert figures["Average time to sell"] == ("45 days", "One slow sale can pull it up")


def test_the_time_a_sale_took_says_what_it_rests_on(browser, store):
    unknown = ("Unknown", "No purchase date is known")
    _add(store, "Found in a box", paid="100")
    sell(store, "Q0001", "2026-12-01", 15000)
    figures = _figures(browser.get("/insights"))
    assert figures["Median time to sell"] == figures["Average time to sell"] == unknown

    sell(store, add(store, "A", "100", acquired="2026-11-21"), "2026-12-01", 15000)
    figures = _figures(browser.get("/insights"))
    assert figures["Median time to sell"] == ("10 days", "From the day you bought it, 1 sale")
    assert figures["Average time to sell"] == ("10 days", "The same sale")

    sell(store, add(store, "B", "100", acquired="2026-11-11"), "2026-12-01", 15000)
    figures = _figures(browser.get("/insights"))
    assert figures["Median time to sell"] == ("15 days", "From the day you bought it, 2 sales")
    assert figures["Average time to sell"] == ("15 days", "One slow sale can pull it up")


def test_something_that_cost_nothing_has_a_profit_but_no_return(browser, store):
    sell(store, add(store, "Gift", "0"), "2026-12-01", 5000)
    figures = _figures(browser.get("/insights"))
    assert figures["Median profit"][0] == "USD 50.00"
    assert figures["Median return"] == ("None", "An item that cost nothing has no return")


def test_a_month_without_a_sale_says_so(browser, store):
    sell(store, add(store, "A", "100"), "2026-11-10", 15000)
    page = browser.get("/")
    assert _figures(page)["Realized in December"] == ("Nothing yet", "No sale so far")
    assert _figures(page)["Realized in total"][0] == "USD 50.00"


@pytest.mark.parametrize(
    ("price", "amount", "tone"),
    [
        (10050, "USD 0.50", "profit"),
        (10000, "USD 0.00", ""),
        (9950, "USD 0.50 loss", "loss"),
    ],
)
def test_only_a_profit_looks_like_one(browser, store, price, amount, tone):
    sell(store, add(store, "A", "100"), "2026-12-01", price)
    page = browser.get("/")
    for question in ("Realized in December", "Realized in total"):
        assert (_figures(page)[question][0], _tone(page, question)) == (amount, tone)


def test_selling_at_cost_is_a_known_zero(browser, store):
    sell(store, add(store, "A", "100"), "2026-12-01", 10000)
    dashboard, insights = browser.get("/"), browser.get("/insights")
    assert _figures(dashboard)["Realized in December"][0] == "USD 0.00"
    assert "| Broke even |" in _table(insights, 'id="months-title"')[0]


# The time range


def test_the_time_range_changes_the_completed_sales_and_nothing_else(browser, store):
    sell(store, add(store, "Old", "100", acquired="2026-05-01"), "2026-06-01", 14000)
    sell(store, add(store, "New", "100"), "2026-12-10", 15000)
    everything, recent = browser.get("/insights"), browser.get("/insights?range=30")

    above, _, below = recent.text.partition('id="sales"')
    assert above == everything.text.partition('id="sales"')[0]
    # The filter stands directly above what it changes.
    assert 'name="range"' in below.partition('id="typical-title"')[0]
    assert "2026-11-23 through 2026-12-22" in below
    assert '<option value="30" selected>Last 30 days</option>' in below
    assert _figures(recent)["Median profit"] == ("USD 50.00", "From 1 sale with a final result")
    assert _figures(everything)["Median profit"][0] == "USD 45.00"

    for made_up in ("7", "", "2026", "<script>"):
        page = browser.get("/insights", params={"range": made_up})
        assert '<option value="all" selected>' in page.text and "<script" not in page.text


def test_a_range_without_a_sale_offers_all_of_them(browser, store):
    sell(store, add(store, "Old", "100", acquired="2026-05-01"), "2026-06-01", 14000)
    page = browser.get("/insights?range=30")
    assert "No sale in this period" in page.text
    assert '<a href="/insights?range=all#sales">Show all time</a>' in page.text
    assert "By source" not in page.text


# What the page at /analytics used to show


def test_the_old_address_leads_to_insights(browser):
    answer = browser.get("/analytics")
    assert (answer.status_code, answer.headers["location"]) == (303, "/insights")


def test_counts_lead_to_the_items_and_sales_they_count(browser, store):
    listed = add(store, "Listed", "10")
    store.transition_status(listed, "listed")
    archive_item(store, add(store, "Kept", "10"), reason="kept")
    sell(store, add(store, "A", "100"), "2026-12-01", 15000)
    sell(store, add(store, "B", "100"), "2026-12-02", 15000, UNFINISHED)
    sell(store, add(store, "C", "100"), "2026-12-03", 15000, SellingCosts())
    page = browser.get("/insights")

    assert re.findall(r'<a href="/inventory\?status=(\w+)">(\d+)</a>', page.text) == [
        ("listed", "1"),
        ("sold", "3"),
        ("archived", "1"),
    ]
    assert (
        "2 sales have unknown costs, so their profit is not final. You confirmed every selling "
        "cost of 1 sale, some selling costs of 1 sale and no selling cost of 1 sale."
        in _plain(page.text)
    )
    links = dict(re.findall(r'<a href="(/sales\?state=\w+)">(\d+) sales?</a>', page.text))
    assert links == {
        "/sales?state=unknown_costs": "2",
        "/sales?state=fully_reconciled": "1",
        "/sales?state=partially_reconciled": "1",
        "/sales?state=incomplete": "1",
    }
    for path, count in links.items():
        listed = re.findall(r'<th scope="row"><a href="/sales/S\d+">', browser.get(path).text)
        assert len(listed) == int(count)


def _estimated(store, estimate, cents):
    item = add(store, "A", "100")
    _valuation(store, item, expected_resale_value=Decimal(estimate))
    sell(store, item, "2026-12-01", cents)


def test_estimates_are_compared_with_what_buyers_paid(browser, store):
    sell(store, add(store, "Never estimated", "100"), "2026-12-01", 15000)
    assert "No sold item had an estimate from before its sale yet" in browser.get("/insights").text

    _estimated(store, "200", 19000)
    assert (
        "You expected Q0002 to sell for USD 200.00, and the buyer paid USD 190.00. "
        "That is USD 10.00 less, or 5.0%." in _plain(browser.get("/insights").text)
    )

    _estimated(store, "100", 10501)
    several = _text(browser.get("/insights"))
    # Off by 10.00 and 5.01. In the middle of 10.00 too much and 5.01 too little is 2.495.
    assert "Compared 2 sales" in several
    assert "Off by, on average USD 7.51" in several
    assert "In the middle USD 2.50 too high" in several
    # 5% too high and 5.01% too low nearly cancel out, which does not make either of them right.
    assert "On average Neither too high nor too low" in several

    _estimated(store, "100", 13000)
    several = _text(browser.get("/insights"))
    assert "In the middle USD 5.01 too low On average 10.0% too low" in several


def test_estimates_in_two_currencies_have_no_amount_in_common(browser, store):
    _estimated(store, "200", 19000)
    item = add(store, "B", "100")
    _valuation(store, item, expected_resale_value=Decimal("100"), currency="EUR")
    store.import_sale(
        inventory_id=item,
        marketplace="eBay",
        external_order_id="1",
        external_line_item_id="1",
        marketplace_sku=item,
        quantity=1,
        gross_amount=Decimal("110"),
        currency="EUR",
        sold_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
    )

    facts = _text(browser.get("/insights")).partition("How good your estimates were")[2]
    assert "Off by, on average More than one currency In the middle More than one" in facts
    assert "On average 2.5% too low" in facts


# The latest items and sales


def test_the_newest_five_are_listed_with_what_became_of_them(browser, store):
    items = [add(store, f"Part {number}", "100") for number in range(1, 8)]
    sell(store, items[0], "2026-12-01", 15000)
    sell(store, items[1], "2026-12-02", 15000, UNFINISHED)
    back = sell(store, items[2], "2026-12-03", 15000)
    SaleCorrections(store).record_return(back.sale_id, ReturnFacts("2026-12-05", 15000, 0, 0))
    page = browser.get("/").text

    recent_items, recent_sales = page.partition('id="items-title"')[2].split('id="sales-title"')
    assert re.findall(r'href="/inventory/(Q\d+)"', recent_items) == items[:1:-1]
    assert re.findall(r'href="/sales/(S\d+)".*?<em class="badge \w+">([\w ]+)<', recent_sales) == [
        ("S000003", "returned"),
        ("S000002", "provisional"),
        ("S000001", "realized"),
    ]
    assert "USD 150.00 for Part 3" in recent_sales


def test_a_sale_that_was_entered_late_stands_where_its_day_belongs(browser, store):
    items = [add(store, f"Part {number}", "100") for number in range(1, 5)]
    for item, day in zip(items, ("2026-12-03", "2026-11-20", "2026-12-05", "2026-12-03")):
        sell(store, item, day, 15000)

    # Of two sales on one day, the one that was entered later is the newer one.
    newest_first = ["S000003", "S000004", "S000001", "S000002"]
    recent = browser.get("/").text.partition('id="sales-title"')[2]
    assert re.findall(r'href="/sales/(S\d+)"', recent) == newest_first
    table = browser.get("/sales").text.partition("<tbody>")[2]
    assert re.findall(r'href="/sales/(S\d+)"', table) == newest_first


def test_the_pages_say_what_they_count_without_filler(browser, store):
    sell(store, add(store, "A", "100"), "2026-12-01", 15000)
    dashboard, insights = _text(browser.get("/")), _text(browser.get("/insights"))

    for sentence in (
        "A result is realized once every cost is known, and provisional until then.",
        "The three are never added up.",
        "Other currencies are never converted",
        "what is unknown is left out instead of counted as zero",
        "Nothing here is a forecast.",
        "The category is the one you chose for an item, or else the one of the research linked to",
    ):
        assert insights.count(sentence) == 1, sentence
    for filler in ("Interpretation boundary", "Deterministic", "Workflow", "Daily workspace"):
        assert filler not in dashboard and filler not in insights
