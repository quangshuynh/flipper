"""How far a result can still move while something about it is unknown, and how that is said."""

from decimal import Decimal
from itertools import product

import pytest

from inventory.amounts import format_share
from sales.bounds import Bound, bound_of_return, share_with_limit, with_limit

COST = Decimal(100)


@pytest.mark.parametrize("left", [Decimal(-40), Decimal(0), Decimal(70), Decimal(130)])
def test_the_limit_of_a_return_holds_whatever_the_cost_turns_out_to_be(left):
    """``left`` is what the sale brought in after selling costs. The cost can only grow."""
    bound = bound_of_return(left, cost_known=False)
    now = (left - COST) / COST
    later = [(left - COST - more) / (COST + more) for more in (Decimal("0.01"), COST, 10 * COST)]
    if bound is Bound.HIGHEST:
        assert all(share <= now for share in later)
    else:
        assert left < 0 and all(share > now for share in later)
    assert bound_of_return(left, cost_known=True) is Bound.EXACT


@pytest.mark.parametrize(
    ("bound", "loss", "expected"),
    [
        (Bound.EXACT, False, "USD 5.00"),
        (Bound.EXACT, True, "USD 5.00"),
        (Bound.HIGHEST, False, "at most USD 5.00"),
        (Bound.HIGHEST, True, "at least USD 5.00"),
        (Bound.OPEN, False, "USD 5.00 so far"),
        (Bound.OPEN, True, "USD 5.00 so far"),
    ],
)
def test_an_amount_carries_the_limit_that_is_certain(bound, loss, expected):
    assert with_limit("USD 5.00", bound, loss=loss) == expected


@pytest.mark.parametrize(
    ("bound", "share", "expected"),
    [
        (Bound.EXACT, "-0.05", "-5.0%"),
        (Bound.HIGHEST, "0.05", "at most 5.0%"),
        (Bound.HIGHEST, "0", "at most 0.0%"),
        (Bound.HIGHEST, "-0.05", "-5.0% or lower"),
        (Bound.OPEN, "0.05", "5.0% so far"),
        (Bound.OPEN, "-0.05", "-5.0% so far"),
    ],
)
def test_a_share_carries_it_too(bound, share, expected):
    assert share_with_limit(Decimal(share), bound) == expected


def test_a_share_can_be_named_inside_its_limit():
    assert share_with_limit(Decimal("0.182"), Bound.EXACT, "margin") == "18.2% margin"
    assert share_with_limit(Decimal("0.182"), Bound.HIGHEST, "margin") == "at most 18.2% margin"
    assert share_with_limit(Decimal(-1), Bound.HIGHEST, "margin") == "-100.0% margin or lower"
    assert share_with_limit(Decimal(-1), Bound.OPEN, "margin") == "-100.0% margin so far"


def test_a_share_never_shows_a_minus_before_zero():
    assert format_share(Decimal("-0.0004")) == format_share(Decimal("0.0004")) == "0.0%"
    assert format_share(Decimal("-0.0006")) == "-0.1%"
    assert format_share(Decimal("12.3456")) == "1,234.6%"


def test_the_loosest_bound_counts_for_a_sum():
    """One part that can move both ways leaves the whole sum without a limit."""
    for first, second in product(Bound, repeat=2):
        joined = Bound.of_sum([first, second])
        assert joined is max(first, second, key=[*Bound].index)
    assert Bound.of_sum([]) is Bound.EXACT
