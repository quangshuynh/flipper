"""What to pay at most for a possible purchase, and where that answer comes from."""

import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from deals.analysis import ASSUMPTION_NAMES, analyze_deal
from inventory.costs import PurchaseCosts
from inventory.errors import InventoryValidationError
from inventory.intake import NewItem, add_item
from inventory.migrations import CURRENT_SCHEMA_VERSION
from inventory.store import InventoryStore
from marketplace.fee_profiles import FeeProfiles
from deals.scoring import DealScoreConfidence
from marketplace.pricing import ItemPricing
from research.buying_plan import BuyingPlans, buying_fields, parse_buying
from research.estimate import Confidence
from research.evidence import Comparables, parse_comparable
from research.prospects import ProspectNotFoundError, Prospects
from sales.profitability import PurchaseLimit

from tests.schema_helpers import database_at_version

TODAY = date(2026, 12, 22)
PROSPECT = {
    "source": "ebay",
    "title": "RTX 4080",
    "category": "electronics",
    "base_price": "620",
    "currency": "USD",
    "condition": "used_tested",
    "inbound_shipping": "0",
}
# Sold for 790.00 with 18.00 of shipping, and a trip of 6.00 to fetch it.
FORM = {
    "expected_resale": "790",
    "selling_fees": "116.44",
    "outbound_shipping": "18",
    "other_selling_cost": "0",
    "tax": "0",
    "travel_cost": "6",
    "other_acquisition_cost": "0",
}


@pytest.fixture
def store(tmp_path):
    moment = datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc)

    def clock():
        nonlocal moment
        moment += timedelta(seconds=1)
        return moment

    return InventoryStore(tmp_path / "inventory.db", clock=clock)


@pytest.fixture
def plans(store):
    return BuyingPlans(store)


def _prospect(store, **fields):
    return Prospects(store).create(PROSPECT | fields).prospect_id


def _saved(store, prospect=None, **fields):
    number = _prospect(store, **(prospect or {}))
    currency = (prospect or {}).get("currency", "USD")
    return BuyingPlans(store).save(number, parse_buying(FORM | fields, currency=currency))


def _found(store, number, *prices, condition=""):
    """Add what similar ones sold for, each as its price, its shipping, and percent to adjust."""
    comparables = Comparables(store)
    for price, shipping, percent in prices:
        fields = {
            "evidence_type": "sold",
            "price": price,
            "shipping": shipping,
            "adjustment_percent": percent,
            "condition": condition,
            "event_date": "2026-12-20",
            "observed_date": "2026-12-22",
        }
        comparables.add(number, parse_comparable(fields, today=TODAY))
    return comparables.list(number)


# The calculation


def test_the_receipt_adds_up_and_the_limits_follow_from_it(store):
    plan = _saved(store, target_profit="80")
    asked = plan.at_asking
    # 790.00 - 116.44 - 18.00 = 655.56 comes in, and 620.00 + 6.00 = 626.00 goes out.
    assert (asked.estimate.net_cents, asked.cost_cents, asked.profit_cents) == (
        655_56,
        626_00,
        29_56,
    )
    assert asked.roi == Decimal(29_56) / 626_00
    assert plan.missing == ()
    assert plan.break_even == PurchaseLimit(649_56)
    assert plan.limit == PurchaseLimit(569_56)

    # Paying the limits leaves exactly what they promise, and one cent more does not.
    assert plan.at(649_56).profit_cents == 0
    assert plan.at(569_56).profit_cents == 80_00
    assert plan.at(569_57).profit_cents == 79_99


def test_the_same_result_reaches_the_deal_score(store):
    """The two calculations are separate code, so they check each other."""
    plan = _saved(store, tax="49.60")
    manual = plan.prospect.opportunity()
    evaluation, _ = analyze_deal(manual.opportunity, manual.inbound_shipping, plan.deal_values)
    assert evaluation.economics.expected_net_profit.amount == Decimal("-20.04")
    assert plan.at_asking.profit_cents == -20_04


