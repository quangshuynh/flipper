"""Working out what to ask for an item, and keeping the fees behind it, in the browser."""

import html
import re
from datetime import datetime, timezone

import pytest

from inventory.archive import archive_item
from inventory.costs import CostLedger
from inventory.details import ItemDetailsRepository, parse_details
from inventory.store import InventoryStore
from marketplace.fee_profiles import FeeProfiles, parse_profile
from marketplace.fees import FEE_PRESETS
from marketplace.listings import MarketplaceListings
from marketplace.offers import Offers
from marketplace.price_ladder import price_ladder
from marketplace.pricing import ItemPricing, parse_pricing
from research.values import ItemValues
from sales.recording import ManualSales, parse_sale_facts, parse_selling_costs
from tests.test_item_pages import _add, _follow, _press, _text, _token
from tests.web_client import local_client
from web.app import app

PRICING = "/inventory/Q0001/pricing"
TODAY = datetime.now(timezone.utc).date().isoformat()
# 10 % and nothing else, so every result can be checked in the head.
TEN_PERCENT = {
    "fee_rate_percent": "10",
    "fixed_fee": "0",
    "buyer_shipping": "0",
    "shipping_cost": "10",
    "other_costs": "0",
}
FEES = {
    "name": "Test market",
    "platform": "mercari",
    "percent": "10",
    "fixed": "0.50",
    "minimum": "0",
    "promoted": "0",
    "payment_percent": "0",
    "payment_fixed": "0",
    "on_buyer_shipping": "yes",
}


@pytest.fixture
def browser(monkeypatch, tmp_path):
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "pricing.db"))
    return local_client(app, follow_redirects=False)


@pytest.fixture
def store(browser, tmp_path):
    return InventoryStore(tmp_path / "pricing.db")


def _plan(store, number="Q0001", **fields):
    return ItemPricing(store).save(number, parse_pricing({**TEN_PERCENT, **fields}))


def _ladder(page) -> dict[str, list[str]]:
    """The table as a person reads it: the name of each price and the cells beside it."""
    body = page.text.partition("<tbody>")[2].partition("</tbody>")[0]
    rows = {}
    for row in re.findall(r"<tr.*?</tr>", body, re.DOTALL):
        cells = re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row, re.DOTALL)
        texts = [" ".join(html.unescape(re.sub(r"<[^>]+>", " ", cell)).split()) for cell in cells]
        rows[texts[0]] = texts[1:]
    return rows


def _receipt(page) -> str:
    return _text(page).partition("At USD")[2].partition("What each price")[0]


# The page of an item


def test_a_new_plan_shows_every_price_from_lowest_to_highest(browser, store):
    _add(store, paid="80")

    saved = _press(
        browser,
        PRICING,
        **TEN_PERCENT,
        asking_price="150",
        minimum_offer="95",
        target_profit="30",
        target_roi="50",
    )
    page = _follow(browser, saved)

    assert "Pricing saved." in _text(page)
    rows = _ladder(page)
    assert list(rows.items()) == [
        # 100.00 less 10.00 fee and 10.00 shipping leaves the 80.00 it cost.
        ("Your lowest offer", ["USD 95.00", "USD 75.50", "USD 4.50 loss", "-5.6%"]),
        ("Break even", ["USD 100.00", "USD 80.00", "Breaks even", "0.0%"]),
        ("To earn USD 30.00", ["USD 133.33", "USD 110.00", "USD 30.00", "37.5%"]),
        ("To earn 50% on its cost", ["USD 144.44", "USD 120.00", "USD 40.00", "50.0%"]),
        ("Your asking price", ["USD 150.00", "USD 125.00", "USD 45.00", "56.2%"]),
    ]
    assert (
        "Price USD 150.00 Marketplace fee USD -15.00 Shipping you pay USD -10.00 "
        "You receive USD 125.00 It cost you USD -80.00 Profit USD 45.00 56.2% of what it cost you."
    ) in _receipt(page)


def test_unknown_assumptions_are_named_and_never_treated_as_zero(browser, store):
    _add(store, paid="80")

    page = _follow(browser, _press(browser, PRICING, asking_price="150", buyer_shipping="0"))

    text = _text(page)
    assert (
        "It still needs selling fees, shipping you pay, and other selling costs, "
        "which you can enter below." in text
    )
    assert _ladder(page) == {"Your asking price": ["USD 150.00", "Unknown", "Unknown", "Unknown"]}
    assert "Marketplace fee Unknown Shipping you pay Unknown" in _receipt(page)
    assert "Profit Unknown" in _receipt(page)


