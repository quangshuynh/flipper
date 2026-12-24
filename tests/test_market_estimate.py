"""An estimate comes only from sold prices and has to look as weak as the evidence behind it."""

from dataclasses import replace
from datetime import date, timedelta
from itertools import permutations

import pytest

from deals.comparables import ComparableCondition, ComparableType
from research.estimate import Confidence, Observation, PriceSummary, estimate_market

TODAY = date(2026, 12, 22)
NEW = ComparableCondition.NEW
USED = ComparableCondition.USED_TESTED
PARTS = ComparableCondition.FOR_PARTS
LOW, MEDIUM, HIGH = Confidence.LOW, Confidence.MEDIUM, Confidence.HIGH


def _sold(price_cents=100_00, *, days_ago=10, **changes):
    """A recent sale in the item's own condition that nobody adjusted. 100_00 is $100.00."""
    values = {
        "reference": "M000001",
        "evidence_type": ComparableType.SOLD,
        "price_cents": price_cents,
        "buyer_shipping_cents": 0,
        "condition": USED,
        "event_date": None if days_ago is None else TODAY - timedelta(days=days_ago),
        "observed_date": TODAY,
    }
    return Observation(**(values | changes))


def _asking(price_cents, **changes):
    return _sold(price_cents, days_ago=None, evidence_type=ComparableType.ACTIVE_ASKING, **changes)


def _estimate(observations, *, condition=USED):
    return estimate_market(observations, condition=condition, today=TODAY)


def _range(estimate):
    return estimate.range_low_cents, estimate.range_high_cents


# What one observation is worth


@pytest.mark.parametrize(("shipping", "base"), [(15_00, 215_00), (0, 200_00), (None, 200_00)])
def test_base_price_adds_buyer_shipping_when_it_was_recorded(shipping, base):
    assert _sold(200_00, buyer_shipping_cents=shipping).base_cents == base


@pytest.mark.parametrize(
    ("price", "bps", "cents", "adjusted"),
    [
        (100_00, -1000, 0, 90_00),
        (100_00, 500, -2_50, 102_50),  # the percentage first, then the amount
        (1_00, 50, 0, 1_01),  # 100.5 cents
        (1_00, -50, 0, 1_00),  # 99.5 cents
        (1_01, 100, 0, 1_02),  # 102.01 cents
        (10_00, 0, -9_99, 1),
        (10_00, 0, -10_00, 0),
        (10_00, 0, -10_01, 0),
        (10_00, -20_000, 0, 0),
    ],
)
def test_adjustments_round_half_up_and_never_go_below_zero(price, bps, cents, adjusted):
    observation = _sold(price, adjustment_bps=bps, adjustment_cents=cents)
    assert observation.adjusted_cents == adjusted


def test_percentage_adjustment_covers_shipping_too():
    observation = _sold(100_00, buyer_shipping_cents=20_00, adjustment_bps=-1000)
    assert observation.adjusted_cents == 108_00


@pytest.mark.parametrize(
    "wrong",
    [
        {"price_cents": 249.99},  # dollars passed by mistake would become a $2.50 sale
        {"price_cents": True},
        {"price_cents": -1},
        {"buyer_shipping_cents": 9.5},
        {"buyer_shipping_cents": -1},
        {"adjustment_cents": 0.5},
        {"adjustment_bps": 2.5},
        {"evidence_type": "sold"},
        {"condition": "used_tested"},
    ],
)
def test_an_observation_refuses_inexact_money_and_untyped_values(wrong):
    with pytest.raises(ValueError):
        _sold(**wrong)


# Value and range


def test_a_single_sale_is_its_own_value_and_range_but_only_low_confidence():
    estimate = _estimate([_sold(250_00)])
    assert estimate.value_cents == 250_00
    assert _range(estimate) == (250_00, 250_00)
    assert estimate.confidence is LOW
    assert "the range is just that price" in estimate.reasons[0]


def test_two_sales_that_disagree_wildly_show_both_prices_and_low_confidence():
    estimate = _estimate([_sold(500_00), _sold(50_00)])
    assert estimate.value_cents == 275_00
    assert _range(estimate) == (50_00, 500_00)
    assert estimate.confidence is LOW
    assert any("USD 50.00" in reason and "USD 500.00" in reason for reason in estimate.reasons)


@pytest.mark.parametrize(
    ("prices", "median"),
    [
        ((3_00, 1_00, 2_00), 2_00),
        ((1_00, 1_01), 1_01),  # 100.5 cents
        ((9_00, 1_00, 2_01, 2_00), 2_01),  # 200.5 cents
    ],
)
def test_the_value_is_the_median_and_half_a_cent_rounds_up(prices, median):
    assert _estimate([_sold(price) for price in prices]).value_cents == median


