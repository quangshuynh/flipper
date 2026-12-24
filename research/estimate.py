"""Turn the owner's own price research into a price range with an explained confidence level.

The owner finds the listings, enters them, and judges how comparable each one is. This module does
the arithmetic and says how far to trust it. The estimate comes only from sold prices. Asking
prices are summarized beside it as context, because nobody has paid them. Confidence starts high,
each weakness in the evidence lowers it, and every one of those steps is listed as a reason.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from fractions import Fraction

from deals.comparables import STALE_AFTER_DAYS, ComparableCondition, ComparableType
from inventory.amounts import format_money

METHOD_VERSION = 2  # raise this when the same observations would produce a different estimate

SALES_FOR_MEDIUM = 3
SALES_FOR_HIGH = 5
PRICES_FOR_QUARTILES = 4
RECENT_DAYS = 90
WIDE_SPREAD_PERCENT = 40


class Confidence(StrEnum):
    NONE = "none"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


# Confidence after this many steps down. Two steps or more is low, the floor for any sale.
_AFTER_STEPS = (Confidence.HIGH, Confidence.MEDIUM, Confidence.LOW)


@dataclass(frozen=True)
class Observation:
    """One listing the owner looked up, with their own judgement of how it compares."""

    reference: str
    evidence_type: ComparableType
    price_cents: int
    buyer_shipping_cents: int | None  # None = not recorded; the price is used as entered
    condition: ComparableCondition
    event_date: date | None  # when it sold, or None if unknown
    observed_date: date
    adjustment_bps: int = 0
    adjustment_cents: int = 0
    adjustment_note: str = ""
    excluded: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.evidence_type, ComparableType):
            raise ValueError("evidence type must be sold or active asking")
        if not isinstance(self.condition, ComparableCondition):
            raise ValueError("condition must be a recognized value or unknown")
        _require_whole("price", self.price_cents, minimum=0)
        if self.buyer_shipping_cents is not None:
            _require_whole("buyer shipping", self.buyer_shipping_cents, minimum=0)
        _require_whole("percentage adjustment", self.adjustment_bps)
        _require_whole("amount adjustment", self.adjustment_cents)

    @property
    def base_cents(self) -> int:
        """What the buyer paid in all, as far as it was recorded."""
        if self.buyer_shipping_cents is None:
            return self.price_cents
        return self.price_cents + self.buyer_shipping_cents

    @property
    def adjusted_cents(self) -> int:
        """The base price after the owner's percentage and then amount, never below zero."""
        scaled = Fraction(self.base_cents * (10_000 + self.adjustment_bps), 10_000)
        return max(0, _half_up(scaled + self.adjustment_cents))


@dataclass(frozen=True)
class PriceSummary:
    """Adjusted prices of one kind of evidence. Dates are sale dates, so asking prices have none."""

    count: int
    low_cents: int
    median_cents: int
    high_cents: int
    lower_quartile_cents: int | None  # None under 4 observations
    upper_quartile_cents: int | None
    earliest: date | None
    latest: date | None
    undated: int


@dataclass(frozen=True)
class MarketEstimate:
    value_cents: int | None  # median of the adjusted sold prices; None without a sale
    range_low_cents: int | None  # quartiles from 4 sold prices, otherwise lowest to highest
    range_high_cents: int | None
    confidence: Confidence
    reasons: tuple[str, ...]  # why the confidence is what it is, strongest first
    limitations: tuple[str, ...]  # what the evidence leaves open, whether or not it cost confidence
    sold: PriceSummary | None
    asking: PriceSummary | None  # context only, never part of the value or the range
    used: tuple[str, ...]  # references that formed the estimate
    excluded: int  # observations of either kind that the owner left out


@dataclass(frozen=True)
class _Finding:
    """What one check says about the evidence, and how many steps of confidence it costs."""

    steps_down: int
    text: str


