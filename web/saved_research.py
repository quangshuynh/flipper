"""The research on one deal, prepared for a page: as it is right now, or as a copy kept it.

A saved copy never changes. What became of the item is looked up each time its page is opened and
set beside what was expected. Amounts are rounded to cents here, and the copy keeps them exactly.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from deals.comparables import ComparableType
from deals.models import AmountStatus, Money
from deals.outcomes import DecisionOutcome, OutcomeMetric
from deals.scoring import effect_on_score
from inventory.amounts import format_exact
from inventory.store import ResearchSnapshotRecord
from reports.item_sales import Result
from reports.service import SELLING_COST_NAMES, SaleReportRow
from research.evidence import NO_MARKETPLACE
from research.prospects import PROSPECT_SOURCES
from sales.bounds import Bound, bound_of_return, share_with_limit, with_limit
from utils.wording import listed
from web.context import money_to_cents, percent
from web.evidence import CONDITION_CHOICES
from web.item_summary import cost_you_in_words

NOT_FINAL = "Not final yet"
_CONDITIONS = dict(CONDITION_CHOICES)


@dataclass(frozen=True)
class Comparison:
    """One measure. ``None`` is unknown, and a difference needs both sides."""

    label: str
    expected: str | None
    actual: str | None
    difference: str = ""


@dataclass(frozen=True)
class Line:
    """One amount of the expected result. ``None`` is unknown."""

    label: str
    text: str | None
    kind: str = ""


@dataclass(frozen=True)
class SavedPrice:
    """What something similar had cost, as it was entered."""

    amount: str
    when: str
    condition: str
    title: str
    notes: str
    url: str
    counted: str  # what the estimate made of it, where shipping or an adjustment changed it


@dataclass(frozen=True)
class SavedResearch:
    """What was known and assumed, on the day a copy was saved or right now."""

    source: str
    condition: str
    location: str
    shipping: Line | None
    notes: str
    url: str
    category_match: str
    lines: tuple[Line, ...]
    expected_return: str
    per_day: str  # what a profit comes to per day, as a sentence
    problems: tuple[str, ...]
    trip: str
    prices: tuple[SavedPrice, ...]
    limits: tuple[str, ...]
    score: Mapping[str, Any] | None


def _at(payload: Any, *path: str) -> Any:
    """What the copy holds at ``path``, or ``None``. A copy need not have every part."""
    for name in path:
        payload = payload.get(name) if isinstance(payload, Mapping) else None
    return payload


def _text(payload: Any, *path: str) -> str:
    value = _at(payload, *path)
    return value if isinstance(value, str) else ""


def _number(payload: Any, *path: str) -> Decimal | None:
    value = _at(payload, *path)
    return None if value is None else Decimal(str(value))


def _money(payload: Any, *path: str) -> Money | None:
    amount = _number(payload, *path, "amount")
    return None if amount is None else Money(amount, _text(payload, *path, "currency"))


def _listed(payload: Any, *path: str) -> list[Any]:
    value = _at(payload, *path)
    return value if isinstance(value, list) else []


def _shown(money: Money | None) -> str | None:
    return None if money is None else money_to_cents(money.amount, money.currency)


def _plain(number: Decimal) -> str:
    """A number without an exponent and without zeros at its end."""
    return f"{number.normalize():,f}"


def _counted(count: int, unit: str) -> str:
    return f"{count} {unit}{'' if count == 1 else 's'}"


# What was known and assumed


def saved_research(snapshot: ResearchSnapshotRecord) -> SavedResearch:
    asking = Money(snapshot.asking_price, snapshot.currency)
    return described(snapshot.payload or {}, asking, snapshot.source)


def described(payload: Mapping[str, Any], asking: Money, source: str) -> SavedResearch:
    """Put what a copy keeps into words. ``source`` counts where the payload names none."""
    source = _text(payload, "opportunity", "source") or source
    condition = _text(payload, "opportunity", "condition") or "unknown"
    roi = _number(payload, "derived", "roi")
    return SavedResearch(
        source=PROSPECT_SOURCES.get(source, source.replace("-", " ").capitalize()),
        condition=_CONDITIONS.get(condition, condition),
        location=_text(payload, "opportunity", "location_text"),
        shipping=_line("Shipping to you", _at(payload, "source_facts", "inbound_shipping")),
        notes=_text(payload, "opportunity", "notes"),
        url=_text(payload, "opportunity", "url"),
        category_match=_text(payload, "derived", "confidence", "category_match"),
        lines=tuple(_lines(asking, payload)),
        expected_return="" if roi is None else percent(roi),
        per_day=_pace(payload),
        problems=tuple(_listed(payload, "derived", "unavailable_reasons")),
        trip=_trip_text(payload),
        prices=tuple(_price(entry) for entry in _listed(payload, "comparables")),
        limits=tuple(_limits(payload)),
        score=_score(payload),
    )


def _score(payload: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The Deal Score as it was kept, with what each part of it does to the score in words."""
    score = _at(payload, "derived", "deal_score")
    if not isinstance(score, Mapping):
        return None
    parts = [
        {**part, "effect": effect_on_score(_text(part, "assessment"))}
        for part in _listed(score, "components")
        if isinstance(part, Mapping)
    ]
    return {**score, "components": parts}


