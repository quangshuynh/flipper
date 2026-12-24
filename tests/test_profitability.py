"""Selling estimates and the prices that reach a target: exact, and honest about unknowns."""

from __future__ import annotations

import random
from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from itertools import product

import pytest

from sales.profitability import (
    FeeSchedule,
    PriceTarget,
    PurchaseLimit,
    SellingAssumptions,
    break_even_price,
    estimate_sale,
    highest_purchase_price,
    net_profit_cents,
    price_for_net,
    price_for_profit,
    price_for_roi,
    purchase_tax_cents,
    return_on_investment,
)


def assume(
    *,
    percent=0,
    fixed=0,
    minimum=0,
    promoted=0,
    payment=0,
    payment_fixed=0,
    fee_on_shipping=True,
    fee_on_tax=False,
    shipping=0,
    label=0,
    other=0,
    tax=None,
) -> SellingAssumptions:
    """Assumptions in short form: rates in basis points, everything else in cents.

    `shipping` is what the buyer pays and `label` what the seller pays. Only the buyer's tax rate
    is unknown until a test gives it.
    """
    fees = FeeSchedule(
        percent_bps=percent,
        fixed_cents=fixed,
        minimum_cents=minimum,
        promoted_bps=promoted,
        payment_percent_bps=payment,
        payment_fixed_cents=payment_fixed,
        on_buyer_shipping=fee_on_shipping,
        on_sales_tax=fee_on_tax,
    )
    return SellingAssumptions(fees, shipping, label, other, tax)


EBAY = {"percent": 1360, "fixed": 40, "fee_on_tax": True}
NOTHING_KNOWN = SellingAssumptions(None, None, None, None)

# --- Estimating one sale ---


def test_ebays_published_fee_example():
    # eBay's own example: 13.6 % of a $210.50 order, plus $0.40, is $29.03.
    assert estimate_sale(21050, assume(tax=0, **EBAY)).marketplace_fee_cents == 2903

    # The same $210.50 as a $190.00 item, $10.00 shipping and $10.50 sales tax (5.25 %).
    estimate = estimate_sale(19000, assume(shipping=1000, tax=525, **EBAY))
    assert estimate.marketplace_fee_cents == 2903
    assert estimate.net_cents == 20000 - 2903  # the tax passes through; it is never income


def test_net_is_what_the_buyer_pays_the_seller_minus_every_cost():
    fees = {"percent": 1000, "fixed": 40, "promoted": 200, "payment": 300, "payment_fixed": 49}
    estimate = estimate_sale(10000, assume(shipping=1200, label=950, other=75, tax=0, **fees))

    assert estimate.marketplace_fee_cents == 1120 + 40
    assert estimate.promoted_fee_cents == 224
    assert estimate.payment_fee_cents == 336 + 49
    assert estimate.total_fees_cents == 1769
    assert estimate.net_cents == 11200 - 1769 - 950 - 75
    assert estimate.missing == ()


@pytest.mark.parametrize(
    ("fee_on_shipping", "fee_on_tax", "marketplace", "promoted"),
    [
        (False, False, 1000, 200),  # the $100.00 price alone
        (True, False, 1100, 220),  # plus $10.00 shipping
        (False, True, 1110, 222),  # price plus $11.00 tax, which is due on shipping too
        (True, True, 1210, 242),  # everything the buyer pays
    ],
)
def test_percentages_apply_to_the_base_the_schedule_names(
    fee_on_shipping, fee_on_tax, marketplace, promoted
):
    base = {"fee_on_shipping": fee_on_shipping, "fee_on_tax": fee_on_tax}
    estimate = estimate_sale(
        10000, assume(shipping=1000, tax=1000, percent=1000, promoted=200, payment=300, **base)
    )

    assert estimate.marketplace_fee_cents == marketplace
    assert estimate.promoted_fee_cents == promoted
    assert estimate.payment_fee_cents == 363  # always 3 % of the full $121.00 payment
    assert estimate.net_cents == 11000 - marketplace - promoted - 363


def test_each_fee_line_rounds_half_up_on_its_own():
    three_fees = assume(percent=500, promoted=500, payment=500, tax=0)

    # 5 % of 10 cents is exactly half a cent. One combined 15 % fee would be 2 cents, not 3.
    estimate = estimate_sale(10, three_fees)
    assert estimate.marketplace_fee_cents == 1
    assert estimate.promoted_fee_cents == 1
    assert estimate.payment_fee_cents == 1
    assert estimate.net_cents == 7

    assert estimate_sale(9, three_fees).net_cents == 9  # 0.45 of a cent rounds down each time