def test_fees_come_from_the_chosen_profile(store):
    ebay = FeeProfiles(store).from_preset("ebay_no_store")
    plan = _saved(store, fee_profile=str(ebay.internal_id), selling_fees="", target_profit="80")
    # The buyer pays 8 % tax on top. 13.6 % of 853.20 is 116.0352, and 0.40 comes with the order.
    assert plan.at_asking.estimate.total_fees_cents == 116_44
    assert plan.limit == PurchaseLimit(569_56)
    assert plan.deal_values["selling_fees"] == "116.44"
    assert plan.fee_summary == ebay.summary

    # The profile knows who relies on it. Once it is deleted, the fees are unknown.
    assert FeeProfiles(store).get(ebay.internal_id).usage == "1 possible purchase"
    FeeProfiles(store).delete(ebay.internal_id)
    plan = BuyingPlans(store).get("P0001")
    assert plan.profile is None
    assert plan.missing == ("selling fees",)
    assert plan.limit == PurchaseLimit(None, ("selling fees",))
    assert plan.deal_values["selling_fees"] == ""


def test_tax_follows_the_price(store):
    plan = _saved(store, tax="49.60", target_profit="80")  # 8 % of what the seller asks
    assert plan.at_asking.tax_cents == 49_60
    # 527.37 and 8 % of it, 42.19, come to 569.56.
    assert plan.limit == PurchaseLimit(527_37)
    limit = plan.at(527_37)
    assert (limit.tax_cents, limit.profit_cents) == (42_19, 80_00)


def test_an_expected_price_counts_only_for_the_condition_it_was_entered_for(store, plans):
    plan = _saved(store, target_profit="80")
    records = _found(store, "P0001", ("790", "0", ""), ("800", "0", ""))
    assert plan.limit.price_cents and plan.deal_score(records, as_of=TODAY).available

    Prospects(store).update("P0001", PROSPECT | {"condition": "for_parts"})
    plan = plans.get("P0001")
    assert plan.expected_cents is None
    assert plan.missing == ("expected selling price",)
    assert plan.outdated_expectation == "USD 790.00 was for a tested one"
    assert plan.limit == PurchaseLimit(None, plan.missing)
    assert not plan.deal_score(records, as_of=TODAY).available
    # What was typed stays in its field. Saving it again says that it still holds.
    assert buying_fields(plan.inputs)["expected_resale"] == "790.00"
    plan = plans.save("P0001", plan.inputs)
    assert (plan.expected_cents, plan.outdated_expectation) == (790_00, "")


@pytest.mark.parametrize(
    ("before", "now", "said"),
    [
        ("used_tested", "used_tested", ""),
        ("used_tested", "used_untested", "USD 790.00 was for a tested one"),
        ("for_parts", "used_tested", "USD 790.00 was for a broken one"),
        # Not knowing the condition contradicts nothing, but a broken one needs its own price.
        ("unknown", "used_tested", ""),
        ("used_tested", "unknown", ""),
        ("unknown", "for_parts", "USD 790.00 was entered before the condition was known"),
    ],
)
def test_a_new_condition_asks_for_the_expected_price_again(store, plans, before, now, said):
    _saved(store, {"condition": before})
    Prospects(store).update("P0001", PROSPECT | {"condition": now})
    plan = plans.get("P0001")
    assert plan.outdated_expectation == said
    assert (plan.expected_cents is None) == bool(said)


def test_a_new_condition_changes_nothing_while_no_price_is_expected(store, plans):
    _saved(store, expected_resale="")
    Prospects(store).update("P0001", PROSPECT | {"condition": "for_parts"})
    assert plans.get("P0001").outdated_expectation == ""


def test_an_amount_of_tax_that_is_no_round_rate_stays_as_entered(store):
    plan = _saved(store, prospect={"base_price": "525"}, tax="43.13")
    assert plan.at_asking.tax_cents == 43_13


