"""One sentence about where an item stands, and the action that usually comes next.

Reselling has a natural order: describe the item, find out what it is worth, set a price, write the
listing, answer offers, and record the sale. This picks the first step that is still open. It only
points somewhere. Every other tab stays available, because real items skip steps.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from inventory.amounts import format_money
from inventory.details import ItemDetails
from inventory.store import InventoryRecord
from marketplace.listings import PRICE_REVIEW_DAYS, ListingRecord
from marketplace.offers import OfferRecord
from marketplace.pricing import PricingPlan
from reports.service import ProfitState, SaleReportRow
from research.prospects import ProspectRecord
from research.values import ValueRecord
from web.buying_advice import listed


@dataclass(frozen=True)
class NextStep:
    """What to read and what to do. Each action is a button text and an address."""

    text: str
    actions: tuple[tuple[str, str], ...] = ()


def prices_of(accepted: Sequence[OfferRecord]) -> str:
    """The agreed prices with their marketplaces, as part of a sentence."""
    return listed([f"{format_money(one.agreed_cents)} on {one.label}" for one in accepted])


def next_step(
    record: InventoryRecord,
    *,
    details: ItemDetails | None,
    plan: PricingPlan,
    value: ValueRecord | None,
    listings: Sequence[ListingRecord],
    offers: Sequence[OfferRecord],
    has_listing_text: bool,
    sale: SaleReportRow | None,
    today: date,
    open_sales: Sequence[str] = (),
    why_no_value: str = "",
    came_from: ProspectRecord | None = None,
) -> NextStep:
    """Work out the next step from what is recorded, without guessing at anything else.

    ``open_sales`` are the S-numbers of the sales of this item that count. ``why_no_value`` says why
    there is no value although somebody looked. ``came_from`` is the possible purchase it was.
    """
    page = f"/inventory/{record.inventory_id}"
    active = [listing for listing in listings if listing.active]
    if active and record.status in ("sold", "archived"):
        places = " and ".join(listing.label for listing in active)
        return NextStep(
            f"This item is {record.status}, but still listed on {places}. End what is online "
            "there, before somebody buys it.",
            (("End the listing" if len(active) == 1 else "End the listings", f"{page}/selling"),),
        )
    if len(open_sales) > 1 or (open_sales and record.status != "sold"):
        return _contradicting_sales(record, open_sales)
    if record.status == "sold":
        return _after_sale(record, sale)
    if record.status == "archived":
        if came_from is not None and came_from.bought_by_mistake:
            found = came_from.prospect_id
            return NextStep(
                "Out of stock, because it was entered by mistake. If you still want to buy it, "
                f"watch {found} again.",
                ((f"Open {found}", f"/deals/opportunities/{found}"),),
            )
        return NextStep("Out of stock. Its costs and history are kept.")

    waiting = [offer for offer in offers if offer.needs_answer]
    countered = [offer for offer in offers if offer.undecided and not offer.needs_answer]
    accepted = [offer for offer in offers if offer.awaits_sale]
    record_sale = ("Record the sale", f"{page}/selling#record-sale")
    if len(accepted) > 1:
        return NextStep(
            f"You agreed on {prices_of(accepted)}. Only one of these buyers can get it, so reopen "
            f"the other {'offer' if len(accepted) == 2 else 'offers'}.",
            (("Open the offers", f"{page}/selling#offers"),),
        )
    if accepted:
        return NextStep(
            f"You agreed on {prices_of(accepted)}. Record the sale once you have been paid.",
            (record_sale,),
        )
    if waiting:
        best = max(waiting, key=lambda offer: offer.amount_cents)
        highest = f"{format_money(best.amount_cents)} on {best.label}"
        return NextStep(
            f"An offer of {highest} is waiting for an answer."
            if len(waiting) == 1
            else f"{len(waiting)} offers are waiting for an answer. The highest is {highest}.",
            (("Answer the offer", f"{page}/selling#offers"), record_sale),
        )
    if countered:
        return _waiting_for_buyers(page, countered, record_sale)
    if active:
        more = (record_sale, ("Add an offer", f"{page}/selling#offers"))
        if old := [listing for listing in active if listing.price_is_old(today)]:
            return _old_prices(page, active, old, today, more)
        return NextStep(f"{_where_listed(active, today)} No offer is waiting.", more)
    if record.status == "listed":
        return NextStep(
            "This item is marked as listed, but it is not recorded where.",
            (("Add the listing", f"{page}/selling#listings"), record_sale),
        )
    return _before_listing(
        page,
        details=details,
        plan=plan,
        value=value,
        why_no_value=why_no_value,
        has_listing_text=has_listing_text,
    )


def _waiting_for_buyers(
    page: str, countered: Sequence[OfferRecord], record_sale: tuple[str, str]
) -> NextStep:
    if len(countered) > 1:
        return NextStep(
            f"You made {len(countered)} counter-offers, and no buyer has answered yet.",
            (("Open the offers", f"{page}/selling#offers"), record_sale),
        )
    (offer,) = countered
    return NextStep(
        f"You asked for {format_money(offer.counter_cents)} instead of the "
        f"{format_money(offer.amount_cents)} offered on {offer.label}. "
        "The buyer has not answered yet.",
        (("Open the offer", f"{page}/offers/{offer.offer_id}"), record_sale),
    )


def _before_listing(
    page: str,
    *,
    details: ItemDetails | None,
    plan: PricingPlan,
    value: ValueRecord | None,
    why_no_value: str,
    has_listing_text: bool,
) -> NextStep:
    prepare = ("Prepare listing", f"{page}/listing")
    already = ("It is listed already", f"{page}/selling#listings")
    if details is None or details.condition is None:
        return NextStep(
            "Say what it is and what condition it is in. Research, the listing text, and the "
            "photo checklist all build on that.",
            (("Describe the item", f"{page}/details"), prepare),
        )
    if plan.inputs.asking_price_cents is None and value is None:
        if why_no_value:
            return NextStep(
                f"{why_no_value}. Decide what it is worth before you set a price.",
                (("Find its value", f"{page}/research"), prepare),
            )
        return NextStep(
            "Find out what others were sold for before you set a price.",
            (("Research the price", f"{page}/research"), prepare),
        )
    if plan.inputs.asking_price_cents is None:
        return NextStep(
            f"Worth about {format_money(value.value_cents)} with shipping. "
            "Decide what to ask for it.",
            (("Set a price", f"{page}/pricing"), prepare),
        )
    if not has_listing_text:
        return NextStep(
            f"Your asking price is {format_money(plan.inputs.asking_price_cents)}. "
            "Next comes the text for the listing.",
            (prepare, already),
        )
    return NextStep(
        "Ready to sell. Copy the text to a marketplace, then note where it is listed.",
        (prepare, already),
    )


def _where_listed(active: Sequence[ListingRecord], today: date) -> str:
    places = [
        f"on {listing.label} for {format_money(listing.asking_price_cents)}" for listing in active
    ]
    days = max(listing.days_listed(today) for listing in active)
    since = "since today" if days == 0 else f"for {days} {'day' if days == 1 else 'days'}"
    return f"Listed {' and '.join(places)}, {since}."


def _old_prices(
    page: str,
    active: Sequence[ListingRecord],
    old: Sequence[ListingRecord],
    today: date,
    more: tuple[tuple[str, str], ...],
) -> NextStep:
    where = f" on {listed([listing.label for listing in old])}" if len(active) > 1 else ""
    if len(old) == 1:
        price = f"the price{where} has been the same for {old[0].days_at_price(today)} days"
        look = ("Look at the price", f"{page}/listings/{old[0].listing_id}#price")
    else:
        price = f"the prices{where} have been the same for more than {PRICE_REVIEW_DAYS} days"
        look = ("Look at the prices", f"{page}/selling#listings")
    return NextStep(
        f"{_where_listed(active, today)} No offer is waiting, and {price}.", (look, *more)
    )


def _contradicting_sales(record: InventoryRecord, open_sales: Sequence[str]) -> NextStep:
    """Versions before returns let a sold item go back on sale while its sale stayed attached."""
    actions = tuple((f"Open {sale_id}", f"/sales/{sale_id}") for sale_id in open_sales)
    if len(open_sales) > 1:
        return NextStep(
            f"This item has {len(open_sales)} sales that count, {listed(open_sales)}, but it can "
            "only be sold once at a time. Record a return for the earlier one if the item came "
            "back, or void the one that never happened.",
            actions,
        )
    return NextStep(
        f"This item is {record.status}, but sale {open_sales[0]} still counts. Record a return "
        "if the item came back, or void the sale if it never happened.",
        actions,
    )


def _after_sale(record: InventoryRecord, sale: SaleReportRow | None) -> NextStep:
    if sale is None:
        return NextStep(
            "Marked as sold, but no sale is recorded, so the profit is unknown.",
            (("Record the sale", f"/inventory/{record.inventory_id}/selling#record-sale"),),
        )
    address = f"/sales/{sale.sale.sale_id}"
    if sale.profit_state is ProfitState.REALIZED:
        return NextStep("Sold, and every cost is confirmed.", (("Open the sale", address),))
    currency = sale.sale.currency
    result = "Sold, but the result is not final."
    if currency != "USD":
        result = f"Sold in {currency}. Flipper converts nothing, so this sale has no result."
    if sale.to_enter:
        of_item = len(sale.to_enter) == len(sale.cost_basis.to_enter)
        return NextStep(
            f"{result} Still unknown: {', '.join(sale.to_enter)}.",
            (
                (
                    "Complete the costs",
                    f"/inventory/{record.inventory_id}/costs"
                    if of_item
                    else f"{address}?edit_accounting=true#accounting",
                ),
            ),
        )
    if currency != "USD":
        return NextStep(result, (("Open the sale", address),))
    if sale.given_up:
        return NextStep(
            f"Sold. Some of its costs nobody will ever know: {', '.join(sale.given_up)}.",
            (("Open the sale", address),),
        )
    return NextStep(
        "Sold. The profit cannot be worked out from what is recorded.",
        (("Open the sale", address),),
    )