def test_sales_tax_is_rounded_to_the_cent_before_a_fee_applies_to_it():
    # 5 % of $10.50 is 52.5 cents, so the buyer pays $11.03 and half of that is $5.515.
    estimate = estimate_sale(1050, assume(payment=5000, tax=500))

    assert estimate.payment_fee_cents == 552  # half of an unrounded $11.025 would give 551


@pytest.mark.parametrize(("price", "fee"), [(0, 80), (494, 80), (504, 80), (505, 81), (1000, 130)])
def test_minimum_fee_replaces_a_smaller_percentage_plus_fixed_fee(price, fee):
    estimate = estimate_sale(price, assume(percent=1000, fixed=30, minimum=80))

    assert estimate.marketplace_fee_cents == fee
    assert estimate.net_cents == price - fee


# --- Unknown inputs ---


def test_nothing_known_names_every_input_and_reports_no_amounts():
    estimate = estimate_sale(10000, NOTHING_KNOWN)

    assert estimate.missing == (
        "selling fees",
        "shipping the buyer pays",
        "shipping you pay",
        "other selling costs",
    )
    assert estimate.marketplace_fee_cents is None
    assert estimate.promoted_fee_cents is None
    assert estimate.payment_fee_cents is None
    assert estimate.total_fees_cents is None
    assert estimate.net_cents is None


@pytest.mark.parametrize(
    ("field", "name"),
    [
        ("fees", "selling fees"),
        ("buyer_shipping_cents", "shipping the buyer pays"),
        ("buyer_tax_bps", "buyer's sales tax rate"),
        ("seller_shipping_cents", "shipping you pay"),
        ("other_costs_cents", "other selling costs"),
    ],
)
def test_a_single_unknown_input_is_named_and_leaves_the_net_unknown(field, name):
    known = assume(tax=800, **EBAY)
    assert estimate_sale(10000, known).net_cents is not None

    estimate = estimate_sale(10000, replace(known, **{field: None}))

    assert estimate.missing == (name,)
    assert estimate.net_cents is None


@pytest.mark.parametrize("unknown", [{"shipping": None, "tax": 800}, {"tax": None}])
def test_fees_that_do_not_depend_on_the_unknown_input_stay_known(unknown):
    # The marketplace looks at the price alone; the payment fee is on everything the buyer pays.
    estimate = estimate_sale(
        10000, assume(percent=1000, payment=300, fee_on_shipping=False, **unknown)
    )

    assert estimate.marketplace_fee_cents == 1000
    assert estimate.promoted_fee_cents == 0  # a zero rate is a known zero on any amount
    assert estimate.payment_fee_cents is None
    assert estimate.total_fees_cents is None
    assert estimate.net_cents is None


@pytest.mark.parametrize(("tax", "fee"), [(800, None), (0, 1000)])
def test_a_fee_on_tax_depends_on_shipping_unless_there_is_no_tax(tax, fee):
    # Tax is due on shipping too, so an unknown shipping charge makes the tax unknown.
    fees = {"percent": 1000, "fee_on_shipping": False, "fee_on_tax": True}
    estimate = estimate_sale(10000, assume(shipping=None, tax=tax, **fees))

    assert estimate.marketplace_fee_cents == fee


@pytest.mark.parametrize(
    "fees",
    [
        {},
        {"percent": 1000, "promoted": 200},  # percentages that leave tax out
        {"fixed": 40, "minimum": 80, "payment_fixed": 49, "fee_on_tax": True},  # flat fees
    ],
)
def test_an_irrelevant_tax_rate_is_neither_needed_nor_counted(fees):
    unknown = estimate_sale(10000, assume(tax=None, **fees))

    assert unknown.missing == ()
    assert unknown == estimate_sale(10000, assume(tax=800, **fees))


@pytest.mark.parametrize(
    "fees",
    [
        {"percent": 1000, "fee_on_tax": True},
        {"promoted": 200, "fee_on_tax": True},
        {"payment": 299},  # the processor's cut always includes the tax
    ],
)
def test_the_tax_rate_is_needed_once_a_percentage_applies_to_it(fees):
    estimate = estimate_sale(10000, assume(tax=None, **fees))

    assert estimate.missing == ("buyer's sales tax rate",)
    assert estimate.net_cents is None