def test_tax_on_something_free_is_not_lost(store):
    plan = _saved(store, prospect={"base_price": "0"}, tax="5", target_profit="80")
    assert plan.at_asking.cost_cents == 11_00
    assert plan.limit == PurchaseLimit(564_56)  # 655.56 - 80.00 - 5.00 - 6.00


def test_a_trip_can_be_worked_out_from_its_parts(store):
    trip = {"one_way_miles": "10", "vehicle_mpg": "30", "gas_price": "3.499"}
    trip["additional_travel_cost"] = "0"
    # 20 miles take two thirds of a gallon, which is 2.3326… and counts as 2.34.
    plan = _saved(store, travel_cost="0.00", **trip)
    assert plan.trip_cents == 2_34
    assert plan.break_even == PurchaseLimit(653_22)
    with pytest.raises(InventoryValidationError, match="cannot be combined"):
        parse_buying(FORM | trip, currency="USD")


def test_both_targets_have_to_be_met(store):
    # 25 % on everything paid allows 655.56 / 1.25 = 524.448, so 518.44 besides the trip.
    plan = _saved(store, target_profit="80", target_roi="25")
    assert plan.limit == PurchaseLimit(518_44)
    assert plan.at(518_44).roi >= Decimal("0.25") > plan.at(518_45).roi


def test_a_target_return_of_zero_asks_for_no_profit(store):
    plan = _saved(store, target_roi="0")
    assert plan.limit == plan.break_even == PurchaseLimit(649_56)


@pytest.mark.parametrize(
    ("asking", "tax"), [("99999.99", "8250.01"), ("12345.67", "1018.52"), ("0.07", "0.01")]
)
def test_at_the_asking_price_the_tax_is_the_one_that_was_typed(store, asking, tax):
    plan = _saved(store, prospect={"base_price": asking}, tax=tax)
    assert plan.at_asking.tax_cents == int(Decimal(tax) * 100)


def test_a_target_that_no_price_can_reach_says_so(store):
    plan = _saved(store, target_profit="650")
    assert plan.limit.price_cents is None
    assert "Even a free item" in plan.limit.impossible
    assert plan.break_even == PurchaseLimit(649_56)


def test_without_a_target_only_the_break_even_price_is_known(store):
    plan = _saved(store)
    assert plan.limit is None
    assert plan.break_even == PurchaseLimit(649_56)


# What is unknown


@pytest.mark.parametrize(
    ("field", "name"),
    [
        ("expected_resale", "expected selling price"),
        ("selling_fees", "selling fees"),
        ("outbound_shipping", "shipping you pay"),
        ("other_selling_cost", "other selling costs"),
        ("tax", "tax on the purchase"),
        ("travel_cost", "cost of the trip"),
        ("other_acquisition_cost", "other buying costs"),
    ],
)
def test_nothing_unknown_counts_as_zero(store, field, name):
    plan = _saved(store, target_profit="80", **{field: ""})
    assert plan.missing == (name,)
    assert plan.limit == plan.break_even == PurchaseLimit(None, (name,))
    assert plan.at_asking.profit_cents is None
    assert plan.at_asking.roi is None


def test_unknown_shipping_of_the_seller_is_named_too(store):
    plan = _saved(store, prospect={"inbound_shipping": ""})
    assert plan.missing == ("shipping to you",)
    assert plan.at_asking.cost_cents is None


def test_the_profit_per_day_follows_the_expected_time_to_sell(store):
    plan = _saved(store, minimum_sale_days="4", maximum_sale_days="8")
    assert (plan.sale_time.minimum_days, plan.sale_time.maximum_days) == (4, 8)
    # 29.56 over eight days, or over four.
    assert plan.daily_profit(plan.at_asking) == (Decimal("3.695"), Decimal("7.39"))
    assert plan.daily_profit(replace(plan.at_asking, profit_cents=None)) is None

    plan = _saved(store)
    assert plan.sale_time is None
    assert plan.daily_profit(plan.at_asking) is None


