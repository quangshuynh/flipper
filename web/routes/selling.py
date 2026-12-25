"""Where an item is offered, what buyers offer for it, and recording the sale.

Flipper never publishes, answers, or ends anything on a marketplace. These pages keep the owner's
notes about it, and the money that follows from them.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from inventory.amounts import format_money
from inventory.errors import InventoryValidationError
from inventory.store import InventoryRecord, InventoryStore, SaleRecord
from marketplace.channels import CHANNELS, channel_key
from marketplace.fee_profiles import FeeProfiles
from marketplace.listings import (
    END_REASONS,
    LISTING_NOTE_MAX,
    PRICE_REVIEW_DAYS,
    SOLD,
    ListingNotFoundError,
    ListingRecord,
    MarketplaceListings,
)
from marketplace.offer_check import check_offer
from marketplace.offers import (
    OFFER_NOTE_MAX,
    OFFER_STATUSES,
    OfferNotFoundError,
    OfferRecord,
    Offers,
    why_over,
)
from marketplace.price_ladder import expected_fees, plan_there, whose_fees
from marketplace.pricing import ItemPricing, PricingPlan
from reports.item_sales import ItemSales, load_item_sales, over_all
from reports.sale_receipt import sale_receipt
from sales.recording import SALE_NOTE_MAX, ManualSales, parse_sale_facts, parse_selling_costs
from utils.wording import listed
from web.context import (
    cents_input,
    local_day,
    local_today,
    open_store,
    post_fields,
    redirect,
    submitted_forms,
    today,
)
from web.edits import EditForm
from web.item_page import CORRECTABLE, IN_STOCK, explain, find_item, item_page, refusals
from web.item_summary import earned_in_words, result_in_words

router = APIRouter()

ELSEWHERE = "elsewhere"  # the choice that asks for the name of the marketplace
# A refused form comes back at its own place on the page, and a browser keeps that place through a
# redirect. So every confirmation names the top, where it can be read.
TOP = "#content"
_EBAY_ITEM = "https://www.ebay.com/itm/"
_Fields = Mapping[str, str]


# The page itself


def _show(
    request: Request,
    store: InventoryStore,
    record: InventoryRecord,
    *,
    entered: Mapping[str, _Fields] | None = None,
    problems: Mapping[str, str] | None = None,
    **context,
) -> Response:
    """Render the tab. ``entered`` and ``problems`` belong to the form that was refused."""
    entered = entered or {}
    listings = MarketplaceListings(store).list(record.inventory_id)
    active = [listing for listing in listings if listing.active]
    offers = Offers(store).list(record.inventory_id)
    plan = ItemPricing(store).plan(record.inventory_id)
    profiles = FeeProfiles(store).list()
    sales = load_item_sales(store, record)
    row = sales.current
    sale = None if row is None else row.sale
    in_stock = record.status in IN_STOCK
    can_sell = sale is None and record.status != "archived"
    selling = entered.get("sale") or _sale_fields(record, active, offers)
    # The one that both sides agreed on comes first, then the newest.
    pending = [offer for offer in reversed(offers) if in_stock and offer.is_pending]
    pending.sort(key=lambda offer: not offer.awaits_sale)
    return item_page(
        request,
        record,
        "selling",
        "selling",
        listings=active,
        ended=[listing for listing in reversed(listings) if not listing.active],
        end_reasons=END_REASONS,
        checks=[
            check_offer(plan, offer, listings=listings, profiles=profiles) for offer in pending
        ],
        answered=[offer for offer in reversed(offers) if offer not in pending],
        offer_statuses=OFFER_STATUSES,
        plan=plan,
        can_sell=can_sell,
        sale=sale,
        row=row,
        receipt=sale_receipt(row, store.list_sale_costs(sale.sale_id)) if row is not None else None,
        earlier_sales=_earlier_sales(store, record, sales),
        all_sales=_all_sales(sales),
        places=[
            *(
                (one.listing_id, f"{one.label}, listed for {format_money(one.asking_price_cents)}")
                for one in active
            ),
            (ELSEWHERE, "Somewhere else"),
        ],
        channels=_free_channels(active),
        every_channel=tuple(CHANNELS.values()),
        listing_fields=entered.get("listing") or _listing_fields(record, plan, active),
        offer_fields=entered.get("offer") or _offer_fields(active),
        sale_fields=selling,
        fee_hint=_fee_hint(store, plan, selling, active),
        **refusals(
            problems,
            listing=in_stock,
            offer=in_stock,
            sale=can_sell and record.quantity == 1,
        ),
        today=today(),
        limits={"listing": LISTING_NOTE_MAX, "offer": OFFER_NOTE_MAX, "sale": SALE_NOTE_MAX},
        **context,
    )


def _refused(request, store, record, form: str, fields: _Fields, error: Exception) -> Response:
    """Show the page again with what was typed, and say at that form what to correct."""
    return _show(
        request,
        store,
        record,
        entered={form: fields},
        problems={form: explain(error)},
        status_code=400,
    )


def _sales_of(store: InventoryStore, record: InventoryRecord) -> list[SaleRecord]:
    """Voided sales are among them, because they can be restored."""
    return [
        sale
        for sale in store.list_sales(include_voided=True)
        if sale.inventory_internal_id == record.internal_id
    ]


def _earlier_sales(
    store: InventoryStore, record: InventoryRecord, sales: ItemSales
) -> list[tuple[SaleRecord, str]]:
    """Every sale but the one that holds the item, newest first, each with what it earned."""
    results = {row.sale.sale_id: result_in_words(row) for row in sales.rows}
    current = None if sales.current is None else sales.current.sale
    return [
        (sale, results.get(sale.sale_id, ""))
        for sale in reversed(_sales_of(store, record))
        if sale != current
    ]


def _all_sales(sales: ItemSales) -> str:
    """What more than one sale of the item came to together, as a sentence."""
    if len(sales.rows) < 2 or sales.result is None:
        return ""
    return f"{over_all(len(sales.rows))} you {earned_in_words(sales.result)}."


def _free_channels(active: Sequence[ListingRecord]) -> tuple[str, ...]:
    """Marketplaces to suggest. An item can only have one listing on each at a time."""
    taken = {listing.platform for listing in active}
    return tuple(label for key, label in CHANNELS.items() if key not in taken)


def _listing_fields(
    record: InventoryRecord, plan: PricingPlan, active: Sequence[ListingRecord]
) -> dict[str, str]:
    """Start with the planned price, and with the eBay listing that a sync has linked."""
    linked = record.ebay_listing_id if not active else None
    planned = plan.inputs.asking_price_cents
    return {
        "marketplace": "eBay" if linked else "",
        "url": f"{_EBAY_ITEM}{linked}" if linked and linked.isdigit() else "",
        "asking_price": cents_input(planned),
        # Before a price is planned, the zero in the plan is only a starting value.
        "buyer_shipping": cents_input(plan.inputs.buyer_shipping_cents if planned else None),
        "listed_on": local_today().isoformat(),
    }


def _offer_fields(active: Sequence[ListingRecord]) -> dict[str, str]:
    return {
        "listing": active[0].listing_id if len(active) == 1 else "",
        "received_on": local_today().isoformat(),
    }


def _sale_fields(
    record: InventoryRecord, active: Sequence[ListingRecord], offers: Sequence[OfferRecord]
) -> dict[str, str]:
    """Only an accepted offer says what the item sold for. An asking price does not.

    Of two accepted offers, nobody knows yet which one it will be. The day starts with today, or
    with the one on which somebody only marked the item as sold.
    """
    agreed = [offer for offer in offers if offer.awaits_sale]
    accepted = agreed[0] if len(agreed) == 1 else None
    if accepted is not None:
        listing = next((one for one in active if one.listing_id == accepted.listing_id), None)
    else:
        listing = active[0] if len(active) == 1 else None
    elsewhere = accepted is not None and listing is None
    return {
        "listing": listing.listing_id if listing is not None else ELSEWHERE if elsewhere else "",
        "marketplace": accepted.label if elsewhere else "",
        "price": "" if accepted is None else cents_input(accepted.agreed_cents),
        "buyer_shipping": "" if listing is None else cents_input(listing.buyer_shipping_cents),
        "sold_on": (local_day(record.sold_at) if record.sold_at else local_today()).isoformat(),
    }


def _fee_hint(
    store: InventoryStore, plan: PricingPlan, selling: _Fields, active: Sequence[ListingRecord]
) -> str:
    """What the fees of the filled-in sale should come to, or nothing while it is not clear."""
    try:
        listing = _chosen(active, selling)
        platform = (
            channel_key(selling.get("marketplace", "")) if listing is None else listing.platform
        )
        facts = parse_sale_facts({**selling, "marketplace": platform})
    except (*CORRECTABLE, ValueError):
        return ""
    return expected_fees(
        plan,
        platform,
        FeeProfiles(store).list(),
        facts.price_cents,
        facts.buyer_shipping_cents,
    )


def _chosen(active: Sequence[ListingRecord], fields: _Fields) -> ListingRecord | None:
    """The listing a form is about: the one that was picked, or the one on the named marketplace.

    An item has at most one active listing on a marketplace, so its name is enough.
    """
    number, name = fields.get("listing", ""), fields.get("marketplace", "")
    if number and number != ELSEWHERE:
        found = next((one for one in active if one.listing_id == number), None)
        if found is None:
            raise ListingNotFoundError(f"listing {number} is not active any more")
        return found
    if not name:
        raise InventoryValidationError(
            "name the marketplace" if number else "choose where, or name another marketplace"
        )
    key = channel_key(name).casefold()
    return next((one for one in active if one.platform.casefold() == key), None)


@router.get("/inventory/{inventory_id}/selling", response_class=HTMLResponse)
def selling_page(request: Request, inventory_id: str):
    store = open_store()
    return _show(request, store, find_item(store, inventory_id))


@router.post("/inventory/{inventory_id}/not-listed")
async def not_listed(request: Request, inventory_id: str):
    """Take back a "listed" that no listing stands for."""
    await post_fields(request)
    store = open_store()
    record = find_item(store, inventory_id)
    page = f"/inventory/{record.inventory_id}/selling{TOP}"
    try:
        if record.status == "listed":
            store.transition_status(record.inventory_id, "acquired")
        elif record.status != "acquired":
            # It was archived or sold since the page was opened. This must not bring it back.
            raise InventoryValidationError(
                f"{record.inventory_id} is not marked as listed, so nothing was changed"
            )
    except CORRECTABLE as exc:
        return redirect(page, error_message=explain(exc))
    return redirect(page, message=f"{record.inventory_id} is in stock and not listed.")


@router.post("/inventory/{inventory_id}/not-sold")
async def not_sold(request: Request, inventory_id: str):
    """Take back a "sold" that no sale stands for."""
    await post_fields(request)
    store = open_store()
    record = find_item(store, inventory_id)
    page = f"/inventory/{record.inventory_id}/selling{TOP}"
    try:
        if record.status not in IN_STOCK:
            store.take_back_sold(record.inventory_id)
    except CORRECTABLE as exc:
        return redirect(page, error_message=explain(exc))
    return redirect(page, message=f"{record.inventory_id} is in stock again.")


# Listings


@router.post("/inventory/{inventory_id}/listings")
async def add_listing(request: Request, inventory_id: str):
    fields = await post_fields(request)
    if (earlier := submitted_forms.earlier(fields)) is not None:
        return earlier
    store = open_store()
    record = find_item(store, inventory_id)
    try:
        listing = MarketplaceListings(store).start(
            record.inventory_id,
            platform=fields.get("marketplace", ""),
            asking_price=fields.get("asking_price", ""),
            buyer_shipping=fields.get("buyer_shipping", ""),
            listed_on=fields.get("listed_on", ""),
            url=fields.get("url", ""),
            note=fields.get("note", ""),
        )
    except CORRECTABLE as exc:
        return _refused(request, store, record, "listing", fields, exc)
    return submitted_forms.remember(
        fields,
        redirect(
            f"/inventory/{record.inventory_id}/selling{TOP}",
            message=f"Listing on {listing.label} added as {listing.listing_id}.",
        ),
    )


def _find_listing(store: InventoryStore, record: InventoryRecord, listing_id: str) -> ListingRecord:
    """Return a listing of this item, or answer that there is no such page."""
    try:
        listing = MarketplaceListings(store).get(listing_id)
    except ListingNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Listing not found") from exc
    if listing.inventory_internal_id != record.internal_id:
        raise HTTPException(status_code=404, detail="Listing not found")
    return listing


def _listing_form(listing: ListingRecord, sent: _Fields | None = None) -> EditForm:
    stored = {
        "url": listing.url or "",
        "buyer_shipping": cents_input(listing.buyer_shipping_cents),
        "listed_on": listing.listed_on,
        "note": listing.note,
    }
    return EditForm("edit", stored, sent)


def _show_listing(
    request: Request,
    store: InventoryStore,
    record: InventoryRecord,
    listing: ListingRecord,
    *,
    entered: Mapping[str, _Fields] | None = None,
    problems: Mapping[str, str] | None = None,
    **context,
) -> Response:
    entered = entered or {}
    plan = ItemPricing(store).plan(record.inventory_id)
    there = plan_there(plan, listing.platform, listing, FeeProfiles(store).list())
    day = local_today().isoformat()
    form = _listing_form(listing, entered.get("edit"))
    sale = next(
        (one for one in _sales_of(store, record) if one.internal_id == listing.sale_internal_id),
        None,
    )
    return item_page(
        request,
        record,
        "selling",
        "listed",
        listing=listing,
        prices=MarketplaceListings(store).prices(listing.listing_id),
        plan=there,
        outcome=there.at(listing.asking_price_cents) if listing.active else None,
        fees=whose_fees(plan, there, listing.platform),
        sale=sale if listing.end_reason == SOLD else None,
        reasons=[(key, label) for key, label in END_REASONS.items() if key != SOLD],
        end_reasons=END_REASONS,
        price_fields=entered.get("price") or {"effective_on": day},
        end_fields=entered.get("end") or {"ended_on": day},
        fields=form.values,
        edits={form.scope: form},
        note_max=LISTING_NOTE_MAX,
        review_days=PRICE_REVIEW_DAYS,
        **refusals(problems, price=listing.active, end=listing.active, edit=True),
        today=today(),
        **context,
    )


@router.get("/inventory/{inventory_id}/listings/{listing_id}", response_class=HTMLResponse)
def listing_page(request: Request, inventory_id: str, listing_id: str):
    store = open_store()
    record = find_item(store, inventory_id)
    return _show_listing(request, store, record, _find_listing(store, record, listing_id))


async def _change_listing(request: Request, inventory_id: str, listing_id: str, form: str, change):
    """Apply one change to a listing. A refused one comes back with what was typed."""
    fields = await post_fields(request)
    store = open_store()
    record = find_item(store, inventory_id)
    listing = _find_listing(store, record, listing_id)
    page = f"/inventory/{record.inventory_id}/listings/{listing.listing_id}{TOP}"
    try:
        message = change(MarketplaceListings(store), listing, fields)
    except CORRECTABLE as exc:
        if form == "reopen":
            return redirect(page, error_message=explain(exc))
        return _show_listing(
            request,
            store,
            record,
            listing,
            entered={form: fields},
            problems={form: explain(exc)},
            status_code=400,
        )
    return redirect(page, message=message)


@router.post("/inventory/{inventory_id}/listings/{listing_id}")
async def edit_listing(request: Request, inventory_id: str, listing_id: str):
    def change(listings: MarketplaceListings, listing: ListingRecord, fields: _Fields) -> str:
        _listing_form(listing, fields).check()
        listings.edit(
            listing.listing_id,
            url=fields.get("url", ""),
            buyer_shipping=fields.get("buyer_shipping", ""),
            note=fields.get("note", ""),
            listed_on=fields.get("listed_on", ""),
        )
        return "Listing corrected."

    return await _change_listing(request, inventory_id, listing_id, "edit", change)


@router.post("/inventory/{inventory_id}/listings/{listing_id}/price")
async def reprice_listing(request: Request, inventory_id: str, listing_id: str):
    def change(listings: MarketplaceListings, listing: ListingRecord, fields: _Fields) -> str:
        if fields.get("keep"):
            after = listings.keep_price(listing.listing_id, on=local_today())
        else:
            day = fields.get("effective_on", "")
            after = listings.reprice(listing.listing_id, fields.get("price", ""), effective_on=day)
        if after.asking_price_cents != listing.asking_price_cents:
            return "Price saved. Change it on the marketplace too, because Flipper cannot do that."
        return (
            f"The price stays at {format_money(after.asking_price_cents)}. Flipper reminds you "
            f"again after {PRICE_REVIEW_DAYS} days."
        )

    return await _change_listing(request, inventory_id, listing_id, "price", change)


@router.post("/inventory/{inventory_id}/listings/{listing_id}/end")
async def end_listing(request: Request, inventory_id: str, listing_id: str):
    def change(listings: MarketplaceListings, listing: ListingRecord, fields: _Fields) -> str:
        listings.end(
            listing.listing_id,
            reason=fields.get("reason", ""),
            ended_on=fields.get("ended_on", ""),
        )
        return f"The {listing.label} listing has ended."

    return await _change_listing(request, inventory_id, listing_id, "end", change)


@router.post("/inventory/{inventory_id}/listings/{listing_id}/reopen")
async def reopen_listing(request: Request, inventory_id: str, listing_id: str):
    def change(listings: MarketplaceListings, listing: ListingRecord, _fields: _Fields) -> str:
        listings.reopen(listing.listing_id)
        return f"The {listing.label} listing is active again."

    return await _change_listing(request, inventory_id, listing_id, "reopen", change)


# Offers


@router.post("/inventory/{inventory_id}/offers")
async def add_offer(request: Request, inventory_id: str):
    fields = await post_fields(request)
    if (earlier := submitted_forms.earlier(fields)) is not None:
        return earlier
    store = open_store()
    record = find_item(store, inventory_id)
    offers = Offers(store)
    try:
        offers.require_in_stock(record.inventory_id)
        active = MarketplaceListings(store).list(record.inventory_id, active_only=True)
        listing = _chosen(active, fields)
        offer = offers.receive(
            record.inventory_id,
            amount=fields.get("amount", ""),
            received_on=fields.get("received_on", ""),
            platform=fields.get("marketplace", ""),
            listing_id="" if listing is None else listing.listing_id,
            note=fields.get("note", ""),
        )
    except (*CORRECTABLE, ValueError) as exc:
        return _refused(request, store, record, "offer", fields, exc)
    return submitted_forms.remember(
        fields,
        redirect(
            f"/inventory/{record.inventory_id}/offers/{offer.offer_id}{TOP}",
            message=f"Offer {offer.offer_id} added.",
        ),
    )


def _find_offer(store: InventoryStore, record: InventoryRecord, offer_id: str) -> OfferRecord:
    """Return an offer on this item, or answer that there is no such page."""
    try:
        offer = Offers(store).get(offer_id)
    except OfferNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Offer not found") from exc
    if offer.inventory_internal_id != record.internal_id:
        raise HTTPException(status_code=404, detail="Offer not found")
    return offer


def _offer_form(offer: OfferRecord, sent: _Fields | None = None) -> EditForm:
    stored = {
        "amount": cents_input(offer.amount_cents),
        "received_on": offer.received_on,
        "note": offer.note,
    }
    return EditForm("edit", stored, sent)


def _show_offer(
    request: Request,
    store: InventoryStore,
    record: InventoryRecord,
    offer: OfferRecord,
    *,
    entered: Mapping[str, _Fields] | None = None,
    problems: Mapping[str, str] | None = None,
    **context,
) -> Response:
    entered = entered or {}
    day = local_today().isoformat()
    form = _offer_form(offer, entered.get("edit"))
    plan = ItemPricing(store).plan(record.inventory_id)
    profiles = FeeProfiles(store).list()
    return item_page(
        request,
        record,
        "selling",
        "offer",
        offer=offer,
        plan=plan,
        check=check_offer(
            plan,
            offer,
            listings=MarketplaceListings(store).list(record.inventory_id),
            profiles=profiles,
        ),
        statuses=OFFER_STATUSES,
        answer_fields=entered.get("answer") or {"decided_on": day},
        counter_fields=entered.get("counter") or {"decided_on": day},
        fields=form.values,
        edits={form.scope: form},
        note_max=OFFER_NOTE_MAX,
        **refusals(
            problems,
            answer=offer.undecided,
            counter=offer.undecided and record.status in IN_STOCK,
            edit=offer.undecided,
        ),
        **context,
    )


@router.get("/inventory/{inventory_id}/offers/{offer_id}", response_class=HTMLResponse)
def offer_page(request: Request, inventory_id: str, offer_id: str):
    store = open_store()
    record = find_item(store, inventory_id)
    return _show_offer(request, store, record, _find_offer(store, record, offer_id))


async def _change_offer(request: Request, inventory_id: str, offer_id: str, form: str, change):
    """Apply one change to an offer. A refused one comes back with what was typed."""
    fields = await post_fields(request)
    store = open_store()
    record = find_item(store, inventory_id)
    offer = _find_offer(store, record, offer_id)
    page = f"/inventory/{record.inventory_id}/offers/{offer.offer_id}{TOP}"
    try:
        changed, message = change(Offers(store), offer, fields)
    except CORRECTABLE as exc:
        if form == "reopen":
            return redirect(page, error_message=explain(exc))
        return _show_offer(
            request,
            store,
            record,
            offer,
            entered={form: fields},
            problems={form: explain(exc)},
            status_code=400,
        )
    if changed.awaits_sale and record.status in IN_STOCK:
        # The sale is the next thing to record, with the agreed price filled in.
        return redirect(f"/inventory/{record.inventory_id}/selling{TOP}", message=message)
    return redirect(page, message=message)


@router.post("/inventory/{inventory_id}/offers/{offer_id}")
async def edit_offer(request: Request, inventory_id: str, offer_id: str):
    def change(offers: Offers, offer: OfferRecord, fields: _Fields):
        _offer_form(offer, fields).check()
        edited = offers.edit(
            offer.offer_id,
            amount=fields.get("amount", ""),
            received_on=fields.get("received_on", ""),
            note=fields.get("note", ""),
        )
        return edited, "Offer corrected."

    return await _change_offer(request, inventory_id, offer_id, "edit", change)


@router.post("/inventory/{inventory_id}/offers/{offer_id}/counter")
async def counter_offer(request: Request, inventory_id: str, offer_id: str):
    def change(offers: Offers, offer: OfferRecord, fields: _Fields):
        countered = offers.counter(
            offer.offer_id,
            amount=fields.get("amount", ""),
            decided_on=fields.get("decided_on", ""),
        )
        return countered, "Counter-offer saved. Send it on the marketplace, if you have not yet."

    return await _change_offer(request, inventory_id, offer_id, "counter", change)


@router.post("/inventory/{inventory_id}/offers/{offer_id}/answer")
async def answer_offer(request: Request, inventory_id: str, offer_id: str):
    def change(offers: Offers, offer: OfferRecord, fields: _Fields):
        status = fields.get("status", "")
        decided = offers.decide(offer.offer_id, status, decided_on=fields.get("decided_on", ""))
        if status == "accepted":
            over = why_over(decided, open_store().get(offer.inventory_id).status)
            return decided, (
                f"You agreed on {format_money(decided.agreed_cents)}. "
                f"{over or 'Record the sale once you have been paid.'}"
            )
        return decided, f"Offer {offer.offer_id} is closed: {OFFER_STATUSES[status].lower()}."

    return await _change_offer(request, inventory_id, offer_id, "answer", change)


@router.post("/inventory/{inventory_id}/offers/{offer_id}/reopen")
async def reopen_offer(request: Request, inventory_id: str, offer_id: str):
    def change(offers: Offers, offer: OfferRecord, _fields: _Fields):
        return offers.reopen(offer.offer_id), f"Offer {offer.offer_id} is open again."

    return await _change_offer(request, inventory_id, offer_id, "reopen", change)


# The sale


@router.post("/inventory/{inventory_id}/sale")
async def record_sale(request: Request, inventory_id: str):
    fields = await post_fields(request)
    if (earlier := submitted_forms.earlier(fields)) is not None:
        return earlier
    store = open_store()
    record = find_item(store, inventory_id)
    listings, sales = MarketplaceListings(store), ManualSales(store)
    try:
        sales.require_sellable(record.inventory_id)
        listing = _chosen(listings.list(record.inventory_id, active_only=True), fields)
        named = fields if listing is None else {**fields, "marketplace": listing.platform}
        sale = sales.record(
            record.inventory_id,
            parse_sale_facts(named, now=store.now()),
            parse_selling_costs(fields),
            listing_id=None if listing is None else listing.listing_id,
        )
    except (*CORRECTABLE, ValueError) as exc:
        return _refused(request, store, record, "sale", fields, exc)
    message = f"Sale {sale.sale_id} recorded."
    if left := listings.list(record.inventory_id, active_only=True):
        places = listed([one.label for one in left])
        message += f" The item is still listed on {places}. End it there before somebody buys it."
    return submitted_forms.remember(
        fields, redirect(f"/sales/{sale.sale_id}{TOP}", message=message)
    )