def test_without_a_purchase_price_the_proceeds_are_known_but_the_profit_is_not(browser, store):
    _add(store)
    _plan(store, asking_price="150")

    page = browser.get(PRICING)

    assert _ladder(page) == {
        "Your asking price": ["USD 150.00", "USD 125.00", "Unknown", "Unknown"]
    }
    assert "It still needs what you paid" in _text(page)
    assert "It cost you Unknown Profit Unknown" in _receipt(page)


def test_a_cost_that_is_still_unknown_turns_results_into_limits(browser, store):
    _add(store, price="80")
    _plan(store, asking_price="150", minimum_offer="90")

    page = browser.get(PRICING)

    rows = _ladder(page)
    assert rows["Break even"][0] == "at least USD 100.00"
    assert rows["Your asking price"][2:] == ["at most USD 45.00", "at most 56.2%"]
    assert rows["Your lowest offer"][2:] == ["at least USD 9.00 loss", "-11.2% or lower"]
    receipt = _receipt(page)
    assert "It cost you, so far known USD -80.00 Profit, at most USD 45.00" in receipt
    assert "At most 56.2% of what it cost you." in receipt
    assert "Not counted, because unknown: purchase tax, shipping to you." in receipt


def test_offers_listings_and_the_value_stand_between_the_targets(browser, store):
    _add(store, paid="80")
    _plan(store, asking_price="150")
    listing = MarketplaceListings(store).start(
        "Q0001", platform="ebay", asking_price="140", buyer_shipping="0", listed_on=TODAY
    )
    Offers(store).receive("Q0001", amount="110", received_on=TODAY, listing_id=listing.listing_id)
    refused = Offers(store).receive("Q0001", amount="50", received_on=TODAY, platform="mercari")
    Offers(store).decide(refused.offer_id, "declined", decided_on=TODAY)
    ItemValues(store).set_own("Q0001", value="135", valued_on=TODAY)

    page = browser.get(PRICING)

    assert list(_ladder(page)) == [
        "Break even",
        f"Offer on eBay, {TODAY}",
        "What it is worth",
        "You ask on eBay",
        "Your planned price",
    ]
    # The receipt follows what buyers see, not the plan.
    assert _receipt(page).startswith(" 140.00 You ask on eBay.")


def test_a_target_stands_before_other_prices_that_are_the_same(browser, store):
    _add(store, paid="80")
    _plan(store, asking_price="100", minimum_offer="100")
    MarketplaceListings(store).start(
        "Q0001", platform="ebay", asking_price="100", buyer_shipping="0", listed_on=TODAY
    )
    # 100.00 - 10.00 of fees - 10.00 of shipping is what the item cost.
    rows = ["Break even", "You ask on eBay", "Your lowest offer"]
    assert list(_ladder(browser.get(PRICING))) == rows


def test_a_value_stands_for_the_price_that_is_left_after_the_shipping(browser, store):
    _add(store, paid="80")
    _plan(store, asking_price="185", buyer_shipping="15")
    ItemValues(store).set_own("Q0001", value="200", valued_on=TODAY)

    rows = _ladder(browser.get(PRICING))

    # Whoever pays 185.00 and 15.00 for shipping pays the 200.00 that it is worth.
    assert rows["What it is worth USD 200.00 with shipping"] == rows["Your asking price"]
    assert rows["Your asking price"] == ["USD 185.00", "USD 170.00", "USD 90.00", "112.5%"]

    _plan(store, buyer_shipping="15")
    receipt = _receipt(browser.get(PRICING))
    assert receipt.startswith(" 185.00 What it is worth, USD 200.00 with shipping.")
    assert "Price USD 185.00 Shipping the buyer pays USD 15.00" in receipt

    _plan(store, asking_price="185", buyer_shipping="0")
    assert _ladder(browser.get(PRICING))["What it is worth"][0] == "USD 200.00"

    # Nothing is left for the item itself, so there is no price to show.
    _plan(store, asking_price="185", buyer_shipping="200")
    assert list(_ladder(browser.get(PRICING))) == ["Break even", "Your asking price"]


