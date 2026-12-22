"""Every price that matters for one item, from the lowest to the highest.

Seen in one list, they answer the questions that come up while selling: does this offer still make
money, how far can the price drop, and is the target above what others were paid.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING

from inventory.amounts import format_money, format_percent
from marketplace.channels import channel_key, channel_label
from marketplace.fee_profiles import FeeProfile
from marketplace.listings import ListingRecord
from marketplace.offers import OfferRecord
from marketplace.pricing import Outcome, PricingPlan

if TYPE_CHECKING:
    from inventory.store import SaleRecord
    from research.values import ValueRecord


@dataclass(frozen=True)
class Rung:
    label: str
    outcome: Outcome
    is_target: bool = False  # worked out to reach something, instead of asked or offered
    is_main: bool = False  # the price the receipt beside the list is about
    fees: str = ""  # whose fees count, where they are not the ones planned for the item


@dataclass(frozen=True)
class PriceLadder:
    rungs: tuple[Rung, ...]
    unreachable: tuple[str, ...]  # why a target has no price at all

    @property
    def main(self) -> Rung | None:
        return next((rung for rung in self.rungs if rung.is_main), None)


def price_ladder(
    plan: PricingPlan,
    *,
    value: ValueRecord | None = None,
    listings: Sequence[ListingRecord] = (),
    offers: Sequence[OfferRecord] = (),
    tried: int | None = None,
    profiles: Sequence[FeeProfile] = (),
) -> PriceLadder:
    """Collect the prices that are known, and let the plan say what a sale at each would leave.

    ``profiles`` are the owner's fees, for prices that belong to another marketplace than the one
    the item is planned for.
    """
    active = [listing for listing in listings if listing.active]
    asked = [
        (f"You ask on {listing.label}", listing.asking_price_cents, listing.platform)
        for listing in active
    ]
    planned = plan.inputs.asking_price_cents
    if planned not in [cents for _, cents, _ in asked]:
        asked.append(("Your planned price" if active else "Your asking price", planned, None))
    # The first price that is known is the one the receipt works out line by line.
    prices = [
        ("The price you entered", tried, None),
        *asked,
        ("What it is worth", None if value is None else value.value_cents, None),
        ("Your lowest offer", plan.inputs.minimum_offer_cents, None),
        *(
            (f"Offer on {offer.label}, {offer.received_on}", offer.amount_cents, offer.platform)
            for offer in offers
            if offer.undecided
        ),
    ]
    rungs = []
    for label, cents, platform in prices:
        if cents is None:
            continue
        there = plan if platform is None else plan.on_marketplace(platform, profiles)
        rungs.append(
            Rung(
                label,
                there.at(cents),
                is_main=not rungs,
                fees="" if there is plan else whose_fees(there, platform),
            )
        )

    unreachable = []
    for label, target in _targets(plan):
        if target.price_cents is not None:
            rungs.append(Rung(label, plan.at(target.price_cents), is_target=True))
        elif target.impossible and target.impossible not in unreachable:
            unreachable.append(target.impossible)
    rungs.sort(key=lambda rung: (rung.outcome.price_cents, not rung.is_target))
    return PriceLadder(tuple(rungs), tuple(unreachable))


def whose_fees(plan: PricingPlan, platform: str) -> str:
    """Name the fees behind a result that does not use the ones planned for the item."""
    if plan.profile is None:
        return f"No fees are set up for {channel_label(platform)}"
    return f"With your “{plan.profile.name}” fees"


def expected_fees(
    plan: PricingPlan,
    platform: str,
    profiles: Sequence[FeeProfile],
    price_cents: int | None,
    buyer_shipping_cents: int | None,
) -> str:
    """Say what the fees of a sale should come to, so that a wrong amount stands out."""
    if price_cents is None:
        return ""
    there = plan.on_marketplace(platform, profiles)
    cents = there.fees_on(price_cents, buyer_shipping_cents)
    if cents is None:
        return ""
    whose = f"Your “{there.profile.name}” fees" if there.profile is not None else "Your fees"
    return f"{whose} would come to about {format_money(cents)}. Enter what was really charged."


def expected_costs(
    plan: PricingPlan, sale: SaleRecord, profiles: Sequence[FeeProfile]
) -> dict[str, str]:
    """What the plan of a sold item expected, by kind of cost, so that a mistyped one stands out."""
    if sale.currency != "USD":
        return {}
    price = sale.gross_amount if sale.item_revenue is None else sale.item_revenue
    try:
        platform = channel_key(sale.marketplace)
    except ValueError:  # an imported name that no fee profile could have
        platform = sale.marketplace
    fees = expected_fees(
        plan, platform, profiles, _whole_cents(price), _whole_cents(sale.gross_amount - price)
    )
    expected = {"fees": fees} if fees else {}
    if plan.inputs.seller_shipping_cents is not None:
        planned = format_money(plan.inputs.seller_shipping_cents)
        expected["shipping"] = f"You planned {planned} for the label, box, and packing."
    return expected


def _whole_cents(amount: Decimal) -> int:
    return int((amount * 100).to_integral_value(rounding=ROUND_HALF_UP))


def _targets(plan: PricingPlan):
    yield "Break even", plan.break_even
    if (target := plan.for_target_profit) is not None:
        yield f"To earn {format_money(plan.inputs.target_profit_cents)}", target
    if (target := plan.for_target_return) is not None:
        yield f"To earn {format_percent(plan.inputs.target_roi_bps)}% on its cost", target
