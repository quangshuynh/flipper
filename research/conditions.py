"""For which condition a price counts.

What a tested one brings says nothing about the same thing once it is broken. So an expected price
or a value belongs to the condition that was known when it was entered.
"""

from __future__ import annotations

from deals.comparables import ComparableCondition

_FOR_PARTS = ComparableCondition.FOR_PARTS.value
# What a thing in each condition is called in a sentence about its price.
_ONE = {
    ComparableCondition.NEW.value: "a new one",
    ComparableCondition.OPEN_BOX.value: "an open-box one",
    ComparableCondition.USED_TESTED.value: "a tested one",
    ComparableCondition.USED_UNTESTED.value: "an untested one",
    _FOR_PARTS: "a broken one",
}


def one_in(condition: str | None) -> str:
    """Name a thing by its condition, as in "a tested one"."""
    return _ONE.get(condition or "", "one in another condition")


def is_for_another(condition: str | None, now: str | None) -> bool:
    """Whether a price was for a thing in another condition than it is in now.

    Not knowing one of the two contradicts nothing. Only a broken one needs a price that says so,
    because what others pay is for working ones.
    """
    if now == _FOR_PARTS:
        return condition != _FOR_PARTS
    return None not in (condition, now) and condition != now
