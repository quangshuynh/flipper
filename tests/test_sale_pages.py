"""What a sale earned: how it adds up, and correcting it in the browser."""

import html
import re
from datetime import datetime, timezone
from decimal import Decimal
from itertools import product

import pytest

from inventory.costs import CostLedger, PurchaseCosts, parse_purchase_costs
from inventory.errors import InventoryValidationError
from inventory.events import ItemHistory
from inventory.store import InventoryStore
from marketplace.fee_profiles import FeeProfiles
from marketplace.pricing import ItemPricing, parse_pricing
from reports.sale_receipt import sale_receipt
from reports.service import load_sale_row
from sales.corrections import SaleCorrections, parse_return_facts
from sales.recording import (
    ManualSales,
    SellingCosts,
    add_selling_costs,
    parse_sale_facts,
    parse_selling_costs,
)
from tests.page_forms import folded_away, read_form, said
from tests.test_item_pages import _add, _follow, _press, _text, _token
from tests.web_client import local_client
from web.app import app

ALL_KNOWN = {"fees": "30.30", "shipping_cost": "5.47", "nothing_else": "yes"}


@pytest.fixture
def browser(monkeypatch, tmp_path):
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "sales.db"))
    return local_client(app, follow_redirects=False)


@pytest.fixture
def store(browser, tmp_path):
    return InventoryStore(tmp_path / "sales.db")


def _sell(store, title="Ryzen 7 7700X", *, paid="132", price="205", shipping="0", costs=None):
    """Buy and sell one item. ``costs`` is what the seller filled in about selling it."""
    item = _add(store, title, paid=paid, acquired_on="2026-04-25")
    facts = {
        "marketplace": "ebay",
        "sold_on": "2026-05-20",
        "price": price,
        "buyer_shipping": shipping,
    }
    return ManualSales(store).record(
        item, parse_sale_facts(facts), parse_selling_costs(costs or {})
    )


def _import(store, *, currency="USD", **fields):
    item = _add(store, "Imported SSD", paid="40", acquired_on="2026-04-25")
    return store.import_sale(
        inventory_id=item,
        marketplace="eBay",
        external_order_id="12-34567-89012",
        external_line_item_id="1001",
        marketplace_sku=item,
        quantity=1,
        gross_amount=Decimal("100"),
        currency=currency,
        sold_at=datetime(2026, 5, 20, 18, tzinfo=timezone.utc),
        **fields,
    )[0]


def _text_of(markup):
    """The words of a part of a page."""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def _receipt(store, sale_id):
    sale = store.get_sale(sale_id)
    row = load_sale_row(store, sale)
    return row, sale_receipt(row, store.list_sale_costs(sale_id))


def _amounts(lines):
    return {line.label: line.amount for line in lines}


# How it adds up


def test_every_line_from_the_payment_down_to_the_profit(store):
    sale = _sell(store, price="205", shipping="12.50", costs=ALL_KNOWN)
    CostLedger(store).add_expense(
        sale.inventory_id, category="repair", amount="8", incurred_on="2026-04-28"
    )
    row, receipt = _receipt(store, sale.sale_id)

    assert _amounts(receipt.paid) == {
        "Price": Decimal("205"),
        "Shipping the buyer paid": Decimal("12.50"),
    }
    assert _amounts(receipt.selling) == {
        "Marketplace fees": Decimal("-30.30"),
        "Shipping you paid": Decimal("-5.47"),
        "Refunds": 0,
        "Other costs and credits": 0,
    }
    assert not receipt.is_open
    assert receipt.received == Decimal("181.73")
    assert _amounts(receipt.item) == {
        "Purchase price": Decimal("-132"),
        "Repairs and other costs": Decimal("-8"),
    }
    assert row.realized_profit == Decimal("41.73")


@pytest.mark.parametrize(
    ("category", "label", "amount"),
    [("repair", "Repairs and other costs", "-0.50"), ("rebate", "Money you got back", "0.50")],
)
def test_the_receipt_says_whether_money_went_out_or_came_back(store, category, label, amount):
    sale = _sell(store, costs=ALL_KNOWN)
    CostLedger(store).add_expense(
        sale.inventory_id, category=category, amount="0.50", incurred_on="2026-04-28"
    )
    _, receipt = _receipt(store, sale.sale_id)
    assert _amounts(receipt.item)[label] == Decimal(amount)


def test_the_receipt_keeps_what_came_back_apart_from_what_was_added(store):
    sale = _sell(store, costs=ALL_KNOWN)
    ledger = CostLedger(store)
    for category, amount in (("repair", "40"), ("rebate", "25"), ("seller_refund", "10.50")):
        ledger.add_expense(
            sale.inventory_id, category=category, amount=amount, incurred_on="2026-04-28"
        )
    row, receipt = _receipt(store, sale.sale_id)
    assert _amounts(receipt.item) == {
        "Purchase price": Decimal("-132"),
        "Repairs and other costs": Decimal("-40"),
        "Money you got back": Decimal("35.50"),
    }
    assert row.realized_profit == receipt.received - Decimal("136.50")


def test_unknown_missing_and_zero_are_three_different_things(store):
    sale = _sell(store, costs={"fees": "0"})
    store.add_sale_cost(sale.sale_id, category="shipping_cost", amount=Decimal("5.47"))
    _, receipt = _receipt(store, sale.sale_id)
    fees, shipping, refunds, other = receipt.selling

    assert (fees.amount, fees.confirmed) == (0, True)
    assert (shipping.amount, shipping.confirmed) == (Decimal("-5.47"), False)
    assert (refunds.amount, refunds.confirmed) == (None, False)
    assert (other.amount, other.confirmed) == (None, False)
    assert receipt.is_open


def _credit(store, sale, amount, effect):
    store.add_sale_cost(
        sale.sale_id, category="other_adjustment", amount=Decimal(amount), effect=effect
    )


@pytest.mark.parametrize(
    ("entries", "expected"),
    [
        ([], None),
        ([("4.10", "reduce")], Decimal("-4.10")),
        ([("4.10", "increase")], Decimal("4.10")),
        ([("4.10", "reduce"), ("10", "increase")], Decimal("5.90")),
        ([("4.10", "reduce"), ("4.10", "increase")], Decimal("0")),
    ],
)
def test_adjustments_can_be_missing_or_add_money(store, entries, expected):
    sale = _sell(store)
    for amount, effect in entries:
        _credit(store, sale, amount, effect)
    row, receipt = _receipt(store, sale.sale_id)

    assert receipt.selling[-1].amount == expected
    assert receipt.received == Decimal("205") + (expected or 0)
    assert row.economics.recorded_profit == receipt.received - 132


@pytest.mark.parametrize(
    ("split", "expense", "fees", "adjustment"),
    product((True, False), (None, "8.35", "-3.20"), (None, "0", "17.05"), (None, "2.20", "-9")),
)
def test_the_lines_always_add_up_to_the_profit_in_every_report(
    store, split, expense, fees, adjustment
):
    sale = _sell(store, price="149.99", shipping="7.31" if split else "0")
    item = sale.inventory_id
    if split:
        CostLedger(store).set_purchase_costs(
            item, PurchaseCosts(13200, itemized=True, tax_cents=1056)
        )
    if expense is not None:
        CostLedger(store).add_expense(
            item,
            category="rebate" if expense.startswith("-") else "repair",
            amount=expense.lstrip("-"),
            incurred_on="2026-04-28",
        )
    if fees is not None:
        add_selling_costs(store, sale.sale_id, parse_selling_costs({"fees": fees}))
    if adjustment is not None:
        effect = "increase" if adjustment.startswith("-") else "reduce"
        _credit(store, sale, adjustment.lstrip("-"), effect)
    row, receipt = _receipt(store, sale.sale_id)
    lines = [*receipt.paid, *receipt.selling, *receipt.item]

    assert sum(line.amount or 0 for line in lines) == row.economics.recorded_profit
    assert receipt.received + sum(line.amount or 0 for line in receipt.item) == (
        row.economics.recorded_profit
    )
    if split:
        assert _amounts(receipt.item)["Shipping to you"] is None
        assert "shipping to you" in row.unknown_costs


