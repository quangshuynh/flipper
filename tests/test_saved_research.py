"""The page that keeps the research on a purchase, and sets what really happened beside it."""

import html
import re
from datetime import date
from decimal import Decimal

import pytest

from inventory.archive import ARCHIVE_REASONS, archive_item
from inventory.costs import PurchaseCosts
from inventory.intake import NewItem, add_item
from inventory.never_known import stop_asking
from inventory.store import InventoryStore
from research.buying_plan import BuyingPlans, parse_buying
from research.evidence import Comparables, parse_comparable
from research.prospects import Prospects
from research.snapshots import save_prospect_snapshot
from sales.corrections import SaleCorrections, parse_return_facts
from sales.recording import ManualSales, parse_sale_facts, parse_selling_costs
from tests.test_decision_outcomes import _payload
from tests.test_item_pages import _press, _text
from tests.web_client import local_client
from web.app import app

DAY = date(2026, 10, 1)
SSD = {
    "source": "facebook-marketplace",
    "title": "Samsung 9100 PRO 4TB",
    "category": "electronics",
    "base_price": "620",
    "currency": "USD",
    "condition": "used_tested",
    "inbound_shipping": "0",
    "source_url": "https://example.com/ssd",
    "location_text": "Example town",
    "notes": "Ask how many hours it ran.",
}
# A trip of 20 miles at 25 miles per gallon costs 2.7672, and 4.2672 with the toll. So it costs
# 624.2672, brings in 790.00 - 116.44 - 18.00 = 655.56, and earns 31.2928, which is 5.0127 %.
PLAN = {
    "expected_resale": "790",
    "selling_fees": "116.44",
    "outbound_shipping": "18",
    "other_selling_cost": "0",
    "tax": "0",
    "other_acquisition_cost": "0",
    "one_way_miles": "10",
    "vehicle_mpg": "25",
    "gas_price": "3.459",
    "additional_travel_cost": "1.50",
    "round_trip_minutes": "40",
    "minimum_sale_days": "7",
    "maximum_sale_days": "21",
}


@pytest.fixture
def browser(monkeypatch, tmp_path):
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "research.db"))
    return local_client(app, follow_redirects=False)


@pytest.fixture
def store(browser, tmp_path):
    return InventoryStore(tmp_path / "research.db")


def _keep(store, *, plan=PLAN, prices=(), **fields) -> str:
    """Research one possible purchase, keep a copy, and return the address of that copy."""
    prospect = Prospects(store).create(SSD | fields).prospect_id
    for price in prices:
        found = {"observed_date": DAY.isoformat(), "currency": "USD", **price}
        Comparables(store).add(prospect, parse_comparable(found, today=DAY))
    currency = fields.get("currency", "USD")
    BuyingPlans(store).save(prospect, parse_buying(plan, currency=currency))
    copy = save_prospect_snapshot(store, prospect, as_of=DAY, save_token="a" * 32)
    return f"/deals/history/{copy.snapshot_id}"


def _buy(store, *, price=600_00, **costs) -> str:
    item = NewItem(
        title="Samsung 9100 PRO 4TB",
        acquired_on="2026-10-02",
        costs=PurchaseCosts(price_cents=price, **costs),
    )
    return add_item(store, item, prospect_id="P0001").inventory_id


def _sell(store, item, *, price="800", day="2026-10-12", **costs):
    facts = {"marketplace": "ebay", "sold_on": day, "price": price, "buyer_shipping": "0"}
    known = {"fees": "118", "shipping_cost": "17", "nothing_else": "yes"} | costs
    return ManualSales(store).record(item, parse_sale_facts(facts), parse_selling_costs(known))


def _take_back(store, **amounts):
    """The buyer sends it back. Without amounts, nothing is known about the refund yet."""
    facts = parse_return_facts({"returned_on": "2026-10-20", "reason": "Did not fit"} | amounts)
    return SaleCorrections(store).record_return("S000001", facts)


# 800.00 - 118.00 - 17.00 is given back but for 8.00 of the fees, and the label back is 12.00. So
# the return costs 17.00 + 8.00 + 12.00 = 37.00.
SETTLED = {"refund": "800", "fee_credit": "110", "return_shipping": "12"}
AGAIN = {"price": "750", "day": "2026-11-01", "fees": "100", "shipping_cost": "15"}


def _table(page) -> dict[str, tuple[str, ...]]:
    """What was expected, what happened, and the difference, for each measure."""
    body = page.text.partition("<tbody>")[2].partition("</tbody>")[0]
    rows = {}
    for row in body.split("</tr>")[:-1]:
        cells = re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row, flags=re.DOTALL)
        name, *values = [
            " ".join(html.unescape(re.sub(r"<[^>]+>", " ", cell)).split()) for cell in cells
        ]
        rows[name] = tuple(values)
    return rows


