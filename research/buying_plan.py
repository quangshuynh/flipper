"""What to pay at most for a possible purchase, from the owner's own assumptions.

What the seller asks is a fact about the listing. What it should sell for later, the fees, the
shipping, and the trip are assumptions, and everything that follows from them is an estimate.
Estimates are worked out again on every view and never stored, so they cannot be mistaken for a
purchase or a sale.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from fractions import Fraction
from functools import cached_property
from math import ceil
from types import MappingProxyType
from typing import TYPE_CHECKING

from deals.analysis import (
    ASSUMPTION_NAMES,
    analyze_deal,
    analyze_trip,
    expected_sale_time,
    score_deal,
)
from deals.comparables import ComparableCondition
from deals.models import CostComponent, Money, SourceIdentity, TimeToSale
from deals.scoring import DealScore, DealScoreConfidence
from deals.travel import TripEstimate
from inventory.amounts import format_money, format_percent, parse_percent, parse_usd
from inventory.errors import InventoryValidationError
from marketplace.fee_profiles import FeeProfile, profile_in
from marketplace.pricing import HIGHEST_TARGET_RETURN, PricingInputs, write_pricing
from research.conditions import is_for_another, one_in
from research.evidence import ComparableRecord, estimate_from, sold_totals
from research.prospects import (
    BOUGHT,
    USD,
    ProspectRecord,
    prospect_from,
    prospect_row,
    prospects_in,
    unbought_prospect_row,
)
from sales.profitability import (
    FeeSchedule,
    PurchaseLimit,
    SellingAssumptions,
    SellingEstimate,
    estimate_sale,
    highest_purchase_price,
    net_profit_cents,
    purchase_tax_cents,
    return_on_investment,
)

if TYPE_CHECKING:
    from inventory.store import InventoryStore
    from research.estimate import MarketEstimate, PriceSummary

# What each assumption is called wherever it is missing or refused.
EXPECTED_PRICE = "expected selling price"
PURCHASE_TAX = "tax on the purchase"
TRIP_COST = "cost of the trip"
OTHER_BUYING_COSTS = "other buying costs"
SHIPPING_TO_YOU = "shipping to you"
AMOUNT_NAMES = {
    "expected_resale": EXPECTED_PRICE,
    "selling_fees": "selling fees",
    "outbound_shipping": "shipping you pay",
    "other_selling_cost": "other selling costs",
    "tax": PURCHASE_TAX,
    "travel_cost": TRIP_COST,
    "other_acquisition_cost": OTHER_BUYING_COSTS,
}
_NUMBERS = {
    "one_way_miles": "one-way distance",
    "vehicle_mpg": "vehicle MPG",
    "gas_price": "gas price",
    "additional_travel_cost": "additional travel cost",
}
_COUNTS = {
    "round_trip_minutes": "travel time",
    "minimum_sale_days": "fewest days until it sells",
    "maximum_sale_days": "most days until it sells",
}
_STARTS_AT_ZERO = ("travel_cost", "other_acquisition_cost", "other_selling_cost")
_PRIVATE_SELLERS = (
    SourceIdentity.FACEBOOK_MARKETPLACE.value,
    SourceIdentity.HARDWARESWAP.value,
    SourceIdentity.CRAIGSLIST.value,
    SourceIdentity.LOCAL.value,
)
# Gas is sold in tenths of a cent, so these may have more than two decimal places.
_NUMBER = re.compile(r"\d{1,9}(\.\d{0,6})?|\.\d{1,6}")


@dataclass(frozen=True)
class BuyingInputs:
    """The owner's assumptions about buying one thing and selling it again.

    ``assumptions`` always has every name in ``ASSUMPTION_NAMES``, as text that a form can show. A
    blank is unknown. Amounts are in the currency of the prospect. ``expected_for`` is the condition
    the prospect was in when the expected selling price was saved, if anybody had said so.
    """

    assumptions: Mapping[str, str]
    fee_profile_id: int | None = None
    target_profit_cents: int | None = None
    target_roi_bps: int | None = None
    expected_for: str | None = None


@dataclass(frozen=True)
class PurchaseOutcome:
    """What paying one price would leave after the later sale.

    ``None`` depends on something unknown. The return is the profit divided by everything it cost
    until it was yours.
    """

    price_cents: int
    tax_cents: int | None
    cost_cents: int | None
    estimate: SellingEstimate | None  # the sale, unless nobody knows what it should bring in
    profit_cents: int | None
    roi: Decimal | None


@dataclass(frozen=True)
class BuyingPlan:
    """A possible purchase with the owner's assumptions, and every estimate that follows from them.

    A plan that nobody has saved starts with zeros for the trip and for other costs. Forms show
    them filled in, so they are visible and easy to change. ``suggested_by`` names the prospect
    whose fees and targets a new plan starts with.
    """

    prospect: ProspectRecord
    inputs: BuyingInputs
    profile: FeeProfile | None
    is_saved: bool = True
    suggested_by: str | None = None

    def _cents(self, name: str) -> int | None:
        return _in_cents(self.inputs.assumptions[name])

    @property
    def currency(self) -> str:
        return self.prospect.fields["currency"]

    @property
    def asking_cents(self) -> int:
        return _in_cents(self.prospect.fields["base_price"])

    @property
    def expected_cents(self) -> int | None:
        """What it should sell for, unless that was entered for one in another condition."""
        return None if self.outdated_expectation else self._cents("expected_resale")

    @property
    def outdated_expectation(self) -> str:
        """Say why the typed price does not count, as in "USD 340.00 was for a tested one"."""
        typed, before = self._cents("expected_resale"), self.inputs.expected_for
        if typed is None or not is_for_another(before, _condition(self.prospect)):
            return ""
        amount = format_money(typed, self.currency)
        if before is None:
            return f"{amount} was entered before the condition was known"
        return f"{amount} was for {one_in(before)}"

    @cached_property
    def _trip(self) -> tuple[CostComponent, TripEstimate | None]:
        return analyze_trip(self.inputs.assumptions, self.currency)

    @property
    def trip(self) -> TripEstimate | None:
        """The trip worked out from its parts, or ``None`` when no part was entered."""
        return self._trip[1]

    @property
    def trip_cents(self) -> int | None:
        """What the trip costs, rounded up to a whole cent because gas can cost fractions."""
        cost = self._trip[0].money
        return None if cost is None else ceil(cost.amount * 100)

    @property
    def shipping_cents(self) -> int | None:
        """The shipping to the owner, which is a part of what the seller's offer costs."""
        return _in_cents(self.prospect.fields["inbound_shipping"])

    @property
    def buying_costs(self) -> tuple[tuple[str, int | None], ...]:
        """What comes on top of the price and the tax on it."""
        return (
            (SHIPPING_TO_YOU, self.shipping_cents),
            (TRIP_COST, self.trip_cents),
            (OTHER_BUYING_COSTS, self._cents("other_acquisition_cost")),
        )

    @property
    def extras(self) -> str:
        """Name what the owner planned to spend besides what the seller gets, or nothing.

        Buying copies none of it, because only the owner knows what they really spent.
        """
        trip, others = self.trip_cents, self._cents("other_acquisition_cost")
        planned = []
        if trip:
            planned.append(f"{format_money(trip, self.currency)} for the trip")
        elif trip is None and self.trip is not None:
            planned.append("a trip")  # what it costs was still unknown
        if others:
            planned.append(f"{format_money(others, self.currency)} for {OTHER_BUYING_COSTS}")
        return " and ".join(planned)

    @property
    def for_the_item(self) -> PricingInputs | None:
        """What an item that is bought with this plan is priced with, or ``None`` for nothing.

        The expected selling price stays with the prospect: what to ask for the item is a decision
        of its own. So does an amount of fees that was typed for one price, because it is no rate,
        and so does every amount in another currency.
        """
        if not self.is_saved or self.currency != USD:
            return None
        return PricingInputs(
            fee_profile_id=self.inputs.fee_profile_id,
            seller_shipping_cents=self.selling.seller_shipping_cents,
            other_costs_cents=self.selling.other_costs_cents,
            target_profit_cents=self.inputs.target_profit_cents,
            target_roi_bps=self.inputs.target_roi_bps,
        )

    @property
    def taken_over(self) -> tuple[str, ...]:
        """Name what the item gets from this plan, as the forms call it."""
        planned = self.for_the_item
        if planned is None:
            return ()
        targets = (planned.target_profit_cents, planned.target_roi_bps)
        names = {
            "the fees you chose": planned.fee_profile_id is not None,
            "the shipping you pay": planned.seller_shipping_cents is not None,
            "other selling costs": bool(planned.other_costs_cents),  # every item starts with none
            "what you want to earn": targets != (None, None),
        }
        return tuple(name for name, is_planned in names.items() if is_planned)

    @property
    def fee_summary(self) -> str:
        """What the chosen profile charges on what, or an empty text for an amount of your own."""
        return "" if self.profile is None else self.profile.summary

    @property
    def selling(self) -> SellingAssumptions:
        """The later sale. The owner pays the shipping, so the buyer's price is all there is."""
        typed = self._cents("selling_fees")
        if self.profile is not None:
            fees = self.profile.schedule
        else:
            fees = None if typed is None else FeeSchedule(fixed_cents=typed)
        return SellingAssumptions(
            fees=fees,
            buyer_shipping_cents=0,
            seller_shipping_cents=self._cents("outbound_shipping"),
            other_costs_cents=self._cents("other_selling_cost"),
            buyer_tax_bps=None if self.profile is None else self.profile.facts.buyer_tax_bps,
        )

    @property
    def sale_time(self) -> TimeToSale | None:
        """How many days the owner expects it to take until it sells."""
        return expected_sale_time(self.inputs.assumptions)

    def daily_profit(self, outcome: PurchaseOutcome) -> tuple[Decimal, Decimal] | None:
        """The profit per day if it sells as slowly, and as quickly, as the owner expects."""
        days = self.sale_time
        if days is None or outcome.profit_cents is None:
            return None
        profit = Decimal(outcome.profit_cents).scaleb(-2)
        return profit / days.maximum_days, profit / days.minimum_days

    @cached_property
    def missing(self) -> tuple[str, ...]:
        """Plain names of everything that is still needed to say what to pay at most."""
        return (
            *(() if self.expected_cents is not None else (EXPECTED_PRICE,)),
            *estimate_sale(0, self.selling).missing,
            *(() if self._cents("tax") is not None else (PURCHASE_TAX,)),
            *(name for name, cents in self.buying_costs if cents is None),
        )

    def _tax_rate(self) -> Fraction | int:
        """The typed tax as a share of the asking price. Tax grows and shrinks with the price."""
        tax = self._cents("tax")
        return Fraction(tax * 10_000, self.asking_cents) if tax and self.asking_cents else 0

    def _tax_on(self, price_cents: int) -> int | None:
        tax = self._cents("tax")
        if not tax or not self.asking_cents:
            return tax  # there is no rate to work out from something that is free
        return purchase_tax_cents(price_cents, self._tax_rate())

    def at(self, price_cents: int) -> PurchaseOutcome:
        """Estimate what is left if the owner pays this price and sells as expected."""
        tax = self._tax_on(price_cents)
        parts = (price_cents, tax, *(cents for _, cents in self.buying_costs))
        cost = None if None in parts else sum(parts)
        expected = self.expected_cents
        estimate = None if expected is None else estimate_sale(expected, self.selling)
        profit = None if estimate is None else net_profit_cents(estimate, cost)
        return PurchaseOutcome(
            price_cents, tax, cost, estimate, profit, return_on_investment(profit, cost)
        )

    @property
    def at_asking(self) -> PurchaseOutcome:
        return self.at(self.asking_cents)

    def _limit(self, profit_cents: int, roi_bps: int | None) -> PurchaseLimit:
        if self.missing:
            return PurchaseLimit(None, self.missing)
        on_top = sum(cents for _, cents in self.buying_costs)
        if not self.asking_cents:
            on_top += self._cents("tax")
        return highest_purchase_price(
            self.expected_cents,
            self.selling,
            purchase_tax_bps=self._tax_rate(),
            other_acquisition_cents=on_top,
            target_profit_cents=profit_cents,
            target_roi_bps=roi_bps,
        )

    @cached_property
    def break_even(self) -> PurchaseLimit:
        """The price above which the owner loses money."""
        return self._limit(0, None)

    @cached_property
    def limit(self) -> PurchaseLimit | None:
        """The most to pay to reach every target, or ``None`` while there is no target."""
        profit, roi = self.inputs.target_profit_cents, self.inputs.target_roi_bps
        return None if profit is None and roi is None else self._limit(profit or 0, roi)

    @property
    def deal_values(self) -> dict[str, str]:
        """The assumptions as the Deal Score takes them, with the fees of the profile as amount."""
        values = dict(self.inputs.assumptions)
        if self.outdated_expectation:
            values["expected_resale"] = ""
        if self.profile is not None:
            estimate = self.at_asking.estimate
            fees = None if estimate is None else estimate.total_fees_cents
            values["selling_fees"] = _plain(fees)
        return values

    def deal_score(self, records: Sequence[ComparableRecord], *, as_of: date) -> DealScore:
        """Score what the seller asks against the prices found for it, and against this plan.

        The prices found are what buyers paid in all. What the seller asks therefore counts with
        the shipping to the owner, and the explanation names both amounts. The estimate from the
        same prices stands beside the score, so the score is never surer than that.
        """
        source = self.prospect.opportunity()
        evaluation, _ = analyze_deal(source.opportunity, source.inbound_shipping, self.deal_values)
        estimate = estimate_from(
            records, condition=_condition(self.prospect), today=as_of, currency=self.currency
        )
        # While the shipping is unknown, the costs are incomplete and there is no score to distort.
        in_all = self.asking_cents + (self.shipping_cents or 0)
        asked = replace(source.opportunity, base_price=Money.of(_plain(in_all), self.currency))
        score = score_deal(asked, evaluation, sold_totals(estimate, self.currency))
        if not score.available:
            return score
        price, *others = score.components
        compared = self._price_compared(in_all, estimate.sold)
        score = replace(score, components=(replace(price, explanation=compared), *others))
        return _no_surer_than(estimate, score)

    def _price_compared(self, in_all_cents: int, sold: PriceSummary) -> str:
        """Name the two amounts that the score compares, as sentences."""
        asks = f"The seller asks {format_money(in_all_cents, self.currency)}"
        if self.shipping_cents:
            asks += " with the shipping to you"
        median = format_money(sold.median_cents, self.currency)
        found = (
            "The one sold price is"
            if sold.count == 1
            else f"The median of {sold.count} sold prices is"
        )
        return f"{asks}. {found} {median}, with shipping and your adjustments."