@pytest.mark.parametrize(
    ("prices", "expected"),
    [
        ((100_00, 200_00, 400_00), (100_00, 400_00)),
        ((100_00, 200_00, 300_00, 400_00), (175_00, 325_00)),
        ((1_00, 1_02, 1_04, 1_06), (1_02, 1_05)),  # 101.5 and 104.5 cents
        ((1_00, 1_01, 1_02, 1_03), (1_01, 1_02)),  # 100.75 and 102.25 cents
        ((1_00, 100_00, 110_00, 120_00, 900_00), (100_00, 120_00)),
    ],
)
def test_the_range_ignores_the_extremes_once_there_are_four_sales(prices, expected):
    assert _range(_estimate([_sold(price) for price in prices])) == expected


def test_the_value_uses_shipping_and_adjustments():
    estimate = _estimate(
        [_sold(80_00, buyer_shipping_cents=10_00), _sold(110_00, adjustment_cents=-10_00)]
    )
    assert estimate.value_cents == 95_00
    assert _range(estimate) == (90_00, 100_00)


def test_the_summary_describes_the_prices_and_dates_behind_the_estimate():
    estimate = _estimate(
        [_sold(90_00, days_ago=30), _sold(110_00, days_ago=None), _sold(101_00, days_ago=5)]
    )
    assert estimate.sold == PriceSummary(
        count=3,
        low_cents=90_00,
        median_cents=101_00,
        high_cents=110_00,
        lower_quartile_cents=None,
        upper_quartile_cents=None,
        earliest=date(2026, 11, 22),
        latest=date(2026, 12, 17),
        undated=1,
    )


def test_the_summary_has_quartiles_from_four_prices():
    summary = _estimate([_sold(price) for price in (1_00, 2_00, 3_00, 4_00)]).sold
    assert (summary.lower_quartile_cents, summary.upper_quartile_cents) == (1_75, 3_25)


def test_the_order_of_the_observations_does_not_change_the_result():
    sales = [_sold(70_00, days_ago=200), _sold(100_00), _sold(104_00), _sold(160_00, days_ago=95)]
    results = {replace(_estimate(ordering), used=()) for ordering in permutations(sales)}
    assert len(results) == 1


# Asking prices and excluded evidence


def test_asking_prices_never_move_the_estimate():
    sales = [_sold(price) for price in (95_00, 100_00, 105_00)]
    without = _estimate(sales)
    beside = _estimate([_asking(1), *sales, _asking(9_000_00), _asking(9_500_00)])
    assert replace(beside, asking=None) == without
    assert beside.asking.count == 3
    assert (beside.asking.low_cents, beside.asking.median_cents) == (1, 9_000_00)


def test_asking_prices_alone_give_no_value_and_say_why():
    estimate = _estimate([_asking(300_00), _asking(320_00)])
    assert estimate.confidence is Confidence.NONE
    assert (estimate.value_cents, estimate.sold, estimate.used) == (None, None, ())
    assert _range(estimate) == (None, None)
    assert estimate.asking.median_cents == 310_00
    assert "asking prices are not sales" in estimate.reasons[0]


def test_nothing_recorded_gives_no_value_and_says_so():
    estimate = _estimate([])
    assert estimate.confidence is Confidence.NONE
    assert (estimate.value_cents, estimate.sold, estimate.asking) == (None, None, None)
    assert "Nothing is recorded" in estimate.reasons[0]


def test_excluding_every_sale_leaves_no_value_even_beside_asking_prices():
    estimate = _estimate([_sold(excluded=True), _sold(excluded=True), _asking(300_00)])
    assert estimate.confidence is Confidence.NONE
    assert (estimate.value_cents, estimate.sold, estimate.excluded) == (None, None, 2)
    assert "left out" in estimate.reasons[0]


def test_excluded_prices_are_left_out_counted_and_disclosed():
    kept = [_sold(95_00, reference="M000001"), _sold(105_00, reference="M000004")]
    estimate = _estimate(
        [
            kept[0],
            _sold(900_00, reference="M000002", excluded=True),
            _asking(1_00, reference="M000003", excluded=True),
            kept[1],
            _asking(120_00, reference="M000005"),
        ]
    )
    assert estimate.value_cents == 100_00
    assert estimate.used == ("M000001", "M000004")
    assert estimate.excluded == 2
    assert estimate.asking.count == 1
    assert any("left 1 sold price out" in text for text in estimate.limitations)


# Confidence


@pytest.mark.parametrize(
    ("sales", "confidence"), [(1, LOW), (2, LOW), (3, MEDIUM), (4, MEDIUM), (5, HIGH)]
)
def test_few_sales_cap_the_confidence(sales, confidence):
    assert _estimate([_sold()] * sales).confidence is confidence