def test_the_deal_score_uses_the_prices_found_and_the_saved_plan(store):
    unplanned = BuyingPlans(store).get(_prospect(store))
    found = _found(store, "P0001", ("780", "", ""), ("790", "", ""), ("800", "", ""))
    assert not unplanned.deal_score(found, as_of=TODAY).available

    plan = BuyingPlans(store).save("P0001", parse_buying(FORM, currency="USD"))
    assert not plan.deal_score([], as_of=TODAY).available
    assert plan.deal_score(found, as_of=TODAY).available


def test_the_deal_score_compares_what_is_paid_in_all(store):
    """Shipping and adjustments count on both sides, as they do in the estimate of the page."""
    shipped = _saved(store, prospect={"base_price": "600", "inbound_shipping": "20"})
    found = _found(store, "P0001", ("760", "20", ""), ("740", "50", ""), ("1600", "0", "-50"))
    score = shipped.deal_score(found, as_of=TODAY)

    in_all = _saved(store, prospect={"base_price": "620", "inbound_shipping": "0"})
    totals = _found(store, "P0002", ("780", "0", ""), ("790", "0", ""), ("800", "0", ""))
    same = in_all.deal_score(totals, as_of=TODAY)
    assert [part.score for part in score.components] == [part.score for part in same.components]
    assert (score.value, score.confidence) == (same.value, same.confidence)

    # The formula has not changed: 620.00 is 21.5 % below 790.00, on a scale from -25 % to 75 %.
    discount = Decimal(790 - 620) / 790
    assert score.components[0].score == 1 + 9 * (discount + Decimal("0.25"))
    assert score.components[0].explanation == (
        "The seller asks USD 620.00 with the shipping to you. "
        "The median of 3 sold prices is USD 790.00, with shipping and your adjustments."
    )
    assert same.components[0].explanation.startswith("The seller asks USD 620.00. The median")


def test_the_deal_score_judges_by_the_median_that_the_page_shows(store):
    """The page counts up to a hundred prices, and an even number of them has a mean as median."""
    plan = _saved(store)
    prices = [(str(700 + number), "0.01", "") for number in range(30)]
    found = _found(store, "P0001", *prices)
    estimate = Comparables(store).estimate("P0001", condition=None, today=TODAY)
    assert estimate.value_cents == 714_51
    price, _ = plan.deal_score(found, as_of=TODAY).components
    assert "The median of 30 sold prices is USD 714.51" in price.explanation
    assert price.score == 1 + 9 * ((Decimal("714.51") - 620) / Decimal("714.51") + Decimal("0.25"))

    only = plan.deal_score(found[:1], as_of=TODAY).components[0].explanation
    assert only.endswith("The one sold price is USD 700.01, with shipping and your adjustments.")


def test_the_deal_score_is_never_surer_than_the_estimate_beside_it(store):
    """Both judge the same prices on the same page, so one cannot be sure while the other is not."""
    five = [(price, "0", "") for price in ("780", "785", "790", "795", "800")]
    _saved(store, {"condition": "for_parts"})
    found = _found(store, "P0001", *five)
    plan = BuyingPlans(store).get("P0001")
    estimate = Comparables(store).estimate("P0001", condition="for_parts", today=TODAY)
    assert estimate.confidence is Confidence.LOW
    score = plan.deal_score(found, as_of=TODAY)
    assert score.confidence is DealScoreConfidence.LOW
    assert score.confidence_reasons == estimate.reasons

    # The other way around, the score knows more reasons for doubt and keeps its own.
    _saved(store, {"condition": "unknown"})
    found = _found(store, "P0002", *five)
    estimate = Comparables(store).estimate("P0002", condition=None, today=TODAY)
    assert estimate.confidence is Confidence.HIGH
    score = BuyingPlans(store).get("P0002").deal_score(found, as_of=TODAY)
    assert score.confidence is DealScoreConfidence.MEDIUM
    assert "the condition is unknown" in score.confidence_reasons

    # And while both are equally sure, each explains itself in its own words.
    _saved(store, {"condition": "used_tested"})
    found = _found(store, "P0003", *five, condition="used_tested")
    estimate = Comparables(store).estimate("P0003", condition="used_tested", today=TODAY)
    score = BuyingPlans(store).get("P0003").deal_score(found, as_of=TODAY)
    assert (estimate.confidence, score.confidence) == (Confidence.HIGH, DealScoreConfidence.HIGH)
    assert score.confidence_reasons[0] == "5 sold prices"


