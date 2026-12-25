"""Fee presets: published rates that give complete estimates and say where they came from."""

from __future__ import annotations

from decimal import Decimal

import pytest

from inventory.amounts import format_money
from marketplace.channels import CHANNELS
from marketplace.fees import FEE_PRESETS, FeePreset, preset
from sales.profitability import SellingAssumptions, estimate_sale, price_for_net

each_preset = pytest.mark.parametrize("item", FEE_PRESETS, ids=lambda item: item.key)


def assumptions(item: FeePreset, shipping: int = 0) -> SellingAssumptions:
    """The preset with its own tax assumption, and no cost beyond its fees."""
    return SellingAssumptions(item.schedule, shipping, 0, 0, item.buyer_tax_bps)


# Total fees by hand on a $200.00 item with $10.00 shipping. Where a preset assumes 8 % sales tax,
# the buyer pays $226.80 in full.
WORKED_FEES = {
    "ebay_no_store": 3124,  # 13.6 % of $226.80 is $30.84, plus $0.40
    "ebay_basic_store_core_parts": 1707,  # 7.35 % is $16.67, plus $0.40
    "ebay_basic_store_other_parts": 2161,  # 9.35 % is $21.21, plus $0.40
    "ebay_basic_store_accessories": 2920,  # 12.7 % is $28.80, plus $0.40
    "facebook_shipped": 2268,  # 10 % of $226.80
    "facebook_local_pickup": 0,
    "mercari": 2100,  # 10 % of $210.00
    "hardwareswap_paypal": 628,  # 2.99 % of $210.00, because nobody adds sales tax
    "local_cash": 0,
}


@each_preset
def test_fees_match_a_calculation_by_hand(item):
    estimate = estimate_sale(20000, assumptions(item, shipping=1000))

    assert estimate.total_fees_cents == WORKED_FEES[item.key]
    assert estimate.net_cents == 21000 - WORKED_FEES[item.key]


def test_ebays_published_example_through_the_preset():
    # 13.6 % of $210.50 plus $0.40 is $29.03: a $200.00 item with 5.25 % sales tax.
    ebay = SellingAssumptions(preset("ebay_no_store").schedule, 0, 0, 0, buyer_tax_bps=525)

    assert estimate_sale(20000, ebay).total_fees_cents == 2903


def test_facebook_charges_its_minimum_on_a_small_shipped_order():
    shipped = assumptions(preset("facebook_shipped"))

    assert estimate_sale(500, shipped).total_fees_cents == 80
    assert estimate_sale(5000, shipped).total_fees_cents == 540  # 10 % of $54.00


@each_preset
def test_a_preset_is_enough_to_find_a_price(item):
    target = price_for_net(10000, assumptions(item))

    assert target.missing == ()
    assert estimate_sale(target.price_cents, assumptions(item)).net_cents >= 10000


@each_preset
def test_the_sales_tax_assumption_is_made_only_where_it_matters_and_is_disclosed(item):
    assert (item.buyer_tax_bps is not None) == item.schedule.depends_on_sales_tax

    if item.buyer_tax_bps is not None:
        disclosed = f"{Decimal(item.buyer_tax_bps) / 100}%" if item.buyer_tax_bps else "no sales"
        assert any(disclosed in note and "tax" in note for note in item.notes)


@each_preset
def test_the_summary_states_every_rate_and_fee_the_schedule_charges(item):
    fees = item.schedule
    rates = (fees.percent_bps, fees.promoted_bps, fees.payment_percent_bps)
    amounts = (fees.fixed_cents, fees.minimum_cents, fees.payment_fixed_cents)

    stated = [f"{Decimal(rate) / 100}%" for rate in rates if rate]
    stated += [format_money(cents) for cents in amounts if cents]
    assert [text for text in stated if text not in item.summary] == []


@each_preset
def test_every_published_claim_names_its_source(item):
    # "No fee" is a claim too. Only cash between two people needs no page to back it up.
    if item.key != "local_cash":
        assert item.source_url.startswith("https://")


@each_preset
def test_no_preset_suggests_paying_without_buyer_protection(item):
    # Friends-and-family payments must never be offered as a way around a fee.
    text = " ".join((item.name, item.summary, *item.notes)).lower()

    assert "friends" not in text


@each_preset
def test_the_platform_is_a_channel_the_rest_of_flipper_knows(item):
    assert item.platform in CHANNELS


def test_presets_are_found_by_their_unique_key():
    assert [preset(item.key) for item in FEE_PRESETS] == list(FEE_PRESETS)

    with pytest.raises(KeyError, match="ebay_unknown"):
        preset("ebay_unknown")