# --- Numbers that cannot be money or rates ---


@pytest.mark.parametrize("value", [-1, True, 13.6, Decimal("13.6"), "1360", None])
@pytest.mark.parametrize(
    "field", ["percent", "fixed", "minimum", "promoted", "payment", "payment_fixed"]
)
def test_fee_schedule_accepts_only_nonnegative_whole_numbers(field, value):
    with pytest.raises(ValueError):
        assume(**{field: value})


@pytest.mark.parametrize("field", ["percent", "promoted", "payment"])
def test_a_single_rate_can_reach_but_not_exceed_100_percent(field):
    assume(**{field: 10_000})
    with pytest.raises(ValueError, match="100 %"):
        assume(**{field: 10_001})


@pytest.mark.parametrize(
    "wrong",
    [
        {"shipping": -1},
        {"shipping": 9.99},
        {"label": -1},
        {"other": Decimal("1.50")},
        {"other": False},
        {"tax": -1},
        {"tax": 8.25},
        {"tax": 10_001},
    ],
)
def test_assumptions_reject_amounts_that_are_not_whole_and_nonnegative(wrong):
    with pytest.raises(ValueError):
        assume(**wrong)


@pytest.mark.parametrize("price", [-1, 99.99, True, None])
def test_a_price_is_a_nonnegative_whole_number_of_cents(price):
    with pytest.raises(ValueError):
        estimate_sale(price, assume())


# --- Profit and return on investment ---


def test_profit_is_the_net_minus_the_item_cost_and_may_be_a_loss():
    estimate = estimate_sale(5000, assume(label=500))

    assert net_profit_cents(estimate, 3500) == 1000
    assert net_profit_cents(estimate, 6000) == -1500
    assert net_profit_cents(estimate, 0) == 4500  # an item that was free has a known cost


def test_profit_is_unknown_without_the_item_cost_or_the_net():
    assert net_profit_cents(estimate_sale(5000, assume()), None) is None
    assert net_profit_cents(estimate_sale(5000, assume(label=None)), 3500) is None


def test_return_on_investment_is_a_ratio_of_the_item_cost():
    assert return_on_investment(2500, 10000) == Decimal("0.25")
    assert return_on_investment(-2500, 10000) == Decimal("-0.25")
    assert return_on_investment(0, 10000) == 0
    assert return_on_investment(3, 1) == 3  # an item that cost a single cent still has a return


@pytest.mark.parametrize(("profit", "cost"), [(None, 10000), (2500, None), (2500, 0), (0, 0)])
def test_return_on_investment_is_undefined_when_unknown_or_when_the_item_was_free(profit, cost):
    assert return_on_investment(profit, cost) is None


def test_an_item_can_cost_less_than_nothing_after_its_rebates():
    kept = estimate_sale(5000, assume(label=800))
    assert kept.net_cents == 4200
    assert net_profit_cents(kept, -200) == 4400
    # The sale may lose what the rebates left over. A return on such a cost has no meaning.
    assert break_even_price(-200, assume(label=800)) == PriceTarget(600)
    assert break_even_price(-900, assume(label=800)) == PriceTarget(0)
    assert return_on_investment(4400, -200) is None
    assert price_for_roi(-200, 2500, assume()) == price_for_roi(0, 2500, assume())


@pytest.mark.parametrize("cost", [35.00, True])
def test_an_item_cost_is_a_whole_number_of_cents(cost):
    with pytest.raises(ValueError):
        net_profit_cents(estimate_sale(5000, assume()), cost)
    with pytest.raises(ValueError):
        return_on_investment(1000, cost)
    with pytest.raises(ValueError):
        break_even_price(cost, assume())
    with pytest.raises(ValueError):
        price_for_roi(cost, 2500, assume())


# --- The price that reaches a target ---


def test_break_even_price_recovers_the_item_cost_and_every_selling_cost():
    assumptions = assume(label=800, tax=0, **EBAY)

    # $50.23 - $6.83 - $0.40 - $8.00 = $35.00. One cent less has the same fee and falls short.
    assert break_even_price(3500, assumptions) == PriceTarget(5023)
    assert estimate_sale(5022, assumptions).net_cents == 3499


