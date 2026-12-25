from datetime import date
from decimal import Decimal

import pytest

from deals.comparables import Comparable, ComparableCondition, ComparableEvidenceSet, ComparableType
from deals.economics import calculate_economics
from deals.models import CostComponent, Money
from deals.scoring import (
    DealScore,
    DealScoreConfidence,
    calculate_deal_score,
    deal_score_to_payload,
    present_deal_score,
    present_frozen_deal_score,
    score_label,
)
from main import main


def evidence(*prices):
    return ComparableEvidenceSet(
        tuple(
            Comparable(
                ComparableType.SOLD,
                "Research",
                Money.of(price),
                date(2026, 9, 19),
                ComparableCondition.USED_TESTED,
                date(2026, 9, 18),
            )
            for price in prices
        ),
        as_of=date(2026, 9, 19),
    )


def economics(base, resale, *, travel="0", fees="0", repair=None):
    return calculate_economics(
        base_price=Money.of(base),
        pickup_travel_cost=CostComponent.estimated(travel),
        other_acquisition_cost=(
            CostComponent.estimated(repair)
            if repair is not None
            else CostComponent.not_applicable()
        ),
        expected_resale=CostComponent.estimated(resale),
        selling_fees=CostComponent.estimated(fees),
    )


def score(base, resale, prices, **kwargs):
    return calculate_deal_score(
        asking_price=Money.of(base),
        economics=economics(base, resale, **kwargs),
        evidence=evidence(*prices),
        condition_known=True,
    )


def test_calibration_ordering_and_bounds_are_not_reverse_engineered_exact_values():
    a = score("50", "250", [240, 250, 250, 260, 250], fees="25")
    b = score("225", "250", [240, 250, 250, 260, 250], fees="25")
    c = score("300", "225", [215, 220, 225, 230, 235], fees="20")
    assert Decimal(1) <= c.value < b.value < a.value <= Decimal(10)
    assert a.label == "Exceptional potential"


def test_a_score_can_be_worked_out_by_hand():
    """This one costs 100 and would sell for 160, and the median of similar ones is 150."""
    result = score("100", "160", [140, 150, 160])
    prices, earnings = result.components

    def rounded(value):
        return value.quantize(Decimal("0.0001"))

    # It asks a third less than the median. 25% more is a 1, and 75% less is a 10.
    assert rounded(prices.score) == Decimal("6.2500")
    # The profit is 60% of the cost, from -25% to 300% a 3.3538, and 37.5% of the proceeds, from
    # -25% to 75% a 6.6250. The first counts 60% and the second 40%.
    assert rounded(earnings.score) == Decimal("4.6623")
    assert (prices.weight, earnings.weight) == (Decimal("0.45"), Decimal("0.55"))
    assert rounded(prices.contribution) == Decimal("2.8125")
    assert rounded(earnings.contribution) == Decimal("2.5643")
    assert result.value == Decimal("5.4")


@pytest.mark.parametrize(
    ("asking", "resale", "median", "expected"), [("1", "250", 250, 10), ("1000", "1", 1, 1)]
)
def test_no_deal_is_better_than_ten_or_worse_than_one(asking, resale, median, expected):
    result = score(asking, resale, [median])
    assert [part.score for part in result.components] == [expected] * 2
    assert result.value == expected


@pytest.mark.parametrize(
    ("value", "label"),
    [
        ("1.0", "Very unfavorable"),
        ("2.9", "Very unfavorable"),
        ("3.0", "Weak"),
        ("4.9", "Weak"),
        ("5.0", "Marginal / needs investigation"),
        ("6.9", "Marginal / needs investigation"),
        ("7.0", "Promising"),
        ("8.9", "Promising"),
        ("9.0", "Exceptional potential"),
        ("10.0", "Exceptional potential"),
    ],
)
def test_every_score_has_one_verdict(value, label):
    assert score_label(Decimal(value)) == label


@pytest.mark.parametrize(
    ("prices", "confidence", "count", "spread"),
    [
        ([100], "LOW", "only one sold price", "one price does not show how far prices differ"),
        ([100, 100], "MEDIUM", "only 2 sold prices", "the sold prices are close together"),
        ([100] * 4, "MEDIUM", "only 4 sold prices", "the sold prices are close together"),
        ([100] * 5, "HIGH", "5 sold prices", "the sold prices are close together"),
        # How far apart they are is measured by the median.
        ([100] * 4 + [125], "HIGH", "5 sold prices", "the sold prices are close together"),
        ([100] * 4 + [126], "MEDIUM", "5 sold prices", "the sold prices differ somewhat"),
        ([100] * 4 + [175], "MEDIUM", "5 sold prices", "the sold prices differ somewhat"),
        ([100] * 4 + [176], "MEDIUM", "5 sold prices", "the sold prices differ a lot"),
        ([100, 100, 176], "LOW", "only 3 sold prices", "the sold prices differ a lot"),
    ],
)
def test_the_confidence_comes_from_the_number_of_prices_and_their_spread(
    prices, confidence, count, spread
):
    result = score("50", "250", prices)
    assert result.confidence is DealScoreConfidence[confidence]
    assert result.confidence_reasons == (count, spread, "the condition is known")


