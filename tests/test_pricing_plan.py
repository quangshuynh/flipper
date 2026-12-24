"""Pricing plans: cost and assumptions in, exact or openly incomplete results out."""

import sqlite3
from contextlib import closing
from dataclasses import replace
from decimal import Decimal

import pytest

from inventory.archive import archive_item
from inventory.corrections import ItemCorrections
from inventory.costs import CostLedger, PurchaseCosts
from inventory.errors import InventoryNotFoundError, InventoryValidationError
from inventory.events import ItemHistory
from inventory.store import InventoryStore
from marketplace.fee_profiles import FeeProfileNotFoundError, FeeProfiles, preset_facts
from marketplace.fees import preset
from marketplace.pricing import ItemPricing, PricingInputs, parse_pricing, pricing_fields
from sales.bounds import Bound

OWN_FEES = PricingInputs(
    asking_price_cents=11999,
    own_rate_bps=1325,
    own_fixed_cents=30,
    seller_shipping_cents=1200,
)


@pytest.fixture
def store(tmp_path):
    store = InventoryStore(tmp_path / "inventory.db")
    store.add(
        title="Dell OptiPlex 7050 Micro",
        source="Estate sale",
        acquired_at="2026-09-02",
        acquisition_cost="35.00",
    )
    return store


@pytest.fixture
def pricing(store):
    return ItemPricing(store)


def test_an_item_nobody_has_priced_has_no_result_and_says_what_it_needs(pricing):
    plan = pricing.plan("q0001")

    assert plan.inputs == PricingInputs()
    assert (plan.asking, plan.lowest_offer) == (None, None)
    assert plan.missing == ("selling fees", "shipping you pay")
    assert plan.break_even.price_cents is None
    assert plan.break_even.missing == ("selling fees", "shipping you pay")
    assert (plan.for_target_profit, plan.for_target_return) == (None, None)
    # The two zeros it starts with have to be visible in the form.
    fields = pricing_fields(plan.inputs)
    assert (fields["buyer_shipping"], fields["other_costs"]) == ("0.00", "0.00")
    assert (fields["shipping_cost"], fields["fee_rate_percent"]) == ("", "")


def test_the_owners_own_fees_give_the_exact_net_profit_and_return(pricing):
    plan = pricing.save("Q0001", OWN_FEES)

    # 13.25 % of $119.99 is $15.898675, so $15.90, plus $0.30.
    assert plan.asking.estimate.total_fees_cents == 1620
    assert plan.asking.estimate.net_cents == 11999 - 1620 - 1200
    assert plan.asking.profit_cents == 11999 - 1620 - 1200 - 3500
    assert plan.asking.roi == Decimal(5679) / Decimal(3500)
    assert plan.fee_summary == "13.25% of price + shipping, USD 0.30 per order"
    assert plan.missing == ()
    assert plan.at(plan.break_even.price_cents).profit_cents >= 0
    assert plan.at(plan.break_even.price_cents - 1).profit_cents < 0


def test_a_chosen_profile_replaces_the_owners_own_fees_without_erasing_them(store, pricing):
    profile = FeeProfiles(store).create(preset_facts(preset("ebay_no_store")))

    plan = pricing.save("Q0001", replace(OWN_FEES, fee_profile_id=profile.internal_id))

    assert plan.schedule == profile.schedule
    assert plan.selling.buyer_tax_bps == 800
    assert plan.fee_summary == profile.summary
    # 13.6 % of $129.59 (with 8 % tax) is $17.62, plus $0.40.
    assert plan.asking.estimate.total_fees_cents == 1802
    without = pricing.save("Q0001", replace(plan.inputs, fee_profile_id=None))
    assert without.asking.estimate.total_fees_cents == 1620


def test_an_edited_profile_changes_the_estimates_of_items_that_use_it(store, pricing):
    profiles = FeeProfiles(store)
    profile = profiles.create(preset_facts(preset("local_cash")))
    inputs = PricingInputs(10000, fee_profile_id=profile.internal_id, seller_shipping_cents=0)
    assert pricing.save("Q0001", inputs).asking.estimate.net_cents == 10000

    profiles.update(
        profile.internal_id,
        replace(profile.facts, schedule=replace(profile.schedule, fixed_cents=500)),
    )

    assert pricing.plan("Q0001").asking.estimate.net_cents == 9500