def test_a_value_for_another_condition_is_no_price_to_sell_at(browser, store):
    _add(store, paid="230")
    details = ItemDetailsRepository(store)
    details.save("Q0001", parse_details({"category": "cpu", "condition": "used_tested"}))
    _plan(store, asking_price="360")
    ItemValues(store).set_own("Q0001", value="340", valued_on=TODAY)
    assert _ladder(browser.get(PRICING))["What it is worth"][0] == "USD 340.00"

    details.save("Q0001", parse_details({"category": "cpu", "condition": "for_parts"}))

    page = browser.get(PRICING)
    assert "What it is worth" not in _ladder(page)
    assert (
        "USD 340.00 was for a tested one, so there is no line for what it is worth. Find its value"
        in _text(page)
    )
    assert '<a href="/inventory/Q0001/research">Find its value</a>' in page.text


def test_a_value_has_no_price_while_the_shipping_is_unknown(browser, store):
    _add(store, paid="80")
    _plan(store, asking_price="150", buyer_shipping="")
    ItemValues(store).set_own("Q0001", value="200", valued_on=TODAY)
    said = (
        "It is worth USD 200.00 with shipping. Which price that leaves depends on the shipping "
        "the buyer pays, and that is still unknown."
    )

    page = browser.get(PRICING)

    assert list(_ladder(page)) == ["Your asking price"]
    assert said in _text(page)

    _plan(store, buyer_shipping="")
    text = _text(browser.get(PRICING))
    assert f"to see fees, shipping, and profit line by line. {said}" in text


def test_prices_on_other_marketplaces_use_the_fees_of_those_marketplaces(browser, store):
    profiles = FeeProfiles(store)
    ebay, paypal = (
        profiles.from_preset("ebay_no_store"),
        profiles.from_preset("hardwareswap_paypal"),
    )
    _add(store, paid="80")
    _plan(store, asking_price="150", fee_profile=str(ebay.internal_id))
    for platform, price in (("ebay", "150"), ("hardwareswap", "140"), ("mercari", "145")):
        MarketplaceListings(store).start(
            "Q0001", platform=platform, asking_price=price, buyer_shipping="0", listed_on=TODAY
        )
    Offers(store).receive("Q0001", amount="100", received_on=TODAY, platform="hardwareswap")

    page = browser.get(PRICING)

    rows = _ladder(page)
    # 2.99 % of what the buyer pays, and the 10.00 for shipping.
    offer = f"Offer on r/hardwareswap, {TODAY} With your “{paypal.name}” fees"
    assert rows[offer][1:3] == ["USD 87.01", "USD 7.01"]
    assert rows[f"You ask on r/hardwareswap With your “{paypal.name}” fees"][1] == "USD 125.81"
    # Nothing is known about Mercari, so nothing is claimed.
    unknown = rows["You ask on Mercari No fees are set up for Mercari"]
    assert unknown == ["USD 145.00", "Unknown", "Unknown", "Unknown"]
    assert "You ask on eBay" in rows and "With your" not in _receipt(page)


def test_the_receipt_says_when_the_fees_of_its_marketplace_are_missing(browser, store):
    profiles = FeeProfiles(store)
    ebay = profiles.from_preset("ebay_no_store")
    _add(store, paid="80")
    _plan(store, asking_price="150", fee_profile=str(ebay.internal_id))
    MarketplaceListings(store).start(
        "Q0001", platform="Shop next door", asking_price="140", buyer_shipping="0", listed_on=TODAY
    )

    page = browser.get(PRICING)

    receipt = _receipt(page)
    assert "No fees are set up for Shop next door." in receipt
    assert "Still needed for the profit: selling fees. Add fees" in receipt
    assert 'href="/settings/fees">Add fees</a>' in page.text