def _no_surer_than(estimate: MarketEstimate, score: DealScore) -> DealScore:
    from_low_to_high = tuple(DealScoreConfidence)
    limit = DealScoreConfidence(estimate.confidence.value.capitalize())
    if from_low_to_high.index(score.confidence) <= from_low_to_high.index(limit):
        return score
    return replace(score, confidence=limit, confidence_reasons=estimate.reasons)


def _condition(prospect: ProspectRecord) -> str | None:
    """The condition that the seller named, or ``None`` while nobody knows it."""
    condition = prospect.fields["condition"]
    return None if condition == ComparableCondition.UNKNOWN.value else condition


def _in_cents(text: str) -> int | None:
    """Exact cents of an amount this module has checked. A blank is unknown."""
    return int(Decimal(text) * 100) if text else None


def _plain(cents: int | None) -> str:
    return "" if cents is None else f"{Decimal(cents).scaleb(-2):.2f}"


def _number(value: str | None, label: str) -> str:
    text = (value or "").strip()
    if text and not _NUMBER.fullmatch(text):
        raise InventoryValidationError(f"{label} must be a number such as 12.5")
    return text


def _count(value: str | None, label: str) -> str:
    text = (value or "").strip()
    if text and not (text.isascii() and text.isdecimal() and len(text) < 10):
        raise InventoryValidationError(f"{label} must be a whole number")
    return text