def test_every_recorded_cost_counts_and_unknown_parts_are_named(store, pricing):
    ledger = CostLedger(store)
    ledger.set_purchase_costs("Q0001", PurchaseCosts(3500, True, None, 800))
    ledger.add_expense("Q0001", category="repair", amount="12.50", incurred_on="2026-09-03")
    store.set_sourcing_travel("Q0001", fuel_cost="1.26", additional_expense="0")

    plan = pricing.save(
        "Q0001", PricingInputs(10000, own_rate_bps=0, own_fixed_cents=0, seller_shipping_cents=0)
    )

    # $35.00 + $8.00 + $12.50 + $1.26
    assert plan.cost_cents == 5676
    assert plan.unknown_costs == ("purchase tax",)
    assert plan.break_even.price_cents == 5676
    assert plan.asking.profit_cents == 10000 - 5676


def test_a_loss_before_the_item_is_counted_makes_no_return_the_highest(store, pricing):
    """The rest of the cost lowers the profit, but it spreads that loss over a higher cost."""
    CostLedger(store).set_purchase_costs("Q0001", PurchaseCosts(3500, True, None, 800))
    plan = pricing.save("Q0001", OWN_FEES)

    low, high = plan.at(1000), plan.at(5000)
    assert low.estimate.net_cents < 0 < high.estimate.net_cents
    assert (low.bound, low.roi_bound) == (Bound.HIGHEST, Bound.OPEN)
    assert (high.bound, high.roi_bound) == (Bound.HIGHEST, Bound.HIGHEST)

    no_net = pricing.save("Q0001", replace(OWN_FEES, seller_shipping_cents=None)).at(5000)
    assert (no_net.profit_cents, no_net.roi, no_net.roi_bound) == (None, None, Bound.HIGHEST)


@pytest.mark.parametrize("unknown", ["own_rate_bps", "own_fixed_cents"])
def test_half_a_fee_is_an_unknown_fee(pricing, unknown):
    plan = pricing.save("Q0001", OWN_FEES)
    half = replace(plan, inputs=replace(OWN_FEES, **{unknown: None}))
    assert (half.schedule, half.fee_summary, half.missing) == (None, "", ("selling fees",))


def test_without_a_purchase_price_the_net_is_known_but_no_profit_is_claimed(store, pricing):
    CostLedger(store).set_purchase_costs("Q0001", PurchaseCosts(None))

    plan = pricing.save("Q0001", replace(OWN_FEES, target_profit_cents=1000, target_roi_bps=2000))

    assert plan.asking.estimate.net_cents == 9179
    assert (plan.cost_cents, plan.asking.profit_cents, plan.asking.roi) == (None, None, None)
    assert plan.unknown_costs == ("purchase price",)
    for target in (plan.break_even, plan.for_target_profit, plan.for_target_return):
        assert (target.price_cents, target.missing) == (None, ("item cost",))


def test_targets_give_the_lowest_price_that_reaches_them(pricing):
    plan = pricing.save(
        "Q0001",
        PricingInputs(
            minimum_offer_cents=6000,
            own_rate_bps=1000,
            own_fixed_cents=0,
            buyer_shipping_cents=1000,
            seller_shipping_cents=1250,
            other_costs_cents=150,
            target_profit_cents=2000,
            target_roi_bps=5000,
        ),
    )

    # The buyer pays $10.00 shipping, on which the fee applies too. $35.00 + $14.00 + $20.00 is
    # 90 % of $76.67, so the price is $66.67. For 50 % of $35.00: $66.50 is 90 % of $73.89.
    assert plan.for_target_profit.price_cents == 6667
    assert plan.for_target_return.price_cents == 6389
    assert plan.at(6667).profit_cents == 2000
    assert plan.lowest_offer.profit_cents == 7000 - 700 - 1250 - 150 - 3500


def test_a_target_return_on_a_free_item_is_explained(store, pricing):
    CostLedger(store).set_purchase_costs("Q0001", PurchaseCosts(0))
    plan = pricing.save("Q0001", replace(OWN_FEES, target_roi_bps=2000))
    assert plan.for_target_return.price_cents is None
    assert "cost nothing" in plan.for_target_return.impossible
    assert plan.asking.roi is None


