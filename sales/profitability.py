"""What a sale would leave, and the prices that reach a target, from stated assumptions.

Two questions come up before any money changes hands: what to list an item for, and what to pay for
it. This module answers both from the owner's own assumptions about fees, shipping and tax. Every
result is an estimate. It is neither an observed market price nor a recorded sale (see
``sales/economics.py``), and it must not be stored or labelled as one.

Money is whole US cents and rates are whole basis points (1360 is 13.60 %). Amounts are worked out
with integers and ``Fraction`` only, so they are exact at any size. ``None`` means unknown. It
spreads to every result that depends on it, and ``missing`` names the input in plain words: an
unknown fee that quietly counted as zero would make a bad purchase look like a good one.
"""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from math import ceil, floor

# Rounding moves what an order keeps by less than this many cents: half a cent for each of the
# three percentage fees, and less than one cent for the sales tax.
_ROUNDING_CENTS = Fraction(5, 2)


def _check_cents(name: str, value: object) -> None:
    """Reject floats, text and booleans before they can turn into a wrong amount."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a whole number of cents, 0 or more")


def _check_whole(name: str, value: object) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be a whole number of cents")


def _check_rate(name: str, value: object) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 10_000:
        raise ValueError(f"{name} must be whole basis points from 0 to 10000 (100 %)")


def _check_return(value: object) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < -10_000:
        raise ValueError("target return must be whole basis points, -10000 (a total loss) or more")


@dataclass(frozen=True)
class FeeSchedule:
    """What a marketplace and a payment processor charge on one order."""

    percent_bps: int = 0  # marketplace percentage
    fixed_cents: int = 0  # marketplace fixed fee per order
    minimum_cents: int = 0  # smallest marketplace fee (percentage + fixed)
    promoted_bps: int = 0  # optional advertising rate, same base as the percentage
    payment_percent_bps: int = 0  # separate payment processor percentage, on the full payment
    payment_fixed_cents: int = 0
    on_buyer_shipping: bool = True  # percentage applies to shipping the buyer pays
    on_sales_tax: bool = False  # percentage applies to the buyer's sales tax

    def __post_init__(self) -> None:
        _check_rate("marketplace percentage", self.percent_bps)
        _check_cents("marketplace fixed fee", self.fixed_cents)
        _check_cents("minimum marketplace fee", self.minimum_cents)
        _check_rate("promoted listing rate", self.promoted_bps)
        _check_rate("payment processor percentage", self.payment_percent_bps)
        _check_cents("payment processor fixed fee", self.payment_fixed_cents)

    @property
    def depends_on_sales_tax(self) -> bool:
        """Whether some percentage applies to the buyer's sales tax."""
        marketplace_rate = self.percent_bps or self.promoted_bps
        return bool(self.payment_percent_bps or (self.on_sales_tax and marketplace_rate))


@dataclass(frozen=True)
class SellingAssumptions:
    """The owner's assumptions about one sale. ``None`` is unknown; ``0`` is a known zero."""

    fees: FeeSchedule | None
    buyer_shipping_cents: int | None  # charged to the buyer; 0 = free or local pickup
    seller_shipping_cents: int | None  # label and packing paid by the seller
    other_costs_cents: int | None = 0  # any other selling cost
    buyer_tax_bps: int | None = None  # the buyer's sales tax rate

    def __post_init__(self) -> None:
        for name, value in (
            ("shipping charged to the buyer", self.buyer_shipping_cents),
            ("your shipping cost", self.seller_shipping_cents),
            ("other selling costs", self.other_costs_cents),
        ):
            if value is not None:
                _check_cents(name, value)
        if self.buyer_tax_bps is not None:
            _check_rate("buyer's sales tax rate", self.buyer_tax_bps)


@dataclass(frozen=True)
class SellingEstimate:
    """Estimated fees and proceeds at one price. A ``None`` amount depends on a missing input."""

    price_cents: int
    buyer_shipping_cents: int | None
    marketplace_fee_cents: int | None
    promoted_fee_cents: int | None
    payment_fee_cents: int | None
    seller_shipping_cents: int | None
    other_costs_cents: int | None
    net_cents: int | None  # what the seller keeps before the item's own cost
    missing: tuple[str, ...]  # plain names of unknown inputs, in a stable order

    @property
    def total_fees_cents(self) -> int | None:
        return _total(self.marketplace_fee_cents, self.promoted_fee_cents, self.payment_fee_cents)


def _total(*amounts: int | None) -> int | None:
    """Add amounts. One unknown amount makes the total unknown."""
    return None if None in amounts else sum(amounts)