def _line(label: str, component: Any, *, is_paid: bool = False) -> Line | None:
    """One assumption, or ``None`` when there was no such cost."""
    money = _money(component, "money")
    if money is None:
        no_such_cost = _text(component, "status") == AmountStatus.NOT_APPLICABLE.value
        return None if no_such_cost else Line(label, None)
    if not money.amount:
        return None
    return Line(label, _shown(Money(-money.amount, money.currency) if is_paid else money))


def _lines(asking: Money, payload: Mapping[str, Any]) -> Iterator[Line]:
    """How the expected result added up. Costs known to be zero are left out."""
    assumed = _at(payload, "assumptions")
    yield Line("Asking price", _shown(asking))
    for line in (
        _line("Shipping to you", _at(payload, "source_facts", "inbound_shipping")),
        _line("Tax on the purchase", _at(assumed, "tax")),
        _line("Cost of the trip", _at(assumed, "travel_cost")),
        _line("Other buying costs", _at(assumed, "other_acquisition_cost")),
    ):
        if line is not None:
            yield line
    yield Line(
        "It would cost you", _shown(_money(payload, "derived", "landed_cost")), "receipt-sum"
    )
    yield Line("Expected selling price", _shown(_money(assumed, "expected_resale", "money")))
    for line in (
        _line("Selling fees", _at(assumed, "selling_fees"), is_paid=True),
        _line("Shipping you pay", _at(assumed, "outbound_shipping"), is_paid=True),
        _line("Other selling costs", _at(assumed, "other_selling_cost"), is_paid=True),
    ):
        if line is not None:
            yield line
    received = _money(payload, "derived", "expected_net_proceeds")
    yield Line("You would receive", _shown(received), "receipt-sum")
    profit = _money(payload, "derived", "expected_net_profit")
    is_loss = profit is not None and profit.amount < 0
    result = Money(-profit.amount, profit.currency) if is_loss else profit
    yield Line("Loss" if is_loss else "Profit", _shown(result), "receipt-total")


def _pace(payload: Mapping[str, Any]) -> str:
    """What the profit comes to per day. A loss has no pace worth knowing."""
    profit = _money(payload, "derived", "expected_net_profit")
    pace = _at(payload, "derived", "profit_velocity")
    slow = _shown(_money(pace, "conservative_profit_per_day"))
    fast = _shown(_money(pace, "optimistic_profit_per_day"))
    low, high = (_at(payload, "time_to_sale", f"{name}_days") for name in ("minimum", "maximum"))
    if None in (profit, slow, fast, low, high) or profit.amount <= 0:
        return ""
    amounts = slow if slow == fast else f"{slow} to {fast}"
    days = _counted(high, "day") if low == high else f"{low} to {high} days"
    return f"That is {amounts} a day if it sells within {days}."