def test_there_is_no_deal_score_while_the_shipping_is_unknown(store):
    plan = _saved(store, prospect={"inbound_shipping": ""})
    found = _found(store, "P0001", ("780", "0", ""))
    assert not plan.deal_score(found, as_of=TODAY).available


def test_part_of_a_trip_is_unknown_and_not_free(store):
    """A blank among the parts of a trip would otherwise count as zero in the price to pay."""
    fuel = {"one_way_miles": "60", "vehicle_mpg": "25", "gas_price": "3.50"}
    for parts, needed in (
        ({"one_way_miles": "10"}, ("vehicle MPG", "gas price", "tolls and parking")),
        (fuel, ("tolls and parking",)),
        ({"additional_travel_cost": "5"}, ("one-way distance", "vehicle MPG", "gas price")),
    ):
        plan = _saved(store, travel_cost="0", target_profit="50", **parts)
        assert plan.missing == ("cost of the trip",)
        assert plan.limit == PurchaseLimit(None, ("cost of the trip",))
        assert plan.at_asking.cost_cents is None
        assert plan.trip.missing_inputs == needed

    plan = _saved(store, travel_cost="0", target_profit="50", **fuel, additional_travel_cost="0")
    assert (plan.missing, plan.trip_cents) == ((), 16_80)


def test_a_new_plan_starts_with_visible_zeros_and_names_the_rest(store):
    plan = BuyingPlans(store).get(_prospect(store))
    assert not plan.is_saved
    assert buying_fields(plan.inputs) == dict.fromkeys(ASSUMPTION_NAMES, "") | {
        "travel_cost": "0.00",
        "other_acquisition_cost": "0.00",
        "other_selling_cost": "0.00",
        "fee_profile": "",
        "target_profit": "",
        "target_roi": "",
    }
    assert plan.missing == (
        "expected selling price",
        "selling fees",
        "shipping you pay",
        "tax on the purchase",
    )


@pytest.mark.parametrize(
    ("source", "tax"),
    [
        ("facebook-marketplace", "0.00"),
        ("craigslist", "0.00"),
        ("hardwareswap", "0.00"),
        ("local", "0.00"),
        ("mercari", ""),
        ("swappa", ""),
        ("other", ""),
    ],
)
def test_private_sellers_are_expected_to_charge_no_tax(store, source, tax):
    plan = BuyingPlans(store).get(_prospect(store, source=source))
    assert plan.inputs.assumptions["tax"] == tax


def test_fees_and_targets_of_the_last_plan_are_suggested_for_the_next(store, plans):
    ebay = FeeProfiles(store).from_preset("ebay_no_store")
    saved = _saved(store, fee_profile=str(ebay.internal_id), target_profit="80", target_roi="15")
    fresh = plans.get(_prospect(store))
    assert (fresh.is_saved, fresh.suggested_by) == (False, "P0001")
    assert fresh.profile == saved.profile
    assert (fresh.inputs.target_profit_cents, fresh.inputs.target_roi_bps) == (80_00, 1500)
    # Nothing about the thing itself is taken over, so there is no result to mistake for one.
    assert fresh.inputs.assumptions["expected_resale"] == ""
    assert fresh.inputs.assumptions["outbound_shipping"] == ""
    assert fresh.limit.price_cents is None

    # Profiles are in dollars, and so is a target of 80.
    abroad = plans.get(_prospect(store, currency="CAD"))
    assert (abroad.profile, abroad.suggested_by) == (None, None)
    assert abroad.inputs.target_profit_cents is None