def _percentage(amount: int | None, rate_bps: int | None) -> int | None:
    """A rate of an amount, half up to the cent. A zero rate is zero even on an unknown amount."""
    if rate_bps == 0:
        return 0
    if amount is None or rate_bps is None:
        return None
    return (amount * rate_bps + 5_000) // 10_000


def _missing_inputs(assumptions: SellingAssumptions) -> tuple[str, ...]:
    """Name each unknown input that the net depends on."""
    fees = assumptions.fees
    needs_tax_rate = fees is not None and fees.depends_on_sales_tax
    unknown = (
        ("selling fees", fees is None),
        ("shipping charged to the buyer", assumptions.buyer_shipping_cents is None),
        ("buyer's sales tax rate", needs_tax_rate and assumptions.buyer_tax_bps is None),
        ("your shipping cost", assumptions.seller_shipping_cents is None),
        ("other selling costs", assumptions.other_costs_cents is None),
    )
    return tuple(name for name, is_unknown in unknown if is_unknown)


def estimate_sale(price_cents: int, assumptions: SellingAssumptions) -> SellingEstimate:
    """Estimate the fees and what the seller keeps if the item sells at this price.

    The marketplace collects the buyer's sales tax and pays it on, so it is never income. It only
    enlarges the amount that some fees are a percentage of.
    """
    _check_cents("price", price_cents)
    fees = assumptions.fees
    shipping = assumptions.buyer_shipping_cents
    order = _total(price_cents, shipping)
    tax = _percentage(order, assumptions.buyer_tax_bps)

    marketplace = promoted = payment = None
    if fees is not None:
        base = _total(
            price_cents,
            shipping if fees.on_buyer_shipping else 0,
            tax if fees.on_sales_tax else 0,
        )
        marketplace = _total(_percentage(base, fees.percent_bps), fees.fixed_cents)
        if marketplace is not None:
            marketplace = max(marketplace, fees.minimum_cents)
        promoted = _percentage(base, fees.promoted_bps)
        payment = _total(
            _percentage(_total(order, tax), fees.payment_percent_bps), fees.payment_fixed_cents
        )

    costs = _total(
        marketplace,
        promoted,
        payment,
        assumptions.seller_shipping_cents,
        assumptions.other_costs_cents,
    )
    return SellingEstimate(
        price_cents=price_cents,
        buyer_shipping_cents=shipping,
        marketplace_fee_cents=marketplace,
        promoted_fee_cents=promoted,
        payment_fee_cents=payment,
        seller_shipping_cents=assumptions.seller_shipping_cents,
        other_costs_cents=assumptions.other_costs_cents,
        net_cents=None if order is None or costs is None else order - costs,
        missing=_missing_inputs(assumptions),
    )


def net_profit_cents(estimate: SellingEstimate, cost_basis_cents: int | None) -> int | None:
    """Estimated profit once the item's own cost is taken off. Negative is a loss.

    The cost itself is negative when rebates and refunds came to more than was paid.
    """
    if cost_basis_cents is not None:
        _check_whole("item cost", cost_basis_cents)
    if estimate.net_cents is None or cost_basis_cents is None:
        return None
    return estimate.net_cents - cost_basis_cents


def return_on_investment(profit_cents: int | None, cost_basis_cents: int | None) -> Decimal | None:
    """Profit as a ratio of the item's cost, so 0.25 is 25 %.

    None when an input is unknown, and for an item that cost nothing or less: any return on zero is
    undefined, not infinite.
    """
    if profit_cents is not None:
        _check_whole("profit", profit_cents)
    if cost_basis_cents is not None:
        _check_whole("item cost", cost_basis_cents)
    if profit_cents is None or cost_basis_cents is None or cost_basis_cents <= 0:
        return None
    return Decimal(profit_cents) / Decimal(cost_basis_cents)


@dataclass(frozen=True)
class PriceTarget:
    """The price that meets a target, or why there is none."""

    price_cents: int | None
    missing: tuple[str, ...] = ()
    impossible: str = ""