# What became of it


def test_what_happened_is_set_beside_what_was_expected(browser, store):
    copy = _keep(store)
    item = _buy(store)
    store.set_sourcing_travel(
        item, round_trip_miles="22", fuel_cost="3.50", additional_expense="1.50", travel_minutes=55
    )
    sale = _sell(store, item)
    page = browser.get(copy)

    # 800.00 - 118.00 - 17.00 - 605.00 = 60.00, and 60.00 of 605.00 is 9.9174 %.
    assert _table(page) == {
        "What it costs you": ("USD 624.27", "USD 605.00", "USD 19.27 less"),
        "Selling price": ("USD 790.00", "USD 800.00", "USD 10.00 more"),
        "Profit": ("USD 31.29", "USD 60.00", "USD 28.71 more"),
        "Return on its cost": ("5.0%", "9.9%", "4.9 points more"),
        "Time until it sold": ("7 to 21 days", "10 days", "As expected"),
        "Miles there and back": ("20", "22", "2 more"),
        "Fuel": ("USD 2.77", "USD 3.50", "USD 0.73 more"),
        "Tolls and parking": ("USD 1.50", "USD 1.50", "The same"),
        "Cost of the trip": ("USD 4.27", "USD 5.00", "USD 0.73 more"),
        "Minutes on the road": ("40", "55", "15 more"),
    }
    assert f'href="/inventory/{item}"' in page.text
    assert f'href="/sales/{sale.sale_id}"' in page.text
    assert "This result is final." in _text(page)


@pytest.mark.parametrize(
    ("costs", "selling", "missing", "cost"),
    [
        ({}, {"fees": ""}, "marketplace fees", "USD 600.00"),
        ({}, {"nothing_else": ""}, "refunds, other costs and credits", "USD 600.00"),
        # Everything about the sale is confirmed, but what the item cost is not complete.
        ({"itemized": True, "shipping_cents": 0}, {}, "purchase tax", "at least USD 600.00"),
    ],
)
def test_a_result_is_not_final_while_a_cost_is_unknown(
    browser, store, costs, selling, missing, cost
):
    copy = _keep(store)
    _sell(store, _buy(store, **costs), **selling)
    page = browser.get(copy)
    assert "This result is final." not in _text(page)
    assert f"This result is not final. Still unknown: {missing}." in _text(page)
    table = _table(page)
    assert table["What it costs you"][1] == cost
    # The same limits as on the page of the sale.
    assert re.fullmatch(r"at most USD \d+\.00", table["Profit"][1])
    assert re.fullmatch(r"at most \d+\.\d%", table["Return on its cost"][1])
    assert table["Profit"][2] == table["Return on its cost"][2] == "Not final yet"


def test_an_unknown_purchase_price_leaves_the_result_unknown(browser, store):
    copy = _keep(store)
    _sell(store, _buy(store, price=None))
    table = _table(browser.get(copy))
    assert table["What it costs you"] == ("USD 624.27", "Unknown", "")
    assert table["Profit"] == ("USD 31.29", "Unknown", "")
    assert table["Selling price"][1:] == ("USD 800.00", "USD 10.00 more")

    unknown = "There is no result yet, because the purchase price is unknown."
    assert unknown in _text(browser.get(copy))
    stop_asking(store, "Q0001")
    never = "There is no result, because you will never know what you paid for the item."
    assert never in _text(browser.get(copy))


def test_something_in_stock_has_no_result_yet(browser, store):
    copy = _keep(store)
    item = _buy(store)
    page = browser.get(copy)
    assert f"You bought it as {item} and have not sold it yet." in _text(page)
    table = _table(page)
    assert table["What it costs you"] == ("USD 624.27", "USD 600.00", "USD 24.27 less")
    for name in ("Selling price", "Profit", "Return on its cost", "Time until it sold"):
        assert table[name][1:] == ("Not sold yet", "")
    assert table["Miles there and back"] == ("20", "Unknown", "")


def test_a_returned_sale_is_no_result(browser, store):
    copy = _keep(store)
    _sell(store, _buy(store))
    _take_back(store)
    page = browser.get(copy)
    assert _table(page)["Selling price"][1] == _table(page)["Profit"][1] == "Not sold yet"
    said = "You bought it as Q0001 and have not sold it yet. S000001 came back"
    assert f"{said}, and what that cost you is not known yet." in _text(page)
    SaleCorrections(store).cancel_return("R000001")
    _take_back(store, **SETTLED)
    page = browser.get(copy)
    assert _table(page)["Profit"][1] == "Not sold yet"
    assert f"{said} and lost you USD 37.00." in _text(page)
    assert 'href="/sales/S000001"' in page.text