def test_prices_through_a_listing_count_the_shipping_that_is_noted_with_it(browser, store):
    _add(store, paid="80")
    _plan(store, asking_price="150", buyer_shipping="20")
    listings, offers = MarketplaceListings(store), Offers(store)
    free = listings.start(
        "Q0001", platform="ebay", asking_price="150", buyer_shipping="0", listed_on=TODAY
    )
    silent = listings.start("Q0001", platform="mercari", asking_price="140", listed_on=TODAY)
    offers.receive("Q0001", amount="120", received_on=TODAY, listing_id=free.listing_id)
    offers.receive("Q0001", amount="110", received_on=TODAY, listing_id=silent.listing_id)
    offers.receive("Q0001", amount="100", received_on=TODAY, platform="local")

    page = browser.get(PRICING)

    rows = _ladder(page)
    # 10 % of what the buyer pays and 10.00 for the label, so nothing is left of free shipping.
    assert rows["You ask on eBay"][1:3] == ["USD 125.00", "USD 45.00"]
    assert rows[f"Offer on eBay, {TODAY}"][1:3] == ["USD 98.00", "USD 18.00"]
    assert "Price USD 150.00 Marketplace fee USD -15.00" in _receipt(page)
    # A price that no listing stands for uses what is planned: 20.00 more, less 10 % of it.
    assert rows[f"Offer on Local sale, {TODAY}"][1:3] == ["USD 98.00", "USD 18.00"]
    # Nobody noted what the buyer pays on Mercari, so nothing is claimed about it.
    for price, label in (("140", "You ask on Mercari"), ("110", f"Offer on Mercari, {TODAY}")):
        unknown = rows[f"{label} Shipping not noted for L000002"]
        assert unknown == [f"USD {price}.00", "Unknown", "Unknown", "Unknown"]
    assert '/listings/L000002#edit">L000002</a>' in page.text
    # Everything that the plan itself needs is there.
    assert "Flipper cannot work out the profit yet" not in _text(page)

    listings.end(free.listing_id, reason="ended", ended_on=TODAY)
    receipt = _receipt(browser.get(PRICING))
    assert receipt.startswith(" 140.00 You ask on Mercari.")
    assert (
        "Still needed for the profit: shipping the buyer pays. Note the shipping with the listing"
    ) in receipt


def test_a_rate_typed_for_one_item_counts_on_every_marketplace(browser, store):
    _add(store, paid="80")
    _plan(store, asking_price="150")
    Offers(store).receive("Q0001", amount="100", received_on=TODAY, platform="mercari")

    assert _ladder(browser.get(PRICING))[f"Offer on Mercari, {TODAY}"][2] == "Breaks even"


def test_the_profile_most_items_use_speaks_for_its_marketplace(store):
    profiles = FeeProfiles(store)
    rare = profiles.create(parse_profile({**FEES, "name": "Rare", "percent": "20"}))
    common = profiles.create(parse_profile({**FEES, "name": "Common"}))
    _add(store, paid="80")
    _add(store, "Ryzen 7 7700X", paid="150")
    ItemPricing(store).save("Q0002", parse_pricing({"fee_profile": str(common.internal_id)}))
    plan = ItemPricing(store).plan("Q0001")

    assert plan.on_marketplace("Mercari", profiles.list()).profile.name == "Common"
    assert plan.on_marketplace("ebay", profiles.list()).schedule is None
    chosen = ItemPricing(store).save("Q0001", parse_pricing({"fee_profile": str(rare.internal_id)}))
    assert chosen.on_marketplace("mercari", profiles.list()) is chosen


def test_another_price_can_be_tried_without_saving_it(browser, store):
    _add(store, paid="80")
    _plan(store, asking_price="150")

    page = browser.get(PRICING, params={"try": "120"})

    assert _ladder(page)["The price you entered"] == [
        "USD 120.00",
        "USD 98.00",
        "USD 18.00",
        "22.5%",
    ]
    assert _receipt(page).startswith(" 120.00 The price you entered.")
    assert ItemPricing(store).inputs("Q0001").asking_price_cents == 150_00

    wrong = browser.get(PRICING, params={"try": "cheap"})
    assert wrong.status_code == 400
    assert "Price to try must be a dollar amount" in _text(wrong)


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"asking_price": "100", "minimum_offer": "120"}, "Lowest offer cannot be more than"),
        ({"fixed_fee": ""}, "Enter both the fee rate and the fixed fee"),
        ({"fee_rate_percent": "120"}, "Fee rate must be at most 100%"),
        ({"target_profit": "lots"}, "Target profit must be a dollar amount"),
        ({"fee_profile": "published:nowhere"}, "Choose published fees from the list"),
        ({"fee_profile": "99"}, "The fee profile was not found"),
    ],
)
def test_a_mistake_keeps_the_form_and_stores_nothing(browser, store, changes, problem):
    _add(store, paid="80")

    page = _press(browser, PRICING, **{**TEN_PERCENT, "other_costs": "3.33", **changes})

    assert page.status_code == 400
    assert problem in _text(page)
    assert 'name="other_costs" value="3.33"' in page.text
    assert ItemPricing(store).inputs("Q0001").other_costs_cents == 0
    assert FeeProfiles(store).list() == []