def _last_short_order(
    percent_bps: int, needed_cents: int, assumptions: SellingAssumptions
) -> int | None:
    """The highest order total (price plus buyer shipping) that keeps less than is needed.

    Only percentage fees are taken off here. The result is negative when no order falls short, and
    None when there is always a higher one that does.
    """
    fees = assumptions.fees
    tax_bps = assumptions.buyer_tax_bps or 0  # unknown here only when no fee depends on it
    excluded = 0 if fees.on_buyer_shipping else assumptions.buyer_shipping_cents

    # The search runs over `amount`: the order total, plus sales tax when the marketplace charges
    # its percentages on tax too.
    def order_for(amount: int) -> int:
        """The smallest order that reaches an amount.

        Rounded tax skips some amounts, so no order adds up to exactly those. A skipped amount only
        falls short if the next one up does: the order is the same and the fees are no lower. The
        highest short amount therefore always belongs to a real order.
        """
        if not fees.on_sales_tax:
            return amount
        return -((5_000 - 10_000 * amount) // (10_000 + tax_bps))

    def falls_short(amount: int) -> bool:
        base = amount - excluded
        paid = amount if fees.on_sales_tax else amount + _percentage(amount, tax_bps)
        kept = (
            order_for(amount)
            - _percentage(base, percent_bps)
            - _percentage(base, fees.promoted_bps)
            - _percentage(paid, fees.payment_percent_bps)
        )
        return kept < needed_cents

    # Without rounding, what is kept is a straight line: kept_share * amount + spared.
    base_rate = Fraction(percent_bps + fees.promoted_bps, 10_000)
    payment_rate = Fraction(fees.payment_percent_bps, 10_000)
    with_tax = 1 + Fraction(tax_bps, 10_000)
    if fees.on_sales_tax:
        kept_share = 1 / with_tax - base_rate - payment_rate
    else:
        kept_share = 1 - base_rate - payment_rate * with_tax
    spared = base_rate * excluded  # the percentages do not apply to excluded shipping

    if kept_share < 0:
        return None

    # Rounding makes neighbouring amounts rise and dip, but amounts exactly $100.00 apart, a ladder,
    # never dip. Rates are whole basis points, so a $100.00 step adds whole cents to a percentage
    # fee and leaves its rounding as it was. At most one rounding still changes along a ladder: the
    # tax inside the amount, or the payment fee on the tax added to it. A straight line that rises
    # or stays level still does so after a single rounding.
    if kept_share == 0:
        # Every ladder is level, so one step of each of the 10,000 shows all there is.
        return None if any(map(falls_short, range(10_000))) else -1

    # The search window: rounding moves the line by less than _ROUNDING_CENTS. An amount that is
    # further below the need than that is surely short, and one that is further above it is surely
    # enough. Between them lie 2 * _ROUNDING_CENTS / kept_share amounts: six or so at ordinary fees,
    # but millions when fees take nearly everything. Bisecting each ladder in the window finds its
    # last short step, and the highest of those is the answer. An ordinary window is one step deep,
    # so there this simply walks down to the first short amount.
    last_short = floor((needed_cents - spared - _ROUNDING_CENTS) / kept_share)
    enough = ceil((needed_cents - spared + _ROUNDING_CENTS) / kept_share)
    for top in range(enough - 1, enough - 10_001, -1):
        ladder = range(top, last_short, -10_000)
        if not ladder:
            break
        if falls_short(ladder[-1]):
            last_short = ladder[bisect_left(ladder, True, key=falls_short)]
    return order_for(last_short)


def price_for_net(target_net_cents: int, assumptions: SellingAssumptions) -> PriceTarget:
    """The lowest price that keeps at least the target, both there and at every higher price.

    Each fee is rounded on its own, so a slightly higher price can keep a few cents less. A price
    that reaches the target is therefore not an answer while a higher one still misses it. The
    target may be negative: how low a price can go for a limited loss is a fair question.
    """
    _check_whole("target net", target_net_cents)
    missing = _missing_inputs(assumptions)
    if missing:
        return PriceTarget(None, missing)

    fees = assumptions.fees
    needed = (
        target_net_cents
        + fees.payment_fixed_cents
        + assumptions.seller_shipping_cents
        + assumptions.other_costs_cents
    )
    # The marketplace takes its minimum, or its percentage plus fixed fee if that is more. So the
    # seller keeps the lower of two results, and an order falls short when either of them does. Each
    # is solved on its own, and the higher of the two last short orders decides.
    last_short = (
        _last_short_order(0, needed + fees.minimum_cents, assumptions),
        _last_short_order(fees.percent_bps, needed + fees.fixed_cents, assumptions),
    )
    if None in last_short:
        return PriceTarget(
            None, impossible="Fees take the whole price, so no price reaches this target."
        )
    return PriceTarget(max(0, max(last_short) + 1 - assumptions.buyer_shipping_cents))


def break_even_price(cost_basis_cents: int | None, assumptions: SellingAssumptions) -> PriceTarget:
    """The lowest price that recovers the item's cost and every selling cost."""
    return price_for_profit(cost_basis_cents, 0, assumptions)


def price_for_profit(
    cost_basis_cents: int | None, profit_cents: int, assumptions: SellingAssumptions
) -> PriceTarget:
    """The lowest price that leaves at least this profit. A negative profit limits a loss."""
    _check_whole("target profit", profit_cents)
    if cost_basis_cents is None:
        return PriceTarget(None, ("item cost", *_missing_inputs(assumptions)))
    _check_whole("item cost", cost_basis_cents)
    return price_for_net(cost_basis_cents + profit_cents, assumptions)


def price_for_roi(
    cost_basis_cents: int | None, roi_bps: int, assumptions: SellingAssumptions
) -> PriceTarget:
    """The lowest price that returns at least this share of the item's cost as profit."""
    _check_return(roi_bps)
    if cost_basis_cents is None:
        return price_for_profit(None, 0, assumptions)
    _check_whole("item cost", cost_basis_cents)
    if cost_basis_cents <= 0:
        return PriceTarget(
            None,
            impossible=(
                "This item cost nothing, so a return on its cost has no meaning. "
                "Use a profit target instead."
            ),
        )
    # Round the profit up: a fraction of a cent less would miss the return that was asked for.
    profit = ceil(Fraction(cost_basis_cents * roi_bps, 10_000))
    return price_for_profit(cost_basis_cents, profit, assumptions)


@dataclass(frozen=True)
class PurchaseLimit:
    """The most to pay for an item to meet a target, or why there is no such price."""

    price_cents: int | None
    missing: tuple[str, ...] = ()
    impossible: str = ""


def purchase_tax_cents(price_cents: int, purchase_tax_bps: int | Fraction) -> int:
    """Sales tax that the owner pays on a purchase, half up to the cent.

    The rate is a ``Fraction`` when it was worked out from an amount of tax on another price.
    """
    _check_cents("purchase price", price_cents)
    if not isinstance(purchase_tax_bps, Fraction) or purchase_tax_bps < 0:
        _check_rate("sales tax rate on the purchase", purchase_tax_bps)
    return _percentage(price_cents, purchase_tax_bps)


def highest_purchase_price(
    expected_price_cents: int | None,
    assumptions: SellingAssumptions,
    *,
    purchase_tax_bps: int | Fraction | None = 0,
    other_acquisition_cents: int | None = 0,
    target_profit_cents: int = 0,
    target_roi_bps: int | None = None,
) -> PurchaseLimit:
    """The most to pay for an item so that a sale at the expected price still meets every target.

    The item's cost is the purchase price, sales tax on it, and other costs of buying it such as
    travel or planned repairs. With both a profit and a return target, both must be met.
    """
    if expected_price_cents is not None:
        _check_cents("expected selling price", expected_price_cents)
    if purchase_tax_bps is not None:
        purchase_tax_cents(0, purchase_tax_bps)  # refuses what is no rate
    if other_acquisition_cents is not None:
        _check_cents("other buying costs", other_acquisition_cents)
    _check_whole("target profit", target_profit_cents)
    if target_roi_bps is not None:
        _check_return(target_roi_bps)

    missing = (
        *(("expected selling price",) if expected_price_cents is None else ()),
        *_missing_inputs(assumptions),
        *(("sales tax rate on the purchase",) if purchase_tax_bps is None else ()),
        *(("other buying costs",) if other_acquisition_cents is None else ()),
    )
    if missing:
        return PurchaseLimit(None, missing)

    net = estimate_sale(expected_price_cents, assumptions).net_cents

    def meets_targets(purchase_price: int) -> bool:
        tax = purchase_tax_cents(purchase_price, purchase_tax_bps)
        cost = purchase_price + tax + other_acquisition_cents
        profit = net - cost
        return profit >= target_profit_cents and (
            target_roi_bps is None or profit * 10_000 >= cost * target_roi_bps
        )

    if not meets_targets(0):
        return PurchaseLimit(
            None, impossible="Even a free item would miss this target at the expected price."
        )
    # A higher purchase price only raises the cost and lowers the profit, so once a target is missed
    # it stays missed. `too_high` starts one cent beyond what the profit target alone allows.
    highest, too_high = 0, net - target_profit_cents - other_acquisition_cents + 1
    while too_high - highest > 1:
        middle = (highest + too_high) // 2
        if meets_targets(middle):
            highest = middle
        else:
            too_high = middle
    return PurchaseLimit(highest)