def test_what_an_earlier_sale_lost_belongs_to_the_outcome(browser, store):
    copy = _keep(store)
    item = _buy(store)
    _sell(store, item)
    _take_back(store, **SETTLED)
    _sell(store, item, **AGAIN)
    page = browser.get(copy)
    # 750.00 - 100.00 - 15.00 - 600.00 = 35.00, less the 37.00 of the return.
    table = _table(page)
    assert table["Profit"] == ("USD 31.29", "USD 2.00 loss", "USD 33.29 less")
    assert table["Return on its cost"] == ("5.0%", "-0.3%", "5.3 points less")
    assert table["Selling price"][1] == "USD 750.00"
    assert table["Time until it sold"][1] == "30 days"
    assert (
        "You bought it as Q0001 and sold it as S000002 . S000001 came back before and lost you "
        "USD 37.00. The profit below is that of both sales together." in _text(page)
    )
    assert "This result is final." in _text(page)


@pytest.mark.parametrize(
    ("back", "profit", "verdict"),
    [
        (
            {"refund": "800", "return_shipping": "12"},
            ("USD 112.00 loss so far", "Not final yet"),
            "This result is not final. Still unknown: marketplace fees of S000001.",
        ),
        (
            {},
            ("Unknown", ""),
            "There is no result yet, because the refund of S000001 is unknown.",
        ),
    ],
)
def test_an_unsettled_return_keeps_the_outcome_open(browser, store, back, profit, verdict):
    copy = _keep(store)
    item = _buy(store)
    _sell(store, item)
    _take_back(store, **back)
    _sell(store, item, **AGAIN)
    page = browser.get(copy)
    assert _table(page)["Profit"][1:] == profit
    assert verdict in _text(page)
    assert "This result is final." not in _text(page)


@pytest.mark.parametrize(
    ("reason", "profit", "share"),
    [
        ("lost", ("USD 600.00 loss", "USD 631.29 less"), ("-100.0%", "105.0 points less")),
        ("kept", ("Not sold", ""), ("Not sold", "")),
    ],
)
def test_what_left_without_a_sale_is_not_waited_for(browser, store, reason, profit, share):
    copy = _keep(store)
    archive_item(store, _buy(store), reason=reason)
    page = browser.get(copy)
    table = _table(page)
    assert table["Selling price"][1] == table["Time until it sold"][1] == "Not sold"
    assert (table["Profit"][1:], table["Return on its cost"][1:]) == (profit, share)
    said = "You bought it as Q0001 and took it out of stock without a sale. Reason: "
    assert f"{said}{ARCHIVE_REASONS[reason]}." in _text(page)
    assert ("This result is final." in _text(page)) == (reason == "lost")


def test_a_loss_is_called_a_loss(browser, store):
    copy = _keep(store, plan=PLAN | {"expected_resale": "700"})
    _sell(store, _buy(store), price="700")
    page = browser.get(copy)
    # Expected 700.00 - 134.44 - 624.2672 = -58.7072, and got 700.00 - 135.00 - 600.00 = -35.00.
    assert _table(page)["Profit"] == ("USD 58.71 loss", "USD 35.00 loss", "USD 23.71 more")
    assert "Loss USD 58.71" in _text(page)


@pytest.mark.parametrize(
    ("days", "difference"), [("12", "2 days sooner"), ("9", "1 day later"), ("10", "As expected")]
)
def test_the_time_is_compared_with_the_expected_range(browser, store, days, difference):
    copy = _keep(store, plan=PLAN | {"minimum_sale_days": days, "maximum_sale_days": days})
    _sell(store, _buy(store))
    row = _table(browser.get(copy))["Time until it sold"]
    assert row == (f"{days} days", "10 days", difference)


def test_different_currencies_are_shown_and_never_compared(browser, store):
    copy = _keep(store, currency="CAD")
    _sell(store, _buy(store))
    table = _table(browser.get(copy))
    assert table["What it costs you"] == ("CAD 624.27", "USD 600.00", "Different currencies")
    assert table["Selling price"] == ("CAD 790.00", "USD 800.00", "Different currencies")
    assert table["Profit"] == ("CAD 31.29", "USD 65.00", "Different currencies")


