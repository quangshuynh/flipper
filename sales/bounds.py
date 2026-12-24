"""How far a result can still move while something about it is unknown, and the words for that."""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal
from enum import StrEnum

from inventory.amounts import format_share


class Bound(StrEnum):
    """What is certain about a result. The later members leave more open."""

    EXACT = "exact"  # nothing is unknown
    HIGHEST = "highest"  # what is unknown can only be a cost, so the result can only get lower
    OPEN = "open"  # it can still go either way

    @classmethod
    def of_sum(cls, parts: Iterable[Bound]) -> Bound:
        """What is certain about a sum of results, which is no more than about any part of it."""
        return max(parts, key=list(cls).index, default=cls.EXACT)


def bound_of_return(left: Decimal | int, *, cost_known: bool) -> Bound:
    """What is certain about a profit divided by the cost of the item.

    ``left`` is what the sale brought in after selling costs. As long as that is not negative, any
    further cost of the item lowers its return. A sale that lost money before the item was even
    counted is different: the same loss is then spread over a higher cost.
    """
    if cost_known:
        return Bound.EXACT
    return Bound.HIGHEST if left >= 0 else Bound.OPEN


def with_limit(amount: str, bound: Bound, *, loss: bool = False) -> str:
    """Add what is certain to a written amount. ``loss`` is for a loss that is named as one."""
    match bound:
        case Bound.HIGHEST:
            return f"{'at least' if loss else 'at most'} {amount}"
        case Bound.OPEN:
            return f"{amount} so far"
    return amount


def share_with_limit(share: Decimal, bound: Bound, name: str = "") -> str:
    """Write a margin or a return in percent with what is certain about it."""
    text = f"{format_share(share)} {name}".rstrip()
    if bound is Bound.HIGHEST and share < 0:
        return f"{text} or lower"
    return with_limit(text, bound)