def test_a_price_is_only_an_answer_if_no_higher_price_falls_short_again():
    # Three separate 5 % fees all round up to a cent at 10 cents, so the net goes 8, 9, 7, 8, 9.
    three_fees = assume(percent=500, promoted=500, payment=500, tax=0)
    assert [estimate_sale(price, three_fees).net_cents for price in range(8, 13)] == [8, 9, 7, 8, 9]

    assert price_for_net(8, three_fees).price_cents == 11
    assert price_for_net(7, three_fees).price_cents == 7


@pytest.mark.parametrize(("target", "price"), [(-80, 0), (-79, 1), (500, 580), (1000, 1111)])
def test_target_price_with_a_minimum_fee(target, price):
    # 10 % but at least $0.80: the minimum decides up to $8.00 and the percentage above it.
    assert price_for_net(target, assume(percent=1000, minimum=80)).price_cents == price


@pytest.mark.parametrize(("target", "price"), [(100, 0), (200, 0), (201, 1)])
def test_shipping_the_buyer_pays_counts_toward_the_target(target, price):
    assert price_for_net(target, assume(shipping=1000, label=800)).price_cents == price


def test_a_deliberate_loss_is_a_valid_target():
    no_fees = assume(label=500)

    assert price_for_net(-300, no_fees).price_cents == 200
    assert price_for_net(-500, no_fees).price_cents == 0
    assert price_for_net(-9999, no_fees).price_cents == 0  # never a negative price
    assert price_for_profit(5000, -1000, no_fees).price_cents == 4500


def test_profit_target_is_added_to_the_item_cost():
    assert price_for_profit(5000, 1500, assume(label=500)).price_cents == 7000
    assert break_even_price(0, assume(label=500)).price_cents == 500  # a free item still ships


@pytest.mark.parametrize(
    ("roi_bps", "price"),
    [
        (0, 333),
        (1000, 367),  # 10 % of $3.33 is 33.3 cents. 33 would be 9.9 %, so the profit must be 34.
        (-1000, 300),  # a 10 % loss is at most 33.3 cents, so 33. Losing 34 would be 10.2 %.
        (20_000, 999),
        (-10_000, 0),
    ],
)
def test_roi_target_is_really_met_after_rounding(roi_bps, price):
    assert price_for_roi(333, roi_bps, assume()).price_cents == price


def test_an_item_that_cost_one_cent_still_has_a_price_for_its_return():
    assert price_for_roi(1, 10_000, assume(label=100)) == PriceTarget(102)


def test_roi_price_for_a_free_item_is_refused_with_a_reason():
    target = price_for_roi(0, 2500, assume())

    assert target.price_cents is None
    assert target.missing == ()
    assert "cost nothing" in target.impossible


def test_unknown_inputs_leave_the_target_price_unknown_and_are_named():
    selling = estimate_sale(0, NOTHING_KNOWN).missing

    assert price_for_net(1000, NOTHING_KNOWN) == PriceTarget(None, selling)
    assert break_even_price(3500, NOTHING_KNOWN) == PriceTarget(None, selling)
    assert break_even_price(None, NOTHING_KNOWN) == PriceTarget(None, ("item cost", *selling))
    assert price_for_profit(None, 500, assume()) == PriceTarget(None, ("item cost",))
    assert price_for_roi(None, 2500, assume()) == PriceTarget(None, ("item cost",))
    assert price_for_net(1000, assume(**EBAY)) == PriceTarget(None, ("buyer's sales tax rate",))


def test_an_unknown_tax_rate_that_no_fee_uses_does_not_block_the_target_price():
    assert price_for_net(900, assume(percent=1000, tax=None)).price_cents == 1000


@pytest.mark.parametrize("target", [10**9, 0, -(10**9)])
@pytest.mark.parametrize(
    "fees",
    [
        {"percent": 6000, "promoted": 5000},
        {"percent": 9300, "fee_on_tax": True, "tax": 800},  # 93 % of 108 % is over 100 %
        {"percent": 5000, "payment": 4700, "tax": 800},
    ],
)
def test_no_price_is_safe_when_fees_take_more_than_each_extra_dollar(fees, target):
    # Even a target far below zero fails, because every higher price loses more.
    result = price_for_net(target, assume(**fees))

    assert result.price_cents is None
    assert result.missing == ()
    assert result.impossible


