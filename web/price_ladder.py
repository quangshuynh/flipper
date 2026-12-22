"""Every price that matters for one item, from the lowest to the highest.

Seen in one list, they answer the questions that come up while selling: does this offer still make
money, how far can the price drop, and is the target above what others were paid.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from inventory.amounts import format_money, format_percent
from marketplace.listings import ListingRecord
from marketplace.offers import OfferRecord
from marketplace.pricing import Outcome, PricingPlan
from research.values import ValueRecord


@dataclass(frozen=True)
class Rung:
    label: str
    outcome: Outcome
    is_target: bool = False  # worked out to reach something, instead of asked or offered
    is_main: bool = False  # the price the receipt beside the list is about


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
) -> PriceLadder:
    """Collect the prices that are known, and let the plan say what a sale at each would leave."""
    active = [listing for listing in listings if listing.active]
    asked = [(f"You ask on {listing.label}", listing.asking_price_cents) for listing in active]
    planned = plan.inputs.asking_price_cents
    if planned not in [cents for _, cents in asked]:
        asked.append(("Your planned price" if active else "Your asking price", planned))
    # The first price that is known is the one the receipt works out line by line.
    prices = [
        ("The price you entered", tried),
        *asked,
        ("What it is worth", None if value is None else value.value_cents),
        ("Your lowest offer", plan.inputs.minimum_offer_cents),
        *(
            (f"Offer on {offer.label}, {offer.received_on}", offer.amount_cents)
            for offer in offers
            if offer.undecided
        ),
    ]
    known = [(label, cents) for label, cents in prices if cents is not None]
    rungs = [
        Rung(label, plan.at(cents), is_main=place == 0)
        for place, (label, cents) in enumerate(known)
    ]

    unreachable = []
    for label, target in _targets(plan):
        if target.price_cents is not None:
            rungs.append(Rung(label, plan.at(target.price_cents), is_target=True))
        elif target.impossible and target.impossible not in unreachable:
            unreachable.append(target.impossible)
    rungs.sort(key=lambda rung: (rung.outcome.price_cents, not rung.is_target))
    return PriceLadder(tuple(rungs), tuple(unreachable))


def _targets(plan: PricingPlan):
    yield "Break even", plan.break_even
    if (target := plan.for_target_profit) is not None:
        yield f"To earn {format_money(plan.inputs.target_profit_cents)}", target
    if (target := plan.for_target_return) is not None:
        yield f"To earn {format_percent(plan.inputs.target_roi_bps)}% on its cost", target
