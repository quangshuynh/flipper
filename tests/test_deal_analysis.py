"""One deal worked out from typed assumptions."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from deals.analysis import ASSUMPTION_NAMES, analyze_deal, assumption_components, score_deal
from deals.comparables import Comparable, ComparableCondition, ComparableEvidenceSet, ComparableType
from deals.manual import MANUAL_CONDITIONS, create_manual_opportunity
from deals.models import AmountStatus, EvidenceLevel, EvidenceProvenance, Money, ProvenanceKind

OPPORTUNITY = {
    "source": "facebook-marketplace",
    "title": "RTX 4080",
    "category": "electronics",
    "base_price": "500",
    "currency": "USD",
    "condition": "used_tested",
    "inbound_shipping": "0",
}
ASSUMPTIONS = {
    "tax": "0",
    "other_acquisition_cost": "0",
    "expected_resale": "700",
    "selling_fees": "90",
    "outbound_shipping": "20",
    "other_selling_cost": "0",
}


# 20 miles at 20 miles per gallon and 2.00 a gallon.
_FUEL = {"one_way_miles": "10", "vehicle_mpg": "20", "gas_price": "2"}


def _analyze(**values):
    manual = create_manual_opportunity(OPPORTUNITY)
    return analyze_deal(manual.opportunity, manual.inbound_shipping, ASSUMPTIONS | values)


@pytest.mark.parametrize(
    ("trip", "status", "amount"),
    [
        ({"travel_cost": "10", "round_trip_minutes": "45"}, AmountStatus.ESTIMATED, "10"),
        ({"travel_cost": "10"}, AmountStatus.ESTIMATED, "10"),
        (_FUEL | {"additional_travel_cost": "2"}, AmountStatus.ESTIMATED, "4"),
        ({"round_trip_minutes": "45"}, AmountStatus.UNKNOWN, None),
        (_FUEL, AmountStatus.UNKNOWN, None),
        ({"additional_travel_cost": "4"}, AmountStatus.UNKNOWN, None),
        ({}, AmountStatus.UNKNOWN, None),
    ],
    ids=[
        "amount and minutes",
        "amount",
        "parts",
        "only minutes",
        "no tolls",
        "only tolls",
        "nothing",
    ],
)
def test_a_saved_copy_names_the_trip_cost_that_the_result_was_worked_out_with(trip, status, amount):
    evaluation, _ = _analyze(**trip)
    kept = assumption_components(ASSUMPTIONS | trip, "USD")["travel_cost"]
    assert kept.status is status
    assert kept.money is None or kept.money.amount == Decimal(amount)

    # 700 - 90 - 20 comes in and 500 goes out, before the trip.
    profit = evaluation.economics.expected_net_profit
    if amount is None:
        assert profit is None
    else:
        assert profit.amount == Decimal("90") - Decimal(amount)


def test_minutes_alone_are_kept_although_they_cost_nothing():
    _, trip = _analyze(round_trip_minutes="45")
    assert trip.assumptions.round_trip_minutes == 45
    assert _analyze()[1] is None


@pytest.mark.parametrize(
    ("days", "expected"),
    [
        (("", ""), None),
        (("1", "1"), (1, 1)),
        (("5", " 30 "), (5, 30)),
        (("5", ""), "both minimum and maximum"),
        (("", "30"), "both minimum and maximum"),
        (("soon", "30"), "whole numbers"),
        (("1.5", "30"), "whole numbers"),
        (("\u0665", "30"), "whole numbers"),  # an Arabic five
        (("0", "30"), "at least 1"),
        (("31", "30"), "at most the maximum"),
    ],
)
def test_the_days_until_it_sells_are_a_range_of_whole_days(days, expected):
    entered = dict(zip(("minimum_sale_days", "maximum_sale_days"), days, strict=True))
    if isinstance(expected, str):
        with pytest.raises(ValueError, match=expected):
            _analyze(**entered)
        return
    time = _analyze(**entered)[0].time_to_sale
    assert (time and (time.minimum_days, time.maximum_days)) == expected


def test_an_answer_that_is_far_too_long_is_refused_before_it_is_read():
    assert _analyze(selling_fees="0" * 64)[0].economics.expected_net_proceeds == Money.of("680")
    with pytest.raises(ValueError, match="too long"):
        _analyze(selling_fees="0" * 65)


def _risks(evaluation) -> tuple[str, ...]:
    return tuple(risk.code for risk in evaluation.risks)


def test_what_is_not_known_about_a_deal_is_a_risk():
    evaluation, _ = _analyze()
    assert _risks(evaluation) == ("no-sold-evidence", "unknown-time-to-sale")
    assert "What the seller asks does not say" in evaluation.risks[0].explanation
    evaluation, _ = _analyze(minimum_sale_days="5", maximum_sale_days="30")
    assert _risks(evaluation) == ("no-sold-evidence",)

    manual = create_manual_opportunity(OPPORTUNITY | {"inbound_shipping": ""})
    evaluation, _ = analyze_deal(manual.opportunity, manual.inbound_shipping, ASSUMPTIONS)
    assert _risks(evaluation) == (
        "no-sold-evidence",
        "unknown-inbound-shipping",
        "unknown-time-to-sale",
    )


@pytest.mark.parametrize(
    ("category", "match"),
    [
        (EvidenceProvenance(ProvenanceKind.SOURCE_API, "eBay Taxonomy ancestry"), "strong"),
        (EvidenceProvenance(ProvenanceKind.SOURCE_API, "eBay"), "weak"),
        (EvidenceProvenance(ProvenanceKind.USER_ASSUMPTION, "Entered"), None),
    ],
)
def test_a_listing_found_on_ebay_says_so(category, match):
    manual = create_manual_opportunity(OPPORTUNITY)
    found = replace(
        manual.opportunity,
        base_price_provenance=EvidenceProvenance(ProvenanceKind.SOURCE_API, "eBay"),
        category_provenance=category,
    )
    evaluation, _ = analyze_deal(found, manual.inbound_shipping, ASSUMPTIONS)
    assert "The eBay search shows what sellers ask" in evaluation.risks[0].explanation
    assert evaluation.confidence.category_match == (match and EvidenceLevel(match))


def test_a_trip_is_never_counted_twice():
    with pytest.raises(ValueError, match="cannot be combined"):
        _analyze(travel_cost="10", additional_travel_cost="4")


def test_every_assumption_is_read():
    """Each name changes the result or is refused, so a renamed field cannot vanish unnoticed."""
    full = {
        "travel_cost": "",
        "minimum_sale_days": "5",
        "maximum_sale_days": "10",
        "one_way_miles": "10",
        "vehicle_mpg": "25",
        "gas_price": "3",
        "additional_travel_cost": "1",
        "round_trip_minutes": "40",
    }
    assert set(full) | set(ASSUMPTIONS) == set(ASSUMPTION_NAMES)
    whole = _analyze(**full)
    for name in ASSUMPTION_NAMES:
        if name == "travel_cost":  # is refused next to the parts of a trip
            with pytest.raises(ValueError, match="cannot be combined"):
                _analyze(**(full | {name: "7"}))
        else:
            assert _analyze(**(full | {name: "7"})) != whole, name


@pytest.mark.parametrize("condition", sorted(MANUAL_CONDITIONS))
def test_a_condition_nobody_stated_does_not_strengthen_the_score(condition):
    """An unknown condition once counted as a known one, because the word itself is not blank."""
    manual = create_manual_opportunity(OPPORTUNITY | {"condition": condition})
    evaluation, _ = analyze_deal(
        manual.opportunity, manual.inbound_shipping, ASSUMPTIONS | {"travel_cost": "0"}
    )
    sold = tuple(
        Comparable(
            ComparableType.SOLD,
            "Own research",
            Money.of(price),
            date(2026, 12, 20),
            ComparableCondition.USED_TESTED,
            date(2026, 12, 18),
        )
        for price in ("690", "700", "710")
    )
    score = score_deal(
        manual.opportunity, evaluation, ComparableEvidenceSet(sold, as_of=date(2026, 12, 22))
    )
    assert score.available
    says_unknown = any("condition is unknown" in text.lower() for text in score.confidence_reasons)
    assert says_unknown is (condition == "unknown")