def _trip_text(payload: Mapping[str, Any]) -> str:
    trip = _at(payload, "trip")
    miles = _number(trip, "round_trip_miles")
    gallons, gas = _number(trip, "estimated_gallons"), _money(trip, "gas_price_per_gallon")
    tolls = _money(trip, "additional_travel_cost")
    minutes = _at(trip, "round_trip_minutes")
    parts = []
    if miles is not None:
        parts.append(f"{_plain(miles)} miles there and back")
    if gallons is not None and gas is not None:
        # Gas prices have tenths of a cent, which rounding would hide.
        price = format_exact(gas.amount, gas.currency)
        parts.append(f"with {gallons:.1f} gallons of gas at {price} a gallon")
    if tolls is not None and tolls.amount:
        parts.append(f"plus {_shown(tolls)} for tolls and parking")
    sentences = [", ".join(parts) + "."] if parts else []
    if minutes is not None:
        sentences.append(f"It was expected to take {_counted(int(minutes), 'minute')}.")
    return " ".join(sentences)


def _price(entry: Mapping[str, Any]) -> SavedPrice:
    is_sold = _text(entry, "evidence_type") == ComparableType.SOLD.value
    seen, sold = f"seen {_text(entry, 'observed_date')}", _text(entry, "event_date")
    if is_sold:
        when = f"sold {sold}" if sold else f"sold, date unknown, {seen}"
    else:
        when = f"asking price, {seen}"
    source = _text(entry, "source")
    condition = _text(entry, "condition") or "unknown"
    price, counted = _money(entry, "price"), _money(entry, "counted")
    return SavedPrice(
        amount=_shown(price) or "Unknown",
        counted=("" if counted in (None, price) else _shown(counted)),
        when=f"{when} on {source}" if source and source != NO_MARKETPLACE else when,
        condition=(
            "Condition not stated"
            if condition == "unknown"
            else _CONDITIONS.get(condition, condition)
        ),
        title=_text(entry, "title"),
        notes=_text(entry, "notes"),
        url=_text(entry, "source_url"),
    )


def _limits(payload: Mapping[str, Any]) -> Iterator[str]:
    """What the copy itself said about its limits."""
    kinds = {_text(entry, "evidence_type") for entry in _listed(payload, "comparables")}
    yield from _listed(payload, "comparable_limitations")
    for risk in _listed(payload, "derived", "risks"):
        # That the listing itself is no sold price says nothing new once there are some.
        if _text(risk, "code") != "no-sold-evidence" or ComparableType.SOLD.value not in kinds:
            yield _text(risk, "explanation")


# What became of it


def comparisons(
    snapshot: ResearchSnapshotRecord, outcome: DecisionOutcome
) -> tuple[Comparison, ...]:
    """Set what happened beside what was expected. An unfinished result is not compared."""
    return (
        _cost(outcome),
        _selling_price(outcome),
        _profit(outcome),
        _return(outcome),
        _days(outcome),
        *_travel(snapshot.payload or {}, outcome),
    )


@dataclass(frozen=True)
class Verdict:
    """How far the outcome is settled, and what keeps it open."""

    text: str
    is_final: bool = False
    because: str = ""


def verdict(outcome: DecisionOutcome) -> Verdict | None:
    """Say whether the result is final, or nothing while there is none to wait for."""
    if not outcome.is_over:
        return None
    if outcome.result is None:
        return Verdict(_why_there_is_none(outcome))
    if outcome.result.bound is Bound.EXACT:
        return Verdict("This result is final.", is_final=True)
    unknown = [*outcome.inventory.cost_basis.missing]
    sales = _all_sales(outcome)
    for row in sales:
        of_sale = f" of {row.sale.sale_id}" if len(sales) > 1 else ""
        unknown += [
            f"{SELLING_COST_NAMES[category]}{of_sale}" for category in row.missing_categories
        ]
    return Verdict("This result is not final.", because=f"Still unknown: {', '.join(unknown)}.")