@pytest.mark.parametrize(
    ("fees", "best_target", "price"),
    [
        ({"percent": 10_000}, 0, 0),
        ({"percent": 10_000, "shipping": 500, "fee_on_shipping": False}, 500, 0),
        # Two halves of an odd price both round up, so every odd price loses a cent.
        ({"percent": 5000, "promoted": 5000}, -1, 0),
        # Here that happens once in every $100.00: at $50.00, with $49.995 and half a cent.
        ({"percent": 9999, "promoted": 1}, -1, 0),
        # The $1.00 minimum costs more than the price up to $1.00, after which nothing is left.
        ({"percent": 10_000, "minimum": 100}, 0, 100),
    ],
)
def test_fees_of_exactly_100_percent_cap_the_net_whatever_the_price(fees, best_target, price):
    assert price_for_net(best_target, assume(**fees)).price_cents == price

    out_of_reach = price_for_net(best_target + 1, assume(**fees))
    assert out_of_reach.price_cents is None
    assert out_of_reach.impossible


def test_huge_prices_stay_exact():
    # 13.6 % of 10**20 cents is a whole amount, so the answer is known. Floats lose cents here.
    price = 10**20
    kept = 864 * 10**17

    assert price_for_net(kept, assume(percent=1360)).price_cents == price
    assert estimate_sale(price - 1, assume(percent=1360)).net_cents == kept - 1


def test_fees_a_hair_under_100_percent_are_solved_exactly_and_quickly():
    # 99.99 % of a total that includes 0.01 % tax keeps one cent of every extra $1,000,000, so
    # rounding decides the result across hundreds of millions of prices. By hand: at $999,950.00
    # the tax rounds up to $100.00 and the fee on $1,000,050.00 is exactly half a cent short of
    # the whole price, so it rounds up and takes it all. That never happens at a higher price.
    assumptions = assume(percent=9999, fee_on_tax=True, tax=1)
    assert estimate_sale(99_995_000, assumptions).net_cents == 0

    assert price_for_net(1, assumptions).price_cents == 99_995_001


@pytest.mark.parametrize("wrong", [10.5, True, "100", None])
def test_targets_are_whole_numbers(wrong):
    with pytest.raises(ValueError):
        price_for_net(wrong, assume())
    with pytest.raises(ValueError):
        price_for_profit(1000, wrong, assume())
    with pytest.raises(ValueError):
        price_for_roi(1000, wrong, assume())
    with pytest.raises(ValueError):
        return_on_investment(wrong or 0.0, 1000)  # None is allowed there: an unknown profit


def test_a_target_return_cannot_ask_to_lose_more_than_the_item_cost():
    with pytest.raises(ValueError):
        price_for_roi(1000, -10_001, assume())


# --- The target price against an exhaustive scan ---


def scan(assumptions: SellingAssumptions, highest_price: int) -> list[int]:
    return [estimate_sale(price, assumptions).net_cents for price in range(highest_price + 1)]


def lowest_safe_price(nets: list[int], target: int) -> int:
    """One cent above the last scanned price that falls short of the target."""
    falls_short = (price for price in reversed(range(len(nets))) if nets[price] < target)
    return next(falls_short, -1) + 1


def assert_matches_scan(assumptions: SellingAssumptions, probe_prices: tuple[int, ...]) -> None:
    """Compare targets on, just below and just above the net at each probe price.

    The scan runs to twice the highest probe, so a price that falls short again later is seen.
    """
    nets = scan(assumptions, 2 * max(probe_prices))
    for target in sorted({nets[price] + extra for price in probe_prices for extra in (-1, 0, 1)}):
        expected = PriceTarget(lowest_safe_price(nets, target))
        assert price_for_net(target, assumptions) == expected, f"target {target}, {assumptions}"


TAXED = {"fee_on_tax": True, "tax": 800}
ON_PRICE_ONLY = {"fee_on_shipping": False}

