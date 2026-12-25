"""What an offer would leave, and how it compares with the price the owner has in mind."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from inventory.amounts import format_money
from marketplace.fee_profiles import FeeProfile
from marketplace.listings import ListingRecord
from marketplace.offers import OfferRecord
from marketplace.price_ladder import listing_of, plan_there, whose_fees
from marketplace.pricing import Outcome, PricingPlan


@dataclass(frozen=True)
class OfferCheck:
    """One offer with its estimate. Nothing here says that a sale has happened."""

    offer: OfferRecord
    listing: ListingRecord | None  # where it was made
    outcome: Outcome  # at the counter-offer, once there is one
    fees: str  # whose fees count, where they are not the ones planned for the item
    remarks: tuple[str, ...]


def check_offer(
    plan: PricingPlan,
    offer: OfferRecord,
    *,
    listings: Sequence[ListingRecord],
    profiles: Sequence[FeeProfile],
) -> OfferCheck:
    """Work out one offer with the fees and the shipping of the listing it came from."""
    price = offer.amount_cents if offer.counter_cents is None else offer.counter_cents
    listing = listing_of(offer, listings)
    there = plan_there(plan, offer.platform, listing, profiles)
    outcome = there.at(price)
    assert outcome is not None  # an offer always has an amount
    return OfferCheck(
        offer,
        listing,
        outcome,
        whose_fees(plan, there, offer.platform),
        tuple(filter(None, (_against_lowest(plan, price), _against_asking(price, listing)))),
    )


def _against_lowest(plan: PricingPlan, price: int) -> str:
    lowest = plan.inputs.minimum_offer_cents
    if lowest is None:
        return ""
    if price < lowest:
        return f"{format_money(lowest - price)} below the lowest you accept"
    if price == lowest:
        return "Exactly the lowest you accept"
    return f"{format_money(price - lowest)} above the lowest you accept"


def _against_asking(price: int, listing: ListingRecord | None) -> str:
    if listing is None or not listing.asking_price_cents:
        return ""
    verb = "ask" if listing.active else "asked"
    asked = f"the {format_money(listing.asking_price_cents)} you {verb} there"
    share = f"{Decimal(price) / listing.asking_price_cents:.0%}"
    difference = price - listing.asking_price_cents
    if share == "100%" and difference:  # so close that only the rounding makes it all of it
        side = "below" if difference < 0 else "above"
        return f"{format_money(abs(difference))} {side} {asked}"
    return f"{share} of {asked}"