def test_a_payment_without_a_split_is_shown_as_one_amount(store):
    sale = _import(store)
    assert _amounts(_receipt(store, sale.sale_id)[1].paid) == {"Paid by the buyer": 100}


def test_a_payment_that_is_only_partly_explained_shows_the_rest(store):
    sale = _import(store, item_revenue=Decimal("91.93"))
    assert _amounts(_receipt(store, sale.sale_id)[1].paid) == {
        "Price": Decimal("91.93"),
        "Shipping the buyer paid": None,
        "Rest of the payment": Decimal("8.07"),
    }


def test_a_returned_sale_leaves_out_what_the_item_cost(store):
    sale = _sell(store, costs=ALL_KNOWN)
    facts = {"returned_on": "2026-05-28", "refund": "205", "fee_credit": "29.90"}
    SaleCorrections(store).record_return(
        sale.sale_id, parse_return_facts({**facts, "return_shipping": "0"})
    )
    row, receipt = _receipt(store, sale.sale_id)

    assert receipt.item == ()
    assert receipt.received == row.realized_profit == Decimal("-5.87")


# Entering costs after the sale


def test_costs_are_completed_together_or_not_at_all(store):
    sale = _sell(store)
    with pytest.raises(InventoryValidationError, match="enter at least one amount"):
        add_selling_costs(store, sale.sale_id, SellingCosts())
    add_selling_costs(store, sale.sale_id, SellingCosts(fees_cents=3030, shipping_cents=0))

    assert store.reconciliation_status(sale.sale_id) == (
        "partially_reconciled",
        ("refunds", "adjustments"),
    )
    assert [cost.amount for cost in store.list_sale_costs(sale.sale_id)] == [Decimal("30.3")]
    newest = ItemHistory(store).list(sale.inventory_id)[0]
    assert newest.summary == "S000001: fees, shipping confirmed as reviewed"

    # The same payout entered again in another window is not counted twice.
    recorded = (
        "^marketplace fees: USD 30.30 is already recorded for S000001, so nothing was changed$"
    )
    with pytest.raises(InventoryValidationError, match=recorded):
        add_selling_costs(
            store, sale.sale_id, SellingCosts(fees_cents=3030, shipping_cents=1, nothing_else=True)
        )
    assert store.reconciliation_status(sale.sale_id)[1] == ("refunds", "adjustments")
    assert len(store.list_sale_costs(sale.sale_id)) == 1


def test_a_refund_and_other_costs_can_be_part_of_the_same_step(store):
    sale = _sell(store)
    costs = {"fees": "", "refund": "15", "other_costs": "0"}
    add_selling_costs(store, sale.sale_id, parse_selling_costs(costs))

    recorded = store.list_sale_costs(sale.sale_id)
    assert [(cost.category, cost.amount) for cost in recorded] == [("refund", 15)]
    assert store.reconciliation_status(sale.sale_id)[1] == ("fees", "shipping")
    for name, label, fact in (
        ("refund", "refund", "USD 15.00 is already recorded"),
        ("other_costs", "other costs", "you confirmed that there was none"),
    ):
        with pytest.raises(InventoryValidationError, match=f"^{label}: {fact} for S000001, so"):
            add_selling_costs(store, sale.sale_id, parse_selling_costs({name: "15"}))
        with pytest.raises(InventoryValidationError, match=f"^{label} must be a dollar amount"):
            parse_selling_costs({name: "some"})
    assert store.list_sale_costs(sale.sale_id) == recorded


def test_nothing_else_leaves_room_for_the_refund_that_was_named(store):
    sale = _sell(store, costs={**ALL_KNOWN, "refund": "15"})
    row, receipt = _receipt(store, sale.sale_id)
    assert _amounts(receipt.selling) == {
        "Marketplace fees": Decimal("-30.30"),
        "Shipping you paid": Decimal("-5.47"),
        "Refunds": -15,
        "Other costs and credits": 0,
    }
    assert row.unknown_costs == ()


def test_costs_need_a_sale_that_counts_and_is_in_dollars(store):
    foreign = _import(store, currency="EUR")
    with pytest.raises(InventoryValidationError, match="was paid in EUR"):
        add_selling_costs(store, foreign.sale_id, SellingCosts(fees_cents=100))
    sale = _sell(store)
    SaleCorrections(store).void(sale.sale_id)
    with pytest.raises(InventoryValidationError, match="is voided; restore it"):
        add_selling_costs(store, sale.sale_id, SellingCosts(fees_cents=100))


# The list


def test_an_empty_list_says_how_a_sale_gets_there(browser):
    page = _text(browser.get("/sales"))
    assert "No sales yet When you sell something, open it in your inventory" in page
    assert "Sales on eBay can also be imported." in page


def test_the_list_names_the_item_and_shows_what_is_unknown(browser, store):
    _sell(store, "Ryzen 7 7700X", costs=ALL_KNOWN)
    _sell(store, "RTX 4080 <Founders>", costs={"shipping_cost": "18"})
    page = browser.get("/sales")
    text = _text(page)

    assert "RTX 4080 &lt;Founders&gt;" in page.text
    assert text.index("RTX 4080") < text.index("Ryzen 7 7700X S000001, Q0001, eBay")
    assert "2026-05-20 USD 205.00 USD 35.77 USD 132.00 USD 37.23 18.2% margin realized" in text
    # A cost that is still unknown makes the costs bigger and the profit smaller.
    assert "USD 205.00 USD 18.00 at least USD 132.00 at most USD 55.00 at most 26.8% margin" in text
    assert "26.8% margin provisional 3 costs unknown" in text


def test_the_list_says_what_kind_of_result_a_sale_has(browser, store):
    _sell(store, "Untaxed", costs=ALL_KNOWN)
    CostLedger(store).set_purchase_costs(
        "Q0001", parse_purchase_costs(price="132", all_in=False, tax="", shipping="0")
    )
    _sell(store, "Lost money", costs=ALL_KNOWN)
    CostLedger(store).set_purchase_costs(
        "Q0002", parse_purchase_costs(price="300", all_in=False, tax="", shipping="0")
    )
    _sell(store, "Unpriced", costs=ALL_KNOWN)
    CostLedger(store).set_purchase_costs("Q0003", PurchaseCosts(None))
    credited = _sell(store, "Credited", costs={"fees": "0", "shipping_cost": "0"})
    store.add_sale_cost(
        credited.sale_id, category="other_adjustment", amount=Decimal("4"), effect="increase"
    )
    rows = browser.get("/sales").text.partition("<tbody>")[2].split("</tr>")[:4]
    credited, unpriced, lost, untaxed = (
        " ".join(html.unescape(re.sub(r"<[^>]+>", " ", row)).split()) for row in rows
    )

    assert "USD 132.00 at least at most USD 37.23 at most 18.2% margin" in untaxed
    assert untaxed.endswith("provisional purchase tax unknown")
    # 205.00 - 35.77 - 300.00 = -130.77, and the tax comes on top of it.
    assert "USD 300.00 at least a loss of at least USD 130.77" in lost
    assert "Unknown Unknown no result purchase price unknown" in unpriced
    assert "USD 4.00 credit some costs unknown" in credited