def estimate_market(
    observations: Sequence[Observation], *, condition: ComparableCondition | None, today: date
) -> MarketEstimate:
    """Estimate a price from the sold observations that are not excluded.

    ``condition`` is the condition of the item being priced, or None when it is not recorded.
    """
    sales = [row for row in observations if row.evidence_type is ComparableType.SOLD]
    for row in sales:
        if row.event_date is not None and row.event_date > today:
            raise ValueError(
                f"{row.reference} is recorded as sold on {row.event_date}, which is after {today}"
            )
    sold = [row for row in sales if not row.excluded]
    asking = [
        row
        for row in observations
        if row.evidence_type is ComparableType.ACTIVE_ASKING and not row.excluded
    ]
    excluded = len(observations) - len(sold) - len(asking)
    summary = _summarize(sold)
    if summary is None:
        if sales:
            reason = "Every recorded sold price is left out, and asking prices never replace them."
        elif observations:
            reason = "Only asking prices are recorded, and asking prices are not sales."
        else:
            reason = "Nothing is recorded yet, so there is no price to estimate."
        return MarketEstimate(
            value_cents=None,
            range_low_cents=None,
            range_high_cents=None,
            confidence=Confidence.NONE,
            reasons=(reason,),
            limitations=(),
            sold=None,
            asking=_summarize(asking),
            used=(),
            excluded=excluded,
        )
    if condition is ComparableCondition.UNKNOWN:
        condition = None
    confidence, reasons = _grade(sold, summary, condition, today)
    range_low, range_high = _range(summary)
    return MarketEstimate(
        value_cents=summary.median_cents,
        range_low_cents=range_low,
        range_high_cents=range_high,
        confidence=confidence,
        reasons=reasons,
        limitations=_limitations(sold, len(sales) - len(sold), condition, today),
        sold=summary,
        asking=_summarize(asking),
        used=tuple(row.reference for row in sold),
        excluded=excluded,
    )


def _grade(
    sold: Sequence[Observation],
    summary: PriceSummary,
    condition: ComparableCondition | None,
    today: date,
) -> tuple[Confidence, tuple[str, ...]]:
    """Add up what every check costs, and explain the result by the checks that decided it."""
    findings = [
        _judge_count(summary.count),
        _judge_age(sold, today),
        _judge_spread(summary),
    ]
    if condition is not None:
        findings.append(_judge_condition(sold, condition))
    steps_down = sum(finding.steps_down for finding in findings)
    weaknesses = [finding for finding in findings if finding.steps_down]
    weaknesses.sort(key=lambda finding: finding.steps_down, reverse=True)
    return (
        _AFTER_STEPS[min(steps_down, len(_AFTER_STEPS) - 1)],
        tuple(finding.text for finding in weaknesses or findings),
    )


def _summarize(observations: Sequence[Observation]) -> PriceSummary | None:
    if not observations:
        return None
    # Fractions keep the median and the quartiles exact until each is rounded, once, to the cent.
    prices = sorted(Fraction(row.adjusted_cents) for row in observations)
    lower = upper = None
    if len(prices) >= PRICES_FOR_QUARTILES:
        first, _, third = statistics.quantiles(prices, n=4, method="inclusive")
        lower, upper = _half_up(first), _half_up(third)
    dates = sorted(row.event_date for row in observations if row.event_date is not None)
    return PriceSummary(
        count=len(prices),
        low_cents=int(prices[0]),
        median_cents=_half_up(statistics.median(prices)),
        high_cents=int(prices[-1]),
        lower_quartile_cents=lower,
        upper_quartile_cents=upper,
        earliest=dates[0] if dates else None,
        latest=dates[-1] if dates else None,
        undated=len(prices) - len(dates),
    )


def _range(summary: PriceSummary) -> tuple[int, int]:
    """The middle half of the prices, or all of them when there are too few for quartiles."""
    if summary.lower_quartile_cents is None or summary.upper_quartile_cents is None:
        return summary.low_cents, summary.high_cents
    return summary.lower_quartile_cents, summary.upper_quartile_cents


def _judge_count(count: int) -> _Finding:
    have = _counted(count, "sold price")
    if count < SALES_FOR_MEDIUM:
        point = ", so the range is just that price" if count == 1 else ""
        return _Finding(
            2, f"Based on only {have}{point}. Fewer than {SALES_FOR_MEDIUM} is low confidence."
        )
    if count < SALES_FOR_HIGH:
        return _Finding(1, f"Based on only {have}. High confidence needs {SALES_FOR_HIGH}.")
    return _Finding(0, f"Based on {have}.")


def _judge_age(sold: Sequence[Observation], today: date) -> _Finding:
    """Ask how old the sales behind the median are, so one new sale cannot vouch for old ones.

    A sale without a date counts as an old one, because it could be.
    """
    dates = [row.event_date for row in sold if row.event_date is not None]
    if not dates:
        return _Finding(2, "No sale date is recorded, so the evidence could be old.")
    newest = max(dates)
    age = f"The newest dated sale is {_counted((today - newest).days, 'day')} old ({newest})."
    recent, current = (
        sum((today - sale).days <= limit for sale in dates)
        for limit in (RECENT_DAYS, STALE_AFTER_DAYS)
    )
    if recent * 2 >= len(sold):
        return _Finding(0, age)
    if current * 2 >= len(sold):
        found = _within(recent, len(sold), RECENT_DAYS) if recent else age
        return _Finding(1, f"{found} High confidence needs half from the last {RECENT_DAYS} days.")
    found = _within(current, len(sold), STALE_AFTER_DAYS) if current else age
    return _Finding(2, f"{found} Prices may have changed since the others.")