def parse_buying(fields: Mapping[str, str], *, currency: str) -> BuyingInputs:
    """Read a submitted form. A blank is unknown, and a known zero has to be typed."""
    assumptions = {
        **{
            name: _plain(parse_usd(fields.get(name), label)) for name, label in AMOUNT_NAMES.items()
        },
        **{name: _number(fields.get(name), label) for name, label in _NUMBERS.items()},
        **{name: _count(fields.get(name), label) for name, label in _COUNTS.items()},
    }
    # The form starts with a trip that costs nothing. Its parts say more than that zero does.
    if assumptions["travel_cost"] == "0.00" and any(assumptions[name] for name in _NUMBERS):
        assumptions["travel_cost"] = ""
    try:
        analyze_trip(assumptions, currency)
        expected_sale_time(assumptions)
    except ValueError as exc:
        raise InventoryValidationError(str(exc)) from exc
    chosen = (fields.get("fee_profile") or "").strip()
    if chosen and not (chosen.isascii() and chosen.isdigit() and len(chosen) < 19):
        raise InventoryValidationError("choose a fee profile from the list")
    if chosen and currency != USD:
        raise InventoryValidationError(
            f"your fee profiles are in US dollars, so enter the selling fees in {currency} yourself"
        )
    if chosen:
        # Kept, an amount from before would silently count again once the profile is removed.
        assumptions["selling_fees"] = ""
    return BuyingInputs(
        assumptions=MappingProxyType(assumptions),
        fee_profile_id=int(chosen) if chosen else None,
        target_profit_cents=parse_usd(fields.get("target_profit"), "target profit"),
        target_roi_bps=parse_percent(
            fields.get("target_roi"), "target return", highest=HIGHEST_TARGET_RETURN
        ),
    )