def test_published_fees_are_copied_the_first_time_they_are_chosen(browser, store):
    _add(store, paid="80")
    _add(store, "Ryzen 7 7700X", paid="150")
    form = {**TEN_PERCENT, "asking_price": "200", "fee_profile": "published:mercari"}

    first = _follow(browser, _press(browser, PRICING, **form))
    again = _follow(browser, _press(browser, "/inventory/Q0002/pricing", **form))

    assert "Mercari is now one of your fee profiles." in _text(first)
    assert "About these fees" in _text(first) and "so the real fee may be higher" in _text(first)
    [profile] = FeeProfiles(store).list()
    assert profile.item_count == 2
    assert ItemPricing(store).plan("Q0002").profile == profile
    assert 'value="published:mercari"' not in again.text
    assert f'<option value="{profile.internal_id}" selected>Mercari</option>' in again.text


def test_the_history_shows_the_price_that_was_replaced(browser, store):
    _add(store, "RTX 4080", paid="400")
    for price in ("620", "599.99"):
        saved = _press(browser, PRICING, **TEN_PERCENT, asking_price=price)
        assert "Pricing saved." in _text(_follow(browser, saved))

    history = _text(browser.get("/inventory/Q0001/history"))
    assert "Pricing: asking price USD 599.99 (was USD 620.00)" in history
    assert "Pricing: asking price USD 620.00, fee rate 10%, fixed fee USD 0.00" in history
    assert "Undo this edit" not in history


def test_the_plan_of_a_sold_item_stays_readable_but_not_changeable(browser, store):
    _add(store, paid="80")
    _plan(store, asking_price="150")
    ManualSales(store).record(
        "Q0001",
        parse_sale_facts(
            {"marketplace": "eBay", "sold_on": TODAY, "price": "140", "buyer_shipping": "0"}
        ),
        parse_selling_costs({}),
    )

    page = browser.get(PRICING)
    refused = _press(browser, PRICING, **{**TEN_PERCENT, "fee_profile": "published:mercari"})

    assert "What it really brought in is recorded with the sale." in _text(page)
    assert _ladder(page)["Your asking price"][2] == "USD 45.00"
    assert f'action="{PRICING}"' not in page.text
    assert refused.status_code == 400
    assert "can no longer be planned" in _text(refused)
    assert FeeProfiles(store).list() == []


@pytest.mark.parametrize("planned", [{}, {"shipping_cost": "8"}])
def test_an_archived_item_nobody_priced_does_not_ask_for_a_price(browser, store, planned):
    _add(store, paid="80")
    ItemPricing(store).save("Q0001", parse_pricing(planned))
    archive_item(store, "Q0001", reason="lost")

    page = browser.get(PRICING)

    assert "No asking price was entered before it left your stock." in _text(page)
    assert "Enter an asking price" not in _text(page)


def test_an_unfinished_plan_of_a_lost_item_asks_for_nothing(browser, store):
    _add(store, paid="80")
    ItemPricing(store).save("Q0001", parse_pricing({"asking_price": "150", "other_costs": "0"}))
    assert "Still needed for the profit: selling fees" in _text(browser.get(PRICING))
    archive_item(store, "Q0001", reason="lost")

    text = _text(browser.get(PRICING))

    assert (
        "Not entered before it left your stock: selling fees, shipping the buyer pays, "
        "shipping you pay." in text
    )
    assert "Still needed" not in text and "It still needs" not in text


def test_a_repair_moves_the_break_even_price(browser, store):
    _add(store, paid="80")
    _plan(store, asking_price="150")
    CostLedger(store).add_expense("Q0001", category="repair", amount="9", incurred_on=TODAY)

    assert _ladder(browser.get(PRICING))["Break even"][0] == "USD 110.00"


def test_an_item_that_brought_money_in_did_not_cost_that_much(browser, store):
    """A rebate can be larger than the price. The amount then stands on the side of the profit."""
    _add(store, paid="50")
    CostLedger(store).add_expense("Q0001", category="rebate", amount="60", incurred_on=TODAY)
    _plan(store, asking_price="30")
    receipt = _receipt(browser.get(PRICING))
    assert (
        "You receive USD 17.00 You got back more than it cost USD 10.00 Profit USD 27.00" in receipt
    )
    assert "It cost you" not in receipt