def test_a_sale_has_the_same_word_for_its_result_in_the_list_and_on_its_page(browser, store):
    _sell(store, "Final", costs=ALL_KNOWN)
    _sell(store, "Open")
    _sell(store, "Unpriced", costs=ALL_KNOWN)
    CostLedger(store).set_purchase_costs("Q0003", PurchaseCosts(None))
    back = _sell(store, "Back", costs=ALL_KNOWN)
    SaleCorrections(store).record_return(
        back.sale_id, parse_return_facts({"returned_on": "2026-05-28"})
    )
    rows = browser.get("/sales").text.partition("<tbody>")[2].split("</tr>")[:4]
    words = ["realized", "provisional", "no result", "returned"]
    for number, (word, row) in enumerate(zip(words, reversed(rows)), 1):
        badge = f'">{word}</span>'
        page = browser.get(f"/sales/S{number:06}").text
        assert f"S{number:06}" in row
        assert (row.count(badge), page.count(badge)) == (1, 1)


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("", {"S000001", "S000002", "S000003"}),
        ("incomplete", {"S000002"}),
        ("fully_reconciled", {"S000001"}),
        ("partially_reconciled", {"S000003"}),
        ("returned", {"S000003"}),
    ],
)
def test_the_list_can_be_narrowed_down(browser, store, state, expected):
    _sell(store, "Sold", costs=ALL_KNOWN)
    _sell(store, "Open")
    back = _sell(store, "Back", costs=ALL_KNOWN)
    SaleCorrections(store).record_return(
        back.sale_id, parse_return_facts({"returned_on": "2026-05-28"})
    )
    page = browser.get("/sales", params={"state": state})
    assert {name for name in ("S000001", "S000002", "S000003") if name in page.text} == expected


def test_a_filter_without_a_match_is_not_an_empty_list(browser, store):
    _sell(store)
    page = _text(browser.get("/sales?state=returned"))
    assert "No sale matches Returned by the buyer: none of your sales. Show all sales" in page
    assert "No sales yet" not in page
    assert browser.get("/sales?state=nonsense").status_code == 200


def test_voided_sales_are_kept_apart(browser, store):
    sale = _sell(store)
    SaleCorrections(store).void(sale.sale_id, reason="Wrong item")
    page = _text(browser.get("/sales"))
    assert "1 voided sale These count nowhere." in page
    assert "S000001, Q0001, eBay, 2026-05-20, voided: Wrong item" in page


# One sale


def test_a_final_sale_says_so_and_an_open_one_names_what_is_missing(browser, store):
    _sell(store, costs=ALL_KNOWN)
    _sell(store, costs={"fees": "30.30"})
    final = _text(browser.get("/sales/S000001"))
    unfinished = _text(browser.get("/sales/S000002"))

    assert "Left after selling costs USD 169.23 Purchase price USD -132.00" in final
    assert "Realized profit USD 37.23 Realized margin 18.2% Return on its cost 28.2%" in final
    assert "Every cost is confirmed, so this result is final." in final
    assert "This result is not final" not in final
    assert (
        "This result is not final. Still unknown: shipping you paid, refunds, other costs"
        in unfinished
    )
    assert "Shipping you paid Unknown Refunds Unknown" in unfinished
    assert "Left after known selling costs USD 174.70" in unfinished
    assert "Recorded profit (provisional) at most USD 42.70" in unfinished
    assert "Recorded margin (provisional) at most 20.8%" in unfinished
    assert "Return on its cost (provisional) at most 32.3%" in unfinished
    assert "USD 0.00" not in unfinished


def test_a_loss_and_an_unknown_purchase_price(browser, store):
    _sell(store, price="100", costs=ALL_KNOWN)
    _sell(store, paid=None, costs=ALL_KNOWN)
    assert "Realized loss USD 67.77" in _text(browser.get("/sales/S000001"))
    unknown = _text(browser.get("/sales/S000002"))
    assert "Purchase price Unknown" in unknown
    assert "Profit Unavailable The profit needs what you paid for the item." in unknown
    assert "This sale has no result yet. Still unknown: purchase price" in unknown


def test_a_cost_of_the_item_that_is_unknown_keeps_the_sale_provisional(browser, store):
    sale = _sell(store, costs=ALL_KNOWN)
    CostLedger(store).set_purchase_costs(
        sale.inventory_id, PurchaseCosts(13200, itemized=True, shipping_cents=0)
    )
    page = browser.get("/sales/S000001")
    text = _text(page)
    assert "Purchase tax Unknown Shipping to you USD 0.00" in text
    assert "This result is not final. Still unknown: purchase tax." in text
    assert '<span class="badge provisional">provisional</span>' in page.text
    assert "fully reconciled" not in text
    assert f'href="/inventory/{sale.inventory_id}/costs">Enter what you paid</a>' in page.text


def test_an_unknown_expense_of_the_trip_keeps_the_sale_provisional(browser, store):
    sale = _sell(store, costs=ALL_KNOWN)
    store.set_sourcing_travel(sale.inventory_id, round_trip_miles="18", fuel_cost="2.50")
    text = _text(browser.get("/sales/S000001"))
    assert "Trip to fetch it USD -2.50 Other expenses of the trip Unknown" in text
    assert "This result is not final. Still unknown: other expenses of the trip." in text

    store.set_sourcing_travel(sale.inventory_id, fuel_cost="2.50", additional_expense="0")
    text = _text(browser.get("/sales/S000001"))
    assert "Every cost is confirmed, so this result is final." in text
    assert "Trip to fetch it USD -2.50" in text and "Unknown" not in text


def test_a_sale_in_another_currency_shows_no_profit_and_no_dollar_form(browser, store):
    _import(store, currency="EUR", buyer_shipping=Decimal("8.07"), item_revenue=Decimal("91.93"))
    page = browser.get("/sales/S000001?edit_accounting=true")
    text = _text(page)
    assert "No currency conversion: this sale was paid in EUR" in text
    assert "Left after known selling costs EUR 100.00 Purchase price USD -40.00" in text
    assert "Profit Unavailable" in text
    assert 'action="/sales/S000001/costs' not in page.text
    assert "Amount (EUR)" in text

    _press(browser, "/sales/S000001/accounting", category="fees", action="record", amount="13.05")
    assert store.list_sale_costs("S000001")[0].currency == "EUR"


def test_the_missing_costs_are_entered_in_one_form(browser, store):
    sale = _sell(store)
    page = browser.get("/sales/S000001?edit_accounting=true")
    fields = {"form_token": _token(page), "fees": "30.30", "shipping_cost": ""}
    first = _press(browser, "/sales/S000001/costs", **fields)
    again = _press(browser, "/sales/S000001/costs", **fields)

    # It stays with the costs until they are complete, and a double click counts once.
    assert first.headers["location"] == again.headers["location"]
    assert first.headers["location"].endswith("edit_accounting=true#accounting")
    assert store.reconciliation_status(sale.sale_id)[1] == ("shipping", "refunds", "adjustments")
    assert len(store.list_sale_costs(sale.sale_id)) == 1
    after = _follow(browser, first)
    assert "Selling costs saved." in _text(after)
    assert 'name="fees"' not in after.text

    fields = {"form_token": _token(after), "shipping_cost": "0", "nothing_else": "yes"}
    done = _press(browser, "/sales/S000001/costs", **fields)
    assert done.headers["location"].endswith("#content")
    text = _text(_follow(browser, done))
    assert "Selling costs saved. Every cost is confirmed, so the result is final." in text
    assert "Realized profit USD 42.70" in text


@pytest.mark.parametrize(
    ("fields", "problem"),
    [
        ({"fees": "", "shipping_cost": ""}, "Enter at least one amount"),
        ({"fees": "1,5", "shipping_cost": "4", "nothing_else": "yes"}, "must be a dollar amount"),
        ({"fees": "-3"}, "must be a dollar amount"),
    ],
)
def test_a_mistake_in_the_costs_keeps_what_was_typed(browser, store, fields, problem):
    _sell(store)
    page = _press(browser, "/sales/S000001/costs", **fields)
    assert page.status_code == 400
    assert problem in _text(page)
    assert store.list_sale_costs("S000001") == []
    assert store.reconciliation_status("S000001")[0] == "incomplete"
    typed = [fields[name] for name in ("fees", "shipping_cost") if fields.get(name)]
    assert all(f'value="{value}"' in page.text for value in typed)
    assert ('value="yes" checked' in page.text) == ("nothing_else" in fields)


def test_more_can_be_added_while_a_cost_is_open(browser, store):
    sale = _sell(store)
    store.add_sale_cost(sale.sale_id, category="marketplace_fee", amount=Decimal("25"))
    page = _text(browser.get("/sales/S000001?edit_accounting=true"))
    assert "0 says that there was nothing more." in page
    assert "More marketplace fees (USD)" in page
    assert "There may be more." in page
    _press(browser, "/sales/S000001/costs", fees="5.30")
    receipt = _receipt(store, "S000001")[1]
    assert (receipt.selling[0].amount, receipt.selling[0].confirmed) == (Decimal("-30.30"), True)