# --- Saving ---


def test_prices_from_an_old_listing_draft_are_used_and_its_text_is_kept(store, pricing):
    with store.transaction() as connection:
        connection.execute(
            """INSERT INTO listing_drafts (
                inventory_internal_id, title, description, condition, defects,
                asking_price_cents, fee_rate_bps, updated_at
            ) VALUES (
                1, 'OptiPlex 7050', 'Tested.', 'used', 'Scuff', 15000, 1325, '2026-09-05T10:00:00Z'
            )"""
        )
    assert pricing.inputs("Q0001").asking_price_cents == 15000
    assert pricing.inputs("Q0001").own_rate_bps == 1325

    pricing.save("Q0001", OWN_FEES)

    assert pricing.inputs("Q0001").asking_price_cents == 11999
    with store.reading() as connection:
        draft = connection.execute("SELECT * FROM listing_drafts").fetchone()
    assert (draft["title"], draft["description"], draft["condition"], draft["defects"]) == (
        "OptiPlex 7050",
        "Tested.",
        "used",
        "Scuff",
    )
    assert (draft["asking_price_cents"], draft["shipping_cost_cents"]) == (11999, 1200)


def test_unknown_and_zero_stay_different_after_saving(pricing):
    blank = PricingInputs(buyer_shipping_cents=None, other_costs_cents=None)
    zero = PricingInputs(0, 0, None, 0, 0, 0, 0, 0, 0, 0)

    assert pricing.save("Q0001", blank).inputs == blank
    assert pricing.inputs("Q0001") == blank
    assert pricing.save("Q0001", zero).inputs == zero
    assert pricing.plan("Q0001").missing == ()


def test_prices_are_planned_only_while_an_item_is_in_stock(store, pricing):
    saved = pricing.save("Q0001", OWN_FEES).inputs
    archive_item(store, "Q0001", reason="kept")

    with pytest.raises(InventoryValidationError, match="^Q0001 is archived"):
        pricing.save("Q0001", replace(OWN_FEES, asking_price_cents=1))

    assert pricing.inputs("Q0001") == saved
    with pytest.raises(InventoryNotFoundError):
        pricing.plan("Q0009")


def test_a_removed_profile_cannot_be_chosen_and_nothing_is_saved(store, pricing):
    with pytest.raises(FeeProfileNotFoundError):
        pricing.save("Q0001", replace(OWN_FEES, fee_profile_id=7))
    with closing(sqlite3.connect(store.path)) as connection:
        for table in ("listing_drafts", "item_pricing"):
            assert connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone() == (0,)


# --- History ---


def test_the_history_says_what_every_price_was_before(store, pricing):
    pricing.save("Q0001", replace(OWN_FEES, minimum_offer_cents=10000))
    profile = FeeProfiles(store).create(preset_facts(preset("ebay_no_store")))
    pricing.save(
        "Q0001",
        PricingInputs(
            asking_price_cents=10999,
            fee_profile_id=profile.internal_id,
            seller_shipping_cents=1200,
            target_roi_bps=2550,
        ),
    )

    changed, first, _added = ItemHistory(store).list("Q0001")
    assert first.kind == changed.kind == "pricing_edited"
    assert first.summary == (
        "Pricing: asking price USD 119.99, lowest offer USD 100.00, fee rate 13.25%, "
        "fixed fee USD 0.30, shipping you pay USD 12.00"
    )
    assert changed.summary == (
        "Pricing: asking price USD 109.99 (was USD 119.99), lowest offer cleared "
        f"(was USD 100.00), fee profile {profile.name}, fee rate cleared (was 13.25%), "
        "fixed fee cleared (was USD 0.30), target return 25.5%"
    )
    assert changed.changes == {
        "asking_price_cents": (11999, 10999),
        "minimum_offer_cents": (10000, None),
        "fee_profile": (None, profile.name),
        "own_rate_bps": (1325, None),
        "own_fixed_cents": (30, None),
        "target_roi_bps": (None, 2550),
    }
    # A price can simply be entered again, so there is no undo for it.
    assert ItemCorrections(store).undoable("Q0001") == frozenset()