def test_a_plan_without_fees_and_targets_suggests_nothing_for_the_next(store, plans):
    """What the last one should sell for, and in which condition, is about that one only."""
    _saved(store, selling_fees="", expected_resale="790")
    following = plans.get(_prospect(store, title="Another one"))
    assert following.suggested_by is None
    assert following.inputs.expected_for is None


def test_nothing_is_suggested_for_one_that_was_already_bought(store, plans):
    _saved(store, target_profit="80")
    number = _prospect(store)
    assert plans.get(number).suggested_by == "P0001"
    _buy(store, number)
    plan = plans.get(number)
    assert not plan.is_saved
    assert (plan.suggested_by, plan.inputs.target_profit_cents) == (None, None)


# Storing it


def test_a_plan_survives_a_restart_and_can_be_changed(store, plans):
    saved = _saved(store, target_profit="80", minimum_sale_days="3", maximum_sale_days="14")
    again = BuyingPlans(InventoryStore(store.path)).get("p0001")
    assert again == saved
    assert again.is_saved
    assert buying_fields(again.inputs)["expected_resale"] == "790.00"

    # A saved form is complete: what is left out becomes unknown again.
    changed = plans.save("P0001", parse_buying({"expected_resale": "700"}, currency="USD"))
    assert changed.expected_cents == 700_00
    assert changed.trip_cents is None
    assert changed.limit is None


def test_plans_are_listed_like_their_prospects(store, plans):
    _saved(store, target_profit="80")
    _prospect(store, title="Second")
    Prospects(store).set_status("P0001", "passed")
    assert [plan.prospect.prospect_id for plan in plans.list()] == ["P0002", "P0001"]
    assert plans.list() == [plans.get("P0002"), plans.get("P0001")]
    assert [plan.prospect.prospect_id for plan in plans.list(status="passed")] == ["P0001"]


def test_a_plan_needs_its_prospect(store, plans):
    with pytest.raises(ProspectNotFoundError):
        plans.get("P0009")
    with pytest.raises(ProspectNotFoundError):
        plans.save("P0009", parse_buying(FORM, currency="USD"))


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"expected_resale": "abc"}, "expected selling price must be a dollar amount"),
        ({"tax": "-5"}, "tax on the purchase must be a dollar amount"),
        ({"selling_fees": "1.005"}, "selling fees must have at most two decimal places"),
        ({"travel_cost": "", "vehicle_mpg": "0"}, "vehicle MPG must be greater than 0"),
        ({"travel_cost": "", "gas_price": "1e3"}, "gas price must be a number"),
        ({"travel_cost": "", "one_way_miles": "9" * 70}, "one-way distance must be"),
        ({"round_trip_minutes": "4.5"}, "travel time must be a whole number"),
        ({"round_trip_minutes": "4²"}, "travel time must be a whole number"),
        ({"round_trip_minutes": "٤"}, "travel time must be a whole number"),
        ({"maximum_sale_days": "9" * 10}, "most days until it sells must be a whole number"),
        ({"minimum_sale_days": "5"}, "both"),
        ({"minimum_sale_days": "9", "maximum_sale_days": "5"}, "at most the maximum"),
        ({"minimum_sale_days": "0", "maximum_sale_days": "5"}, "must be at least 1"),
        ({"minimum_sale_days": "soon", "maximum_sale_days": "5"}, "whole number"),
        ({"target_profit": "lots"}, "target profit must be a dollar amount"),
        ({"target_roi": "1001"}, "target return must be at most 1000%"),
        ({"fee_profile": "x"}, "choose a fee profile from the list"),
        ({"fee_profile": "²"}, "choose a fee profile from the list"),
        ({"fee_profile": "9" * 19}, "choose a fee profile from the list"),
    ],
)
def test_a_refused_plan_names_the_field(fields, message):
    with pytest.raises(InventoryValidationError, match=message):
        parse_buying(FORM | fields, currency="USD")