def test_the_form_says_what_the_fees_should_come_to(browser, store):
    ebay = FeeProfiles(store).from_preset("ebay_no_store")
    sale = _sell(store, price="349.99", shipping="10")
    ItemPricing(store)  # an item without a plan uses the fees of the marketplace it sold on
    page = _text(browser.get("/sales/S000001?edit_accounting=true"))
    assert f"Your “{ebay.name}” fees would come to about USD" in page
    assert "Enter what was really charged." in page

    item = _add(store, "Planned", paid="10", acquired_on="2026-04-25")
    ItemPricing(store).save(
        item, parse_pricing({"fee_profile": "", "shipping_cost": "8.50", "buyer_shipping": "0"})
    )
    facts = {"marketplace": "Mercari", "sold_on": "2026-05-20", "price": "20"}
    ManualSales(store).record(item, parse_sale_facts({**facts, "buyer_shipping": "0"}))
    planned = _text(browser.get("/sales/S000002?edit_accounting=true"))
    assert "You planned USD 8.50 for the label, box, and packing." in planned
    assert "would come to about" not in planned
    assert store.list_sale_costs(sale.sale_id) == []


def test_the_form_for_more_costs_says_what_is_recorded_already(browser, store):
    """Somebody who reads what the fees should come to must not enter all of it once more."""
    FeeProfiles(store).from_preset("ebay_no_store")
    item = _add(store, "Ryzen 7 7800X3D", paid="240", acquired_on="2026-04-25")
    ItemPricing(store).save(item, parse_pricing({"shipping_cost": "9.50"}))
    facts = {"marketplace": "ebay", "sold_on": "2026-05-20", "price": "340", "buyer_shipping": "15"}
    ManualSales(store).record(item, parse_sale_facts(facts))
    store.add_sale_cost("S000001", category="marketplace_fee", amount=Decimal("48.68"))
    store.add_sale_cost("S000001", category="shipping_cost", amount=Decimal("11.20"))

    page = _text(browser.get("/sales/S000001?edit_accounting=true"))

    assert (
        "More marketplace fees (USD) USD 48.68 is recorded already. Your “eBay, no Store” fees "
        "would come to about USD 52.54 in all."
    ) in page
    assert (
        "More shipping you paid (USD) USD 11.20 is recorded already. You planned USD 9.50 in all "
        "for the label, box, and packing."
    ) in page
    assert "Enter what was really charged" not in page


@pytest.mark.parametrize(
    ("recorded", "confirm", "label"),
    [
        ("", False, "No refund and no other costs"),
        ("refund", False, "No more refunds and no other costs"),
        ("refund", True, "No other costs"),
        ("other_adjustment", False, "No refund and no further costs"),
        ("other_adjustment", True, "No refund"),
    ],
)
def test_what_says_that_there_is_nothing_more_fits_what_there_was(
    browser, store, recorded, confirm, label
):
    _sell(store)
    if recorded:
        amount = Decimal("20")
        store.add_sale_cost("S000001", category=recorded, amount=amount, confirm=confirm)
    page = browser.get("/sales/S000001?edit_accounting=true")
    assert f"{label} Leave this open if there was one, and add it below." in _text(page)

    _press(browser, "/sales/S000001/costs", nothing_else="yes")

    receipt = _receipt(store, "S000001")[1]
    assert [line.confirmed for line in receipt.selling] == [False, False, True, True]
    assert sum(line.amount for line in receipt.selling[2:]) == (Decimal("-20") if recorded else 0)


def test_one_cost_can_be_added_confirmed_and_opened_again(browser, store):
    _sell(store, costs=ALL_KNOWN)

    def change(**fields):
        return _press(browser, "/sales/S000001/accounting", **fields)

    credit = change(
        category="adjustments",
        action="record",
        amount="2.50",
        effect="increase",
        note="Promotion",
    )
    assert "Amount added, and this cost is confirmed." in _text(_follow(browser, credit))
    change(category="refunds", action="record", amount="12", effect="reduce")
    change(category="refunds", action="record", amount="2", effect="increase")
    row, receipt = _receipt(store, "S000001")
    assert [line.amount for line in receipt.selling[2:]] == [Decimal("-10"), Decimal("2.5")]
    assert row.realized_profit == Decimal("29.73")

    reopened = change(category="refunds", action="unknown")
    text = _text(_follow(browser, reopened))
    assert "Open again. The profit is provisional until you confirm it." in text
    assert "Refunds so far USD -10.00" in text
    change(category="refunds", action="confirm_existing")
    assert _receipt(store, "S000001")[0].realized_profit == Decimal("29.73")


@pytest.mark.parametrize(
    ("fields", "problem"),
    [
        ({"category": "fees", "action": "record", "amount": "0"}, "Enter a positive amount"),
        ({"category": "fees", "action": "record", "amount": ""}, "Amount is required"),
        ({"category": "fees", "action": "record", "amount": "3.999"}, "two decimal places"),
    ],
)
def test_a_wrong_amount_changes_nothing_and_says_why(browser, store, fields, problem):
    _sell(store)
    page = _press(browser, "/sales/S000001/accounting", note="Label", **fields)
    assert page.status_code == 400
    assert problem in _text(page)
    # What was typed stays, and only with the cost that it was typed for.
    assert page.text.count(f'name="amount" value="{fields["amount"]}"') >= 1
    assert page.text.count('name="note" value="Label"') == 1
    assert store.list_sale_costs("S000001") == []
    assert store.reconciliation_status("S000001")[0] == "incomplete"


@pytest.mark.parametrize(
    "fields",
    [
        {"category": "marketplace_tax", "action": "record", "amount": "3"},
        {"category": "fees", "action": "delete"},
    ],
)
def test_a_request_that_no_form_sends_changes_nothing(browser, store, fields):
    _sell(store)
    answer = _press(browser, "/sales/S000001/accounting", **fields)
    assert "Invalid accounting action." in _text(_follow(browser, answer))
    assert store.list_sale_costs("S000001") == []
    assert store.reconciliation_status("S000001")[0] == "incomplete"


@pytest.mark.parametrize(
    ("fields", "problem"),
    [
        (
            {"category": "refunds", "amount": "205.01"},
            "Refunds of USD 205.01 are more than the USD 205.00 that the buyer paid for S000001.",
        ),
        (
            {"category": "fees", "amount": "30.31", "effect": "increase"},
            "USD 30.31 back is more than the USD 30.30 of marketplace fees recorded for S000001; "
            "enter what you paid first.",
        ),
        (
            {"category": "shipping", "amount": "6", "effect": "increase"},
            "USD 6.00 back is more than the USD 5.47 of shipping you paid recorded for S000001; "
            "enter what you paid first.",
        ),
        (
            {"category": "refunds", "amount": "1", "effect": "increase"},
            "USD 1.00 back is more than the USD 0.00 of refunds recorded for S000001; "
            "enter what you paid first.",
        ),
        ({"category": "fees", "amount": "1", "effect": "double"}, "Effect must be reduce or"),
    ],
)
def test_no_more_can_go_back_than_was_paid(browser, store, fields, problem):
    _sell(store, costs=ALL_KNOWN)
    before = _receipt(store, "S000001")
    page = _press(browser, "/sales/S000001/accounting", action="record", **fields)
    assert page.status_code == 400
    assert problem in _text(page)
    assert _receipt(store, "S000001") == before


FEE = "/sales/S000001/costs/C000001/change"


def _history(store, item="Q0001"):
    return [event.summary for event in ItemHistory(store).list(item)]


