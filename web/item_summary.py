"""The figures at the top of an item: what it cost, what it is worth, the price, and the result.

They answer the owner's questions in the order they come up. A figure that depends on something
unknown says so instead of showing a number, and an estimate is never worded like a result.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from inventory.amounts import format_money
from inventory.archive import WRITE_OFF_REASONS, archive_reason_label
from inventory.costs import CostBasis
from inventory.store import InventoryRecord
from marketplace.fee_profiles import FeeProfile
from marketplace.listings import ListingRecord
from marketplace.price_ladder import plan_there
from marketplace.pricing import PricingPlan
from reports.item_sales import Result, is_written_off, over_all, write_off
from reports.portfolio import is_stale
from reports.service import SaleReportRow
from research.values import ValueRecord
from sales.bounds import Bound
from utils.wording import listed
from web.context import limited_amount, money


@dataclass(frozen=True)
class Figure:
    """One question with its answer. Without an amount, ``missing`` stands in its place."""

    question: str
    amount: str
    note: str
    path: str
    missing: str = ""
    tone: str = ""


def item_figures(
    record: InventoryRecord,
    *,
    plan: PricingPlan,
    value: ValueRecord | None,
    listings: Sequence[ListingRecord],
    sale: SaleReportRow | None,
    today: date,
    returned: Sequence[SaleReportRow] = (),
    profiles: Sequence[FeeProfile] = (),
    why_no_value: str = "",
) -> tuple[Figure, ...]:
    """Choose the figures that matter for where the item stands.

    ``returned`` are earlier sales whose item came back. ``profiles`` are the owner's fees, for an
    item that is listed on another marketplace than the one it was planned for. ``why_no_value``
    says why there is no value although somebody looked.
    """
    page = f"/inventory/{record.inventory_id}"
    paid = _paid(record, sale, page)
    earlier = (_with_returned(record, sale, returned, f"{page}/selling"),) if returned else ()
    if record.status == "sold":
        return (paid, *(() if sale is None else _sold(sale)), *earlier)
    if record.status == "archived":
        return (paid, *_archived(record, page), *earlier)
    active = [listing for listing in listings if listing.active]
    price = plan.inputs.asking_price_cents
    listing = active[0] if active else None
    if listing is not None:
        price = listing.asking_price_cents
        plan = plan_there(plan, listing.platform, listing, profiles)
    return (
        paid,
        _worth(value, why_no_value, page, today),
        _asking(active, price, page),
        _would_earn(plan, price, page, listing),
        *earlier,
    )


def _paid(record: InventoryRecord, sale: SaleReportRow | None, page: str) -> Figure:
    basis = record.cost_basis
    path = f"{page}/costs"
    if basis.recorded is None:
        note = "Add the price to see any profit"
        if basis.price_given_up:
            note = "You will never know the price"
        elif sale is not None and sale.sale.currency != "USD":
            # A price in US dollars gives this sale no profit either.
            note = f"Still unknown: {', '.join(basis.missing)}"
        return Figure("You paid", "", note, path, "Unknown")
    paid = basis.recorded
    before_refunds = paid + basis.refunds
    if paid < 0:
        paid, note = before_refunds, "More than that came back"
    elif basis.refunds:
        note = f"{money(before_refunds)} less what you got back"
    elif paid > basis.purchase_price:
        note = f"{money(basis.purchase_price)} plus what was added to it"
    else:
        note = "Everything recorded so far"
    if basis.missing:
        note = f"Still unknown: {', '.join(basis.missing)}"
    return Figure("You paid", money(paid), note, path)


def _worth(value: ValueRecord | None, why_none: str, page: str, today: date) -> Figure:
    path = f"{page}/research"
    if value is None:
        if why_none:
            return Figure("It is worth", "", why_none, path, "Not known yet")
        return Figure("It is worth", "", "Compare it with sold ones", path, "Not researched")
    parts = []
    if value.range_low_cents is not None and value.range_high_cents is not None:
        low, high = format_money(value.range_low_cents), format_money(value.range_high_cents)
        parts.append(f"Between {low} and {high}")
    parts.append(f"{value.label}, {value.valued_on}")
    if is_stale(value, today):
        parts.append(f"{(today - value.valued_on).days} days old, so check it again")
    return Figure("It is worth about", format_money(value.value_cents), ". ".join(parts), path)


def _asking(active: Sequence[ListingRecord], price: int | None, page: str) -> Figure:
    if active:
        others = [
            f"{format_money(listing.asking_price_cents)} on {listing.label}"
            for listing in active[1:]
        ]
        note = f"On {active[0].label}{f', and {listed(others)}' if others else ''}"
        return Figure(
            "You ask", format_money(active[0].asking_price_cents), note, f"{page}/selling"
        )
    if price is None:
        return Figure("You ask", "", "Work out a price", f"{page}/pricing", "No price yet")
    return Figure("You plan to ask", format_money(price), "Not listed yet", f"{page}/pricing")


def _would_earn(
    plan: PricingPlan, price: int | None, page: str, listing: ListingRecord | None
) -> Figure:
    path = f"{page}/pricing"
    outcome = plan.at(price)
    if outcome is None:
        return Figure("You would earn", "", "Needs an asking price", path, "Not known yet")
    if outcome.profit_cents is None:
        needs = plan.missing or ("what you paid",)
        if listing is not None and listing.buyer_shipping_cents is None and len(needs) == 1:
            path = f"{page}/listings/{listing.listing_id}"
        return Figure("You would earn", "", f"Needs {listed(needs)}", path, "Not known yet")
    loses = outcome.profit_cents < 0
    note = "Estimated, after fees and shipping"
    if plan.unknown_costs:
        limit = "At least" if loses else "At most"
        note = f"{limit}. Still unknown: {', '.join(plan.unknown_costs)}"
    if loses:
        return Figure(
            "You would lose", format_money(-outcome.profit_cents), note, path, tone="loss"
        )
    return Figure("You would earn", format_money(outcome.profit_cents), note, path)


def _sold(row: SaleReportRow) -> tuple[Figure, ...]:
    sale = row.sale
    path = f"/sales/{sale.sale_id}"
    sold = Figure(
        "It sold for",
        money(sale.gross_amount, sale.currency),
        f"On {sale.marketplace}, {sale.sold_on}",
        path,
    )
    cost = _selling_cost(row, path)
    if row.economics is None:
        missing, why = _without_the_price(row.cost_basis)
        if sale.currency != "USD":
            missing, why = "No result", f"Flipper does not convert {sale.currency}"
        return sold, cost, Figure("You earned", "", why, path, missing)
    result = Result(row.economics.recorded_profit, row.bound)
    limit = _limit(result)
    note = f"{limit}. Some costs are unknown" if limit else "Final, every cost is confirmed"
    earned = Figure(
        f"You {_verb(result)}", money(abs(result.profit)), note, path, tone=_tone(result)
    )
    return sold, cost, earned


def _without_the_price(basis: CostBasis) -> tuple[str, str]:
    """What stands in the place of a result that needs the purchase price, and why."""
    if basis.price_given_up:
        return "No result", "You will never know what you paid"
    return "Not known yet", "Needs what you paid"


def _verb(result: Result) -> str:
    return "lost" if result.profit < 0 else "earned"


def _tone(result: Result) -> str:
    if result.bound is not Bound.EXACT:
        return "provisional"
    return "loss" if result.profit < 0 else "profit" if result.profit else ""


def _limit(result: Result) -> str:
    """What is certain about a result that is not final yet, or nothing for a final one."""
    match result.bound:
        case Bound.HIGHEST:
            return f"Provisional, at {'least' if result.profit < 0 else 'most'}"
        case Bound.OPEN:
            return "Provisional, so far"
    return ""


def earned_in_words(result: Result) -> str:
    """What was earned, as the end of a sentence, such as "lost at least USD 5.00"."""
    return f"{_verb(result)} {limited_amount(result.profit, result.bound)}"


def cost_you_in_words(result: Result) -> str:
    """The same about a sale that came back, such as "lost you USD 5.00"."""
    return f"{_verb(result)} you {limited_amount(result.profit, result.bound)}"


def result_in_words(row: SaleReportRow) -> str:
    """What one sale earned, as a sentence of its own."""
    result = Result.of(row)
    if result is not None:
        return f"You {earned_in_words(result)}."
    if row.awaits_refund:
        return "No result until you enter the refund."
    if row.sale.currency != "USD":
        return f"No result, because Flipper does not convert {row.sale.currency}."
    if row.cost_basis.price_given_up:
        return "No result, because you will never know what you paid for the item."
    return "No result until you enter what you paid for the item."


def _with_returned(
    record: InventoryRecord,
    sale: SaleReportRow | None,
    returned: Sequence[SaleReportRow],
    path: str,
) -> Figure:
    """What sales that came back have cost, together with what became of the item afterwards."""
    names = listed([row.sale.sale_id for row in returned])
    plural = "s" if len(returned) > 1 else ""
    whole = back = Result.total(Result.of(row) for row in returned)
    if sale is not None:
        what = over_all(len(returned) + 1)
        whole = Result.total([back, Result.of(sale)])
    elif is_written_off(record):
        what = f"With its returned sale{plural}"
        whole = Result.total([back, write_off(record)])
    else:
        what = f"The returned sale{plural}"
    if back is None or whole is None:
        if without := [row for row in (*returned, sale) if row and row.economics is None]:
            return _without_result(what, without, path)
        # Every sale has its result. It is the loss of the item itself that is unknown.
        missing, why = _without_the_price(record.cost_basis)
        return Figure(what, "", why, f"/inventory/{record.inventory_id}/costs", missing)
    if whole is back:
        question = f"{what} {_verb(back)} you"
        note = f"{names}. The other figures leave {'them' if plural else 'it'} out"
    else:
        question = f"{what} you {_verb(whole)}"
        note = f"{names} came back and {cost_you_in_words(back)}"
    limit = _limit(whole)
    return Figure(
        question,
        money(abs(whole.profit)),
        f"{limit}. {note}" if limit else note,
        path,
        tone=_tone(whole),
    )


def _without_result(what: str, without: Sequence[SaleReportRow], path: str) -> Figure:
    """Name the sales that keep a sum from being known, and say whether that can still change."""
    never = any(row.sale.currency != "USD" or row.cost_basis.price_given_up for row in without)
    names = listed([row.sale.sale_id for row in without])
    note = f"{names} {'have' if len(without) > 1 else 'has'} no result{'' if never else ' yet'}"
    return Figure(what, "", note, path, "No result" if never else "Not known yet")


def _selling_cost(row: SaleReportRow, path: str) -> Figure:
    question = "Selling it cost you"
    selling = row.reducing_costs - row.increasing_credits
    unknown = [name for name in row.unknown_costs if name not in row.cost_basis.missing]
    if unknown and not selling:
        # Nothing was recorded, which is not the same as a sale without costs.
        return Figure(question, "", f"Still unknown: {', '.join(unknown)}", path, "Unknown")
    note = "Fees, shipping, and refunds"
    if selling < 0:
        question, note = "Selling it brought you", "You were credited more than it cost"
    if unknown:
        note = f"Without {listed(unknown)}, still unknown"
    return Figure(question, money(abs(selling), row.sale.currency), note, path)


_NO_LOSS_BECAUSE = {
    "kept": "You kept it, so its cost is in no result",
    "split": "Its cost belongs to its parts now",
    "other": "Its cost is in no result",
    None: "No reason is recorded, so its cost is in no result",
}


def _archived(record: InventoryRecord, page: str) -> tuple[Figure, ...]:
    reason = record.archive_reason
    left = Figure(
        "It left your stock",
        record.left_on or "",
        archive_reason_label(reason),
        f"{page}/history",
        "Date not recorded",
    )
    path = f"{page}/costs"
    if reason in WRITE_OFF_REASONS:
        note = "What was not refunded" if reason == "sent_back" else "What it had cost"
        return left, _written_off(record.cost_basis, note, path)
    if reason in _NO_LOSS_BECAUSE:
        return left, Figure("Counted as a loss", "No", _NO_LOSS_BECAUSE[reason], path)
    return (left,)


def _written_off(basis: CostBasis, note: str, path: str) -> Figure:
    if basis.recorded is None:
        return Figure("You lost", "", _without_the_price(basis)[1], path, "Unknown")
    unknown = f" Still unknown: {', '.join(basis.missing)}" if basis.missing else ""
    if basis.recorded < 0:
        note = f"At most.{unknown}" if unknown else "More came back than it had cost"
        return Figure("You gained", money(-basis.recorded), note, path, tone="profit")
    note = f"At least.{unknown}" if unknown else note
    tone = "loss" if basis.recorded else ""
    return Figure("You lost", money(basis.recorded), note, path, tone=tone)


def cost_in_words(basis: CostBasis) -> str:
    """The cost of an item inside a sentence, or nothing where there is no cost to name."""
    if basis.recorded is None or basis.recorded <= 0:
        return ""
    return f"{'' if basis.complete else 'at least '}{money(basis.recorded)}"


def cost_when_it_left(record: InventoryRecord) -> str:
    """Say what becomes of the cost of an item that has just left the stock without a sale."""
    reason, basis = record.archive_reason, record.cost_basis
    if reason == "entered_in_error":
        return ""
    cost = cost_in_words(basis)
    if reason not in WRITE_OFF_REASONS:
        if basis.recorded is None:
            return "What it cost you was never recorded."
        parts = " Give its parts that cost when you add them." if reason == "split" else ""
        return f"What it cost you, {cost}, no longer counts in any total.{parts}" if cost else ""
    if basis.price_given_up:
        return "How much you lost stays unknown, because you will never know what you paid."
    if basis.recorded is None:
        return "How much you lost is unknown until you enter what you paid."
    if basis.recorded == 0 and basis.missing:
        return f"You lost the {listed(basis.missing)}."
    if basis.recorded < 0:
        return f"You gained {'' if basis.complete else 'at most '}{money(-basis.recorded)}."
    return f"You lost {cost or 'nothing'}."
