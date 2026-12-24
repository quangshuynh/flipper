"""What the plan for a possible purchase comes down to, in one sentence or two."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from inventory.amounts import format_money, format_percent
from research.buying_plan import BuyingPlan
from research.prospects import BOUGHT


@dataclass(frozen=True)
class BuyingAdvice:
    """What to pay at most, and how the seller's price compares with that."""

    heading: str
    text: str
    price_cents: int | None = None  # the most to pay, when there is such a price
    asking: str = ""  # how the seller's price compares with it, as a sentence of its own
    is_met: bool | None = None  # whether the asking price is low enough, or ``None`` if unknown


def buying_advice(plan: BuyingPlan) -> BuyingAdvice:
    """Put the limit into words. Without a target it is the price at which nothing is earned."""
    is_over = plan.prospect.status == BOUGHT
    has_target = plan.limit is not None
    limit = plan.limit if has_target else plan.break_even
    if limit.missing:
        needs = listed(
            [name if name.startswith("your ") else f"the {name}" for name in limit.missing]
        )
        if is_over:
            return BuyingAdvice("No limit was worked out", f"It still needed {needs}.")
        outdated = f" {plan.outdated_expectation}." if plan.outdated_expectation else ""
        return BuyingAdvice("No limit yet", f"It still needs {needs}.{outdated}")
    if limit.price_cents is None:
        if has_target:
            return BuyingAdvice("No price reaches your target", limit.impossible, is_met=False)
        return BuyingAdvice(
            "You would lose money at any price",
            "Even a free one would bring in less than it costs you.",
            is_met=False,
        )
    price = format_money(limit.price_cents, plan.currency)
    text = asking = _compared(plan, limit.price_cents, is_over)
    if not has_target:
        heading = f"You {'would have lost' if is_over else 'lose'} money above {price}"
    else:
        heading = f"{'Your limit was' if is_over else 'Pay at most'} {price}"
        text = f"That {'would have left' if is_over else 'leaves'} you {_target(plan)}. {asking}"
    is_met = plan.asking_cents <= limit.price_cents
    return BuyingAdvice(heading, text, limit.price_cents, asking, is_met)


def _target(plan: BuyingPlan) -> str:
    """What the owner wants to earn. Both parts are least amounts, so one may turn out higher."""
    wanted = []
    if plan.inputs.target_profit_cents is not None:
        wanted.append(format_money(plan.inputs.target_profit_cents, plan.currency))
    if plan.inputs.target_roi_bps is not None:
        wanted.append(f"{format_percent(plan.inputs.target_roi_bps)}% of what it costs")
    return f"at least {listed(wanted)}"


def _compared(plan: BuyingPlan, limit_cents: int, is_over: bool) -> str:
    asks = "asked" if is_over else "asks"
    difference = plan.asking_cents - limit_cents
    if not difference:
        return f"That {'was' if is_over else 'is'} what the seller {asks}."
    amount = format_money(abs(difference), plan.currency)
    return f"The seller {asks} {amount} {'more' if difference > 0 else 'less'}."


def listed(names: Sequence[str]) -> str:
    """Join names the way a sentence does, for example ``fees, shipping and tax``."""
    *most, last = names
    return f"{', '.join(most)} and {last}" if most else last