def test_an_amount_is_corrected_in_its_place(browser, store):
    """Entering the right amount as well would count both, and call the result final."""
    _sell(store, costs=ALL_KNOWN)
    page = browser.get("/sales/S000001?edit_accounting=true")
    form = read_form(page, FEE)
    assert (form["amount"], form["effect"], form["note"]) == ("30.30", "reduce", "")
    assert f'action="{FEE}#cost-C000001"' in page.text
    assert page.text.count("<summary>Add another amount</summary>") == 2
    assert page.text.count("<summary>Enter this cost</summary>") == 2

    done = _press(browser, FEE, **{**form, "amount": "31.30", "note": "13.6% and 0.40"})
    text = _text(_follow(browser, done))
    assert "C000001 changed. Every cost is confirmed, so the result is final." in text
    fee, _shipping = store.list_sale_costs("S000001")
    assert (fee.cost_id, fee.amount, fee.note) == ("C000001", Decimal("31.30"), "13.6% and 0.40")
    assert _receipt(store, "S000001")[0].realized_profit == Decimal("36.23")
    assert _history(store)[0] == ("S000001: marketplace fee cost USD 30.30 changed to USD 31.30")
    assert "13.6%" not in " ".join(_history(store))  # a note can name a person


def test_an_amount_can_turn_out_to_be_money_that_came_back(browser, store):
    _sell(store, costs={**ALL_KNOWN, "nothing_else": "", "other_costs": "4"})
    path = "/sales/S000001/costs/C000003/change"
    form = read_form(browser.get("/sales/S000001?edit_accounting=true"), path)
    before = store.reconciliation_status("S000001")
    _press(browser, path, **{**form, "effect": "increase"})
    assert store.get_sale_cost("C000003").effect == "increase"
    # Refunds were open before, and a corrected amount says nothing about them.
    assert (
        store.reconciliation_status("S000001") == before == ("partially_reconciled", ("refunds",))
    )
    assert _history(store)[0] == ("S000001: other cost USD 4.00 changed to credit USD 4.00")


def test_saving_an_amount_without_a_change_leaves_no_trace(browser, store):
    _sell(store, costs=ALL_KNOWN)
    # An older version took fractions of a cent, which no form accepts for a new amount.
    store.add_sale_cost("S000001", category="other_adjustment", amount=Decimal("0.125"))
    page = browser.get("/sales/S000001?edit_accounting=true")
    path = "/sales/S000001/costs/C000003/change"
    form = read_form(page, path)
    before = _history(store)
    assert form["amount"] == "0.125"
    assert _press(browser, path, **form).status_code == 303
    assert _history(store) == before
    _press(browser, path, **{**form, "note": "Insurance"})
    assert store.get_sale_cost("C000003").amount == Decimal("0.125")
    assert _history(store)[0] == "S000001: note of other cost USD 0.125 changed"


@pytest.mark.parametrize(
    ("cost", "fields", "problem"),
    [
        ("C000001", {"amount": ""}, "Amount is required."),
        ("C000001", {"amount": "3.999"}, "Amount must have at most two decimal places."),
        ("C000001", {"amount": "0"}, "Enter a positive amount, or remove C000001 if there was"),
        ("C000001", {"effect": "double"}, "Effect must be reduce or increase."),
        ("C000001", {"note": "x" * 501}, "Note must be at most 500 characters"),
        (
            "C000003",
            {"amount": "205.01"},
            "Refunds of USD 205.01 are more than the USD 205.00 that the buyer paid for S000001.",
        ),
        ("C000002", {"effect": "increase"}, "USD 5.47 back is more than the USD 0.00 of shipping"),
    ],
)
def test_a_corrected_amount_has_to_be_possible(browser, store, cost, fields, problem):
    _sell(store, costs={**ALL_KNOWN, "refund": "12"})
    path = f"/sales/S000001/costs/{cost}/change"
    page = browser.get("/sales/S000001?edit_accounting=true")
    sent = {**read_form(page, path), "note": "Label", **fields}
    before = _receipt(store, "S000001")
    refused = _press(browser, path, **sent)

    assert refused.status_code == 400
    # The reason stands beside the form, which is open and holds what was typed.
    (part,) = re.findall(rf'<details id="cost-{cost}" open>(.*?)</details>', refused.text, re.S)
    assert problem in _text_of(part)
    kept = read_form(refused, path)
    assert {**kept, "effect": sent["effect"]} == sent
    assert _receipt(store, "S000001") == before


def test_an_amount_that_was_corrected_elsewhere_is_not_replaced_unseen(browser, store):
    _sell(store, costs=ALL_KNOWN)
    page = browser.get("/sales/S000001?edit_accounting=true")
    form = read_form(page, FEE)
    store.change_sale_cost("C000001", amount=Decimal("31.30"))
    refused = _press(browser, FEE, **{**form, "amount": "29"})
    assert refused.status_code == 400
    assert "Stored now: 31.30. Saving replaces it." in _text(refused)
    assert store.get_sale_cost("C000001").amount == Decimal("31.30")
    again = read_form(refused, FEE)
    assert _press(browser, FEE, **again).status_code == 303
    assert store.get_sale_cost("C000001").amount == Decimal("29")


def test_only_an_amount_of_this_sale_that_was_typed_can_be_corrected(browser, store):
    _sell(store, costs=ALL_KNOWN)
    imported = _import(store)
    store.import_ebay_finances_cost(
        imported.sale_id,
        category="marketplace_fee",
        amount=Decimal("13"),
        currency="USD",
        external_transaction_id="T1",
        external_component_key="fee",
    )
    page = browser.get(f"/sales/{imported.sale_id}?edit_accounting=true")
    assert "/costs/C000003/" not in page.text
    fields = {"amount": "1", "effect": "reduce", "note": ""}
    for sale, cost, problem in (
        (imported.sale_id, "C000003", "C000003 comes from eBay, so it cannot be changed here."),
        (imported.sale_id, "C000001", f"Cost C000001 was not found on {imported.sale_id}."),
        ("S000001", "C000099", "Sale cost C000099 was not found."),
    ):
        answer = _press(browser, f"/sales/{sale}/costs/{cost}/change", **fields)
        assert answer.status_code == 400
        assert f"{problem} Nothing was saved." in _text(answer)
    SaleCorrections(store).void("S000001", reason="Mistake")
    answer = _press(browser, FEE, **fields)
    assert "S000001 is voided; restore it before changing its costs. Nothing was saved." in _text(
        answer
    )
    assert store.get_sale_cost("C000001").amount == Decimal("30.30")


def test_a_corrected_cost_of_a_return_still_belongs_to_the_return(store):
    sale = _sell(store, costs=ALL_KNOWN)
    corrections = SaleCorrections(store)
    facts = {"returned_on": "2026-05-25", "refund": "205", "fee_credit": "0"}
    record = corrections.record_return(
        sale.sale_id, parse_return_facts({**facts, "return_shipping": "9", "reason": ""})
    )
    (label,) = [cost for cost in store.list_sale_costs(sale.sale_id) if cost.amount == 9]
    store.change_sale_cost(label.cost_id, amount=Decimal("8.40"))
    store.change_sale_cost("C000001", amount=Decimal("31.30"))
    canceled = corrections.cancel_return(record.return_id)
    # The return takes its own cost with it. The other one stays, and is looked at again.
    assert [cost.cost_id for cost in store.list_sale_costs(sale.sale_id)] == ["C000001", "C000002"]
    assert (canceled.still_counted, canceled.to_confirm) == ((), ("fees",))
    assert _receipt(store, sale.sale_id)[0].economics.recorded_profit == Decimal("36.23")