def test_an_unknown_condition_takes_some_of_the_confidence():
    result = calculate_deal_score(
        asking_price=Money.of("50"), economics=economics("50", "250"), evidence=evidence(*[100] * 5)
    )
    assert result.confidence is DealScoreConfidence.MEDIUM
    assert result.confidence_reasons[-1] == "the condition is unknown"


def test_price_above_and_far_below_comps_are_explainable_but_cheap_is_not_a_scam_claim():
    poor = score("300", "250", [240, 250, 260], fees="25")
    cheap = score("1", "250", [240, 250, 260], fees="25")
    assert poor.components[0].assessment == "strong negative"
    assert cheap.components[0].assessment == "strong positive"
    assert all("scam" not in part.explanation.lower() for part in cheap.components)


@pytest.mark.parametrize(
    ("base", "assessment", "effect"),
    [
        # Similar ones sold for 100, so each asking price is a discount of its own.
        ("40", "strong positive", "raises the score a lot"),
        ("60", "positive", "raises the score"),
        ("80", "neutral", "neither raises nor lowers the score"),
        ("100", "negative", "lowers the score"),
        ("120", "strong negative", "lowers the score a lot"),
    ],
)
def test_a_part_says_what_it_does_to_the_score(base, assessment, effect):
    part = score(base, "100", [100]).components[0]
    assert (part.assessment, part.effect) == (assessment, effect)


def test_what_a_part_does_is_said_and_never_stored():
    stored = deal_score_to_payload(score("50", "250", [250]))
    assert {name for part in stored["components"] for name in part} == {
        "name",
        "score",
        "weight",
        "contribution",
        "assessment",
        "explanation",
    }


def test_sparse_dispersed_and_strong_comps_change_confidence_not_score_formula():
    sparse = score("50", "250", [250])
    dispersed = score("50", "250", [100, 250, 400, 250, 250])
    strong = score("50", "250", [245, 248, 250, 252, 255])
    assert sparse.confidence is DealScoreConfidence.LOW
    assert dispersed.confidence is DealScoreConfidence.MEDIUM
    assert strong.confidence is DealScoreConfidence.HIGH
    assert sparse.value == strong.value


def test_unknowns_are_unavailable_while_known_zero_costs_are_complete():
    missing_ask = calculate_deal_score(
        asking_price=None, economics=economics("50", "250"), evidence=evidence(250)
    )
    missing_comps = calculate_deal_score(
        asking_price=Money.of("50"), economics=economics("50", "250"), evidence=evidence()
    )
    incomplete = calculate_deal_score(
        asking_price=Money.of("50"),
        economics=calculate_economics(base_price=Money.of("50")),
        evidence=evidence(250),
    )
    known_zero = score("50", "250", [250], travel="0", fees="0")
    assert not missing_ask.available and not missing_comps.available and not incomplete.available
    assert known_zero.available


def test_a_score_explains_itself_without_the_words_of_an_accountant():
    explained = score("50", "250", [245, 250, 255], travel="10", fees="25")
    assert [(part.name, part.explanation) for part in explained.components] == [
        (
            "Asking price against sold prices",
            "The asking price is compared with the median of 3 sold prices.",
        ),
        (
            "What you would earn",
            "The profit is compared with all that it would cost you, and with what the sale would "
            "leave you. The cost includes what you named besides the asking price.",
        ),
    ]
    assert explained.confidence_reasons == (
        "only 3 sold prices",
        "the sold prices are close together",
        "the condition is known",
    )

    alone = score("50", "250", [250])
    assert alone.components[0].explanation == "The asking price is compared with one sold price."
    assert alone.components[1].explanation.endswith("with what the sale would leave you.")
    assert alone.confidence_reasons[:2] == (
        "only one sold price",
        "one price does not show how far prices differ",
    )

    for prices, reason in (
        ([200, 250, 300], "the sold prices differ somewhat"),
        ([100, 250, 400], "the sold prices differ a lot"),
    ):
        assert score("50", "250", prices).confidence_reasons[1] == reason


def test_a_missing_score_says_what_is_missing():
    def reasons(asking="50", costs=None, prices=(250,)):
        return calculate_deal_score(
            asking_price=asking and Money.of(asking),
            economics=costs or economics("50", "250"),
            evidence=evidence(*prices),
        ).unavailable_reasons

    assert reasons(asking=None) == ("the asking price is unknown",)
    assert reasons(prices=()) == ("there is no sold price in USD",)
    unknown = calculate_economics(base_price=Money.of("50"))
    assert reasons(costs=unknown) == ("what you would earn is unknown",)
    assert reasons(costs=economics("0", "250")) == ("it would cost you nothing",)
    assert reasons(costs=economics("50", "20", fees="20")) == ("the sale would leave you nothing",)
    assert reasons(prices=(0, 0, 250)) == ("the median sold price is zero",)
    # A single dollar is enough for each of them.
    assert reasons(costs=economics("1", "20", fees="19"), prices=(1,)) == ()