VARIED_FEES = {
    "none": assume(),
    "flat only": assume(fixed=40, payment_fixed=49, label=650, other=25),
    "minimum only": assume(minimum=250, shipping=100),
    "one basis point each": assume(percent=1, promoted=1, payment=1, fee_on_tax=True, tax=1),
    "eBay": assume(shipping=1200, label=950, tax=800, **EBAY),
    "eBay, shipping left out": assume(shipping=1200, tax=825, **EBAY, **ON_PRICE_ONLY),
    "eBay, promoted": assume(promoted=750, shipping=799, label=950, tax=625, **EBAY),
    "eBay, promoted, 100 % tax": assume(promoted=1200, tax=10_000, **EBAY),
    "Facebook": assume(percent=1000, minimum=80, shipping=900, **TAXED),
    "large minimum": assume(percent=1000, fixed=9, minimum=300),
    "minimum below the fixed fee": assume(percent=800, fixed=60, minimum=20),
    "minimum and every other fee": assume(
        percent=1500, fixed=30, minimum=220, promoted=1100, payment=349, payment_fixed=49, **TAXED
    ),
    "payment processor only": assume(payment=299, shipping=600, tax=800),
    "Swappa": assume(
        percent=300, payment=349, payment_fixed=49, shipping=1500, tax=800, **ON_PRICE_ONLY
    ),
    "three equal": assume(percent=1500, promoted=1500, payment=1500, tax=0),
    "three equal, taxed": assume(percent=2500, promoted=2500, payment=2500, **TAXED),
    "thirds": assume(percent=3333, promoted=3333, payment=1666, tax=1111),
    "promoted without a percentage": assume(promoted=1700, minimum=99, **TAXED),
    "45 % of a total doubled by tax": assume(percent=4500, fee_on_tax=True, tax=9999),
    "97 % in one fee": assume(percent=9700),
    "97 % in one fee, minimum": assume(percent=9700, minimum=1500, shipping=50),
    "97 % in three fees": assume(percent=5000, promoted=3000, payment=1700, tax=0),
    "97 % including tax": assume(percent=4000, promoted=2981, payment=2000, shipping=77, **TAXED),
    "97 %, tax on the payment only": assume(
        percent=3001, promoted=2459, payment=3929, shipping=321, tax=800
    ),
    "97 %, shipping left out": assume(
        percent=5211, promoted=3770, shipping=1234, label=1100, **TAXED, **ON_PRICE_ONLY
    ),
}


@pytest.mark.parametrize("name", VARIED_FEES)
def test_target_price_matches_a_scan(name):
    assert_matches_scan(VARIED_FEES[name], (0, 1, 9, 80, 400, 1100, 2000))


def random_assumptions(rng: random.Random) -> SellingAssumptions:
    """Any mix of fees that leaves the seller at least 5 % of each extra dollar."""
    while True:
        tax = rng.choice((0, 1, 625, 800, 825, 1000, 2500, 10_000))
        rates = [rng.choice((0, 1, 299, 1000, 1360, rng.randrange(10_000))) for _ in range(3)]
        if sum(rates) * (10_000 + tax) <= 95_000_000:
            break
    return assume(
        percent=rates[0],
        promoted=rates[1],
        payment=rates[2],
        fixed=rng.choice((0, 0, 40, 99)),
        minimum=rng.choice((0, 0, 80, 400)),
        payment_fixed=rng.choice((0, 49)),
        fee_on_shipping=rng.random() < 0.5,
        fee_on_tax=rng.random() < 0.5,
        shipping=rng.choice((0, 1, 799, 1500)),
        label=rng.choice((0, 650)),
        other=rng.choice((0, 123)),
        tax=tax,
    )


@pytest.mark.parametrize("seed", range(40))
def test_target_price_matches_a_scan_with_random_fees(seed):
    assert_matches_scan(random_assumptions(random.Random(seed)), (0, 1, 9, 80, 400, 800))


@pytest.mark.parametrize(
    ("sale", "target", "price"),
    [
        (
            {"percent": 169, "promoted": 1237, "payment": 6, "shipping": 1295, "tax": 932},
            48_312,
            55_834,
        ),
        (
            {"percent": 846, "promoted": 84, "payment": 242, "shipping": 1295, "tax": 546},
            58_806,
            65_803,
        ),
        (
            {
                "percent": 1350,
                "promoted": 573,
                "payment": 3,
                "tax": 504,
                **ON_PRICE_ONLY,
                "shipping": 500,
            },
            59_473,
            73_934,
        ),
    ],
)
def test_four_roundings_in_the_same_direction_are_all_expected(sale, target, price):
    # Rounding moves what these orders keep by more than 1.6 cents, which few orders ever reach.
    assumptions = assume(fee_on_tax=True, **sale)
    assert price_for_net(target, assumptions) == PriceTarget(price)
    assert estimate_sale(price, assumptions).net_cents == target
    assert estimate_sale(price - 1, assumptions).net_cents < target