def test_a_cost_that_cannot_be_true_is_not_confirmed(browser, store):
    """Older versions could take a fee out while what came back of it was still recorded."""
    _sell(store, costs=ALL_KNOWN)
    accounting = "/sales/S000001/accounting"
    _press(browser, accounting, category="fees", action="record", amount="20", effect="increase")
    assert _receipt(store, "S000001")[0].realized_profit == Decimal("57.23")
    kept = _follow(browser, _press(browser, "/sales/S000001/costs/C000001/remove"))
    assert "Without C000001, the USD 20.00 you got back (C000003) would be more" in _text(kept)
    with store.transaction() as connection:
        store.delete_sale_cost(connection, "C000001")
    store.set_reconciliation_confirmation("S000001", "fees", confirmed=False)

    refused = _press(browser, accounting, category="fees", action="confirm_existing")
    assert refused.status_code == 400
    assert "USD 20.00 back is more than the USD 0.00 of marketplace fees" in _text(refused)
    # One part of the fee alone is refused as well, because the button also confirms it.
    refused = _press(browser, accounting, category="fees", action="record", amount="15")
    assert "USD 20.00 back is more than the USD 15.00 of marketplace fees" in _text(refused)
    assert len(store.list_sale_costs("S000001")) == 2
    _press(browser, accounting, category="fees", action="record", amount="29.30")
    assert _receipt(store, "S000001")[0].realized_profit == Decimal("58.23")


def test_the_price_cannot_be_corrected_below_what_was_refunded(browser, store):
    _sell(store, costs={**ALL_KNOWN, "refund": "150"})
    facts = {"marketplace": "eBay", "sold_on": "2026-05-20", "buyer_shipping": "0"}
    refused = _press(browser, "/sales/S000001/edit", **facts, price="100")
    assert refused.status_code == 400
    assert "Refunds of USD 150.00 are more than the USD 100.00 that the buyer paid" in _text(
        refused
    )
    assert store.get_sale("S000001").gross_amount == 205
    assert _press(browser, "/sales/S000001/edit", **facts, price="150").status_code == 303


def test_removing_an_amount_opens_its_cost_again(browser, store):
    _sell(store, costs=ALL_KNOWN)
    _sell(store, costs=ALL_KNOWN)
    imported = _import(store)
    answer = _press(browser, "/sales/S000001/costs/C000001/remove")
    text = _text(_follow(browser, answer))
    assert "C000001 removed. Confirm the rest, or enter the right amount." in text
    assert "Marketplace fees Unknown" in text
    assert _receipt(store, "S000001")[0].realized_profit is None

    # A cost is only reachable through its own sale.
    other = _press(browser, "/sales/S000001/costs/C000003/remove")
    assert "was not found on S000001" in _text(_follow(browser, other))
    missing = _press(browser, f"/sales/{imported.sale_id}/costs/C000099/remove")
    assert "C000099" in _text(_follow(browser, missing))
    assert len(store.list_sale_costs("S000002")) == 2


def test_a_sale_entered_by_hand_can_be_corrected(browser, store):
    sale = _sell(store)
    form = browser.get("/sales/S000001/edit")
    assert 'value="205.00"' in form.text and 'value="2026-05-20"' in form.text
    fields = {"marketplace": "Mercari", "sold_on": "2026-05-21", "price": "199.5"}

    missing = _press(browser, "/sales/S000001/edit", **fields, buyer_shipping="", note="boxed")
    assert missing.status_code == 400
    assert "Shipping the buyer paid is required" in _text(missing)
    assert 'value="199.5"' in missing.text and "boxed" in missing.text
    assert store.get_sale("S000001") == sale

    saved = _press(browser, "/sales/S000001/edit", **fields, buyer_shipping="0", note="boxed")
    text = _text(_follow(browser, saved))
    assert "S000001 corrected." in text
    assert "Price USD 199.50" in text and "boxed" in text and "Mercari" in text
    assert "S000001: edited" in ItemHistory(store).list(sale.inventory_id)[0].summary


def test_facts_from_a_marketplace_cannot_be_edited(browser, store):
    _import(store)
    answer = browser.get("/sales/S000001/edit")
    assert "its price and date come from eBay" in _text(_follow(browser, answer))
    assert "Correct it" not in _text(browser.get("/sales/S000001"))
    refused = _press(
        browser,
        "/sales/S000001/edit",
        marketplace="eBay",
        sold_on="2026-05-20",
        price="1",
        buyer_shipping="0",
    )
    assert refused.status_code == 400
    assert store.get_sale("S000001").gross_amount == 100


# Returns, voids, and undoing them


def test_a_return_brings_the_item_back_and_can_be_canceled(browser, store):
    sale = _sell(store, costs=ALL_KNOWN)
    form = browser.get("/sales/S000001/return")
    text = _text(form)
    assert "The buyer paid USD 205.00 in total." in text
    assert "USD 30.30 of fees are recorded." in text
    fields = {
        "form_token": _token(form),
        "returned_on": "2026-05-28",
        "refund": "205",
        "fee_credit": "29.90",
        "return_shipping": "0",
        "reason": "Did not fit the case",
    }
    first = _press(browser, "/sales/S000001/return", **fields)
    again = _press(browser, "/sales/S000001/return", **fields)
    assert first.headers["location"] == again.headers["location"]
    page = _text(_follow(browser, first))
    assert "Return R000001 recorded. Q0001 is in stock again." in page
    assert "The buyer sent it back on 2026-05-28: Did not fit the case." in page
    assert "What the sale cost you stays in your books, and Q0001 came back to you." in page
    assert "Realized loss USD 5.87" in page
    assert "The item came back, so what it cost you is not counted here." in page
    assert "If something went wrong" not in page
    assert store.get("Q0001").status == "acquired"
    assert "is already returned" in _text(_follow(browser, browser.get("/sales/S000001/return")))

    canceled = _press(browser, "/sales/S000001/returns/R000001/cancel")
    page = _text(_follow(browser, canceled))
    assert "R000001 canceled. The sale stands again as it was." in page
    assert "Realized profit USD 37.23" in page
    assert "Canceled returns R000001 2026-05-28, Did not fit the case" in page
    assert store.get(sale.inventory_id).status == "sold"
    twice = _press(browser, "/sales/S000001/returns/R000001/cancel")
    assert said(twice) == "R000001 is already canceled."


def test_canceling_a_return_names_what_was_entered_since(browser, store):
    _sell(store, costs=ALL_KNOWN)
    _press(
        browser,
        "/sales/S000001/return",
        returned_on="2026-05-28",
        refund="",
        fee_credit="0",
        return_shipping="0",
    )
    _press(browser, "/sales/S000001/accounting", category="refunds", amount="205", action="record")

    canceled = _press(browser, "/sales/S000001/returns/R000001/cancel")

    assert canceled.headers["location"].endswith("#accounting")
    page = _text(_follow(browser, canceled))
    assert (
        "R000001 canceled. The sale stands again. Entered after the return and still counted: "
        "refunds USD -205.00 (C000003). Remove what belonged to the return." in page
    )
    assert "Refunds Not confirmed USD -205.00" in page
    assert "as it was" not in page
    assert "Realized" not in page


def test_canceling_a_return_names_the_costs_that_changed_since(browser, store):
    _sell(store, costs=ALL_KNOWN)
    SaleCorrections(store).record_return(
        "S000001",
        parse_return_facts(
            {"returned_on": "2026-05-28", "refund": "205", "fee_credit": "0"}
            | {"return_shipping": "0"}
        ),
    )
    store.remove_sale_cost("C000001")
    store.change_sale_cost("C000002", amount=Decimal("9"))
    canceled = _press(browser, "/sales/S000001/returns/R000001/cancel")
    page = _text(_follow(browser, canceled))
    assert (
        "The sale stands again. Changed since, so check and confirm: marketplace fees and shipping "
        "you paid." in page
    )
    assert "Marketplace fees Not confirmed Unknown" in page
    assert "Shipping you paid Not confirmed USD -9.00" in page


def test_after_a_return_no_limit_is_claimed_while_fees_can_come_back(browser, store):
    _sell(store, costs=ALL_KNOWN)
    fields = {"returned_on": "2026-05-28", "refund": "205", "return_shipping": "9"}
    _press(browser, "/sales/S000001/return", **fields)
    page = _text(browser.get("/sales/S000001"))
    # 30.30 of fees, and 5.47 + 9.00 of shipping.
    assert "Recorded loss (provisional) USD 44.77 so far" in page
    assert "Some of them may still come back." in page
    assert "There may be more." not in page
    assert "Recorded margin (provisional) -21.8% so far" in page
    listed = _text(browser.get("/sales"))
    assert "USD 249.77 so far Not counted the item came back" in listed
    assert "a loss of USD 44.77 so far -21.8% margin so far" in listed

    _press(browser, "/sales/S000001/costs", fee_credit="0")
    page = _text(browser.get("/sales/S000001"))
    assert "Realized loss USD 44.77 Realized margin -21.8%" in page


