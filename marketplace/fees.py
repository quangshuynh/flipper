"""Published marketplace fees, as starting points for the owner's own fee profiles.

The owner copies a preset into a profile and edits it there. A preset is not live data. Marketplaces
change their fees, so each one names its source and the day it was checked. Where a ``FeeSchedule``
cannot express a rule, such as a lower rate above some amount, the notes say so and say which way
the estimate is off.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sales.profitability import FeeSchedule

_CHECKED_ON = date(2026, 12, 22)

_PLANNING_TAX_BPS = 800
_PLANNING_TAX_NOTE = (
    "This estimate includes the fee on the buyer's sales tax. 8% is a round planning figure. The "
    "real rate varies by the buyer's address."
)

_EBAY_STORE_NOTES = (
    "The part of a sale above USD 2,500.00 is charged 2.35% instead, so this estimate is too high "
    "for a larger sale.",
    "The Store subscription is a separate cost and is not included.",
    _PLANNING_TAX_NOTE,
)
_EBAY_STORE_FEES_URL = (
    "https://www.ebay.com/help/selling/fees-credits-invoices/store-selling-fees?id=4809"
)


@dataclass(frozen=True)
class FeePreset:
    """Published fees for one way of selling, with what a seller should know about them."""

    key: str
    name: str
    platform: str  # a key of marketplace.channels.CHANNELS
    schedule: FeeSchedule
    buyer_tax_bps: int | None  # an assumption, or None when no fee depends on sales tax
    summary: str  # one plain sentence: what is charged on what
    notes: tuple[str, ...]  # caveats a seller must know
    source_url: str
    checked_on: date


FEE_PRESETS: tuple[FeePreset, ...] = (
    FeePreset(
        key="ebay_no_store",
        name="eBay, no Store",
        platform="ebay",
        schedule=FeeSchedule(percent_bps=1360, fixed_cents=40, on_sales_tax=True),
        buyer_tax_bps=_PLANNING_TAX_BPS,
        summary=(
            "13.6% of everything the buyer pays, including shipping and sales tax, "
            "plus USD 0.40 per order."
        ),
        notes=(
            "This is the rate for most categories. Check the category when you list.",
            "An order of USD 10.00 or less is charged USD 0.30 instead of USD 0.40, so this "
            "estimate is USD 0.10 too high for it.",
            "The part of a sale above USD 7,500.00 is charged 2.35% instead, so this estimate is "
            "too high for a larger sale.",
            _PLANNING_TAX_NOTE,
        ),
        source_url="https://www.ebay.com/help/selling/fees-credits-invoices/selling-fees?id=4822",
        checked_on=_CHECKED_ON,
    ),
    FeePreset(
        key="ebay_basic_store_core_parts",
        name="eBay Basic Store: CPUs, RAM, motherboards, drives, computers, monitors",
        platform="ebay",
        schedule=FeeSchedule(percent_bps=735, fixed_cents=40, on_sales_tax=True),
        buyer_tax_bps=_PLANNING_TAX_BPS,
        summary=(
            "7.35% of everything the buyer pays, including shipping and sales tax, "
            "plus USD 0.40 per order."
        ),
        notes=_EBAY_STORE_NOTES,
        source_url=_EBAY_STORE_FEES_URL,
        checked_on=_CHECKED_ON,
    ),
    FeePreset(
        key="ebay_basic_store_other_parts",
        name="eBay Basic Store: graphics cards, coolers, power supplies, other computer parts",
        platform="ebay",
        schedule=FeeSchedule(percent_bps=935, fixed_cents=40, on_sales_tax=True),
        buyer_tax_bps=_PLANNING_TAX_BPS,
        summary=(
            "9.35% of everything the buyer pays, including shipping and sales tax, "
            "plus USD 0.40 per order."
        ),
        notes=(
            "eBay's page does not name these parts individually. Check the category when you list.",
            *_EBAY_STORE_NOTES,
        ),
        source_url=_EBAY_STORE_FEES_URL,
        checked_on=_CHECKED_ON,
    ),
    FeePreset(
        key="ebay_basic_store_accessories",
        name="eBay Basic Store: keyboards, mice, cables, accessories",
        platform="ebay",
        schedule=FeeSchedule(percent_bps=1270, fixed_cents=40, on_sales_tax=True),
        buyer_tax_bps=_PLANNING_TAX_BPS,
        summary=(
            "12.7% of everything the buyer pays, including shipping and sales tax, "
            "plus USD 0.40 per order."
        ),
        notes=_EBAY_STORE_NOTES,
        source_url=_EBAY_STORE_FEES_URL,
        checked_on=_CHECKED_ON,
    ),
    FeePreset(
        key="facebook_shipped",
        name="Facebook Marketplace, shipped",
        platform="facebook",
        schedule=FeeSchedule(percent_bps=1000, minimum_cents=80, on_sales_tax=True),
        buyer_tax_bps=_PLANNING_TAX_BPS,
        summary=(
            "10% of everything the buyer pays, including shipping and sales tax, "
            "with a minimum of USD 0.80."
        ),
        notes=(
            "Another Facebook page still says 5%. Check the fee on your payout.",
            _PLANNING_TAX_NOTE,
        ),
        source_url="https://www.facebook.com/legal/checkout_terms",
        checked_on=_CHECKED_ON,
    ),
    FeePreset(
        key="facebook_local_pickup",
        name="Facebook Marketplace, local pickup",
        platform="facebook",
        schedule=FeeSchedule(),
        buyer_tax_bps=None,
        summary="No fee when the buyer picks the item up.",
        notes=("Shipped orders are charged a fee. Use the shipped preset for those.",),
        source_url=(
            "https://www.facebook.com/fb-answers/fees-for-selling-on-facebook-marketplace/"
        ),
        checked_on=_CHECKED_ON,
    ),
    FeePreset(
        key="mercari",
        name="Mercari",
        platform="mercari",
        schedule=FeeSchedule(percent_bps=1000),
        buyer_tax_bps=None,
        summary="10% of the item price and the shipping the buyer pays.",
        notes=(
            "Mercari's page does not say whether sales tax counts. This preset leaves it out, so "
            "the real fee may be higher.",
        ),
        source_url="https://www.mercari.com/us/help_center/article/169/",
        checked_on=_CHECKED_ON,
    ),
    FeePreset(
        key="hardwareswap_paypal",
        name="r/hardwareswap with PayPal Goods and Services",
        platform="hardwareswap",
        schedule=FeeSchedule(payment_percent_bps=299),
        buyer_tax_bps=0,
        summary="PayPal charges 2.99% of the full payment, with no fixed fee.",
        notes=(
            "This assumes that no sales tax is added, which is normal between private people.",
            "PayPal's page does not say whether shipping counts. This preset assumes that it does.",
            "PayPal keeps its fee when you refund a buyer.",
        ),
        source_url="https://www.paypal.com/us/business/paypal-business-fees",
        checked_on=_CHECKED_ON,
    ),
    FeePreset(
        key="local_cash",
        name="Local cash sale",
        platform="local",
        schedule=FeeSchedule(),
        buyer_tax_bps=None,
        summary="No fee when the buyer pays you in cash.",
        notes=("Travel to meet the buyer is still a cost. Add it to your other selling costs.",),
        source_url="",
        checked_on=_CHECKED_ON,
    ),
)


def preset(key: str) -> FeePreset:
    """Look a preset up by its key. An unknown key raises KeyError."""
    for candidate in FEE_PRESETS:
        if candidate.key == key:
            return candidate
    raise KeyError(f"unknown fee preset: {key}")