def _all_sales(outcome: DecisionOutcome) -> tuple[SaleReportRow, ...]:
    return (*outcome.returned, *(() if outcome.sale is None else (outcome.sale,)))


def _why_there_is_none(outcome: DecisionOutcome) -> str:
    """Name what nobody can enter first, so that nothing is asked for that would not help."""
    sales = _all_sales(outcome)
    for row in sales:
        if row.sale.currency != "USD":
            return (
                f"There is no result, because {row.sale.sale_id} was sold in {row.sale.currency} "
                "and the item bought in USD. Flipper never converts currencies."
            )
    if outcome.inventory.cost_basis.price_given_up:
        return "There is no result, because you will never know what you paid for the item."
    if outcome.inventory.cost_basis.recorded is None:
        return "There is no result yet, because the purchase price is unknown."
    open_refunds = listed([row.sale.sale_id for row in sales if row.awaits_refund])
    return f"There is no result yet, because the refund of {open_refunds} is unknown."


def came_back(outcome: DecisionOutcome) -> str:
    """What the returned sales did, as the end of a sentence that begins with their numbers."""
    lost = Result.total(Result.of(row) for row in outcome.returned)
    what = ", and what that cost you is not known yet"
    if lost is not None:
        what = f" and {cost_you_in_words(lost)}"
    if outcome.sale is None:
        return f"came back{what}."
    count = len(outcome.returned) + 1
    every = "both sales" if count == 2 else f"all {count} sales"
    return f"came back before{what}. The profit below is that of {every} together."


def _expected(metric: OutcomeMetric) -> Money | None:
    if metric.expected is None or metric.currency is None:
        return None
    return Money(metric.expected, metric.currency)


def _compared(actual: Decimal, expected: Decimal, shown: Callable[[Decimal], str]) -> str:
    """Say by how much, in the precision that is shown."""
    difference = actual - expected
    text = shown(abs(difference))
    if text == shown(Decimal(0)):
        return "The same"
    return f"{text} {'more' if difference > 0 else 'less'}"


def _money_difference(actual: Money | None, expected: Money | None) -> str:
    if actual is None or expected is None:
        return ""
    if actual.currency != expected.currency:
        return "Different currencies"
    return _compared(
        actual.amount, expected.amount, lambda amount: money_to_cents(amount, actual.currency)
    )


def _cost(outcome: DecisionOutcome) -> Comparison:
    basis, expected = outcome.inventory.cost_basis, _expected(outcome.acquisition_cost)
    label = "What it costs you"
    if basis.recorded is None:
        return Comparison(label, _shown(expected), None)
    actual = Money(basis.recorded)
    if not basis.complete:
        return Comparison(label, _shown(expected), f"at least {_shown(actual)}", NOT_FINAL)
    return Comparison(label, _shown(expected), _shown(actual), _money_difference(actual, expected))


def _selling_price(outcome: DecisionOutcome) -> Comparison:
    label, expected = "Selling price", _expected(outcome.resale)
    if outcome.sale is None:
        return Comparison(label, _shown(expected), _unsold(outcome))
    actual = Money(outcome.sale.sale.gross_amount, outcome.sale.sale.currency)
    return Comparison(label, _shown(expected), _shown(actual), _money_difference(actual, expected))


def _result(money: Money | None) -> str | None:
    if money is None or money.amount >= 0:
        return _shown(money)
    return f"{_shown(Money(-money.amount, money.currency))} loss"


def _unsold(outcome: DecisionOutcome) -> str:
    """What stands in the place of a sale. Only something in stock can still be sold."""
    without = {"archived": "Not sold", "sold": "No sale recorded"}
    return without.get(outcome.inventory.status, "Not sold yet")