def test_a_return_on_a_cost_that_is_partly_unknown_can_also_rise(browser, store):
    """The buyer kept the item and got more back than was left. A higher cost spreads that loss."""
    sale = _sell(store, price="100", costs={"fees": "20", "shipping_cost": "15", "refund": "90"})
    store.set_reconciliation_confirmation(sale.sale_id, "adjustments", confirmed=True)
    CostLedger(store).set_purchase_costs(
        sale.inventory_id, PurchaseCosts(13200, itemized=True, shipping_cents=0)
    )
    page = _text(browser.get("/sales/S000001"))
    assert "Recorded loss (provisional) at least USD 157.00" in page
    assert "Recorded margin (provisional) -157.0% or lower" in page
    assert "Return on its cost (provisional) -118.9% so far" in page


def _quick_form(browser):
    """The form for the costs that are still unknown."""
    page = browser.get("/sales/S000001?edit_accounting=true")
    found = re.search(r'<form class="form cost-entry".*?</form>', page.text, re.DOTALL)
    return found[0] if found else ""


def test_after_a_return_the_page_asks_for_what_the_return_left_open(browser, store):
    _sell(store, costs=ALL_KNOWN)
    _press(browser, "/sales/S000001/return", returned_on="2026-05-28")
    form = _quick_form(browser)
    assert re.findall(r'name="(\w+)"', form) == [
        "form_token",
        "refund",
        "fee_credit",
        "shipping_cost",
    ]
    text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", form)).split())
    assert "Refunded to the buyer (USD) The buyer paid USD 205.00 in total." in text
    assert "Fees you got back (USD) USD 30.30 of fees are recorded." in text
    assert "More shipping you paid (USD) With what you paid to get it back." in text

    saved = _press(
        browser, "/sales/S000001/costs", refund="205", fee_credit="26", shipping_cost="9.10"
    )
    text = _text(_follow(browser, saved))
    # 30.30 - 26 of fees, and 5.47 + 9.10 of shipping. Nothing else is lost.
    assert "Every cost is confirmed, so the result is final." in text
    assert "Realized loss USD 18.87" in text
    (credit,) = [cost for cost in store.list_sale_costs("S000001") if cost.effect == "increase"]
    assert (credit.category, credit.amount) == ("marketplace_fee", 26)


def test_after_a_return_the_fees_stay_open_until_both_sides_are_known(browser, store):
    """What was charged says nothing about what came back, and the other way around."""
    _sell(store, costs={"shipping_cost": "5.47", "nothing_else": "yes"})
    _press(
        browser,
        "/sales/S000001/return",
        returned_on="2026-05-28",
        refund="205",
        return_shipping="0",
    )
    assert re.findall(r'name="(\w+)"', _quick_form(browser)) == [
        "form_token",
        "fees",
        "fee_credit",
    ]
    costs = "/sales/S000001/costs"
    none_back = _press(browser, costs, fee_credit="0")
    assert "Selling costs saved." in _text(_follow(browser, none_back))
    assert store.reconciliation_status("S000001")[1] == ("fees",)
    refused = _press(browser, costs, fee_credit="4")
    assert "enter what you paid first" in _text(refused)
    _press(browser, costs, fees="30.30")
    assert store.reconciliation_status("S000001")[1] == ("fees",)
    assert re.findall(r'name="(\w+)"', _quick_form(browser)) == ["form_token", "fee_credit"]
    _press(browser, costs, fee_credit="30.30")
    assert _receipt(store, "S000001")[0].realized_profit == Decimal("-5.47")


def test_the_return_page_names_what_ebay_has_reported(browser, store):
    sale = _import(store).sale_id
    for number, (kind, amount, effect) in enumerate(
        (
            ("marketplace_fee", "13.60", "reduce"),
            ("marketplace_fee", "3.40", "increase"),
            ("shipping_cost", "9", "reduce"),
            ("refund", "25", "reduce"),
        )
    ):
        store.import_ebay_finances_cost(
            sale,
            category=kind,
            amount=Decimal(amount),
            effect=effect,
            currency="USD",
            external_transaction_id=f"T{number}",
            external_component_key=kind,
            related_cost_id="C000001" if effect == "increase" else None,
        )
    asked = (
        "More refunded to the buyer (USD) The buyer paid USD 100.00 in total. USD 25.00 is "
        "refunded already. Enter 0 if that was all.",
        "More fees you got back (USD) USD 13.60 of fees are recorded. USD 3.40 came back already. "
        "Enter 0 if that was all.",
    )
    form = _text(browser.get(f"/sales/{sale}/return"))
    for text in (*asked, "0 if the buyer paid for it. eBay reported USD 9.00 of shipping so far."):
        assert text in form

    _press(browser, f"/sales/{sale}/return", returned_on="2026-05-28")
    form = _text_of(_quick_form(browser))
    for text in (
        *asked,
        "More shipping you paid (USD) With what you paid to get it back. eBay reported USD 9.00 "
        "of shipping so far.",
    ):
        assert text in form
    refused = _press(browser, f"/sales/{sale}/costs", refund="25")
    assert refused.status_code == 400
    assert (
        "Refund: eBay already reported USD 25.00 for S000001; enter 0 if that was all, or leave it "
        "out here and add it as another amount." in _text(refused)
    )


def test_no_fees_mean_that_none_can_come_back(browser, store):
    _sell(store, costs={**ALL_KNOWN, "fees": "0"})
    form = _text(browser.get("/sales/S000001/return"))
    assert "Fees you got back" not in form
    _press(
        browser,
        "/sales/S000001/return",
        returned_on="2026-05-28",
        refund="205",
        return_shipping="0",
    )
    assert _receipt(store, "S000001")[0].realized_profit == Decimal("-5.47")


def test_a_return_with_another_cost_still_open_asks_for_it(browser, store):
    _sell(store, costs={"fees": "30.30", "shipping_cost": "5.47"})
    _press(
        browser,
        "/sales/S000001/return",
        returned_on="2026-05-28",
        refund="205",
        fee_credit="30.30",
        return_shipping="0",
    )
    form = _quick_form(browser)
    assert "No other costs" in form and "No refund" not in form
    _press(browser, "/sales/S000001/costs", no_other_costs="yes")
    assert _receipt(store, "S000001")[0].realized_profit == Decimal("-5.47")


def test_a_return_without_its_refund_asks_for_it_and_shows_no_profit(browser, store):
    _sell(store, costs=ALL_KNOWN)
    returned = _press(browser, "/sales/S000001/return", returned_on="2026-05-28", refund="")
    page = _text(_follow(browser, returned))
    assert "Profit Unavailable" in page and "provisional" not in page
    assert "It came back, so the result depends on the refund. Enter the refund" in page
    assert "The profit needs what you paid for the item." not in page
    listed = _text(browser.get("/sales"))
    assert "Not counted the item came back Unknown returned 3 costs unknown" in listed

    _press(browser, "/sales/S000001/accounting", category="refunds", amount="205", action="record")
    # The fees are open, because some of them can come back. Without a return they could not.
    text = _text(browser.get("/sales/S000001"))
    assert "Recorded loss (provisional) USD 35.77 so far" in text


def test_a_mistake_in_a_return_keeps_what_was_typed(browser, store):
    _sell(store, costs=ALL_KNOWN)
    page = _press(
        browser, "/sales/S000001/return", returned_on="2026-05-28", refund="999", reason="Broken"
    )
    assert page.status_code == 400
    assert 'value="999"' in page.text and 'value="Broken"' in page.text
    assert store.get_sale("S000001").is_open


