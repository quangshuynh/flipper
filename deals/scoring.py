"""Deterministic, explainable Deal Score v1.

The score measures modeled opportunity quality, not purchase suitability or realized outcome.
Unknown inputs never become zero.  Confidence describes evidence strength separately.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from enum import Enum

from deals.comparables import ComparableEvidenceSet, ComparableType, EvidenceSummary
from deals.models import CalculationState, DealEconomics, Money

DEAL_SCORE_VERSION = "deal-score-v1"

# What an assessment of one part means for the score. The assessment is stored with every snapshot.
# Beside a profit, "negative" would read like a verdict on the purchase, so nobody is shown it.
_EFFECTS = {
    "strong positive": "raises the score a lot",
    "positive": "raises the score",
    "neutral": "neither raises nor lowers the score",
    "negative": "lowers the score",
    "strong negative": "lowers the score a lot",
}


def effect_on_score(assessment: str) -> str:
    """Say what a part with this assessment does to the score."""
    return _EFFECTS.get(assessment, assessment)


class DealScoreConfidence(str, Enum):
    LOW = "Low"
    MEDIUM = "Medium"
    HIGH = "High"


@dataclass(frozen=True)
class ScoreComponent:
    name: str
    score: Decimal
    weight: Decimal
    contribution: Decimal
    assessment: str
    explanation: str

    @property
    def effect(self) -> str:
        return effect_on_score(self.assessment)


@dataclass(frozen=True)
class DealScore:
    version: str
    value: Decimal | None
    label: str | None
    confidence: DealScoreConfidence | None
    components: tuple[ScoreComponent, ...] = ()
    unavailable_reasons: tuple[str, ...] = ()
    confidence_reasons: tuple[str, ...] = ()

    @property
    def available(self) -> bool:
        return self.value is not None


@dataclass(frozen=True)
class DealScorePresentation:
    """Small display-only projection shared by Deal cards."""

    available: bool
    value: str | None
    label: str | None
    confidence: str | None
    unavailable_reason: str | None
    frozen: bool = False


# What a card says when a score lacks only one thing. The first words that a reason contains decide.
# Snapshots keep their reasons, so the words of earlier versions stay here beside the present ones.
_NEEDS = (
    ("sold comparable", "Needs sold prices"),
    ("sold price", "Needs sold prices"),
    ("asking price", "Needs asking price"),
    ("landed cost", "Needs cost estimate"),
    ("would cost you", "Needs cost estimate"),
    ("modeled economics", "Needs assumptions"),
    ("expected net proceeds", "Needs resale estimate"),
    ("would leave you", "Needs resale estimate"),
)


def _concise_unavailable_reason(reasons: tuple[str, ...]) -> str | None:
    needs = {
        next((need for words, need in _NEEDS if words in reason), "Needs evaluation")
        for reason in reasons
    }
    if len(needs) > 1:
        return "Needs evaluation"
    return next(iter(needs), None)


def present_deal_score(score: DealScore, *, frozen: bool = False) -> DealScorePresentation:
    return DealScorePresentation(
        available=score.available,
        value=str(score.value) if score.value is not None else None,
        label=score.label,
        confidence=score.confidence.value if score.confidence else None,
        unavailable_reason=_concise_unavailable_reason(score.unavailable_reasons),
        frozen=frozen,
    )


def present_frozen_deal_score(payload: dict) -> DealScorePresentation | None:
    """Read the frozen v1 projection; older or malformed payloads remain unavailable to callers."""
    score = payload.get("derived", {}).get("deal_score")
    if not isinstance(score, dict) or score.get("version") != DEAL_SCORE_VERSION:
        return None
    reasons = score.get("unavailable_reasons")
    normalized_reasons = (
        tuple(reason for reason in reasons if isinstance(reason, str))
        if isinstance(reasons, list)
        else ()
    )
    value = score.get("value")
    return DealScorePresentation(
        available=value is not None,
        value=value if isinstance(value, str) else None,
        label=score.get("label") if isinstance(score.get("label"), str) else None,
        confidence=(score.get("confidence") if isinstance(score.get("confidence"), str) else None),
        unavailable_reason=_concise_unavailable_reason(normalized_reasons),
        frozen=True,
    )


def _clamp(value: Decimal, low: Decimal, high: Decimal) -> Decimal:
    return max(low, min(high, value))


def _linear(value: Decimal, unfavorable: Decimal, exceptional: Decimal) -> Decimal:
    position = _clamp((value - unfavorable) / (exceptional - unfavorable), Decimal(0), Decimal(1))
    return Decimal(1) + Decimal(9) * position


def _assessment(value: Decimal) -> str:
    if value >= Decimal("8.5"):
        return "strong positive"
    if value >= Decimal("6.5"):
        return "positive"
    if value >= Decimal("4.5"):
        return "neutral"
    if value >= Decimal("2.5"):
        return "negative"
    return "strong negative"


def score_label(value: Decimal) -> str:
    if value < Decimal(3):
        return "Very unfavorable"
    if value < Decimal(5):
        return "Weak"
    if value < Decimal(7):
        return "Marginal / needs investigation"
    if value < Decimal(9):
        return "Promising"
    return "Exceptional potential"


def _matching_sold_summary(
    evidence: ComparableEvidenceSet, currency: str
) -> EvidenceSummary | None:
    return next(
        (
            summary
            for summary in evidence.summaries(ComparableType.SOLD)
            if summary.currency == currency
        ),
        None,
    )


def _confidence(
    summary: EvidenceSummary, *, condition_known: bool
) -> tuple[DealScoreConfidence, tuple[str, ...]]:
    dispersion = (
        (summary.maximum.amount - summary.minimum.amount) / summary.median.amount
        if summary.median.amount > 0
        else None
    )
    points = 0
    reasons: list[str] = []
    if summary.count >= 5:
        points += 2
        reasons.append(f"{summary.count} sold prices")
    elif summary.count >= 2:
        points += 1
        reasons.append(f"only {summary.count} sold prices")
    else:
        reasons.append("only one sold price")
    if summary.count < 2:
        reasons.append("one price does not show how far prices differ")
    elif dispersion is not None and dispersion <= Decimal("0.25"):
        points += 2
        reasons.append("the sold prices are close together")
    elif dispersion is not None and dispersion <= Decimal("0.75"):
        points += 1
        reasons.append("the sold prices differ somewhat")
    else:
        reasons.append("the sold prices differ a lot")
    if condition_known:
        points += 1
        reasons.append("the condition is known")
    else:
        reasons.append("the condition is unknown")
    confidence = (
        DealScoreConfidence.HIGH
        if points >= 5
        else DealScoreConfidence.MEDIUM
        if points >= 3
        else DealScoreConfidence.LOW
    )
    return confidence, tuple(reasons)


def calculate_deal_score(
    *,
    asking_price: Money | None,
    economics: DealEconomics,
    evidence: ComparableEvidenceSet,
    condition_known: bool = False,
) -> DealScore:
    """Calculate Deal Score v1 from sold evidence and complete modeled economics.

    Price-vs-comps is 45%. Economic spread is 55%, itself composed of 60% ROI and
    40% net margin. Piecewise-linear anchor ranges are documented in the user docs.
    """
    reasons: list[str] = []
    if asking_price is None:
        reasons.append("the asking price is unknown")
        summary = None
    else:
        summary = _matching_sold_summary(evidence, asking_price.currency)
        if summary is None:
            reasons.append(f"there is no sold price in {asking_price.currency}")
        elif summary.median.amount <= 0:
            reasons.append("the median sold price is zero")
    landed, proceeds = economics.landed_cost, economics.expected_net_proceeds
    if economics.state is not CalculationState.AVAILABLE or landed is None or proceeds is None:
        reasons.append("what you would earn is unknown")
    elif landed.amount <= 0:
        reasons.append("it would cost you nothing")
    elif proceeds.amount <= 0:
        reasons.append("the sale would leave you nothing")
    if reasons:
        return DealScore(
            DEAL_SCORE_VERSION, None, None, None, unavailable_reasons=tuple(dict.fromkeys(reasons))
        )

    assert asking_price is not None and summary is not None
    assert economics.landed_cost is not None and economics.expected_net_proceeds is not None
    assert economics.expected_net_profit is not None
    discount = (summary.median.amount - asking_price.amount) / summary.median.amount
    price_score = _linear(discount, Decimal("-0.25"), Decimal("0.75"))
    roi = economics.expected_net_profit.amount / economics.landed_cost.amount
    margin = economics.expected_net_profit.amount / economics.expected_net_proceeds.amount
    roi_score = _linear(roi, Decimal("-0.25"), Decimal(3))
    margin_score = _linear(margin, Decimal("-0.25"), Decimal("0.75"))
    economics_score = Decimal("0.60") * roi_score + Decimal("0.40") * margin_score
    price_weight = Decimal("0.45")
    economics_weight = Decimal("0.55")
    raw = price_weight * price_score + economics_weight * economics_score
    value = _clamp(raw, Decimal(1), Decimal(10)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    found = "one sold price" if summary.count == 1 else f"the median of {summary.count} sold prices"
    besides = (
        " The cost includes what you named besides the asking price."
        if economics.landed_cost.amount != asking_price.amount
        else ""
    )
    components = (
        ScoreComponent(
            "Asking price against sold prices",
            price_score,
            price_weight,
            price_weight * price_score,
            _assessment(price_score),
            f"The asking price is compared with {found}.",
        ),
        ScoreComponent(
            "What you would earn",
            economics_score,
            economics_weight,
            economics_weight * economics_score,
            _assessment(economics_score),
            "The profit is compared with all that it would cost you, and with what the sale would "
            f"leave you.{besides}",
        ),
    )
    confidence, confidence_reasons = _confidence(summary, condition_known=condition_known)
    return DealScore(
        DEAL_SCORE_VERSION,
        value,
        score_label(value),
        confidence,
        components,
        confidence_reasons=confidence_reasons,
    )


def deal_score_to_payload(score: DealScore) -> dict:
    return {
        "version": score.version,
        "value": str(score.value) if score.value is not None else None,
        "label": score.label,
        "confidence": score.confidence.value if score.confidence else None,
        "components": [
            {
                "name": item.name,
                "score": str(item.score),
                "weight": str(item.weight),
                "contribution": str(item.contribution),
                "assessment": item.assessment,
                "explanation": item.explanation,
            }
            for item in score.components
        ],
        "unavailable_reasons": list(score.unavailable_reasons),
        "confidence_reasons": list(score.confidence_reasons),
    }
