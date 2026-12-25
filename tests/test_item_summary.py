"""What the overview of an item says: its figures, its next step, and its history in words."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from inventory.archive import archive_item
from inventory.costs import CostLedger, PurchaseCosts, parse_purchase_costs
from inventory.details import ItemDetailsRepository, parse_details, same_product
from inventory.intake import add_item, parse_new_item
from inventory.never_known import ask_again, stop_asking, stop_asking_about_sale
from inventory.store import RECONCILIATION_CATEGORIES, InventoryStore
from marketplace.fee_profiles import FeeProfiles
from marketplace.listing_texts import ListingTexts
from marketplace.listings import MarketplaceListings
from marketplace.offers import Offers
from marketplace.pricing import ItemPricing, parse_pricing
from reports.item_sales import load_item_sales
from reports.portfolio import is_stale
from research.evidence import Comparables, parse_comparable
from research.values import ItemValues
from sales.corrections import SaleCorrections, parse_return_facts
from sales.recording import ManualSales, parse_sale_facts, parse_selling_costs
from tests.page_forms import said
from web.context import SubmittedForms, redirect
from web.item_summary import cost_when_it_left, item_figures, result_in_words
from web.next_step import next_step

TODAY = date(2026, 12, 22)
NO_EXTRAS = {"buyer_shipping": "0", "other_costs": "0"}


@pytest.fixture
def store(tmp_path):
    store = InventoryStore(
        tmp_path / "summary.db", clock=lambda: datetime(2026, 12, 22, 15, tzinfo=timezone.utc)
    )
    store.initialize()
    return store


def _add(store, **fields):
    fields = {"title": "RTX 4080", "price": "560", "all_in": "yes", **fields}
    return add_item(store, parse_new_item(fields, now=store.now())).inventory_id


def _describe(store, condition, number="Q0001"):
    details = parse_details({"category": "cpu", "condition": condition})
    ItemDetailsRepository(store).save(number, details)


def _facts(store, number="Q0001"):
    record = store.get(number)
    sales = load_item_sales(store, record)
    listings = MarketplaceListings(store).list(number)
    shared = {
        "plan": ItemPricing(store).plan(number),
        "value": ItemValues(store).current(number),
        "why_no_value": ItemValues(store).why_none(number),
        "listings": listings,
        "sale": sales.current,
        "today": TODAY,
    }
    figures = item_figures(
        record, returned=sales.returned, profiles=FeeProfiles(store).list(), **shared
    )
    step = next_step(
        record,
        details=ItemDetailsRepository(store).get(number),
        offers=Offers(store).list(number),
        has_listing_text=bool(ListingTexts(store).by_platform(number)),
        **shared,
    )
    return figures, step


def _figure(store, question, number="Q0001"):
    figures, _ = _facts(store, number)
    return next(figure for figure in figures if figure.question == question)


def _first_action(store, number="Q0001"):
    _, step = _facts(store, number)
    return step.actions[0]


def test_the_next_step_follows_the_item_from_purchase_to_final_profit(store):
    page = f"/inventory/{_add(store)}"
    assert _first_action(store) == ("Describe the item", f"{page}/details")

    ItemDetailsRepository(store).save(
        "Q0001", parse_details({"category": "gpu", "condition": "used_tested"})
    )
    assert _first_action(store) == ("Research the price", f"{page}/research")

    ItemValues(store).set_own("Q0001", value="775", valued_on="2026-12-20")
    assert _first_action(store) == ("Set a price", f"{page}/pricing")
    assert "Worth about USD 775.00 with shipping." in _facts(store)[1].text

    ItemPricing(store).save("Q0001", parse_pricing({"asking_price": "789.99"}))
    assert _first_action(store) == ("Prepare listing", f"{page}/listing")

    listings = MarketplaceListings(store)
    listed = listings.start("Q0001", platform="ebay", asking_price="789.99", listed_on="2026-12-21")
    text = _facts(store)[1].text
    assert text == "Listed on eBay for USD 789.99, for 1 day. No offer is waiting."

    offers = Offers(store)
    offer = offers.receive(
        "Q0001", amount="730", received_on="2026-12-21", listing_id=listed.listing_id
    )
    assert _first_action(store) == ("Answer the offer", f"{page}/selling#offers")
    assert "An offer of USD 730.00 on eBay is waiting" in _facts(store)[1].text
    offers.receive("Q0001", amount="745", received_on="2026-12-22", platform="facebook")
    assert "2 offers are waiting for an answer. The highest is USD 745.00 on Facebook" in (
        _facts(store)[1].text
    )

    offers.decide(offer.offer_id, "accepted", decided_on="2026-12-22")
    assert "You agreed on USD 730.00 on eBay." in _facts(store)[1].text
    assert _first_action(store) == ("Record the sale", f"{page}/selling#record-sale")

    sale = ManualSales(store).record(
        "Q0001",
        parse_sale_facts(
            {"marketplace": "ebay", "sold_on": "2026-12-22", "price": "730", "buyer_shipping": "0"},
            now=store.now(),
        ),
        parse_selling_costs({"fees": "99.68"}),
        listing_id=listed.listing_id,
    )
    step = _facts(store)[1]
    assert step.text == (
        "Sold, but the result is not final. "
        "Still unknown: shipping you paid, refunds, other costs and credits."
    )
    assert step.actions[0] == (
        "Complete the costs",
        f"/sales/{sale.sale_id}?edit_accounting=true#accounting",
    )

    # Once the item is back, the offer that it was sold for says nothing about it any more.
    back = parse_return_facts({"returned_on": "2026-12-22", "refund": "0"}, now=store.now())
    SaleCorrections(store).record_return(sale.sale_id, back)
    assert _first_action(store) == ("Answer the offer", f"{page}/selling#offers")
    assert "USD 745.00 on Facebook Marketplace is waiting" in _facts(store)[1].text


def test_the_steps_before_an_item_is_listed(store):
    page = f"/inventory/{_add(store)}"
    ItemDetailsRepository(store).save("Q0001", parse_details({"category": "gpu"}))
    assert _first_action(store) == ("Describe the item", f"{page}/details")  # in what condition?

    _describe(store, "used_tested")
    ItemPricing(store).save("Q0001", parse_pricing({"asking_price": "789.99"}))
    step = _facts(store)[1]
    assert step.text == ("Your asking price is USD 789.99. Next comes the text for the listing.")
    listed_already = ("It is listed already", f"{page}/selling#listings")
    assert step.actions == (("Prepare listing", f"{page}/listing"), listed_already)

    ListingTexts(store).save("Q0001", "ebay", title="RTX 4080", body="Tested and working.")
    step = _facts(store)[1]
    assert step.text == (
        "Ready to sell. Copy the text to a marketplace, then note where it is listed."
    )
    assert step.actions == (("Prepare listing", f"{page}/listing"), listed_already)


def test_a_declined_offer_waits_for_nobody(store):
    _add(store)
    _describe(store, "used_tested")
    offers = Offers(store)
    offer = offers.receive("Q0001", amount="730", received_on="2026-12-21", platform="ebay")
    offers.counter(offer.offer_id, amount="760", decided_on="2026-12-22")
    offers.decide(offer.offer_id, "declined", decided_on="2026-12-22")

    assert _first_action(store) == ("Research the price", "/inventory/Q0001/research")


def test_a_price_that_stood_still_is_the_next_thing_to_look_at(store):
    page = f"/inventory/{_add(store)}"
    listings = MarketplaceListings(store)
    listings.start("Q0001", platform="ebay", asking_price="789.99", listed_on="2026-11-21")

    step = _facts(store)[1]
    assert step.text == (
        "Listed on eBay for USD 789.99, for 31 days. No offer is waiting, and the price has been "
        "the same for 31 days."
    )
    assert step.actions[0] == ("Look at the price", f"{page}/listings/L000001#price")

    # Which one it is has to be said once there are several.
    listings.start("Q0001", platform="mercari", asking_price="800", listed_on="2026-12-20")
    step = _facts(store)[1]
    assert step.text.endswith("and the price on eBay has been the same for 31 days.")
    assert step.actions[0] == ("Look at the price", f"{page}/listings/L000001#price")

    listings.start("Q0001", platform="facebook", asking_price="700", listed_on="2026-11-01")
    step = _facts(store)[1]
    assert step.text.endswith(
        "and the prices on Facebook Marketplace and eBay have been the same for more than 30 days."
    )
    assert step.actions[0] == ("Look at the prices", f"{page}/selling#listings")


def test_a_value_for_another_condition_leads_back_to_research(store):
    _add(store, price="230")
    _describe(store, "used_tested")
    ItemValues(store).set_own("Q0001", value="340", valued_on="2026-12-20")
    _describe(store, "for_parts")

    worth = _figure(store, "It is worth")
    assert (worth.amount, worth.missing) == ("", "Not known yet")
    assert (worth.note, worth.path) == (
        "USD 340.00 was for a tested one",
        "/inventory/Q0001/research",
    )
    step = _facts(store)[1]
    assert step.text == (
        "USD 340.00 was for a tested one. Decide what it is worth before you set a price."
    )
    assert step.actions[0] == ("Find its value", "/inventory/Q0001/research")


def test_sold_prices_without_a_value_are_not_called_unresearched(store):
    _add(store)
    _describe(store, "used_tested")
    for price in ("240", "250", "260"):
        form = {"evidence_type": "sold", "price": price, "observed_date": "2026-12-20"}
        Comparables(store).add("Q0001", parse_comparable(form, today=TODAY))

    worth = _figure(store, "It is worth")
    assert (worth.missing, worth.note) == (
        "Not known yet",
        "3 sold prices found, no value chosen yet",
    )
    step = _facts(store)[1]
    assert step.text == (
        "3 sold prices found, no value chosen yet. Decide what it is worth before you set a price."
    )
    assert step.actions[0] == ("Find its value", "/inventory/Q0001/research")


def test_a_counter_offer_waits_for_the_buyer(store):
    page = f"/inventory/{_add(store)}"
    offers = Offers(store)
    first = offers.receive("Q0001", amount="730", received_on="2026-12-21", platform="ebay")
    offers.counter(first.offer_id, amount="760", decided_on="2026-12-22")
    step = _facts(store)[1]
    assert step.text == (
        "You asked for USD 760.00 instead of the USD 730.00 offered on eBay. "
        "The buyer has not answered yet."
    )
    assert step.actions[0] == ("Open the offer", f"{page}/offers/{first.offer_id}")

    second = offers.receive("Q0001", amount="720", received_on="2026-12-21", platform="mercari")
    offers.counter(second.offer_id, amount="755", decided_on="2026-12-22")
    step = _facts(store)[1]
    assert step.text == "You made 2 counter-offers, and no buyer has answered yet."
    assert step.actions[0] == ("Open the offers", f"{page}/selling#offers")

    # Another one that nobody answered comes first, and is the only one that waits.
    offers.receive("Q0001", amount="700", received_on="2026-12-22", platform="facebook")
    step = _facts(store)[1]
    assert step.text == "An offer of USD 700.00 on Facebook Marketplace is waiting for an answer."
    assert step.actions[0] == ("Answer the offer", f"{page}/selling#offers")


def test_an_item_marked_listed_by_an_older_version_asks_where_it_is_listed(store):
    _add(store)
    store.transition_status("Q0001", "listed")
    assert _first_action(store) == ("Add the listing", "/inventory/Q0001/selling#listings")


def test_figures_never_show_a_number_that_depends_on_something_unknown(store):
    _add(store, price="", all_in="")
    assert _figure(store, "You paid").missing == "Unknown"
    assert _figure(store, "It is worth").missing == "Not researched"
    assert _figure(store, "You ask").missing == "No price yet"
    assert _figure(store, "You would earn").amount == ""

    ItemPricing(store).save(
        "Q0001",
        parse_pricing(
            {
                "asking_price": "700",
                "fee_rate_percent": "10",
                "fixed_fee": "0",
                "shipping_cost": "15",
                **NO_EXTRAS,
            }
        ),
    )
    unknown = _figure(store, "You would earn")
    assert (unknown.amount, unknown.missing) == ("", "Not known yet")

    CostLedger(store).set_purchase_costs(
        "Q0001", parse_purchase_costs(price="560", all_in=False, tax="", shipping="0")
    )
    earn = _figure(store, "You would earn")
    assert earn.amount == "USD 55.00"
    assert earn.note == "At most. Still unknown: purchase tax"
    assert _figure(store, "You paid").note == "Still unknown: purchase tax"


def test_an_item_listed_elsewhere_is_judged_by_the_fees_that_are_charged_there(store):
    _add(store)
    ebay = FeeProfiles(store).from_preset("ebay_no_store")
    FeeProfiles(store).from_preset("local_cash")
    plan = {
        "asking_price": "700",
        "fee_profile": str(ebay.internal_id),
        "shipping_cost": "0",
        **NO_EXTRAS,
    }
    ItemPricing(store).save("Q0001", parse_pricing(plan))
    assert _figure(store, "You would earn").amount == "USD 36.78"

    listings = MarketplaceListings(store)
    noted = {"asking_price": "700", "buyer_shipping": "0", "listed_on": "2026-12-21"}
    listings.start("Q0001", platform="local", **noted)
    assert _figure(store, "You would earn").amount == "USD 140.00"

    # Nobody entered what Mercari charges, so there is no result to show.
    listings.end("L000001", reason="ended", ended_on="2026-12-21")
    listings.start("Q0001", platform="mercari", **noted)
    earn = _figure(store, "You would earn")
    assert (earn.missing, earn.note) == ("Not known yet", "Needs selling fees")
    assert earn.path == "/inventory/Q0001/pricing"


def test_an_item_is_judged_by_the_shipping_that_is_noted_with_its_listing(store):
    _add(store)
    fees = {"fee_rate_percent": "10", "fixed_fee": "0", "shipping_cost": "15", "other_costs": "0"}
    ItemPricing(store).save(
        "Q0001", parse_pricing({**fees, "asking_price": "700", "buyer_shipping": "15"})
    )
    assert _figure(store, "You would earn").amount == "USD 68.50"

    listings = MarketplaceListings(store)
    listed = {"asking_price": "700", "listed_on": "2026-12-21"}
    listings.start("Q0001", platform="ebay", buyer_shipping="0", **listed)
    assert _figure(store, "You would earn").amount == "USD 55.00"

    listings.edit("L000001", url="", buyer_shipping="", note="", listed_on="2026-12-21")
    earn = _figure(store, "You would earn")
    assert (earn.missing, earn.note) == ("Not known yet", "Needs shipping the buyer pays")
    assert earn.path == "/inventory/Q0001/listings/L000001"


def test_every_unknown_part_of_an_estimate_leads_to_the_page_that_asks_for_it(store):
    """The listing only asks for its own shipping. The Pricing page asks for everything else."""
    _add(store)
    plan = {"asking_price": "700", "fee_rate_percent": "10", "fixed_fee": "0", "other_costs": "0"}
    ItemPricing(store).save("Q0001", parse_pricing(plan))
    listed = {"asking_price": "700", "listed_on": "2026-12-21"}
    MarketplaceListings(store).start("Q0001", platform="ebay", **listed)

    earn = _figure(store, "You would earn")
    assert earn.note == "Needs shipping the buyer pays and shipping you pay"
    assert earn.path == "/inventory/Q0001/pricing"


def test_a_price_that_leaves_nothing_is_no_loss(store):
    _add(store)
    free = {"fee_rate_percent": "0", "fixed_fee": "0", "shipping_cost": "0", **NO_EXTRAS}
    ItemPricing(store).save("Q0001", parse_pricing({"asking_price": "560", **free}))

    earn = _figure(store, "You would earn")
    assert (earn.amount, earn.tone) == ("USD 0.00", "")


def test_every_place_where_it_is_listed_is_named(store):
    _add(store)
    places = (("ebay", "789.99"), ("mercari", "800"), ("facebook", "700"))
    for platform, price in places:
        MarketplaceListings(store).start(
            "Q0001", platform=platform, asking_price=price, listed_on="2026-12-20"
        )

    asked = _figure(store, "You ask")
    assert asked.amount == "USD 789.99"
    assert asked.note == (
        "On eBay, and USD 800.00 on Mercari and USD 700.00 on Facebook Marketplace"
    )
    assert _facts(store)[1].text == (
        "Listed on eBay for USD 789.99, on Mercari for USD 800.00, and on Facebook Marketplace "
        "for USD 700.00, for 2 days. No offer is waiting."
    )

    # Selling it on one of them leaves the others online.
    sold = _sell(store, "2026-12-21", "700", ALL_KNOWN)
    assert sold.sale_id == "S000001"
    assert _facts(store)[1].text == (
        "This item is sold, but still listed on eBay, Mercari, and Facebook Marketplace. End what "
        "is online there, before somebody buys it."
    )


def test_what_was_paid_says_which_way_later_costs_and_refunds_moved_it(store):
    _add(store)
    assert _figure(store, "You paid").note == "Everything recorded so far"

    ledger = CostLedger(store)
    ledger.add_expense("Q0001", category="rebate", amount="25", incurred_on="2026-12-20")
    paid = _figure(store, "You paid")
    assert (paid.amount, paid.note) == ("USD 535.00", "USD 560.00 less what you got back")

    ledger.add_expense("Q0001", category="repair", amount="40", incurred_on="2026-12-21")
    paid = _figure(store, "You paid")
    assert (paid.amount, paid.note) == ("USD 575.00", "USD 600.00 less what you got back")

    ledger.void_expense("E000001")
    paid = _figure(store, "You paid")
    assert (paid.amount, paid.note) == ("USD 600.00", "USD 560.00 plus what was added to it")


def test_sending_it_back_belongs_to_what_was_paid(store):
    _add(store)
    archive_item(store, "Q0001", reason="sent_back", refund="600", return_shipping="14.30")
    paid = _figure(store, "You paid")
    assert (paid.amount, paid.note) == ("USD 574.30", "More than that came back")


def test_a_price_below_cost_is_worded_as_a_loss(store):
    _add(store)
    ItemPricing(store).save(
        "Q0001",
        parse_pricing(
            {
                "asking_price": "500",
                "fee_rate_percent": "0",
                "fixed_fee": "0",
                "shipping_cost": "0",
                **NO_EXTRAS,
            }
        ),
    )
    lose = _figure(store, "You would lose")
    assert (lose.amount, lose.tone) == ("USD 60.00", "loss")
    assert lose.note == "Estimated, after fees and shipping"

    # What is still unknown can only make a loss bigger.
    CostLedger(store).set_purchase_costs(
        "Q0001", parse_purchase_costs(price="560", all_in=False, tax="", shipping="0")
    )
    assert _figure(store, "You would lose").note == "At least. Still unknown: purchase tax"


def test_what_was_lost_with_an_item_is_at_least_its_known_cost(store):
    _add(store)
    CostLedger(store).set_purchase_costs(
        "Q0001", parse_purchase_costs(price="560", all_in=False, tax="", shipping="0")
    )
    archive_item(store, "Q0001", reason="lost")
    lost = _figure(store, "You lost")
    assert (lost.amount, lost.note) == ("USD 560.00", "At least. Still unknown: purchase tax")

    CostLedger(store).set_purchase_costs("Q0001", parse_purchase_costs(price="560", all_in=True))
    assert _figure(store, "You lost").note == "What it had cost"


def test_an_old_value_asks_to_be_checked_again(store):
    _add(store, acquired_on="2026-05-01")
    ItemValues(store).set_own("Q0001", value="775", valued_on="2026-06-01", low="700", high="820")
    worth = _figure(store, "It is worth about")
    assert worth.note == (
        "Between USD 700.00 and USD 820.00. Your own judgment, 2026-06-01. "
        "204 days old, so check it again"
    )


@pytest.mark.parametrize(("days", "is_old"), [(90, False), (91, True)])
def test_a_value_is_old_here_when_it_is_old_everywhere(store, days, is_old):
    _add(store, acquired_on="2026-05-01")
    value = ItemValues(store).set_own("Q0001", value="775", valued_on=TODAY - timedelta(days=days))
    assert ("check it again" in _figure(store, "It is worth about").note) is is_old
    assert is_stale(value, TODAY) is is_old


def test_a_sold_item_shows_its_result_and_whether_it_is_final(store):
    _add(store, acquired_on="2026-11-02")
    ManualSales(store).record(
        "Q0001",
        parse_sale_facts(
            {
                "marketplace": "local",
                "sold_on": "2026-12-01",
                "price": "700",
                "buyer_shipping": "0",
            },
            now=store.now(),
        ),
        parse_selling_costs({"fees": "0", "shipping_cost": "0", "nothing_else": "yes"}),
    )
    earned = _figure(store, "You earned")
    assert (earned.amount, earned.tone) == ("USD 140.00", "profit")
    assert earned.note == "Final, every cost is confirmed"

    _add(store, title="Cooler", acquired_on="2026-11-02")
    ManualSales(store).record(
        "Q0002",
        parse_sale_facts(
            {"marketplace": "ebay", "sold_on": "2026-12-01", "price": "500", "buyer_shipping": "0"},
            now=store.now(),
        ),
        parse_selling_costs({"fees": "", "shipping_cost": "12"}),
    )
    lost = _figure(store, "You lost", "Q0002")
    assert (lost.amount, lost.tone) == ("USD 72.00", "provisional")
    assert "marketplace fees" in _figure(store, "Selling it cost you", "Q0002").note


@pytest.mark.parametrize(
    ("price", "fees", "amount", "tone", "note"),
    [
        ("560.50", "0", "USD 0.50", "profit", "Final, every cost is confirmed"),
        ("560", "0", "USD 0.00", "", "Final, every cost is confirmed"),
        ("560.50", "", "USD 0.50", "provisional", "Provisional, at most. Some costs are unknown"),
    ],
)
def test_a_sale_that_leaves_next_to_nothing_is_no_loss(store, price, fees, amount, tone, note):
    _add(store, acquired_on="2026-11-02")
    _sell(store, "2026-12-01", price, {"fees": fees, "shipping_cost": "0", "nothing_else": "yes"})
    earned = _figure(store, "You earned")
    assert (earned.amount, earned.tone, earned.note) == (amount, tone, note)


def test_a_sale_without_costs_is_not_called_unknown(store):
    _add(store, acquired_on="2026-11-02")
    _sell(store, "2026-12-01", "700", {"fees": "0", "shipping_cost": "0", "nothing_else": "yes"})
    cost = _figure(store, "Selling it cost you")
    assert (cost.amount, cost.note) == ("USD 0.00", "Fees, shipping, and refunds")


def test_selling_costs_that_nobody_recorded_are_unknown_and_not_zero(store):
    _add(store, acquired_on="2026-11-02")
    facts = {
        "marketplace": "facebook",
        "sold_on": "2026-12-01",
        "price": "700",
        "buyer_shipping": "0",
    }
    ManualSales(store).record(
        "Q0001",
        parse_sale_facts(facts, now=store.now()),
        parse_selling_costs({"fees": "", "shipping_cost": ""}),
    )
    cost = _figure(store, "Selling it cost you")
    assert (cost.amount, cost.missing) == ("", "Unknown")
    assert cost.note.startswith("Still unknown: marketplace fees")


@pytest.mark.parametrize(
    ("costs", "question", "amount", "note"),
    [
        (
            {"fees": "40", "shipping_cost": "10", "fee_credit": "8", "nothing_else": "yes"},
            "Selling it cost you",
            "USD 42.00",
            "Fees, shipping, and refunds",
        ),
        (
            {"fees": "40", "shipping_cost": ""},
            "Selling it cost you",
            "USD 40.00",
            "Without shipping you paid, refunds, and other costs and credits, still unknown",
        ),
    ],
)
def test_what_selling_cost_counts_what_came_back(store, costs, question, amount, note):
    _add(store, acquired_on="2026-11-02")
    _sell(store, "2026-12-01", "700", costs)
    cost = _figure(store, question)
    assert (cost.amount, cost.note, cost.missing) == (amount, note, "")


def test_more_credit_than_costs_is_never_a_negative_cost(store):
    """A marketplace can give back more than it charged, such as for a parcel that it lost."""
    _add(store, acquired_on="2026-11-02")
    sale = _sell(store, "2026-12-01", "700", {"fees": "", "shipping_cost": "5"})
    credit = {"category": "other_adjustment", "effect": "increase", "amount": Decimal("25.00")}
    store.add_sale_cost(sale.sale_id, **credit)

    came = _figure(store, "Selling it brought you")
    assert came.amount == "USD 20.00"
    assert (
        came.note == "Without marketplace fees, refunds, and other costs and credits, still unknown"
    )

    for category in RECONCILIATION_CATEGORIES:
        store.set_reconciliation_confirmation(sale.sale_id, category, confirmed=True)
    came = _figure(store, "Selling it brought you")
    assert (came.amount, came.note) == ("USD 20.00", "You were credited more than it cost")


def test_a_sale_in_another_currency_shows_no_profit(store):
    _add(store, acquired_on="2026-11-02")
    store.update("Q0001", marketplace="ebay", marketplace_sku="Q0001")
    store.import_sale(
        inventory_id="Q0001",
        marketplace="ebay",
        external_order_id="made-up-order",
        external_line_item_id="1",
        marketplace_sku="Q0001",
        quantity=1,
        gross_amount=Decimal("700.00"),
        currency="CAD",
        sold_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
    )
    earned = _figure(store, "You earned")
    assert (earned.missing, earned.note) == ("No result", "Flipper does not convert CAD")
    no_result = "Sold in CAD. Flipper converts nothing, so this sale has no result."
    unknown = "marketplace fees, shipping you paid, refunds, other costs and credits"
    assert _facts(store)[1].text == f"{no_result} Still unknown: {unknown}."

    # Nobody is told to enter a price for the sake of a profit that never comes.
    CostLedger(store).set_purchase_costs("Q0001", PurchaseCosts(None))
    assert _figure(store, "You earned").note == "Flipper does not convert CAD"
    assert _figure(store, "You paid").note == "Still unknown: purchase price"
    assert _facts(store)[1].text == f"{no_result} Still unknown: purchase price, {unknown}."
    for category in RECONCILIATION_CATEGORIES:
        store.set_reconciliation_confirmation("S000001", category, confirmed=True)
    stop_asking_about_sale(store, "S000001")
    assert _facts(store)[1].text == no_result


def test_a_price_that_was_given_up_is_not_asked_for(store):
    _add(store, price="")
    assert _figure(store, "You paid").note == "Add the price to see any profit"
    stop_asking(store, "Q0001")
    assert _figure(store, "You paid").note == "You will never know the price"

    _sell(store, "2026-12-05", "700", ALL_KNOWN)
    earned = _figure(store, "You earned")
    assert (earned.missing, earned.note) == ("No result", "You will never know what you paid")
    row = load_item_sales(store, store.get("Q0001")).current
    never = "No result, because you will never know what you paid for the item."
    assert result_in_words(row) == never
    ask_again(store, "Q0001")
    earned = _figure(store, "You earned")
    assert (earned.missing, earned.note) == ("Not known yet", "Needs what you paid")
    row = load_item_sales(store, store.get("Q0001")).current
    assert result_in_words(row) == "No result until you enter what you paid for the item."

    lost = archive_item(store, _add(store, price=""), reason="lost")
    assert cost_when_it_left(lost) == "How much you lost is unknown until you enter what you paid."
    assert _figure(store, "You lost", "Q0002").note == "Needs what you paid"
    stop_asking(store, lost.inventory_id)
    assert _figure(store, "You lost", "Q0002").note == "You will never know what you paid"
    assert cost_when_it_left(store.get(lost.inventory_id)) == (
        "How much you lost stays unknown, because you will never know what you paid."
    )


ALL_KNOWN = {"fees": "10", "shipping_cost": "0", "nothing_else": "yes"}
REFUNDED = {"refund": "700", "fee_credit": "8", "return_shipping": "11.70"}


def _sell(store, day, price, costs, number="Q0001"):
    facts = {"marketplace": "local", "sold_on": day, "price": price, "buyer_shipping": "0"}
    return ManualSales(store).record(
        number, parse_sale_facts(facts, now=store.now()), parse_selling_costs(costs)
    )


def _take_back(store, sale, facts):
    SaleCorrections(store).record_return(
        sale.sale_id,
        parse_return_facts({"returned_on": "2026-12-05", **facts}, now=store.now()),
    )


@pytest.mark.parametrize(
    ("first", "refund", "again", "said"),
    [
        (
            ALL_KNOWN,
            REFUNDED,
            {**ALL_KNOWN, "fees": "5"},
            ("Over both sales you lost", "USD 78.70", "loss", "S000001 came back and lost you"),
        ),
        (
            ALL_KNOWN,
            {**REFUNDED, "refund": "400"},
            {**ALL_KNOWN, "fees": "5"},
            (
                "Over both sales you earned",
                "USD 221.30",
                "profit",
                "S000001 came back and earned you USD 286.30",
            ),
        ),
        (
            ALL_KNOWN,
            REFUNDED,
            {"fees": "5"},
            (
                "Over both sales you lost",
                "USD 78.70",
                "provisional",
                "Provisional, at least. S000001 came back and lost you USD 13.70",
            ),
        ),
        (
            ALL_KNOWN,
            {"refund": "700"},
            {**ALL_KNOWN, "fees": "5"},
            (
                "Over both sales you lost",
                "USD 75.00",
                "provisional",
                "Provisional, so far. S000001 came back and lost you USD 10.00 so far",
            ),
        ),
        (
            ALL_KNOWN,
            {},
            ALL_KNOWN,
            ("Over both sales", "", "", "S000001 has no result yet"),
        ),
    ],
)
def test_an_item_that_came_back_says_what_all_its_sales_earned(store, first, refund, again, said):
    """Each sale has its own result, and none of them is what the item earned."""
    _add(store, acquired_on="2026-11-02")
    _take_back(store, _sell(store, "2026-12-01", "700", first), refund)
    _sell(store, "2026-12-10", "500", again)
    figures, _step = _facts(store)
    question, amount, tone, note = said
    assert len(figures) == 5
    assert (figures[-1].question, figures[-1].amount, figures[-1].tone) == (question, amount, tone)
    assert figures[-1].note.startswith(note)
    assert figures[-1].path == "/inventory/Q0001/selling"
    assert figures[-2].question == "You lost"  # the last sale alone


def test_what_a_returned_sale_cost_is_shown_while_the_item_is_in_stock(store):
    _add(store, acquired_on="2026-11-02")
    _take_back(store, _sell(store, "2026-12-01", "700", ALL_KNOWN), REFUNDED)
    lost = _figure(store, "The returned sale lost you")
    assert (lost.amount, lost.tone, lost.note) == (
        "USD 13.70",
        "loss",
        "S000001. The other figures leave it out",
    )
    # A sale that never happened is none.
    second = _sell(store, "2026-12-10", "500", ALL_KNOWN)
    SaleCorrections(store).void(second.sale_id, reason="Mistake")
    assert _figure(store, "The returned sale lost you").amount == "USD 13.70"

    _take_back(store, _sell(store, "2026-12-05", "600", ALL_KNOWN), {**REFUNDED, "refund": "600"})
    both = _figure(store, "The returned sales lost you")
    assert (both.amount, both.note) == (
        "USD 27.40",
        "S000001 and S000003. The other figures leave them out",
    )


def test_sales_without_a_result_are_named_and_said_to_be_final_or_not(store):
    """A refund can still be entered. What Flipper never converts will never have a result."""
    _add(store, acquired_on="2026-11-02")
    store.update("Q0001", marketplace="ebay", marketplace_sku="Q0001")
    _take_back(store, _sell(store, "2026-12-01", "700", ALL_KNOWN), REFUNDED)
    store.import_sale(
        inventory_id="Q0001",
        marketplace="ebay",
        external_order_id="made-up-order",
        external_line_item_id="1",
        marketplace_sku="Q0001",
        quantity=1,
        gross_amount=Decimal("700.00"),
        currency="CAD",
        sold_at=datetime(2026, 12, 10, tzinfo=timezone.utc),
    )
    over_both = _figure(store, "Over both sales")
    assert (over_both.amount, over_both.missing) == ("", "No result")
    assert over_both.note == "S000002 has no result"
    row = load_item_sales(store, store.get("Q0001")).current
    assert result_in_words(row) == "No result, because Flipper does not convert CAD."

    # A second return without its refund still waits for something.
    _add(store, title="Cooler", acquired_on="2026-11-02")
    _take_back(store, _sell(store, "2026-12-01", "60", ALL_KNOWN, "Q0002"), {})
    waits = _figure(store, "The returned sale", "Q0002")
    assert (waits.missing, waits.note) == ("Not known yet", "S000003 has no result yet")
    _take_back(store, _sell(store, "2026-12-05", "60", ALL_KNOWN, "Q0002"), {})
    waits = _figure(store, "The returned sales", "Q0002")
    assert waits.note == "S000003 and S000004 have no result yet"


def test_an_item_that_was_lost_after_it_came_back_adds_both_losses(store):
    _add(store, acquired_on="2026-11-02")
    _take_back(store, _sell(store, "2026-12-01", "700", ALL_KNOWN), REFUNDED)
    archive_item(store, "Q0001", reason="lost")
    in_all = _figure(store, "With its returned sale you lost")
    assert (in_all.amount, in_all.tone) == ("USD 573.70", "loss")
    assert _figure(store, "You lost").amount == "USD 560.00"

    # What was kept is no loss, but the returned sale still is one.
    _add(store, title="Kept", acquired_on="2026-11-02")
    _take_back(store, _sell(store, "2026-12-01", "700", ALL_KNOWN, "Q0002"), REFUNDED)
    archive_item(store, "Q0002", reason="kept")
    assert _figure(store, "The returned sale lost you", "Q0002").amount == "USD 13.70"


@pytest.mark.parametrize(
    ("given_up", "missing", "note"),
    [
        (False, "Not known yet", "Needs what you paid"),
        (True, "No result", "You will never know what you paid"),
    ],
)
def test_a_loss_after_a_return_needs_what_was_paid(store, given_up, missing, note):
    """The refund is settled, so the sale has a result. Only the price of the item is missing."""
    _add(store, price="", all_in="", acquired_on="2026-11-02")
    _take_back(store, _sell(store, "2026-12-01", "700", ALL_KNOWN), REFUNDED)
    archive_item(store, "Q0001", reason="lost")
    if given_up:
        stop_asking(store, "Q0001")
    in_all = _figure(store, "With its returned sale")
    assert (in_all.amount, in_all.missing, in_all.note) == ("", missing, note)
    assert in_all.path == "/inventory/Q0001/costs"


def test_something_that_was_never_sold_has_no_result(store):
    _add(store)
    assert load_item_sales(store, store.get("Q0001")).result is None


def test_two_sales_that_both_count_are_never_added_up(store):
    """The cost of the item would count twice. The page asks to put the sales right instead."""
    _add(store, acquired_on="2026-11-02")
    _take_back(store, _sell(store, "2026-12-01", "700", ALL_KNOWN), REFUNDED)
    _sell(store, "2026-12-10", "500", ALL_KNOWN)
    with store.transaction() as connection:
        connection.execute("DELETE FROM sale_returns")
    figures, _step = _facts(store)
    assert [figure.question for figure in figures] == [
        "You paid",
        "It sold for",
        "Selling it cost you",
        "You lost",
    ]
    assert load_item_sales(store, store.get("Q0001")).result is None


@pytest.mark.parametrize(
    ("reason", "said"),
    [
        ("lost", ("You lost", "USD 560.00", "What it had cost")),
        ("disposed", ("You lost", "USD 560.00", "What it had cost")),
        ("sent_back", ("You lost", "USD 560.00", "What was not refunded")),
        ("kept", ("Counted as a loss", "No", "You kept it, so its cost is in no result")),
        ("split", ("Counted as a loss", "No", "Its cost belongs to its parts now")),
        ("other", ("Counted as a loss", "No", "Its cost is in no result")),
        ("entered_in_error", None),
    ],
)
def test_only_a_write_off_counts_as_a_loss(store, reason, said):
    _add(store)
    archive_item(store, "Q0001", reason=reason, refund="0", left_on="2026-12-20")
    (_paid, left, *cost), step = _facts(store)
    assert (left.question, left.amount) == ("It left your stock", "2026-12-20")
    assert [(figure.question, figure.amount, figure.note) for figure in cost] == (
        [said] * bool(said)
    )
    assert step.actions == ()


@pytest.mark.parametrize(
    ("refund", "tax", "said"),
    [
        ("500", "0", ("You lost", "USD 60.00", "What was not refunded")),
        ("560", "0", ("You lost", "USD 0.00", "What was not refunded")),
        ("565", "0", ("You gained", "USD 5.00", "More came back than it had cost")),
        ("560", "", ("You lost", "USD 0.00", "At least. Still unknown: purchase tax")),
        ("565", "", ("You gained", "USD 5.00", "At most. Still unknown: purchase tax")),
    ],
)
def test_a_refund_from_the_seller_takes_off_what_was_lost(store, refund, tax, said):
    _add(store)
    CostLedger(store).set_purchase_costs(
        "Q0001", parse_purchase_costs(price="560", all_in=False, tax=tax, shipping="0")
    )
    archive_item(store, "Q0001", reason="sent_back", refund=refund)
    (_paid, _left, lost), _step = _facts(store)
    assert (lost.question, lost.amount, lost.note) == said


def test_getting_everything_back_is_no_loss(store):
    _add(store)
    archive_item(store, "Q0001", reason="sent_back", refund="560")
    lost = _figure(store, "You lost")
    assert (lost.amount, lost.tone) == ("USD 0.00", "")


@pytest.mark.parametrize(
    ("refund", "tax", "paid", "told"),
    [
        ("559.50", "0", ("USD 0.50", "USD 560.00 less what you got back"), "You lost USD 0.50."),
        ("560", "0", ("USD 0.00", "USD 560.00 less what you got back"), "You lost nothing."),
        ("565", "0", ("USD 560.00", "More than that came back"), "You gained USD 5.00."),
        ("590", "24.80", ("USD 584.80", "More than that came back"), "You gained USD 5.20."),
        ("560", "", ("USD 0.00", "Still unknown: purchase tax"), "You lost the purchase tax."),
        ("565", "", ("USD 560.00", "Still unknown: purchase tax"), "You gained at most USD 5.00."),
    ],
)
def test_nobody_pays_less_than_nothing(store, refund, tax, paid, told):
    _add(store)
    CostLedger(store).set_purchase_costs(
        "Q0001", parse_purchase_costs(price="560", all_in=False, tax=tax, shipping="0")
    )
    record = archive_item(store, "Q0001", reason="sent_back", refund=refund)
    figure = _figure(store, "You paid")
    assert (figure.amount, figure.note) == paid
    assert cost_when_it_left(record) == told


def test_an_item_without_a_recorded_reason_is_no_loss(store):
    _add(store)
    store.transition_status("Q0001", "archived")
    (_paid, left, cost), _step = _facts(store)
    assert (left.amount, left.note, left.missing) == (
        "",
        "Reason not recorded",
        "Date not recorded",
    )
    assert (cost.amount, cost.note) == (
        "No",
        "No reason is recorded, so its cost is in no result",
    )


def test_another_unit_shares_the_product_and_nothing_about_its_own_state():
    model = parse_details(
        {
            "category": "ssd",
            "brand": "Samsung",
            "model": "9100 PRO",
            "part_number": "MZ-VAP2T0",
            "attr:capacity_gb": "2 TB",
            "attr:health_percent": "97",
            "condition": "used_tested",
            "included:Heatsink": "on",
            "warranty_status": "active",
        }
    )
    unit = parse_details({"category": "ssd", "condition": "new"})

    copy = same_product(model, unit)
    assert (copy.brand, copy.model, copy.part_number) == ("Samsung", "9100 PRO", "MZ-VAP2T0")
    assert "capacity_gb" in copy.attributes and "health_percent" not in copy.attributes
    assert (copy.condition, copy.included, copy.warranty_status) == ("new", (), None)
    assert same_product(None, unit) == unit
    assert same_product(model, parse_details({"category": "cpu"})).brand == ""


def test_a_submitted_form_leads_to_the_same_page_and_is_forgotten_in_time():
    forms = SubmittedForms()
    sent = {"form_token": forms.new_token(), "amount": "10", "note": ""}
    assert forms.earlier(sent) is None

    answer = forms.remember(sent, redirect("/inventory/Q0001/costs#added", message="Saved."))
    assert said(answer) == "Saved."
    again = forms.earlier(dict(reversed(sent.items())))
    assert (again.status_code, again.headers["location"]) == (303, answer.headers["location"])
    for changed in ({"amount": "25"}, {"note": "10"}, {"form_token": forms.new_token()}):
        assert forms.earlier(sent | changed) is None

    del sent["form_token"]
    forms.remember(sent, answer)
    assert forms.earlier(sent) is None, "a form without a token is never taken for another one"
    sent["form_token"] = forms.new_token()
    forms.remember(sent, answer)
    for _ in range(SubmittedForms.LIMIT):
        assert forms.earlier(sent) is not None
        forms.remember({"form_token": forms.new_token()}, answer)
    assert forms.earlier(sent) is None


def test_the_cost_of_an_item_includes_what_was_added_to_it(store):
    _add(store)
    CostLedger(store).add_expense(
        "Q0001", category="repair", amount="12.40", incurred_on="2026-12-03"
    )
    paid = _figure(store, "You paid")
    assert paid.amount == "USD 572.40"
    assert paid.note == "USD 560.00 plus what was added to it"
    assert store.get("Q0001").cost_basis.recorded == Decimal("572.40")