def test_every_earlier_sale_names_its_result(browser, store):
    first = _sell(store, costs=ALL_KNOWN)
    facts = {"returned_on": "2026-05-28", "refund": "205", "fee_credit": "27.30"}
    SaleCorrections(store).record_return(
        first.sale_id, parse_return_facts({**facts, "return_shipping": "", "reason": "Too loud"})
    )
    selling = _text(browser.get("/inventory/Q0001/selling"))
    earlier = "Earlier sales S000001 USD 205.00 on eBay Sold 2026-05-20, returned 2026-05-28: "
    assert f"{earlier}Too loud. You lost at least USD 8.47." in selling
    assert "Over both sales" not in selling

    again = {"marketplace": "local", "sold_on": "2026-06-20", "price": "190", "buyer_shipping": "0"}
    ManualSales(store).record("Q0001", parse_sale_facts(again), parse_selling_costs(ALL_KNOWN))
    selling = _text(browser.get("/inventory/Q0001/selling"))
    assert f"{earlier}Too loud. You lost at least USD 8.47." in selling
    assert "Over both sales you earned at most USD 13.76." in selling
    overview = _text(browser.get("/inventory/Q0001"))
    assert (
        "Over both sales you earned USD 13.76 Provisional, at most. S000001 came back" in overview
    )

    # A sale that never happened has no result, and one without its refund has none yet.
    SaleCorrections(store).void("S000002", reason="Mistake")
    SaleCorrections(store).cancel_return("R000001")
    SaleCorrections(store).record_return(
        first.sale_id, parse_return_facts({"returned_on": "2026-05-28"})
    )
    selling = _text(browser.get("/inventory/Q0001/selling"))
    assert "Sold 2026-06-20, voided: Mistake. S000001" in selling
    assert "returned 2026-05-28. No result until you enter the refund." in selling


@pytest.mark.parametrize("costs", [{}, {"fees": "0", "shipping_cost": "4", "nothing_else": "yes"}])
def test_something_given_away_has_no_margin(browser, store, costs):
    _sell(store, "Free cable", paid="5", price="0", costs=costs)
    for path in ("/", "/insights", "/sales", "/sales/S000001", "/inventory/Q0001"):
        page = browser.get(path)
        assert page.status_code == 200, path
        assert "Free cable" in page.text or path == "/insights"
    row = _text_of(browser.get("/sales").text.partition("<tbody>")[2].partition("</tr>")[0])
    assert ("USD 9.00 loss realized" if costs else "a loss of at least USD 5.00") in row
    assert "margin" not in row


def _sell_twice(store):
    """What versions without returns left behind: two sales of one item, and both count."""
    first = _sell(store, costs=ALL_KNOWN)
    SaleCorrections(store).record_return(
        first.sale_id, parse_return_facts({"returned_on": "2026-05-28"})
    )
    again = {"marketplace": "local", "sold_on": "2026-06-20", "price": "190", "buyer_shipping": "0"}
    ManualSales(store).record("Q0001", parse_sale_facts(again))
    with store.transaction() as connection:
        connection.execute("DELETE FROM sale_returns")


def test_an_item_with_two_sales_says_how_to_put_them_right(browser, store):
    _sell_twice(store)
    overview = _text(browser.get("/inventory/Q0001"))
    assert (
        "This item has 2 sales that count, S000001 and S000002, but it can only be sold once at a "
        "time. Record a return for the earlier one if the item came back, or void the one that "
        "never happened. Open S000001 Open S000002" in overview
    )
    selling = _text(browser.get("/inventory/Q0001/selling"))
    assert "Open sale S000002" in selling
    assert (
        "Earlier sales S000001 USD 205.00 on eBay Sold 2026-05-20, still counts. "
        "You earned at most USD 37.23." in selling
    )
    assert "Over both sales" not in selling
    form = _text(browser.get("/sales/S000001/return"))
    assert "Q0001 stays sold, because S000002 still counts." in form
    assert "goes back into stock" not in form

    returned = _press(
        browser, "/sales/S000001/return", returned_on="2026-05-28", refund="205", fee_credit="0"
    )

    page = _text(_follow(browser, returned))
    assert "Return R000002 recorded. Q0001 stays sold, because S000002 still counts." in page
    assert "What the sale cost you stays in your books, and Q0001 came back to you." in page
    assert "2 sales that count" not in _text(browser.get("/inventory/Q0001"))


def test_voiding_one_of_two_sales_does_not_claim_that_the_item_is_in_stock(browser, store):
    _sell_twice(store)
    page = _text(browser.get("/sales/S000002"))
    assert "Voiding takes it out of every total. Q0001 stays sold, because S000001 still" in page
    voided = _press(browser, "/sales/S000002/void")
    page = _text(_follow(browser, voided))
    assert "S000002 voided. Q0001 stays sold, because S000001 still counts." in page


def test_an_item_that_went_back_on_sale_with_its_sale_says_how_to_put_it_right(browser, store):
    """Versions before returns allowed that, and then no other sale can be recorded."""
    _sell(store, costs=ALL_KNOWN)
    with store.transaction() as connection:
        connection.execute("UPDATE inventory_items SET status = 'listed', sold_at = NULL")
    overview = _text(browser.get("/inventory/Q0001"))
    assert (
        "This item is listed, but sale S000001 still counts. Record a return if the item came "
        "back, or void the sale if it never happened. Open S000001" in overview
    )


def test_a_return_of_another_sale_cannot_be_canceled_from_here(browser, store):
    _sell(store, "One")
    _sell(store, "Two")
    SaleCorrections(store).record_return(
        "S000002", parse_return_facts({"returned_on": "2026-05-28"})
    )
    answer = _press(browser, "/sales/S000001/returns/R000001/cancel")
    assert "R000001 belongs to another sale." in _text(_follow(browser, answer))
    assert store.get_sale("S000002").returned
    unknown = _press(browser, "/sales/S000001/returns/R000009/cancel")
    assert said(unknown) == "Return R000009 was not found."


def test_a_refused_void_keeps_the_reason(browser, store):
    _sell(store)
    address = "/sales/S000001/void"
    refused = browser.post(address, data={"reason": "The buyer never paid. " * 30})
    assert refused.status_code == 400
    assert "Reason must be at most 500 characters." in _text(refused)
    assert folded_away(refused, "notice error") == []
    assert read_form(refused, address)["reason"].startswith("The buyer never paid.")
    assert store.get_sale("S000001").is_open

    SaleCorrections(store).record_return(
        "S000001", parse_return_facts({"returned_on": "2026-05-28"})
    )
    late = browser.post(address, data={"reason": "The buyer never paid"})
    assert late.status_code == 400
    assert "cancel that return before voiding the sale. Nothing was saved." in _text(late)


def test_a_sale_that_never_happened_can_be_voided_and_restored(browser, store):
    _sell(store, costs=ALL_KNOWN)
    voided = _press(browser, "/sales/S000001/void", reason="Buyer never paid")
    page = browser.get("/sales/S000001")
    text = _text(page)
    assert "S000001 voided. Q0001 is in stock again." in _text(_follow(browser, voided))
    assert "counts nowhere. Reason: Buyer never paid" in text
    assert "Not counted Price USD 205.00" in text
    assert "Left after selling costs USD 169.23 A voided sale has no result." in text
    assert "Realized" not in text and "is final" not in text
    assert "/void" not in page.text and "Edit selling costs" not in text
    assert store.get("Q0001").status == "acquired"
    assert "is voided" in _text(_follow(browser, browser.get("/sales/S000001/edit")))
    assert "is already voided" in _text(_follow(browser, browser.get("/sales/S000001/return")))

    restored = _press(browser, "/sales/S000001/restore")
    text = _text(_follow(browser, restored))
    assert "S000001 restored. It counts again." in text
    assert "Realized profit USD 37.23" in text
    assert said(_press(browser, "/sales/S000001/restore")) == "S000001 is not voided."


def test_a_sale_that_does_not_exist_is_not_found(browser, store):
    for path in ("", "/edit", "/return"):
        assert browser.get(f"/sales/S000404{path}").status_code == 404
    for path in ("costs", "accounting", "costs/C000001/remove", "void", "restore"):
        assert _press(browser, f"/sales/S000404/{path}").status_code == 404
