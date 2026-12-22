"""What an offer would leave, and how it compares with the price the owner has in mind."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from inventory.amounts import format_money
from marketplace.fee_profiles import FeeProfile
from marketplace.listings import ListingRecord
from marketplace.offers import OfferRecord
from marketplace.price_ladder import whose_fees
from marketplace.pricing import Outcome, PricingPlan


@dataclass(frozen=True)
class OfferCheck:
    """One offer with its estimate. Nothing here says that a sale has happened."""

    offer: OfferRecord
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
    """Work out one offer with the fees of the marketplace it came from."""
    price = offer.amount_cents if offer.counter_cents is None else offer.counter_cents
    there = plan.on_marketplace(offer.platform, profiles)
    outcome = there.at(price)
    assert outcome is not None  # an offer always has an amount
    return OfferCheck(
        offer,
        outcome,
        "" if there is plan else whose_fees(there, offer.platform),
        tuple(
            filter(None, (_against_lowest(plan, price), _against_asking(offer, price, listings)))
        ),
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


def _against_asking(offer: OfferRecord, price: int, listings: Sequence[ListingRecord]) -> str:
    listing = next((one for one in listings if one.listing_id == offer.listing_id), None)
    if listing is None or not listing.asking_price_cents:
        return ""
    share = Decimal(price) / listing.asking_price_cents
    return f"{share:.0%} of the {format_money(listing.asking_price_cents)} you ask there"