def test_a_form_takes_every_number_that_can_be_stored():
    form = {
        "round_trip_minutes": "45",
        "minimum_sale_days": "1",
        "maximum_sale_days": "9" * 9,
        "fee_profile": "9" * 18,
    }
    inputs = parse_buying(FORM | form, currency="USD")
    assert inputs.assumptions["maximum_sale_days"] == "999999999"
    assert inputs.fee_profile_id == 10**18 - 1


def test_fee_profiles_are_for_us_dollars_only(store):
    ebay = FeeProfiles(store).from_preset("ebay_no_store")
    chosen = {"fee_profile": str(ebay.internal_id)}
    with pytest.raises(InventoryValidationError, match="US dollars"):
        parse_buying(FORM | chosen, currency="CAD")

    # The currency of a prospect can be corrected later. The profile then no longer counts.
    _saved(store, **chosen)
    Prospects(store).update("P0001", PROSPECT | {"currency": "CAD"})
    plan = BuyingPlans(store).get("P0001")
    assert plan.profile is None
    assert plan.missing == ("selling fees",)


def test_a_profile_counts_what_still_relies_on_it(store):
    ebay = FeeProfiles(store).from_preset("ebay_no_store")
    chosen = {"fee_profile": str(ebay.internal_id)}
    for _ in range(3):
        _saved(store, **chosen)
    Prospects(store).set_status("P0002", "passed")
    _buy(store, "P0003")
    # The third became an item, which took the fees along. Nobody waits for the second any more.
    assert FeeProfiles(store).get(ebay.internal_id).usage == "1 item and 1 possible purchase"
    FeeProfiles(store).delete(ebay.internal_id)
    assert BuyingPlans(store).get("P0003").missing == ("selling fees",)


def test_an_unknown_profile_is_refused_and_nothing_changes(store, plans):
    saved = _saved(store)
    with pytest.raises(LookupError, match="fee profile"):
        plans.save("P0001", replace(saved.inputs, fee_profile_id=77, target_profit_cents=1))
    assert plans.get("P0001") == saved


# Buying it


def _buy(store, number="P0001"):
    item = NewItem(title="RTX 4080", costs=PurchaseCosts(price_cents=560_00))
    return add_item(store, item, prospect_id=number)


@pytest.mark.parametrize(
    ("planned", "extras"),
    [
        ({"travel_cost": "0", "other_acquisition_cost": "0"}, ""),
        ({"travel_cost": "12.50", "other_acquisition_cost": "0"}, "USD 12.50 for the trip"),
        (
            {
                "travel_cost": "",
                "one_way_miles": "60",
                "vehicle_mpg": "25",
                "gas_price": "3.50",
                "additional_travel_cost": "0",
                "other_acquisition_cost": "25",
            },
            "USD 16.80 for the trip and USD 25.00 for other buying costs",
        ),
        # The trip was planned, and what it costs was still unknown.
        (
            {"travel_cost": "", "one_way_miles": "60", "other_acquisition_cost": "25"},
            "a trip and USD 25.00 for other buying costs",
        ),
        ({"travel_cost": "", "other_acquisition_cost": ""}, ""),
        # On foot. A trip that is known to cost nothing is nothing to spend.
        (
            {
                "travel_cost": "",
                "one_way_miles": "0",
                "vehicle_mpg": "25",
                "gas_price": "3.50",
                "additional_travel_cost": "0",
            },
            "",
        ),
    ],
)
def test_the_planned_costs_that_the_seller_does_not_get_are_named(store, planned, extras):
    assert _saved(store, **planned).extras == extras


