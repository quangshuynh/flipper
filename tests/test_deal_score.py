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
    assert frozen.label == "Exceptional potential"
    assert frozen.confidence == "High"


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
