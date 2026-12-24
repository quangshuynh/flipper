"""What the plan for a possible purchase comes down to, in words."""

from datetime import date

import pytest

from inventory.intake import add_item, parse_new_item
from inventory.store import InventoryStore
from research.buying_plan import BuyingPlans, parse_buying
from research.evidence import Comparables, parse_comparable
from research.prospects import Prospects
from tests.test_buying_plan import FORM, PROSPECT
from web.buying_advice import buying_advice
from web.possible_purchases import possible_purchases

TODAY = date(2026, 12, 22)


@pytest.fixture
def store(tmp_path):
    return InventoryStore(tmp_path / "inventory.db")


def _plan(store, *, asking="620", currency="USD", **fields):
    prospect = Prospects(store).create(PROSPECT | {"base_price": asking, "currency": currency})
    form = parse_buying(FORM | fields, currency=currency)
    return BuyingPlans(store).save(prospect.prospect_id, form)


def _advice(store, **fields):
    advice = buying_advice(_plan(store, **fields))
    return advice.heading, advice.text


# Selling for 790.00 brings in 655.56 after fees and shipping, and the trip costs 6.00.


@pytest.mark.parametrize(
    ("asking", "compared", "is_met"),
    [
        ("620", "The seller asks USD 50.44 more.", False),
        ("569.57", "The seller asks USD 0.01 more.", False),
        ("569.56", "That is what the seller asks.", True),
        ("500", "The seller asks USD 69.56 less.", True),
    ],
)
def test_the_limit_is_compared_with_what_the_seller_asks(store, asking, compared, is_met):
    advice = buying_advice(_plan(store, asking=asking, target_profit="80"))
    assert advice.heading == "Pay at most USD 569.56"
    assert advice.text == f"That leaves you at least USD 80.00. {compared}"
    assert (advice.price_cents, advice.asking, advice.is_met) == (569_56, compared, is_met)


def test_a_target_return_and_both_targets_together_are_named(store):
    heading, text = _advice(store, target_roi="25")
    # A quarter on top of 518.44 + 6.00 = 524.44 is 655.55.
    assert heading == "Pay at most USD 518.44"
    assert text.startswith("That leaves you at least 25% of what it costs.")
    _, text = _advice(store, target_profit="80", target_roi="25")
    assert text.startswith("That leaves you at least USD 80.00 and 25% of what it costs.")


def test_without_a_target_it_says_where_the_loss_begins(store):
    assert _advice(store) == (
        "You lose money above USD 649.56",
        "The seller asks USD 29.56 less.",
    )


def test_what_is_missing_reads_like_a_sentence(store):
    assert _advice(store, selling_fees="") == ("No limit yet", "It still needs the selling fees.")
    heading, text = _advice(store, selling_fees="", outbound_shipping="", tax="")
    assert heading == "No limit yet"
    assert text == (
        "It still needs the selling fees, the shipping you pay, and the tax on the purchase."
    )


def test_a_goal_out_of_reach_differs_from_a_certain_loss(store):
    heading, text = _advice(store, target_profit="700")
    assert heading == "No price reaches your target"
    assert "free" in text
    assert _advice(store, expected_resale="100") == (
        "You would lose money at any price",
        "Even a free one would bring in less than it costs you.",
    )


def test_amounts_keep_the_currency_of_the_purchase(store):
    heading, text = _advice(store, currency="EUR", target_profit="80")
    assert heading == "Pay at most EUR 569.56"
    assert text == "That leaves you at least EUR 80.00. The seller asks EUR 50.44 more."


def _bought(store, **fields):
    plan = _plan(store, **fields)
    item = parse_new_item(
        {"title": "RTX 4080", "price": "600", "acquired_on": "2026-12-01"}, now=store.now()
    )
    add_item(store, item, prospect_id=plan.prospect.prospect_id)
    advice = buying_advice(BuyingPlans(store).get(plan.prospect.prospect_id))
    return advice.heading, advice.text


def test_after_the_purchase_it_is_told_as_the_past(store):
    assert _bought(store, target_profit="80") == (
        "Your limit was USD 569.56",
        "That would have left you at least USD 80.00. The seller asked USD 50.44 more.",
    )
    assert _bought(store)[0] == "You would have lost money above USD 649.56"
    assert _bought(store, asking="649.56")[1] == "That was what the seller asked."
    assert _bought(store, selling_fees="") == (
        "No limit was worked out",
        "It still needed the selling fees.",
    )


# The list


def test_the_list_counts_only_prices_that_count(store):
    _plan(store, target_profit="80")
    Prospects(store).create(
        PROSPECT | {"title": "Three coolers", "location_text": "Boston", "condition": "unknown"}
    )
    comparables = Comparables(store)
    for kind in ("sold", "sold", "active_asking"):
        fields = {"evidence_type": kind, "price": "780", "observed_date": "2026-12-22"}
        comparables.add("P0001", parse_comparable(fields, today=TODAY))
    comparables.set_excluded("M000002", True)
    Prospects(store).set_status("P0001", "passed")

    newest, oldest = possible_purchases(store, as_of=TODAY)
    assert (newest.prospect.prospect_id, newest.is_open) == ("P0002", True)
    assert newest.summary == "eBay, Boston"  # a condition nobody stated is not worth a word
    assert (newest.sold, newest.asking, newest.score.available) == (0, 0, False)
    assert (oldest.prospect.prospect_id, oldest.is_open) == ("P0001", False)
    assert oldest.summary == "eBay, used, tested working"
    assert (oldest.sold, oldest.asking, oldest.score.available) == (1, 1, True)
    assert oldest.advice.price_cents == 569_56