def buying_fields(inputs: BuyingInputs) -> dict[str, str]:
    """Prefill a form: the inverse of :func:`parse_buying`."""
    return {
        **inputs.assumptions,
        "fee_profile": "" if inputs.fee_profile_id is None else str(inputs.fee_profile_id),
        "target_profit": _plain(inputs.target_profit_cents),
        "target_roi": (
            "" if inputs.target_roi_bps is None else format_percent(inputs.target_roi_bps)
        ),
    }


def _starting_assumptions(prospect: ProspectRecord) -> Mapping[str, str]:
    zeros = _STARTS_AT_ZERO
    if prospect.fields["source"] in _PRIVATE_SELLERS:
        zeros += ("tax",)
    return MappingProxyType({name: "0.00" if name in zeros else "" for name in ASSUMPTION_NAMES})


def _read(row: sqlite3.Row) -> BuyingInputs:
    stored = json.loads(row["assumptions_json"])
    return BuyingInputs(
        assumptions=MappingProxyType({name: stored.get(name, "") for name in ASSUMPTION_NAMES}),
        fee_profile_id=row["fee_profile_internal_id"],
        target_profit_cents=row["target_profit_cents"],
        target_roi_bps=row["target_roi_bps"],
        expected_for=stored.get("expected_for"),
    )