def _within(part: int, total: int, days: int) -> str:
    verb = "is" if part == 1 else "are"
    return f"Only {part} of {total} sold prices {verb} dated within the last {days} days."


def _judge_spread(summary: PriceSummary) -> _Finding:
    low, high = _range(summary)
    whole = summary.lower_quartile_cents is None
    subject = "They run" if whole else "The middle half runs"
    span = f"{subject} from {format_money(low)} to {format_money(high)}"
    # Multiplying instead of dividing also gives the right answer for a median of zero.
    if (high - low) * 100 > WIDE_SPREAD_PERCENT * summary.median_cents:
        limit = f"{WIDE_SPREAD_PERCENT}% of the {format_money(summary.median_cents)} median"
        return _Finding(1, f"Sold prices disagree. {span}, a gap of more than {limit}.")
    return _Finding(0, f"Sold prices agree. {span}.")


def _judge_condition(sold: Sequence[Observation], condition: ComparableCondition) -> _Finding:
    if condition is ComparableCondition.FOR_PARTS and all(
        row.condition is not condition for row in sold
    ):
        # What a working one brings says next to nothing about a broken one, however much of it
        # the owner took off.
        return _Finding(
            2,
            "No sold price is for one that is broken or for parts, which usually sells for less.",
        )
    clean = sum(row.condition is condition and not _is_adjusted(row) for row in sold)
    if clean == 0:
        return _Finding(1, "No sold price matches this item's condition without an adjustment.")
    ending = "this item's condition without an adjustment."
    match = _share(clean, len(sold), f"matches {ending}", f"match {ending}")
    if clean * 2 < len(sold):
        return _Finding(1, f"Only {match}")
    return _Finding(0, match)


def _limitations(
    sold: Sequence[Observation],
    excluded_sales: int,
    condition: ComparableCondition | None,
    today: date,
) -> tuple[str, ...]:
    """List what the owner should know about the sold prices, whether or not it cost confidence."""
    limitations = []
    if condition is None:
        limitations.append(
            "Condition was not compared, because this item's condition is not recorded."
        )
    dates = [row.event_date for row in sold if row.event_date is not None]
    undated = len(sold) - len(dates)
    old = sum((today - sale).days > STALE_AFTER_DAYS for sale in dates)
    weak_spots = (
        (
            sum(row.adjusted_cents == 0 for row in sold),
            "counts as USD 0.00. Check that this is right.",
            "count as USD 0.00. Check that this is right.",
        ),
        (
            sum(condition is not None and row.condition is not condition for row in sold),
            "is in a different or unrecorded condition.",
            "are in a different or unrecorded condition.",
        ),
        (
            sum(row.buyer_shipping_cents is None for row in sold),
            "does not say whether shipping was extra.",
            "do not say whether shipping was extra.",
        ),
        # When every sale is undated or old, the reasons already say so.
        (undated if dates else 0, "has no sale date.", "have no sale date."),
        (
            old if old < len(dates) else 0,
            f"is more than {STALE_AFTER_DAYS} days old.",
            f"are more than {STALE_AFTER_DAYS} days old.",
        ),
        (
            sum(_is_adjusted(row) for row in sold),
            "includes your own adjustment.",
            "include your own adjustment.",
        ),
    )
    limitations.extend(_share(part, len(sold), one, many) for part, one, many in weak_spots if part)
    if excluded_sales:
        limitations.append(
            f"You left {_counted(excluded_sales, 'sold price')} out of this estimate."
        )
    return tuple(limitations)


def _is_adjusted(row: Observation) -> bool:
    return row.adjustment_bps != 0 or row.adjustment_cents != 0


def _require_whole(name: str, value: int, *, minimum: int | None = None) -> None:
    """Refuse floats, which are not exact and are usually dollars where cents belong."""
    if type(value) is not int:
        raise ValueError(f"{name} must be a whole number, not {value!r}")
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} must be at least {minimum}, not {value}")


def _half_up(cents: Fraction) -> int:
    return math.floor(cents + Fraction(1, 2))


def _counted(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _share(part: int, total: int, one: str, many: str) -> str:
    """Say how many of the sold prices something is true of, with the ending that fits."""
    if total == 1:
        return f"The only sold price {one}"
    return f"{part} of {total} sold prices {one if part == 1 else many}"