@pytest.mark.parametrize(
    ("days_ago", "confidence"),
    [(0, HIGH), (90, HIGH), (91, MEDIUM), (180, MEDIUM), (181, LOW), (None, LOW)],
)
def test_confidence_falls_as_the_sales_age(days_ago, confidence):
    assert _estimate([_sold(days_ago=days_ago)] * 5).confidence is confidence


@pytest.mark.parametrize("old", [91, 900, None])
@pytest.mark.parametrize(("fresh", "aged"), [(3, 3), (3, 2)])
def test_half_of_the_sales_being_recent_is_enough_for_high_confidence(fresh, aged, old):
    estimate = _estimate([_sold(days_ago=90)] * fresh + [_sold(days_ago=old)] * aged)
    assert estimate.confidence is HIGH


@pytest.mark.parametrize(
    ("ages", "confidence", "reason"),
    [
        ((90, 90, 91, 91, 91), MEDIUM, "Only 2 of 5 sold prices are dated within the last 90"),
        ((90, 91, 180, 900, None), MEDIUM, "Only 1 of 5 sold prices is dated within the last 90"),
        ((91, 180, 180, 181, 900, None), MEDIUM, "The newest dated sale is 91 days old"),
        ((1, 180, 181, 900, 900), LOW, "Only 2 of 5 sold prices are dated within the last 180"),
        ((1, None, None, None, None), LOW, "Only 1 of 5 sold prices is dated within the last 180"),
    ],
)
def test_a_new_sale_does_not_make_old_or_undated_ones_current(ages, confidence, reason):
    estimate = _estimate([_sold(days_ago=age) for age in ages])
    assert estimate.confidence is confidence
    assert estimate.reasons[0].startswith(reason)


@pytest.mark.parametrize(
    ("prices", "confidence"),
    [
        # Under four sales the whole range counts. $40.00 is exactly 40% of the $100.00 median.
        ((80_00, 100_00, 120_00), MEDIUM),
        ((80_00, 100_00, 120_01), LOW),
        # From four sales the middle half counts, so one odd sale at each end does no harm.
        ((1_00, 80_00, 100_00, 120_00, 900_00), HIGH),
        ((1_00, 80_00, 100_00, 120_01, 900_00), MEDIUM),
    ],
)
def test_confidence_falls_when_sales_disagree_by_more_than_40_percent(prices, confidence):
    assert _estimate([_sold(price) for price in prices]).confidence is confidence


@pytest.mark.parametrize("price", [0, 100_00])
def test_identical_prices_agree_even_when_they_are_zero(price):
    estimate = _estimate([_sold(price)] * 5)
    assert estimate.value_cents == price
    assert _range(estimate) == (price, price)
    assert estimate.confidence is HIGH


def test_prices_adjusted_down_to_zero_still_count_and_are_called_out():
    wiped_out = _sold(50_00, adjustment_cents=-80_00)
    estimate = _estimate([wiped_out, wiped_out, _sold(100_00)])
    assert estimate.value_cents == 0
    assert _range(estimate) == (0, 100_00)
    assert estimate.confidence is LOW
    assert any("2 of 3" in text and "USD 0.00" in text for text in estimate.limitations)


@pytest.mark.parametrize(
    "mismatch",
    [
        {"condition": NEW},
        {"condition": ComparableCondition.UNKNOWN},
        {"adjustment_bps": -500},
        {"adjustment_cents": 1_00},
    ],
)
@pytest.mark.parametrize(("clean", "others", "confidence"), [(3, 3, HIGH), (2, 3, MEDIUM)])
def test_confidence_falls_when_under_half_the_sales_are_a_clean_match(
    mismatch, clean, others, confidence
):
    sales = [_sold()] * clean + [_sold(**mismatch)] * others
    assert _estimate(sales).confidence is confidence


@pytest.mark.parametrize(
    "other",
    [
        {},
        {"adjustment_bps": -6000},
        {"condition": NEW},
        {"condition": ComparableCondition.UNKNOWN},
    ],
)
def test_what_working_ones_bring_says_little_about_a_broken_one(other):
    estimate = _estimate([_sold(**other)] * 5, condition=PARTS)
    assert estimate.confidence is LOW
    assert estimate.reasons == (
        "No sold price is for one that is broken or for parts, which usually sells for less.",
    )


@pytest.mark.parametrize("adjusted", [0, -500])
def test_one_sold_for_parts_is_enough_to_judge_a_broken_one_like_any_other(adjusted):
    broken = _sold(condition=PARTS, adjustment_bps=adjusted)
    assert _estimate([_sold()] * 5 + [broken], condition=PARTS).confidence is MEDIUM
    assert _estimate([_sold(condition=PARTS)] * 5, condition=PARTS).confidence is HIGH