def test_fees_that_take_everything_have_no_break_even_price(store):
    _add(store, paid="80")
    plan = _plan(store, fee_rate_percent="100", asking_price="150", target_profit="10")

    ladder = price_ladder(plan)

    assert [rung.label for rung in ladder.rungs] == ["Your asking price"]
    assert len(ladder.unreachable) == 1 and "no price reaches" in ladder.unreachable[0]


def test_an_item_nobody_priced_has_nothing_to_show_yet(browser, store):
    _add(store, paid="80")

    page = browser.get(PRICING)

    assert "Enter an asking price to see fees, shipping, and profit line by line." in _text(page)
    assert "<tbody>" not in page.text


# Fee profiles


def test_the_settings_lead_to_the_selling_fees(browser):
    assert 'href="/settings/fees"' in browser.get("/settings").text


def test_published_fees_name_their_source_and_can_be_added_once(browser, store):
    page = browser.get("/settings/fees")
    assert "None yet. Start with published fees below, or enter your own." in _text(page)
    for preset in FEE_PRESETS:
        assert preset.summary in _text(page)
        assert not preset.source_url or f'href="{preset.source_url}"' in page.text

    for _ in range(2):
        answer = _follow(browser, _press(browser, "/settings/fees/published/ebay_no_store"))
        assert "eBay, no Store added." in _text(answer)

    [profile] = FeeProfiles(store).list()
    assert "/settings/fees/published/ebay_no_store" not in answer.text
    assert f"{profile.summary} Not used yet, checked 2026-12-22" in _text(answer)
    unknown = _follow(browser, _press(browser, "/settings/fees/published/nowhere"))
    assert "Choose published fees from the list." in _text(unknown)


def test_own_fees_are_added_once_changed_and_removed(browser, store):
    token = _token(browser.get("/settings/fees"))
    first = _press(browser, "/settings/fees", **FEES, form_token=token)
    second = _press(browser, "/settings/fees", **FEES, form_token=token)
    assert first.headers["location"] == second.headers["location"]
    [profile] = FeeProfiles(store).list()
    _add(store, paid="80")
    _plan(store, asking_price="150", fee_profile=str(profile.internal_id))
    page = f"/settings/fees/{profile.internal_id}"

    form = browser.get(page)
    assert 'name="fixed" value="0.50"' in form.text
    assert "Used by 1 item." in _text(form)

    saved = _follow(browser, _press(browser, page, **{**FEES, "percent": "12", "fixed": "0"}))
    assert "Test market saved." in _text(saved)
    # 150.00 less 12 % and 10.00 shipping.
    assert _ladder(browser.get(PRICING))["Your asking price"][1] == "USD 122.00"

    removed = _follow(browser, _press(browser, f"{page}/remove"))
    assert "Test market removed." in _text(removed)
    assert ItemPricing(store).plan("Q0001").profile is None


@pytest.mark.parametrize("missing", ["name", "percent", "fixed", "payment_percent"])
def test_a_fee_that_was_not_filled_in_is_not_taken_for_no_fee(browser, store, missing):
    page = _press(browser, "/settings/fees", **{**FEES, missing: ""})

    assert page.status_code == 400
    assert "is required" in _text(page)
    assert '<details class="panel put-away" id="new" open>' in page.text
    assert FeeProfiles(store).list() == []


def test_a_wrong_change_to_fees_is_explained_and_keeps_the_old_ones(browser, store):
    _press(browser, "/settings/fees", **FEES)
    [profile] = FeeProfiles(store).list()

    page = _press(browser, f"/settings/fees/{profile.internal_id}", **{**FEES, "percent": "ten"})

    assert page.status_code == 400
    assert 'name="percent" value="ten"' in page.text
    assert FeeProfiles(store).get(profile.internal_id) == profile


@pytest.mark.parametrize("number", ["99", "x1", "9" * 30, "-1"])
def test_fees_that_do_not_exist_answer_404(browser, store, number):
    assert browser.get(f"/settings/fees/{number}").status_code == 404
    assert _press(browser, f"/settings/fees/{number}", **FEES).status_code == 404
    assert _press(browser, f"/settings/fees/{number}/remove").status_code == 404