def _plan_in(connection: sqlite3.Connection, prospect: ProspectRecord) -> BuyingPlan:
    """Return the stored plan, or the one that a prospect starts with."""
    row = connection.execute(
        "SELECT * FROM prospect_plans WHERE prospect_internal_id = ?", (prospect.internal_id,)
    ).fetchone()
    suggested_by = None
    if row is not None:
        inputs = _read(row)
    else:
        inputs = BuyingInputs(_starting_assumptions(prospect))
    if row is None and prospect.status != BOUGHT:
        last = connection.execute(
            """SELECT prospect_plans.*, prospects.prospect_id, prospects.fields_json
            FROM prospect_plans
            JOIN prospects ON prospects.internal_id = prospect_plans.prospect_internal_id
            ORDER BY prospect_plans.updated_at DESC, prospects.internal_id DESC LIMIT 1"""
        ).fetchone()
        # Fees and targets rarely change from one purchase to the next. Another currency does
        # change them.
        if last and json.loads(last["fields_json"])["currency"] == prospect.fields["currency"]:
            usual = replace(_read(last), assumptions=inputs.assumptions, expected_for=None)
            if usual != inputs:
                inputs, suggested_by = usual, last["prospect_id"]
    profile = None
    # A profile counts in dollars. The currency of a prospect can be corrected after choosing one.
    if inputs.fee_profile_id is not None and prospect.fields["currency"] == USD:
        profile = profile_in(connection, inputs.fee_profile_id)
    return BuyingPlan(prospect, inputs, profile, row is not None, suggested_by)