def test_planned_costs_are_named_in_the_currency_of_the_plan(store):
    plan = _saved(store, {"currency": "EUR"}, travel_cost="0", other_acquisition_cost="4.5")
    assert plan.extras == "EUR 4.50 for other buying costs"


def test_what_was_planned_for_selling_it_moves_to_the_item(store, plans):
    ebay = FeeProfiles(store).from_preset("ebay_no_store")
    before = _saved(
        store,
        fee_profile=str(ebay.internal_id),
        other_selling_cost="2",
        target_profit="80",
        target_roi="10",
    )
    assert before.taken_over == (
        "the fees you chose",
        "the shipping you pay",
        "other selling costs",
        "what you want to earn",
    )
    item = _buy(store)
    priced = ItemPricing(store).inputs(item.inventory_id)
    assert priced.fee_profile_id == ebay.internal_id
    assert priced.seller_shipping_cents == 18_00
    assert priced.other_costs_cents == 2_00
    assert (priced.target_profit_cents, priced.target_roi_bps) == (80_00, 1000)
    # What it might sell for is no asking price, and only the owner sets that.
    assert priced.asking_price_cents is None
    assert priced.minimum_offer_cents is None

    # The plan stays as a record of what was expected, and can no longer be changed.
    after = plans.get("P0001")
    assert after.inputs == before.inputs
    with pytest.raises(InventoryValidationError, match="already bought as Q0001"):
        plans.save("P0001", before.inputs)


def test_an_amount_of_fees_typed_for_one_price_is_no_rate_for_another(store):
    assert _saved(store).taken_over == ("the shipping you pay",)
    priced = ItemPricing(store).inputs(_buy(store).inventory_id)
    assert (priced.own_rate_bps, priced.own_fixed_cents) == (None, None)
    assert priced.seller_shipping_cents == 18_00


def test_without_a_plan_the_item_starts_like_any_other(store, plans):
    ebay = FeeProfiles(store).from_preset("ebay_no_store")
    _saved(store, fee_profile=str(ebay.internal_id), target_profit="80")
    # The page would start with the fees and the target of the last plan. Nobody has saved them.
    unsaved = plans.get(_prospect(store))
    assert (unsaved.inputs.target_profit_cents, unsaved.taken_over) == (80_00, ())
    bought = _buy(store, "P0002")
    other = add_item(store, NewItem(title="Something else"))
    pricing = ItemPricing(store)
    assert pricing.inputs(bought.inventory_id) == pricing.inputs(other.inventory_id)


def test_amounts_in_another_currency_stay_with_the_prospect(store):
    plan = _saved(store, prospect={"currency": "CAD"}, target_profit="80")
    assert plan.taken_over == ()
    bought = _buy(store)
    assert ItemPricing(store).inputs(bought.inventory_id).seller_shipping_cents is None


# Upgrading


def test_older_databases_get_plans_without_losing_a_prospect(tmp_path, monkeypatch):
    path = database_at_version(tmp_path / "old.db", 22, monkeypatch)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            """INSERT INTO prospects (
                prospect_id, title, fields_json, status, created_at, updated_at
            ) VALUES ('P0001', 'RTX 4080', '{"source": "ebay", "title": "RTX 4080",
                "category": "electronics", "base_price": "620.00", "currency": "USD",
                "source_url": "", "location_text": "", "condition": "used_tested",
                "inbound_shipping": "0.00", "notes": ""}', 'watching',
                '2026-12-01T10:00:00Z', '2026-12-01T10:00:00Z')"""
        )
        connection.execute("UPDATE prospect_id_sequence SET last_value = 1")
    store = InventoryStore(path)
    store.initialize()
    assert CURRENT_SCHEMA_VERSION >= 23
    assert not BuyingPlans(store).get("P0001").is_saved
    plan = BuyingPlans(store).save("P0001", parse_buying(FORM, currency="USD"))
    assert plan.break_even == PurchaseLimit(649_56)
