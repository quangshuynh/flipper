"""Every price that matters for one item, from the lowest to the highest.

Seen in one list, they answer the questions that come up while selling: does this offer still make
money, how far can the price drop, and is the target above what others were paid.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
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
    listing: ListingRecord | None = None  # where it was asked or offered
    note: str = ""  # the total behind the price, where the shipping was taken off


@dataclass(frozen=True)
class PriceLadder:
    rungs: tuple[Rung, ...]
    unreachable: tuple[str, ...]  # why a target, or the value, has no price

    @property
    def main(self) -> Rung | None:
        return next((rung for rung in self.rungs if rung.is_main), None)


def price_ladder(
    plan: PricingPlan,
    *,
    value: ValueRecord | None = None,
    why_no_value: str = "",
    listings: Sequence[ListingRecord] = (),
    offers: Sequence[OfferRecord] = (),
    tried: int | None = None,
    profiles: Sequence[FeeProfile] = (),
) -> PriceLadder:
    """Collect the prices that are known, and let the plan say what a sale at each would leave.

    ``profiles`` are the owner's fees, for prices that belong to another marketplace than the one
    the item is planned for. ``listings`` may include ended ones, because an offer can outlive its
    listing. ``why_no_value`` says why there is no value although somebody looked.
    """
    rungs: list[Rung] = []
    unreachable: list[str] = []

    def add(
        label: str,
        cents: int | None,
        platform: str = "",
        listing: ListingRecord | None = None,
        note: str = "",
    ) -> None:
        if cents is None:
            return
        there = plan_there(plan, platform, listing, profiles) if platform else plan
        rungs.append(
            Rung(
                label,
                there.at(cents),
                is_main=not rungs,  # the first price that is known
                fees=whose_fees(plan, there, platform) if platform else "",
                listing=listing,
                note=note,
            )
        )

    active = [listing for listing in listings if listing.active]
    add("The price you entered", tried)
    for listing in active:
        add(f"You ask on {listing.label}", listing.asking_price_cents, listing.platform, listing)
    if plan.inputs.asking_price_cents not in [one.asking_price_cents for one in active]:
        planned = "Your planned price" if active else "Your asking price"
        add(planned, plan.inputs.asking_price_cents)
    if value is None:
        if why_no_value:
            unreachable.append(f"{why_no_value}, so there is no line for what it is worth.")
    else:
        # A buyer pays the value in all, so the price is what the shipping leaves of it.
        total, shipping = value.value_cents, plan.inputs.buyer_shipping_cents
        if shipping is None:
            unreachable.append(
                f"It is worth {format_money(total)} with shipping. Which price that leaves depends "
                "on the shipping the buyer pays, and that is still unknown."
            )
        elif total > shipping:
            note = f"{format_money(total)} with shipping" if shipping else ""
            add("What it is worth", total - shipping, note=note)
    add("Your lowest offer", plan.inputs.minimum_offer_cents)
    for offer in offers:
        if offer.undecided:
            add(
                f"Offer on {offer.label}, {offer.received_on}",
                offer.amount_cents,
                offer.platform,
                listing_of(offer, listings),
            )

    for label, target in _targets(plan):
        if target.price_cents is not None:
            rungs.append(Rung(label, plan.at(target.price_cents), is_target=True))
        elif target.impossible and target.impossible not in unreachable:
            unreachable.append(target.impossible)
    rungs.sort(key=lambda rung: (rung.outcome.price_cents, not rung.is_target))
    return PriceLadder(tuple(rungs), tuple(unreachable))


def plan_there(
    plan: PricingPlan,
    platform: str,
    listing: ListingRecord | None,
    profiles: Sequence[FeeProfile],
) -> PricingPlan:
    """The plan for a sale in one place: the fees charged there, and the shipping of its listing.

    What the buyer pays for shipping is noted with each listing. As long as it is not, it is
    unknown there, whatever was planned. Without a listing, the shipping that was planned counts.
    """
    there = plan.on_marketplace(platform, profiles)
    if listing is None:
        return there
    shipping = listing.buyer_shipping_cents
    return replace(there, inputs=replace(there.inputs, buyer_shipping_cents=shipping))


def listing_of(offer: OfferRecord, listings: Sequence[ListingRecord]) -> ListingRecord | None:
    """Find the listing that an offer came from."""
    if offer.listing_id is None:
        return None
    return next((one for one in listings if one.listing_id == offer.listing_id), None)


def whose_fees(plan: PricingPlan, there: PricingPlan, platform: str) -> str:
    """Name the fees behind a result in one place, where they are not the ones that were planned."""
    if there.schedule is None:
        return f"No fees are set up for {channel_label(platform)}"
    if there.profile == plan.profile:
        return ""
    return f"With your “{there.profile.name}” fees"


def expected_fees(
    plan: PricingPlan,
    platform: str,
    profiles: Sequence[FeeProfile],
    price_cents: int | None,
    buyer_shipping_cents: int | None,
    *,
    in_part: bool = False,
) -> str:
    """Say what the fees of a sale should come to, so that a wrong amount stands out.

    ``in_part`` is for fees of which some are recorded already.
    """
    if price_cents is None:
        return ""
    there = plan.on_marketplace(platform, profiles)
    cents = there.fees_on(price_cents, buyer_shipping_cents)
    if cents is None:
        return ""
    whose = f"Your “{there.profile.name}” fees" if there.profile is not None else "Your fees"
    amount = f"{whose} would come to about {format_money(cents)}"
    return f"{amount} in all." if in_part else f"{amount}. Enter what was really charged."


def expected_costs(
    plan: PricingPlan,
    sale: SaleRecord,
    profiles: Sequence[FeeProfile],
    recorded: Collection[str],
) -> dict[str, str]:
    """What the plan of a sold item expected, by kind of cost, so that a mistyped one stands out.

    ``recorded`` names the kinds that have an amount already. The plan is for all of such a kind,
    and what can still be entered is only the rest.
    """
    if sale.currency != "USD":
        return {}
    price = sale.gross_amount if sale.item_revenue is None else sale.item_revenue
    try:
        platform = channel_key(sale.marketplace)
    except ValueError:  # an imported name that no fee profile could have
        platform = sale.marketplace
    fees = expected_fees(
        plan,
        platform,
        profiles,
        _whole_cents(price),
        _whole_cents(sale.gross_amount - price),
        in_part="fees" in recorded,
    )
    expected = {"fees": fees} if fees else {}
    if plan.inputs.seller_shipping_cents is not None:
        planned = format_money(plan.inputs.seller_shipping_cents)
        in_all = " in all" if "shipping" in recorded else ""
        expected["shipping"] = f"You planned {planned}{in_all} for the label, box, and packing."
    return expected


def _whole_cents(amount: Decimal) -> int:
    return int((amount * 100).to_integral_value(rounding=ROUND_HALF_UP))


def _targets(plan: PricingPlan):
    yield "Break even", plan.break_even
    if (target := plan.for_target_profit) is not None:
        yield f"To earn {format_money(plan.inputs.target_profit_cents)}", target
    if (target := plan.for_target_return) is not None:
        yield f"To earn {format_percent(plan.inputs.target_roi_bps)}% on its cost", target