def test_a_tax_rate_of_zero_adds_nothing_even_to_a_very_large_price():
    sale = assume(payment=299, tax=0)
    price = price_for_net(10**9, sale).price_cents
    assert estimate_sale(price, sale).net_cents == 10**9
    assert estimate_sale(price - 1, sale).net_cents < 10**9


TAX_IN_EVERY_FEE = {"percent": 4000, "promoted": 1000, "payment": 2141, "fee_on_tax": True}
TAX_IN_THE_PAYMENT_FEE = {"percent": 3000, "promoted": 1999, "payment": 4629}


@pytest.mark.parametrize(
    ("assumptions", "highest_probe"),
    [
        (assume(tax=4000, minimum=900, shipping=250, **TAX_IN_EVERY_FEE), 24_000),
        (assume(tax=800, shipping=250, **TAX_IN_THE_PAYMENT_FEE, **ON_PRICE_ONLY), 36_000),
    ],
    ids=["tax in every fee", "tax in the payment fee"],
)
def test_target_price_matches_a_scan_just_under_100_percent(assumptions, highest_probe):
    # Under 0.03 % is kept here, so rounding decides the result across more than $100.00 of prices.
    assert_matches_scan(assumptions, (0, highest_probe))


@pytest.mark.parametrize(
    ("assumptions", "repeats_after"),
    [
        # 80 % of a total with 25 % tax: $80.00 more on the price is $100.00 more on the total.
        (assume(percent=3999, promoted=4001, fee_on_tax=True, tax=2500), 8000),
        # 46 % of the price, and 50 % of the price with 8 % tax.
        (assume(percent=1301, promoted=3299, payment=5000, tax=800), 10_000),
    ],
    ids=["tax in every fee", "tax in the payment fee"],
)
def test_target_price_matches_a_scan_at_exactly_100_percent(assumptions, repeats_after):
    # $100.00 more adds whole cents to each percentage, so from there the same nets come back.
    nets = scan(assumptions, 2 * repeats_after)
    assert nets[:repeats_after] == nets[repeats_after:-1]

    assert price_for_net(min(nets), assumptions) == PriceTarget(0)
    assert price_for_net(min(nets) + 1, assumptions).impossible


# --- The most to pay for an item ---

TEN_PERCENT_FEE = assume(percent=1000)  # keeps $90.00 of a $100.00 sale


def test_highest_purchase_price_leaves_the_target_profit():
    assert highest_purchase_price(10000, TEN_PERCENT_FEE) == PurchaseLimit(9000)
    assert highest_purchase_price(
        10000, TEN_PERCENT_FEE, target_profit_cents=2000, other_acquisition_cents=550
    ) == PurchaseLimit(6450)


def test_tax_on_the_purchase_is_part_of_what_the_item_costs():
    # $64.81 plus $5.18 tax is $69.99. One cent more also adds a cent of tax and costs $70.01.
    limit = highest_purchase_price(
        10000, TEN_PERCENT_FEE, purchase_tax_bps=800, target_profit_cents=2000
    )

    assert limit.price_cents == 6481


@pytest.mark.parametrize(
    ("profit", "roi_bps", "price"),
    [
        (0, 5000, 6000),  # $30.00 is 50 % of $60.00
        (2000, 5000, 6000),  # the return is the stricter target
        (4000, 5000, 5000),  # the profit is the stricter target
        (0, 3333, 6750),  # $22.50 on $67.50. One cent more would return only 33.31 %.
        (-5000, -1000, 10000),  # losing 10 % of $100.00
        (-5000, -10_000, 14000),  # the return allows any loss, so the profit decides
    ],
)
def test_purchase_price_meets_both_the_profit_and_the_return_target(profit, roi_bps, price):
    limit = highest_purchase_price(
        10000, TEN_PERCENT_FEE, target_profit_cents=profit, target_roi_bps=roi_bps
    )

    assert limit.price_cents == price


