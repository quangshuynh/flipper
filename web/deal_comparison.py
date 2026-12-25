"""Several deals side by side, in the words of the page of a possible purchase.

A comparison starts with the saved assumptions, and what is changed in it counts only there. It
says what each deal is better at and never chooses one, because only the owner knows whether a
small quick profit is worth more to them than a large slow one.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from itertools import combinations

from deals.analysis import ASSUMPTION_NAMES, TRIP_NAMES, analyze_deal, analyze_trip, score_deal
from deals.comparables import ComparableEvidenceSet, ComparableType
from deals.evaluation import DealEvaluation, compare
from deals.models import CostComponent, DealEconomics, DealOpportunity, Money, TimeToSale
from deals.scoring import DealScore, present_deal_score
from deals.travel import TripEstimate
from research.buying_plan import (
    AMOUNT_NAMES,
    SHIPPING_TO_YOU,
    BuyingPlan,
    buying_fields,
    parse_buying,
)
from research.estimate import PriceSummary
from research.evidence import ComparableRecord, estimate_from
from utils.wording import capital, listed
from web.buying_advice import buying_advice
from web.context import cents_input, money, money_to_cents, percent
from web.possible_purchases import where_and_condition
from web.results_summary import counted

# How a sentence says each thing that one deal can be better at.
_BETTER = {
    "expected net profit": "leaves you more",
    "ROI": "has the higher return",
    "capital tied up": "ties up less money",
    "maximum time-to-sale": "should sell sooner",
    "conservative profit velocity": "leaves you more a day",
}
# The same about the better one of two losses.
_LOSES_LESS = {
    "expected net profit": "loses less",
    "ROI": "loses a smaller share of its cost",
}


@dataclass(frozen=True)
class Fact:
    """What one deal answers to one question. A blank text is unknown."""

    text: str = ""
    note: str = ""
    tone: str = ""  # "profit" or "loss"


NONE, NONE_FOUND = Fact("None"), Fact("None found")
# A question that no deal has a better answer to than one of these takes up no room.
_SILENT = {Fact(), NONE, NONE_FOUND}


@dataclass(frozen=True)
class Candidate:
    """One deal of a comparison, worked out."""

    path: str
    title: str
    summary: str  # where it is and in what condition
    currency: str
    evaluation: DealEvaluation
    facts: Mapping[str, Fact]  # by question, in the order in which a decision needs them
    fields: Mapping[str, str]  # its assumptions, the way a form holds them
    fees: str = ""  # what the chosen fees charge, when their amount follows the selling price


@dataclass(frozen=True)
class Row:
    question: str
    facts: tuple[Fact, ...]


@dataclass(frozen=True)
class Difference:
    """What each of two deals is better at, as the rest of a sentence about it.

    It is blank for one that is not better at anything that is known about both.
    """

    titles: tuple[str, str]
    better: tuple[str, str]


def side_by_side(candidates: Sequence[Candidate]) -> tuple[Row, ...]:
    """Every question with the answers beside each other, without those that nobody can answer."""
    questions = candidates[0].facts if candidates else ()
    rows = (
        Row(question, tuple(candidate.facts[question] for candidate in candidates))
        for question in questions
    )
    return tuple(row for row in rows if not _SILENT.issuperset(row.facts))


def differences(candidates: Sequence[Candidate]) -> tuple[Difference, ...]:
    """Compare every two of them in what is known about both, without weighing one thing up."""
    found = []
    for left, right in combinations(candidates, 2):
        result = compare(left.evaluation, right.evaluation)
        better = (_better(left, result.left_advantages), _better(right, result.right_advantages))
        found.append(Difference((left.title, right.title), better))
    return tuple(found)


def _better(candidate: Candidate, advantages: Sequence[str]) -> str:
    profit = candidate.evaluation.economics.expected_net_profit
    loses = profit is not None and profit.amount < 0
    words = _BETTER | _LOSES_LESS if loses else _BETTER
    texts = [words[name] for name in advantages if name in words]
    return listed(texts) if texts else ""


# Where the deals come from


def from_plan(
    plan: BuyingPlan,
    records: Sequence[ComparableRecord],
    changes: Mapping[str, str] | None = None,
    *,
    as_of: date,
) -> Candidate:
    """Work out a possible purchase. ``changes`` replace all of its saved assumptions."""
    fees = plan.fee_summary
    if changes is not None:
        plan = _changed(plan, changes)
    prospect, currency = plan.prospect, plan.currency
    source = prospect.opportunity()
    # The page of the possible purchase counts the trip in whole cents, and so does this one.
    values = plan.deal_values | dict.fromkeys(TRIP_NAMES, "")
    values["travel_cost"] = cents_input(plan.trip_cents)
    evaluation, _ = analyze_deal(source.opportunity, source.inbound_shipping, values)
    trip_cost, _ = analyze_trip(values, currency)
    estimate = estimate_from(
        records, condition=prospect.fields["condition"], today=as_of, currency=currency
    )
    fields = buying_fields(plan.inputs)
    return Candidate(
        path=f"/deals/opportunities/{prospect.prospect_id}",
        title=prospect.title,
        summary=where_and_condition(prospect),
        currency=currency,
        evaluation=evaluation,
        facts=_facts(
            source.opportunity,
            evaluation,
            plan.deal_score(records, as_of=as_of),
            limit=_limit(plan),
            sold=_found(estimate.sold, "sold", currency) or Fact(note="None found yet"),
            asking=_found(estimate.asking, "found", currency) or NONE_FOUND,
            trip=_trip(trip_cost, plan.trip),
            missing=plan.missing,
        ),
        fields={name: fields[name] for name in ASSUMPTION_NAMES},
        fees=fees,
    )


def _changed(plan: BuyingPlan, changes: Mapping[str, str]) -> BuyingPlan:
    """The same plan with other assumptions. What it should earn stays as it was planned.

    An amount typed for the fees counts instead of the chosen ones, which otherwise follow the
    expected selling price.
    """
    typed = {name: changes.get(name, "") for name in ASSUMPTION_NAMES}
    fields = buying_fields(plan.inputs) | typed
    if typed["selling_fees"].strip() or plan.profile is None:
        fields["fee_profile"] = ""
    inputs = parse_buying(fields, currency=plan.currency)
    profile = None if inputs.fee_profile_id is None else plan.profile
    return replace(plan, inputs=inputs, profile=profile)


def _limit(plan: BuyingPlan) -> Fact:
    advice = buying_advice(plan)
    if advice.price_cents is None:
        return Fact("" if advice.is_met is None else "No price", advice.text)
    note = advice.asking if plan.limit is not None else f"To lose nothing. {advice.asking}"
    return Fact(money(_from_cents(advice.price_cents), plan.currency), note)


def _found(summary: PriceSummary | None, word: str, currency: str) -> Fact | None:
    if summary is None:
        return None
    amounts = (summary.median_cents, summary.low_cents, summary.high_cents)
    return _prices(summary.count, word, currency, *map(_from_cents, amounts))


def from_listing(
    path: str,
    opportunity: DealOpportunity,
    shipping: CostComponent,
    evidence: ComparableEvidenceSet,
    changes: Mapping[str, str] | None = None,
) -> Candidate:
    """Work out a live eBay listing. Nothing is saved for it, so its assumptions start blank."""
    currency = opportunity.base_price.currency
    values = parse_buying(changes or {}, currency=currency).assumptions
    evaluation, _ = analyze_deal(opportunity, shipping, values)
    trip_cost, trip = analyze_trip(values, currency)
    missing = missing_amounts(values, currency)
    if shipping.money is None:
        missing.append(SHIPPING_TO_YOU)
    condition = (opportunity.condition or "").replace("_", " ").lower()

    def prices(kind: ComparableType, word: str) -> Fact | None:
        for summary in evidence.summaries(kind):
            if summary.currency == currency:
                amounts = (summary.median, summary.minimum, summary.maximum)
                return _prices(summary.count, word, currency, *(item.amount for item in amounts))
        return None

    return Candidate(
        path=path,
        title=opportunity.title,
        summary=f"eBay, {condition}" if condition else "eBay",
        currency=currency,
        evaluation=evaluation,
        facts=_facts(
            opportunity,
            evaluation,
            score_deal(opportunity, evaluation, evidence),
            limit=Fact(note="Only worked out for the possible purchases that you added."),
            sold=prices(ComparableType.SOLD, "sold") or Fact(note="None found yet"),
            asking=prices(ComparableType.ACTIVE_ASKING, "found") or NONE_FOUND,
            trip=_trip(trip_cost, trip),
            missing=missing,
        ),
        fields=values,
    )


def missing_amounts(values: Mapping[str, str], currency: str) -> list[str]:
    """What nobody has said yet of what buying one thing and selling it again takes."""
    known = {name for name, value in values.items() if value}
    if analyze_trip(values, currency)[0].money is not None:
        known.add("travel_cost")
    return [label for name, label in AMOUNT_NAMES.items() if name not in known]


# The answers


def _facts(
    opportunity: DealOpportunity,
    evaluation: DealEvaluation,
    score: DealScore,
    *,
    limit: Fact,
    sold: Fact,
    asking: Fact,
    trip: Fact,
    missing: Sequence[str],
) -> dict[str, Fact]:
    economics = evaluation.economics
    return {
        "Seller asks": _amount(opportunity.base_price),
        "Pay at most": limit,
        "It would cost you": _amount(economics.landed_cost),
        "You would receive": _amount(economics.expected_net_proceeds),
        "Profit": _profit(economics.expected_net_profit),
        "Return on its cost": Fact() if economics.roi is None else Fact(percent(economics.roi)),
        "Sells within": _days(evaluation.time_to_sale),
        "Profit a day": _pace(economics),
        "Deal Score": _score(score),
        "Similar ones sold for": sold,
        "Sellers ask for similar ones": asking,
        "The trip": trip,
        "Still unknown": Fact(_sentence(missing) or "Nothing"),
    }


def _sentence(names: Sequence[str]) -> str:
    return capital(", ".join(names))


def _from_cents(cents: int) -> Decimal:
    return Decimal(cents).scaleb(-2)


def _amount(value: Money | None) -> Fact:
    return Fact() if value is None else Fact(money_to_cents(value.amount, value.currency))


def _profit(value: Money | None) -> Fact:
    if value is None or value.amount > 0:
        return replace(_amount(value), tone="" if value is None else "profit")
    if value.amount == 0:
        return Fact("Breaks even")
    return Fact(f"{money_to_cents(-value.amount, value.currency)} loss", tone="loss")


def _days(expected: TimeToSale | None) -> Fact:
    if expected is None:
        return Fact()
    longest = counted(expected.maximum_days, "day", "days")
    if expected.minimum_days == expected.maximum_days:
        return Fact(longest, "Your assumption")
    return Fact(f"{expected.minimum_days} to {longest}", "Your assumption")


def _pace(economics: DealEconomics) -> Fact:
    if economics.profit_velocity is None:
        return Fact()
    if economics.expected_net_profit.amount <= 0:
        return NONE
    slow = _amount(economics.profit_velocity.conservative_profit_per_day).text
    fast = _amount(economics.profit_velocity.optimistic_profit_per_day).text
    return Fact(slow if slow == fast else f"{slow} to {fast}")


def _score(score: DealScore) -> Fact:
    shown = present_deal_score(score)
    if not shown.available:
        return Fact(note=shown.unavailable_reason or "")
    return Fact(f"{shown.value} / 10", f"{shown.confidence} confidence")


def _prices(
    count: int, word: str, currency: str, middle: Decimal, low: Decimal, high: Decimal
) -> Fact:
    """The price in the middle, and how many there are from the lowest to the highest."""
    lowest, highest = money_to_cents(low, currency), money_to_cents(high, currency)
    span = "" if low == high else f", {lowest} to {highest}"
    return Fact(money_to_cents(middle, currency), f"{count} {word}{span}")


def _trip(cost: CostComponent, trip: TripEstimate | None) -> Fact:
    """What fetching it costs, and how far and how long that is if somebody said so."""
    note = []
    if trip is not None and trip.round_trip_miles is not None:
        note.append(f"{trip.round_trip_miles.normalize():f} miles")
    if trip is not None and trip.assumptions.round_trip_minutes is not None:
        note.append(f"{trip.assumptions.round_trip_minutes} minutes")
    if cost.money is not None and not cost.money.amount and not note:
        return NONE
    text = ", ".join(note)
    if trip is not None and trip.missing_inputs:
        needs = f"It still needs the {', '.join(trip.missing_inputs)}."
        text = f"{text}. {needs}" if text else needs
    return replace(_amount(cost.money), note=text)