def _profit(outcome: DecisionOutcome) -> Comparison:
    label, expected = "Profit", _expected(outcome.profit)
    if not outcome.is_over:
        return Comparison(label, _result(expected), _unsold(outcome))
    if outcome.result is None:
        return Comparison(label, _result(expected), None)
    actual, bound = Money(outcome.result.profit), outcome.result.bound
    if bound is not Bound.EXACT:
        so_far = with_limit(_result(actual), bound, loss=actual.amount < 0)
        return Comparison(label, _result(expected), so_far, NOT_FINAL)
    return Comparison(
        label, _result(expected), _result(actual), _money_difference(actual, expected)
    )


def _return(outcome: DecisionOutcome) -> Comparison:
    label, metric = "Return on its cost", outcome.roi
    expected = None if metric.expected is None else percent(metric.expected)
    if not outcome.is_over:
        return Comparison(label, expected, _unsold(outcome))
    if metric.actual is None:
        return Comparison(label, expected, None)
    if outcome.result.bound is not Bound.EXACT:
        return Comparison(label, expected, _open_return(outcome), NOT_FINAL)
    difference = ""
    if metric.expected is not None:
        difference = _compared(
            metric.actual, metric.expected, lambda points: f"{points * 100:,.1f} points"
        )
    return Comparison(label, expected, percent(metric.actual), difference)


def _open_return(outcome: DecisionOutcome) -> str | None:
    """The return of a sale that is not final, with the limit that is certain."""
    if outcome.sale is None:
        return None
    basis, result = outcome.inventory.cost_basis, outcome.result
    left = result.profit + basis.recorded
    spread = bound_of_return(left, cost_known=basis.complete)
    return share_with_limit(outcome.roi.actual, Bound.of_sum([result.bound, spread]))


def _days(outcome: DecisionOutcome) -> Comparison:
    label, held = "Time until it sold", outcome.actual_holding_days
    low, high = outcome.expected_minimum_days, outcome.expected_maximum_days
    expected = None
    if low is not None and high is not None:
        expected = _counted(high, "day") if low == high else f"{low} to {high} days"
    if outcome.sale is None:
        return Comparison(label, expected, _unsold(outcome))
    if held is None:
        return Comparison(label, expected, None)
    difference = ""
    if expected is not None:
        difference = "As expected"
        if held < low:
            difference = f"{_counted(low - held, 'day')} sooner"
        elif held > high:
            difference = f"{_counted(held - high, 'day')} later"
    return Comparison(label, expected, _counted(held, "day"), difference)


def _travel(payload: Mapping[str, Any], outcome: DecisionOutcome) -> Iterator[Comparison]:
    """The trip to fetch it. Something that came by mail has none, and needs no rows for it."""
    typed = _money(payload, "assumptions", "travel_cost", "money")
    rows = (
        _amount_of_trip("Miles there and back", outcome.travel_miles),
        _cost_of_trip("Fuel", outcome.travel_fuel),
        _cost_of_trip("Tolls and parking", outcome.travel_additional),
        _cost_of_trip("Cost of the trip", outcome.travel_total, typed),
        _amount_of_trip("Minutes on the road", outcome.travel_minutes),
    )
    return (row for row in rows if row is not None)


def _amount_of_trip(label: str, metric: OutcomeMetric) -> Comparison | None:
    expected, actual = metric.expected, metric.actual
    if actual is None:
        return Comparison(label, _plain(expected), None) if expected else None
    if expected is None:
        return Comparison(label, None, _plain(actual))
    return Comparison(label, _plain(expected), _plain(actual), _compared(actual, expected, _plain))


def _cost_of_trip(
    label: str, metric: OutcomeMetric, typed: Money | None = None
) -> Comparison | None:
    """``typed`` is an expected cost that was entered without its distance and fuel."""
    expected = _expected(metric) or typed
    actual = None if metric.actual is None else Money(metric.actual)
    if actual is None and (expected is None or not expected.amount):
        return None
    return Comparison(label, _shown(expected), _shown(actual), _money_difference(actual, expected))