@pytest.mark.parametrize("condition", [None, ComparableCondition.UNKNOWN])
def test_condition_is_not_compared_when_the_item_has_none_recorded(condition):
    estimate = _estimate([_sold(condition=NEW)] * 5, condition=condition)
    assert estimate.confidence is HIGH
    assert len(estimate.limitations) == 1
    assert "Condition was not compared" in estimate.limitations[0]


def test_weaknesses_add_up_but_any_sale_keeps_the_confidence_at_low():
    aging = [_sold(price, days_ago=100) for price in (50_00, 60_00, 100_00, 150_00, 160_00)]
    assert _estimate(aging).confidence is LOW
    hopeless = [_sold(10_00, days_ago=900, condition=NEW), _sold(500_00, days_ago=None)]
    assert _estimate(hopeless).confidence is LOW


def test_a_sale_cannot_be_dated_after_today():
    with pytest.raises(ValueError, match="M000007"):
        _estimate([_sold(), _sold(reference="M000007", days_ago=-1)])


# Explanations


def test_reasons_name_every_weakness_and_start_with_the_worst():
    estimate = _estimate(
        [
            _sold(50_00, days_ago=200, condition=NEW),
            _sold(100_00, days_ago=300, condition=NEW),
            _sold(100_00, days_ago=None, condition=NEW),
            _sold(500_00, days_ago=250),
        ]
    )
    worst, *others = estimate.reasons
    assert "200 days old" in worst
    assert len(others) == 3
    for fact in ("only 4 sold prices", "USD 87.50 to USD 200.00", "Only 1 of 4 sold prices"):
        assert any(fact in reason for reason in others)


def test_sales_in_other_conditions_only_lower_the_confidence_by_one_step():
    estimate = _estimate([_sold(condition=NEW)] * 5)
    assert estimate.confidence is MEDIUM
    [reason] = estimate.reasons
    assert reason == "No sold price matches this item's condition without an adjustment."


def test_a_reason_says_so_when_no_sale_is_a_clean_match():
    sales = [_sold(condition=NEW)] * 3 + [_sold(adjustment_bps=-500)] * 3
    [reason] = _estimate(sales).reasons
    assert reason.startswith("No sold price matches this item's condition")


def test_a_gap_between_a_few_prices_is_the_one_between_all_of_them():
    reasons = _estimate([_sold(price) for price in (60_00, 100_00, 130_00)]).reasons
    assert any("They run from USD 60.00 to USD 130.00" in reason for reason in reasons)


def test_high_confidence_is_explained_too():
    sales = [_sold(price, days_ago=12) for price in (90_00, 95_00, 100_00, 105_00, 110_00)]
    reasons = " ".join(_estimate([*sales, _sold(115_00, days_ago=10, condition=NEW)]).reasons)
    middle = "The middle half runs from USD 96.25 to USD 108.75"
    for fact in ("6 sold prices", "10 days old", middle, "5 of 6 sold prices"):
        assert fact in reasons


@pytest.mark.parametrize(
    ("weak_spot", "topic"),
    [
        ({"buyer_shipping_cents": None}, "shipping"),
        ({"days_ago": None}, "date"),
        ({"days_ago": 181}, "180 days old"),
        ({"condition": NEW}, "condition"),
        ({"adjustment_bps": 100}, "adjust"),
    ],
)
def test_weak_spots_that_do_not_lower_the_confidence_are_still_disclosed(weak_spot, topic):
    estimate = _estimate([_sold()] * 3 + [_sold(**weak_spot)] * 2)
    assert estimate.confidence is HIGH
    [limitation] = estimate.limitations
    assert limitation.startswith("2 of 5 sold prices")
    assert topic in limitation


@pytest.mark.parametrize("days_ago", [None, 181])
def test_an_age_that_already_lowered_the_confidence_is_not_repeated_as_a_limitation(days_ago):
    estimate = _estimate([_sold(days_ago=days_ago)] * 5)
    assert (len(estimate.reasons), estimate.limitations) == (1, ())


def test_clean_evidence_has_no_limitations():
    assert _estimate([_sold()] * 4 + [_sold(days_ago=180)]).limitations == ()


@pytest.mark.parametrize(
    ("silent", "stated", "sentence"),
    [
        (2, 3, "2 of 5 sold prices do not say whether shipping was extra."),
        (1, 4, "1 of 5 sold prices does not say whether shipping was extra."),
        (1, 0, "The only sold price does not say whether shipping was extra."),
    ],
)
def test_explanations_read_as_plain_sentences(silent, stated, sentence):
    sales = [_sold(buyer_shipping_cents=None)] * silent + [_sold()] * stated
    assert sentence in _estimate(sales).limitations