def test_a_copy_without_an_item_asks_for_it(browser, store):
    copy = _keep(store)
    page = browser.get(copy)
    assert "<tbody>" not in page.text
    assert "No actual outcome is available" in _text(page)
    store.add(title="SSD", source="Example", acquired_at="2026-10-02", acquisition_cost="600")
    answer = _press(browser, f"{copy}/link", inventory_id="q0001")
    assert answer.status_code == 303
    linked = browser.get(answer.headers["location"])
    assert "Inventory link saved." in _text(linked)
    assert _table(linked)["What it costs you"][1] == "USD 600.00"


# What was known and assumed


def test_the_copy_shows_what_the_seller_said_and_what_was_assumed(browser, store):
    sold = {
        "evidence_type": "sold",
        "price": "790",
        "shipping": "0",
        "condition": "used_tested",
        "event_date": "2026-09-20",
        "source": "eBay",
        "title": "9100 PRO 4TB",
        "source_url": "https://example.com/sold",
    }
    asking = {"evidence_type": "active_asking", "price": "829.99", "condition": "unknown"}
    page = browser.get(_keep(store, prices=[sold, asking | {"source": "Swappa"}]))
    said = _text(page)

    assert "Asking price USD 620.00" in said
    assert "Condition Used, tested working" in said
    assert "Found on Facebook Marketplace" in said
    assert "Location Example town" in said
    assert "Ask how many hours it ran." in said
    assert "It would cost you USD 624.27" in said
    assert "Selling fees USD -116.44" in said
    assert "You would receive USD 655.56" in said
    assert "Profit USD 31.29" in said
    assert "A return of 5.0% on what it would cost you." in said
    # A gas price has tenths of a cent, and they stay.
    assert "20 miles there and back, with 0.8 gallons of gas at USD 3.459 a gallon" in said
    assert "USD 790.00 sold 2026-09-20 on eBay" in said
    assert "USD 829.99 asking price, seen 2026-10-01 on Swappa" in said
    assert "Condition not stated" in said
    # No limit stands beside the score here, so it keeps the label that was saved with it.
    assert "/ 10 Weak, low confidence" in said
    assert "Asking price against sold prices Neither raises nor lowers the score " in said
    assert "What you would earn Lowers the score " in said
    # Costs that were known to be zero are left out here, as on the page it was saved from.
    assert "Tax on the purchase" not in said
    for link in ("https://example.com/ssd", "https://example.com/sold"):
        assert f'href="{link}" target="_blank" rel="noopener noreferrer nofollow"' in page.text


def test_no_inner_names_or_endless_fractions_are_shown(browser, store):
    prices = [
        {"evidence_type": "sold", "price": price, "condition": "used_tested", "source": "eBay"}
        for price in ("790", "795", "801")
    ]
    copy = _keep(store, prices=prices)
    _sell(store, _buy(store))
    for path in (copy, "/deals/history"):
        said = _text(browser.get(path))
        assert not re.search(r"\d\.\d{4,}", said)
        assert not re.search(r"\b[a-z]+_[a-z_]+\b", said)
        assert "T00:" not in said and "Z " not in said
        assert "facebook-marketplace" not in said


def test_unknown_assumptions_are_named_and_never_shown_as_zero(browser, store):
    plan = {name: value for name, value in PLAN.items() if name not in {"selling_fees", "tax"}}
    said = _text(browser.get(_keep(store, plan=plan, inbound_shipping="")))
    assert "Shipping to you Unknown" in said
    assert "Selling fees Unknown" in said
    assert "Profit Unknown" in said
    assert "It could not be worked out, because" in said


def test_a_copy_with_few_facts_is_still_shown(browser, store):
    """Version 1 of the format requires little, so nothing may depend on the rest."""
    copy = store.save_research_snapshot(
        opportunity_identity="manual:camera",
        source="estate-sale",
        title="Camera",
        category="electronics",
        currency="USD",
        asking_price=Decimal("50.00"),
        expected_resale=Decimal("180.00"),
        expected_profit=Decimal("74.00"),
        payload=_payload(),
        save_token="a" * 32,
    )
    page = browser.get(f"/deals/history/{copy.snapshot_id}")
    assert page.status_code == 200
    assert "Asking price USD 50.00" in _text(page)
    assert "There was no Deal Score" in _text(page)
    assert "No prices of similar things were saved." in _text(page)


def test_the_history_leads_to_each_copy(browser, store):
    assert "No saved research yet" in _text(browser.get("/deals/history"))
    copy = _keep(store)
    _buy(store)
    page = browser.get("/deals/history")
    assert re.search(rf'<a href="{copy}">\s*Samsung 9100 PRO 4TB\s*</a>', page.text)
    said = _text(page)
    assert "USD 620.00" in said and "USD 790.00" in said and "USD 31.29" in said
    assert 'href="/inventory/Q0001"' in page.text