@pytest.mark.parametrize(
    ("asking", "costs", "prices", "expected"),
    [
        (None, economics("50", "250"), (250,), "Needs asking price"),
        ("50", economics("50", "250"), (), "Needs sold prices"),
        ("50", calculate_economics(base_price=Money.of("50")), (250,), "Needs evaluation"),
        ("50", economics("0", "250"), (250,), "Needs cost estimate"),
        ("50", economics("50", "20", fees="20"), (250,), "Needs resale estimate"),
        ("50", calculate_economics(base_price=Money.of("50")), (), "Needs evaluation"),
    ],
)
def test_a_card_says_in_two_words_what_a_score_needs(asking, costs, prices, expected):
    missing = calculate_deal_score(
        asking_price=asking and Money.of(asking), economics=costs, evidence=evidence(*prices)
    )
    assert present_deal_score(missing).unavailable_reason == expected


def test_travel_and_explicit_repair_cost_reduce_score_once_and_repeatability_is_exact():
    baseline = score("50", "250", [250, 250, 250], travel="0")
    travel = score("50", "250", [250, 250, 250], travel="50")
    repair = score("50", "250", [250, 250, 250], repair="75")
    repeated = score("50", "250", [250, 250, 250], travel="0")
    assert travel.value < baseline.value
    assert repair.value < baseline.value
    assert repeated == baseline


def test_high_score_can_have_low_or_high_confidence():
    low = score("40", "250", [250])
    high = score("40", "250", [245, 248, 250, 252, 255])
    assert low.value == high.value and low.value >= Decimal("9")
    assert low.confidence is DealScoreConfidence.LOW
    assert high.confidence is DealScoreConfidence.HIGH


def test_cli_uses_authoritative_score_and_explains_unavailable(capsys):
    common = [
        "deals",
        "analyze",
        "--title",
        "CLI deal",
        "--source",
        "local",
        "--category",
        "electronics",
        "--base-price",
        "50",
        "--expected-resale",
        "250",
    ]
    assert main(common) == 0
    assert "Deal Score: Unavailable" in capsys.readouterr().out
    assert main(common + ["--sold-comparable", "250", "--condition", "Used"]) == 0
    output = capsys.readouterr().out
    assert "Deal Score:" in output and "/ 10" in output
    assert "Confidence: Low" in output
    assert "Asking price against sold prices: raises the score a lot." in output


def test_card_presentations_project_authoritative_results_without_rescoring():
    unavailable = calculate_deal_score(
        asking_price=Money.of("50"), economics=economics("50", "250"), evidence=evidence()
    )
    card = present_deal_score(unavailable)
    assert not card.available
    assert card.value is None
    assert card.unavailable_reason == "Needs sold prices"

    available = score("50", "250", [245, 248, 250, 252, 255])
    frozen = present_frozen_deal_score(
        {
            "derived": {
                "deal_score": {
                    "version": available.version,
                    "value": str(available.value),
                    "label": available.label,
                    "confidence": available.confidence.value,
                    "unavailable_reasons": [],
                }
            }
        }
    )
    assert frozen.available and frozen.frozen
    assert frozen.value == str(available.value)
    assert frozen.label == "Exceptional potential"
    assert frozen.confidence == "High"


def test_a_saved_score_that_was_missing_still_says_what_it_needed():
    missing = calculate_deal_score(
        asking_price=Money.of("50"), economics=economics("50", "250"), evidence=evidence()
    )
    saved = {"derived": {"deal_score": deal_score_to_payload(missing)}}
    shown = present_frozen_deal_score(saved)
    assert (shown.available, shown.value, shown.label, shown.confidence) == (False, *[None] * 3)
    assert (shown.unavailable_reason, shown.frozen) == ("Needs sold prices", True)
    assert present_deal_score(missing).frozen is False


@pytest.mark.parametrize(
    "stored", ["7.0", {"value": "7.0"}, {"version": "deal-score-v0", "value": "7.0"}]
)
def test_a_score_that_this_version_does_not_know_is_not_shown(stored):
    assert present_frozen_deal_score({"derived": {"deal_score": stored}}) is None


@pytest.mark.parametrize(
    ("reasons", "expected"),
    [
        (
            ("sold comparable evidence in the asking-price currency is unavailable",),
            "Needs sold prices",
        ),
        (("modeled economics are incomplete",), "Needs assumptions"),
        (("landed cost and expected net proceeds are required",), "Needs cost estimate"),
        (("expected net proceeds must be greater than zero",), "Needs resale estimate"),
        (
            (
                "sold comparable evidence in the asking-price currency is unavailable",
                "modeled economics are incomplete",
            ),
            "Needs evaluation",
        ),
    ],
)
def test_card_unavailable_copy_is_concise_and_requirement_specific(reasons, expected):
    result = DealScore("deal-score-v1", None, None, None, unavailable_reasons=reasons)
    assert present_deal_score(result).unavailable_reason == expected
