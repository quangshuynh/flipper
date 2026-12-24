"""What to ask for one item: its recorded cost, the owner's assumptions, and what follows from them.

A plan combines three things that must not be confused. The cost is recorded fact. The fees,
shipping, and targets are the owner's assumptions. The results are estimates that are worked out
again on every view and never stored, so they cannot be mistaken for a sale.

The asking price, the lowest offer, the owner's own fees, and the shipping cost live in the listing
draft, where earlier versions of Flipper already kept them. The rest has a table of its own.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from decimal import Decimal
from math import ceil
from typing import TYPE_CHECKING

from inventory.amounts import format_money, format_percent, parse_percent, parse_usd
from inventory.costs import CostBasis
from inventory.errors import InventoryValidationError
from inventory.events import Change, Scalar, changed_fields, record_event
from marketplace.fee_profiles import FeeProfile, describe_fees, profile_in
from sales.bounds import Bound, bound_of_return
from sales.profitability import (
    FeeSchedule,
    PriceTarget,
    SellingAssumptions,
    SellingEstimate,
    break_even_price,
    estimate_sale,
    net_profit_cents,
    price_for_profit,
    price_for_roi,
    return_on_investment,
)

if TYPE_CHECKING:
    from inventory.store import InventoryStore

HIGHEST_TARGET_RETURN = 1000  # percent
EDITABLE_STATUSES = ("acquired", "listed")

_AMOUNTS = {
    "asking_price": ("asking price", "asking_price_cents"),
    "minimum_offer": ("lowest offer", "minimum_offer_cents"),
    "fixed_fee": ("fixed fee", "own_fixed_cents"),
    "buyer_shipping": ("shipping charged to the buyer", "buyer_shipping_cents"),
    "shipping_cost": ("your shipping cost", "seller_shipping_cents"),
    "other_costs": ("other selling costs", "other_costs_cents"),
    "target_profit": ("target profit", "target_profit_cents"),
}
_FACT_LABELS = {
    **{target: label for label, target in _AMOUNTS.values()},
    "fee_profile": "fee profile",
    "own_rate_bps": "fee rate",
    "target_roi_bps": "target return",
}


@dataclass(frozen=True)
class PricingInputs:
    """The owner's assumptions about selling one item. ``None`` is unknown.

    An item nobody has priced yet starts with two zeros: no shipping charged on top of the price,
    and no other selling costs. Forms show them filled in, so they are visible and easy to change.
    """

    asking_price_cents: int | None = None
    minimum_offer_cents: int | None = None
    fee_profile_id: int | None = None
    own_rate_bps: int | None = None  # the owner's own fees count only without a profile
    own_fixed_cents: int | None = None
    buyer_shipping_cents: int | None = 0
    seller_shipping_cents: int | None = None
    other_costs_cents: int | None = 0
    target_profit_cents: int | None = None
    target_roi_bps: int | None = None


@dataclass(frozen=True)
class Outcome:
    """What a sale at one price would leave.

    ``profit_cents`` is ``None`` while the item has no cost or a part of the sale is unknown. The
    return is the profit divided by what the item has cost so far. ``cost_known`` says whether that
    is all of it.
    """

    estimate: SellingEstimate
    profit_cents: int | None
    roi: Decimal | None
    cost_known: bool

    @property
    def bound(self) -> Bound:
        """What is certain about the estimated profit."""
        return Bound.EXACT if self.cost_known else Bound.HIGHEST

    @property
    def roi_bound(self) -> Bound:
        """What is certain about the estimated return."""
        return bound_of_return(self.estimate.net_cents or 0, cost_known=self.cost_known)

    @property
    def price_cents(self) -> int:
        return self.estimate.price_cents


@dataclass(frozen=True)
class PricingPlan:
    """One item's cost and assumptions, with every estimate that follows from them.

    ``cost_cents`` is everything recorded so far. ``unknown_costs`` names parts that are still
    missing. While there are any, the real break-even price is higher and the profit is lower.
    """

    inputs: PricingInputs
    profile: FeeProfile | None
    cost_cents: int | None
    unknown_costs: tuple[str, ...]

    @property
    def schedule(self) -> FeeSchedule | None:
        if self.profile is not None:
            return self.profile.schedule
        if self.inputs.own_rate_bps is None or self.inputs.own_fixed_cents is None:
            return None
        return FeeSchedule(
            percent_bps=self.inputs.own_rate_bps, fixed_cents=self.inputs.own_fixed_cents
        )

    @property
    def fee_summary(self) -> str:
        """What is charged on what, or an empty text while the fees are unknown."""
        if self.profile is not None:
            return self.profile.summary
        return "" if self.schedule is None else describe_fees(self.schedule)

    @property
    def selling(self) -> SellingAssumptions:
        return SellingAssumptions(
            fees=self.schedule,
            buyer_shipping_cents=self.inputs.buyer_shipping_cents,
            seller_shipping_cents=self.inputs.seller_shipping_cents,
            other_costs_cents=self.inputs.other_costs_cents,
            buyer_tax_bps=self.profile.facts.buyer_tax_bps if self.profile is not None else None,
        )

    @property
    def missing(self) -> tuple[str, ...]:
        """Plain names of the assumptions that every estimate still needs."""
        return estimate_sale(0, self.selling).missing

    def at(self, price_cents: int | None) -> Outcome | None:
        """Estimate a sale at one price, or return ``None`` when there is no price."""
        if price_cents is None:
            return None
        estimate = estimate_sale(price_cents, self.selling)
        profit = net_profit_cents(estimate, self.cost_cents)
        roi = return_on_investment(profit, self.cost_cents)
        return Outcome(estimate, profit, roi, cost_known=not self.unknown_costs)

    def fees_on(self, price_cents: int, buyer_shipping_cents: int | None) -> int | None:
        """The fees to expect on a sale with its real price and shipping, to check a payout."""
        selling = replace(self.selling, buyer_shipping_cents=buyer_shipping_cents)
        return estimate_sale(price_cents, selling).total_fees_cents

    def on_marketplace(self, platform: str, profiles: Sequence[FeeProfile]) -> PricingPlan:
        """The same plan with the fees of the marketplace a price was asked or offered on.

        An item is planned for one marketplace, but listings and offers can come from others. Their
        fees come from the owner's profiles. Where there is none for that marketplace the fees are
        unknown, and so is the result. A rate typed for this item alone names no marketplace, so it
        counts everywhere.
        """
        if self.profile is None and self.schedule is not None:
            return self
        if self.profile is not None and _same_place(self.profile, platform):
            return self
        found = [profile for profile in profiles if _same_place(profile, platform)]
        return replace(
            self,
            # With several, the one that most items use is the likeliest.
            profile=max(found, key=lambda one: one.item_count, default=None),
            # A rate that was typed before a profile was chosen no longer counts anywhere.
            inputs=replace(self.inputs, own_rate_bps=None, own_fixed_cents=None),
        )

    @property
    def asking(self) -> Outcome | None:
        return self.at(self.inputs.asking_price_cents)

    @property
    def lowest_offer(self) -> Outcome | None:
        return self.at(self.inputs.minimum_offer_cents)

    @property
    def break_even(self) -> PriceTarget:
        return break_even_price(self.cost_cents, self.selling)

    @property
    def for_target_profit(self) -> PriceTarget | None:
        if self.inputs.target_profit_cents is None:
            return None
        return price_for_profit(self.cost_cents, self.inputs.target_profit_cents, self.selling)

    @property
    def for_target_return(self) -> PriceTarget | None:
        if self.inputs.target_roi_bps is None:
            return None
        return price_for_roi(self.cost_cents, self.inputs.target_roi_bps, self.selling)


def _same_place(profile: FeeProfile, platform: str) -> bool:
    return profile.facts.platform.casefold() == platform.casefold()


def cost_in_cents(basis: CostBasis) -> int | None:
    """Everything recorded about what an item cost, rounded up to a whole cent.

    Mileage can add fractions of a cent. Rounded down, a break-even price could miss them.
    """
    return None if basis.recorded is None else ceil(basis.recorded * 100)


def parse_pricing(fields: Mapping[str, str]) -> PricingInputs:
    """Read a submitted form. A blank is unknown, and a known zero has to be typed."""
    amounts = {
        target: parse_usd(fields.get(field), label) for field, (label, target) in _AMOUNTS.items()
    }
    asking, minimum = amounts["asking_price_cents"], amounts["minimum_offer_cents"]
    if asking is not None and minimum is not None and minimum > asking:
        raise InventoryValidationError("lowest offer cannot be more than the asking price")
    rate = parse_percent(fields.get("fee_rate_percent"), "fee rate")
    chosen = (fields.get("fee_profile") or "").strip()
    if chosen and not (chosen.isascii() and chosen.isdigit() and len(chosen) < 19):
        raise InventoryValidationError("choose a fee profile from the list")
    if not chosen and (rate is None) != (amounts["own_fixed_cents"] is None):
        raise InventoryValidationError(
            "enter both the fee rate and the fixed fee, with 0 where there is none"
        )
    if chosen:
        # The profile replaces a rate that was typed for this item. Kept, that rate would silently
        # count again as soon as the profile is removed.
        rate = amounts["own_fixed_cents"] = None
    return PricingInputs(
        **amounts,
        fee_profile_id=int(chosen) if chosen else None,
        own_rate_bps=rate,
        target_roi_bps=parse_percent(
            fields.get("target_roi"), "target return", highest=HIGHEST_TARGET_RETURN
        ),
    )


def pricing_fields(inputs: PricingInputs) -> dict[str, str]:
    """Prefill a form: the inverse of :func:`parse_pricing`."""

    def percent(value: int | None) -> str:
        return "" if value is None else format_percent(value)

    amounts = {name: getattr(inputs, target) for name, (_, target) in _AMOUNTS.items()}
    return {
        **{
            name: "" if cents is None else f"{Decimal(cents).scaleb(-2):.2f}"
            for name, cents in amounts.items()
        },
        "fee_profile": "" if inputs.fee_profile_id is None else str(inputs.fee_profile_id),
        "fee_rate_percent": percent(inputs.own_rate_bps),
        "target_roi": percent(inputs.target_roi_bps),
    }


def write_pricing(
    connection: sqlite3.Connection, inventory_internal_id: int, inputs: PricingInputs, *, at: str
) -> None:
    """Store an item's assumptions inside the caller's transaction."""
    connection.execute(
        """INSERT INTO listing_drafts (
            inventory_internal_id, asking_price_cents, minimum_offer_cents, fee_rate_bps,
            fixed_fee_cents, shipping_cost_cents, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (inventory_internal_id) DO UPDATE SET
            asking_price_cents = excluded.asking_price_cents,
            minimum_offer_cents = excluded.minimum_offer_cents,
            fee_rate_bps = excluded.fee_rate_bps,
            fixed_fee_cents = excluded.fixed_fee_cents,
            shipping_cost_cents = excluded.shipping_cost_cents,
            updated_at = excluded.updated_at""",
        (
            inventory_internal_id,
            inputs.asking_price_cents,
            inputs.minimum_offer_cents,
            inputs.own_rate_bps,
            inputs.own_fixed_cents,
            inputs.seller_shipping_cents,
            at,
        ),
    )
    connection.execute(
        """INSERT INTO item_pricing (
            inventory_internal_id, fee_profile_internal_id, buyer_shipping_cents,
            other_costs_cents, target_profit_cents, target_roi_bps, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (inventory_internal_id) DO UPDATE SET
            fee_profile_internal_id = excluded.fee_profile_internal_id,
            buyer_shipping_cents = excluded.buyer_shipping_cents,
            other_costs_cents = excluded.other_costs_cents,
            target_profit_cents = excluded.target_profit_cents,
            target_roi_bps = excluded.target_roi_bps,
            updated_at = excluded.updated_at""",
        (
            inventory_internal_id,
            inputs.fee_profile_id,
            inputs.buyer_shipping_cents,
            inputs.other_costs_cents,
            inputs.target_profit_cents,
            inputs.target_roi_bps,
            at,
        ),
    )


def _inputs_in(connection: sqlite3.Connection, inventory_internal_id: int) -> PricingInputs:
    """An item's assumptions, or the ones that an item starts with."""
    draft = connection.execute(
        "SELECT * FROM listing_drafts WHERE inventory_internal_id = ?", (inventory_internal_id,)
    ).fetchone()
    extra = connection.execute(
        "SELECT * FROM item_pricing WHERE inventory_internal_id = ?", (inventory_internal_id,)
    ).fetchone()
    inputs = PricingInputs()
    if draft is not None:
        inputs = replace(
            inputs,
            asking_price_cents=draft["asking_price_cents"],
            minimum_offer_cents=draft["minimum_offer_cents"],
            own_rate_bps=draft["fee_rate_bps"],
            own_fixed_cents=draft["fixed_fee_cents"],
            seller_shipping_cents=draft["shipping_cost_cents"],
        )
    if extra is not None:
        inputs = replace(
            inputs,
            fee_profile_id=extra["fee_profile_internal_id"],
            buyer_shipping_cents=extra["buyer_shipping_cents"],
            other_costs_cents=extra["other_costs_cents"],
            target_profit_cents=extra["target_profit_cents"],
            target_roi_bps=extra["target_roi_bps"],
        )
    return inputs


def _history_facts(connection: sqlite3.Connection, inputs: PricingInputs) -> dict[str, Scalar]:
    """The assumptions as the history keeps them. The fees have their name, which outlives them."""
    facts = {
        "fee_profile" if name == "fee_profile_id" else name: value
        for name, value in asdict(inputs).items()
    }
    if inputs.fee_profile_id is not None:
        facts["fee_profile"] = profile_in(connection, inputs.fee_profile_id).name
    return facts


def _in_words(name: str, change: Change) -> str:
    """One change for the history, such as "asking price USD 95.00 (was USD 110.00)"."""

    def text(value: Scalar) -> str:
        if isinstance(value, int):
            return f"{format_percent(value)}%" if name.endswith("_bps") else format_money(value)
        return str(value)

    before, after = change
    now = "cleared" if after is None else text(after)
    return f"{_FACT_LABELS[name]} {now}{'' if before is None else f' (was {text(before)})'}"


class ItemPricing:
    """Reads and changes the pricing assumptions of items."""

    def __init__(self, store: InventoryStore) -> None:
        self._store = store

    def inputs(self, inventory_id: str) -> PricingInputs:
        return self.plan(inventory_id).inputs

    def plan(self, inventory_id: str) -> PricingPlan:
        """Load one item's plan from a single consistent view of its records."""
        item = self._store.get(inventory_id)
        with self._store.reading() as connection:
            inputs = _inputs_in(connection, item.internal_id)
            profile = (
                None
                if inputs.fee_profile_id is None
                else profile_in(connection, inputs.fee_profile_id)
            )
        return PricingPlan(inputs, profile, cost_in_cents(item.cost_basis), item.cost_basis.missing)

    def save(self, inventory_id: str, inputs: PricingInputs) -> PricingPlan:
        """Replace an item's assumptions. The text of its listing draft is left alone.

        The history says what each of them was before.
        """
        with self._store.transaction() as connection:
            item = self._store.item_row(connection, inventory_id)
            if item["status"] not in EDITABLE_STATUSES:
                raise InventoryValidationError(
                    f"{item['inventory_id']} is {item['status']}, so its prices can no longer be "
                    "planned"
                )
            at = self._store.now()
            changes = changed_fields(
                _history_facts(connection, _inputs_in(connection, item["internal_id"])),
                _history_facts(connection, inputs),
            )
            write_pricing(connection, item["internal_id"], inputs, at=at)
            if changes:
                edited = ", ".join(_in_words(name, change) for name, change in changes.items())
                record_event(
                    connection,
                    item["internal_id"],
                    at=at,
                    kind="pricing_edited",
                    summary=f"Pricing: {edited}",
                    changes=changes,
                )
        return self.plan(inventory_id)