def test_the_history_tells_no_costs_from_unknown_ones(store, pricing):
    pricing.save("Q0001", PricingInputs(buyer_shipping_cents=None, seller_shipping_cents=0))
    assert ItemHistory(store).list("Q0001")[0].summary == (
        "Pricing: shipping the buyer pays cleared (was USD 0.00), shipping you pay USD 0.00"
    )


def test_a_price_that_stays_the_same_is_not_in_the_history(store, pricing):
    pricing.save("Q0001", PricingInputs())  # the form as it is before anything is entered
    assert [event.kind for event in ItemHistory(store).list("Q0001")] == ["added"]

    pricing.save("Q0001", OWN_FEES)
    pricing.save("Q0001", OWN_FEES)
    kinds = [event.kind for event in ItemHistory(store).list("Q0001")]
    assert kinds == ["pricing_edited", "added"]


# --- Form text ---


@pytest.mark.parametrize(
    "inputs",
    [
        PricingInputs(),
        OWN_FEES,
        PricingInputs(buyer_shipping_cents=None, other_costs_cents=None),
        PricingInputs(25000, 21050, 3, None, None, 1200, 950, 125, 4000, 2550),
        PricingInputs(25000, 21050, None, 1360, 40, 1200, 950, 125, 4000, 2550),
        PricingInputs(0, 0, None, 0, 0, 0, 0, 0, 0, 0),
    ],
)
def test_a_form_that_is_sent_back_unchanged_changes_nothing(inputs):
    assert parse_pricing(pricing_fields(inputs)) == inputs


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"asking_price": "about 200"}, "^asking price must be a dollar amount"),
        ({"asking_price": "200", "minimum_offer": "200.01"}, "^lowest offer cannot be more"),
        ({"shipping_cost": "-3"}, "^shipping you pay must be a dollar amount"),
        ({"fee_rate_percent": "13.25"}, "^enter both the fee rate and the fixed fee"),
        ({"fixed_fee": "0.30"}, "^enter both the fee rate and the fixed fee"),
        ({"fee_rate_percent": "101", "fixed_fee": "0"}, "^fee rate must be at most 100%"),
        ({"fee_profile": "eBay"}, "^choose a fee profile from the list"),
        ({"fee_profile": "-1"}, "^choose a fee profile from the list"),
        ({"fee_profile": "9" * 19}, "^choose a fee profile from the list"),
        ({"fee_profile": "²"}, "^choose a fee profile from the list"),
        ({"target_roi": "1001"}, "^target return must be at most 1000%"),
    ],
)
def test_unusable_pricing_text_is_refused_by_name(fields, message):
    with pytest.raises(InventoryValidationError, match=message):
        parse_pricing(fields)


def test_the_number_of_a_profile_may_be_as_long_as_the_database_can_count():
    assert parse_pricing({"fee_profile": "9" * 18}).fee_profile_id == 10**18 - 1


@pytest.mark.parametrize("own", [{"fee_rate_percent": "13.25"}, {"fixed_fee": "1"}])
def test_a_chosen_profile_replaces_fees_that_were_typed_for_the_item(own):
    inputs = parse_pricing(own | {"fee_profile": "2"})
    assert (inputs.fee_profile_id, inputs.own_rate_bps, inputs.own_fixed_cents) == (2, None, None)


def test_removing_a_profile_does_not_bring_back_an_older_rate(store, pricing):
    profiles = FeeProfiles(store)
    ebay = profiles.from_preset("ebay_no_store")
    form = {
        "asking_price": "100",
        "fee_rate_percent": "5",
        "fixed_fee": "1",
        "shipping_cost": "0",
        "buyer_shipping": "0",
        "other_costs": "0",
    }
    pricing.save("Q0001", parse_pricing(form))
    assert pricing.plan("Q0001").asking.estimate.total_fees_cents == 6_00
    pricing.save("Q0001", parse_pricing(form | {"fee_profile": str(ebay.internal_id)}))
    profiles.delete(ebay.internal_id)
    assert pricing.plan("Q0001").missing == ("selling fees",)