def test_a_target_that_even_a_free_item_misses_has_no_purchase_price():
    # $20.00 less a $9.00 label keeps $11.00.
    sale = assume(label=900)
    assert highest_purchase_price(2000, sale, target_profit_cents=1100) == PurchaseLimit(0)

    limit = highest_purchase_price(2000, sale, target_profit_cents=1101)
    assert limit.price_cents is None
    assert limit.missing == ()
    assert limit.impossible


def test_unknown_inputs_leave_the_purchase_limit_unknown_and_are_named():
    limit = highest_purchase_price(
        None, assume(label=None), purchase_tax_bps=None, other_acquisition_cents=None
    )

    assert limit.price_cents is None
    assert limit.missing == (
        "expected selling price",
        "shipping you pay",
        "sales tax rate on the purchase",
        "other buying costs",
    )
    assert limit.impossible == ""


def test_huge_purchase_prices_stay_exact():
    limit = highest_purchase_price(10**20, assume(), target_roi_bps=2500)

    assert limit.price_cents == 8 * 10**19


def highest_price_by_scan(net, taxes, other, profit, roi_bps):
    """The last purchase price that meets each target as it is defined, or None."""
    highest = None
    for price, tax in enumerate(taxes):
        cost = price + tax + other
        gain = net - cost
        if gain >= profit and (roi_bps is None or gain * 10_000 >= cost * roi_bps):
            highest = price
    return highest


@pytest.mark.parametrize("tax_bps", [0, 1, 825, 10_000])
def test_purchase_limit_matches_a_scan(tax_bps):
    sale = assume(percent=1000, fixed=40)
    exact_taxes = (Decimal(price * tax_bps) / 10_000 for price in range(2400))
    taxes = [int(tax.quantize(Decimal(1), ROUND_HALF_UP)) for tax in exact_taxes]

    for case in product(
        (0, 1, 950, 2222),  # expected selling price
        (0, 137),  # other buying costs
        (-400, 0, 1, 333),  # target profit
        (None, -10_000, -2500, 0, 1, 3333, 45_000),  # target return
    ):
        expected_price, other, profit, roi_bps = case
        net = estimate_sale(expected_price, sale).net_cents
        limit = highest_purchase_price(
            expected_price,
            sale,
            purchase_tax_bps=tax_bps,
            other_acquisition_cents=other,
            target_profit_cents=profit,
            target_roi_bps=roi_bps,
        )

        assert limit.price_cents == highest_price_by_scan(net, taxes, other, profit, roi_bps), case
        assert bool(limit.impossible) == (limit.price_cents is None), case


@pytest.mark.parametrize(
    ("wrong", "name"),
    [
        ({"expected_price_cents": -1}, "expected selling price"),
        ({"expected_price_cents": 99.99}, "expected selling price"),
        ({"purchase_tax_bps": -1}, "sales tax rate on the purchase"),
        ({"purchase_tax_bps": 10_001}, "sales tax rate on the purchase"),
        ({"purchase_tax_bps": Fraction(-1, 3)}, "sales tax rate on the purchase"),
        ({"other_acquisition_cents": -1}, "other buying costs"),
        ({"other_acquisition_cents": 5.5}, "other buying costs"),
        ({"target_profit_cents": 20.5}, "target profit"),
        ({"target_roi_bps": 25.5}, "target return"),
        ({"target_roi_bps": -10_001}, "target return"),
    ],
)
@pytest.mark.parametrize("sale", [assume(), NOTHING_KNOWN], ids=["all known", "fees unknown"])
def test_purchase_limit_rejects_numbers_that_are_not_whole_or_not_possible(wrong, name, sale):
    with pytest.raises(ValueError, match=f"^{name} must be whole|^{name} must be a whole"):
        highest_purchase_price(**{"expected_price_cents": 10000, "assumptions": sale, **wrong})


@pytest.mark.parametrize("price", [-1, 99.99, True])
def test_tax_is_only_worked_out_for_a_price_in_whole_cents(price):
    with pytest.raises(ValueError, match="^purchase price must be a whole number of cents"):
        purchase_tax_cents(price, 800)


def test_a_worked_out_tax_rate_may_be_a_fraction_and_zero():
    assert purchase_tax_cents(10_000, Fraction(2500, 3)) == 833
    assert purchase_tax_cents(10_000, Fraction(0)) == 0