def start_pricing(
    connection: sqlite3.Connection, prospect_id: str, *, inventory_internal_id: int, at: str
) -> None:
    """Give an item that was just bought the selling costs and targets that were planned for it."""
    prospect = prospect_from(prospect_row(connection, prospect_id))
    planned = _plan_in(connection, prospect).for_the_item
    if planned is not None:
        write_pricing(connection, inventory_internal_id, planned, at=at)


class BuyingPlans:
    """Reads and changes what the owner assumes about possible purchases."""

    def __init__(self, store: InventoryStore) -> None:
        self._store = store

    def get(self, prospect_id: str) -> BuyingPlan:
        with self._store.reading() as connection:
            return _plan_in(connection, prospect_from(prospect_row(connection, prospect_id)))

    def list(self, *, status: str | None = None) -> list[BuyingPlan]:
        """Return the plan of every prospect, or of those with one status, newest first."""
        with self._store.reading() as connection:
            return [
                _plan_in(connection, prospect)
                for prospect in prospects_in(connection, status=status)
            ]

    def save(self, prospect_id: str, inputs: BuyingInputs) -> BuyingPlan:
        """Replace the plan of a prospect that was not bought yet.

        Its expected selling price then counts for the condition that the prospect is in now.
        """
        with self._store.transaction() as connection:
            prospect = prospect_from(unbought_prospect_row(connection, prospect_id))
            if inputs.fee_profile_id is not None:
                profile_in(connection, inputs.fee_profile_id)
            connection.execute(
                """INSERT INTO prospect_plans (
                    prospect_internal_id, assumptions_json, fee_profile_internal_id,
                    target_profit_cents, target_roi_bps, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (prospect_internal_id) DO UPDATE SET
                    assumptions_json = excluded.assumptions_json,
                    fee_profile_internal_id = excluded.fee_profile_internal_id,
                    target_profit_cents = excluded.target_profit_cents,
                    target_roi_bps = excluded.target_roi_bps,
                    updated_at = excluded.updated_at""",
                (
                    prospect.internal_id,
                    json.dumps(dict(inputs.assumptions) | {"expected_for": _condition(prospect)}),
                    inputs.fee_profile_id,
                    inputs.target_profit_cents,
                    inputs.target_roi_bps,
                    self._store.now(),
                ),
            )
            return _plan_in(connection, prospect)
