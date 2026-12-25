"""What is waiting for the owner, and where each of it is done.

The dashboard counts these things, and the inventory list can be narrowed down to them. Both use
the checks in this module, so a number always leads to exactly the things it counted.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from ebay.seller_oauth import SellerOAuthConfig
from inventory.amounts import format_money
from inventory.archive import WRITE_OFF_REASONS
from inventory.costs import COST_PARTS
from inventory.details import ItemDetails, ItemDetailsRepository
from inventory.store import InventoryRecord, InventoryStore
from marketplace.listings import PRICE_REVIEW_DAYS, ListingRecord, MarketplaceListings
from marketplace.offers import OfferRecord, Offers
from reports.portfolio import STALE_VALUE_DAYS, is_stale
from reports.service import ACTIVE_INVENTORY_STATUSES, SaleReportRow
from research.values import ItemValues, ValueRecord
from web.buying_advice import listed
from web.next_step import prices_of

_NAMED = 4  # so many numbers are named before "and 7 more" says it better


@dataclass(frozen=True)
class Shelf:
    """What the checks look at, read once for all items. Every key is an item's internal ID."""

    values: Mapping[int, ValueRecord]
    why_no_value: Mapping[int, str]  # for items that somebody looked into without a result
    details: Mapping[int, ItemDetails]
    files: Mapping[int, int]
    listings: Mapping[int, Sequence[ListingRecord]]  # active ones, also of items that are gone
    offers: Mapping[int, Sequence[OfferRecord]]  # those that the owner has not answered
    agreed: Mapping[int, Sequence[OfferRecord]]  # accepted, but without a sale so far
    sold: Collection[int]  # items with a sale that counts
    reads_ebay: bool  # whether the owner has connected an eBay account
    today: date


def load_shelf(store: InventoryStore, *, today: date) -> Shelf:
    # A counter-offer waits for the buyer, so there is nothing to do about it.
    waiting = Offers(store).waiting()
    return Shelf(
        values=ItemValues(store).current_by_item(),
        why_no_value=ItemValues(store).why_none_by_item(),
        details=ItemDetailsRepository(store).by_item(),
        files=store.attachment_counts(),
        listings=_by_item(MarketplaceListings(store).list(active_only=True)),
        offers=_by_item(offer for offer in waiting if offer.needs_answer),
        agreed=_by_item(offer for offer in waiting if offer.awaits_sale),
        sold={sale.inventory_internal_id for sale in store.list_sales() if sale.is_open},
        reads_ebay=bool(SellerOAuthConfig.connection_status_from_environment().connected),
        today=today,
    )


def _by_item(records: Iterable) -> dict[int, list]:
    found: dict[int, list] = {}
    for record in records:
        found.setdefault(record.inventory_internal_id, []).append(record)
    return found


# What an item can be waiting for


@dataclass(frozen=True)
class Need:
    key: str  # its name in the address of the inventory list
    action: str  # what to do about it, for the filter of that list and for the link in each row
    place: str  # where that is done, below /inventory/Q0001
    applies: Callable[[InventoryRecord, Shelf], bool]
    fact: str = ""  # what is not known, where that is no task of its own


def _in_stock(item: InventoryRecord) -> bool:
    return item.status in ACTIVE_INVENTORY_STATUSES


def _has_unanswered_offer(item: InventoryRecord, shelf: Shelf) -> bool:
    return bool(shelf.offers.get(item.internal_id))


def _awaits_sale(item: InventoryRecord, shelf: Shelf) -> bool:
    return bool(shelf.agreed.get(item.internal_id))


def _is_gone_but_listed(item: InventoryRecord, shelf: Shelf) -> bool:
    return not _in_stock(item) and bool(shelf.listings.get(item.internal_id))


def _has_no_price(item: InventoryRecord, shelf: Shelf) -> bool:
    """Also for a written-off item, whose loss is unknown until then.

    A sold item is left out, because its sale already names everything that it still needs.
    """
    lost = item.status == "archived" and item.archive_reason in WRITE_OFF_REASONS
    asked_for = COST_PARTS["purchase_price"] in item.cost_basis.to_enter
    return asked_for and (_in_stock(item) or lost)


def _needs_value(item: InventoryRecord, shelf: Shelf) -> bool:
    value = shelf.values.get(item.internal_id)
    return _in_stock(item) and (value is None or is_stale(value, shelf.today))


def _old_prices(item: InventoryRecord, shelf: Shelf) -> list[ListingRecord]:
    listings = shelf.listings.get(item.internal_id, ())
    return [listing for listing in listings if listing.price_is_old(shelf.today)]


def _has_old_price(item: InventoryRecord, shelf: Shelf) -> bool:
    """Once a buyer has agreed on a price, the asking price is no question any more."""
    return _in_stock(item) and not _awaits_sale(item, shelf) and bool(_old_prices(item, shelf))


def _has_no_files(item: InventoryRecord, shelf: Shelf) -> bool:
    return _in_stock(item) and not shelf.files.get(item.internal_id)


def _has_no_ebay_link(item: InventoryRecord, shelf: Shelf) -> bool:
    """Whether Flipper could not recognize this item in a sale or a listing from eBay.

    It only reads those of an account that is connected. An item that is only listed somewhere else
    needs no such link. When nobody noted where it is listed, it may well be on eBay, unless its
    marketplace field names another one.
    """
    if item.status != "listed" or not shelf.reads_ebay:
        return False
    marketplace = (item.marketplace or "").casefold()
    noted = shelf.listings.get(item.internal_id)
    on_ebay = (
        any(listing.platform == "ebay" for listing in noted)
        if noted
        else marketplace in {"", "ebay"}
    )
    linked = item.ebay_listing_id and item.marketplace_sku
    return on_ebay and not linked


def _has_unknown_costs(item: InventoryRecord, shelf: Shelf) -> bool:
    return _in_stock(item) and not item.cost_basis.complete


def _has_no_date(item: InventoryRecord, shelf: Shelf) -> bool:
    """Also for what is gone, because how long it took to sell stays unknown without it."""
    return item.acquired_at is None


def _has_no_condition(item: InventoryRecord, shelf: Shelf) -> bool:
    details = shelf.details.get(item.internal_id)
    known = details is not None and details.condition not in (None, "unknown")
    return _in_stock(item) and not known


def _has_no_sale(item: InventoryRecord, shelf: Shelf) -> bool:
    """Somebody only marked it as sold, so what it brought in is missing from every total."""
    return item.status == "sold" and item.internal_id not in shelf.sold


NEEDS = {
    need.key: need
    for need in (
        Need("answer", "Answer the offer", "/selling#offers", _has_unanswered_offer),
        Need("ending", "End the listing", "/selling#listings", _is_gone_but_listed),
        Need("sale", "Record the sale", "/selling#record-sale", _awaits_sale),
        Need("price", "Add the price", "/costs", _has_no_price),
        Need("value", "Find its value", "/research", _needs_value),
        Need("asking", "Look at the price", "/selling#listings", _has_old_price),
        Need("files", "Add photos", "#files-title", _has_no_files),
        Need("ebay", "Link it to eBay", "/edit", _has_no_ebay_link),
    )
}

# What can be looked for in the inventory list, but is never held against anybody on the dashboard.
GAPS = {
    gap.key: gap
    for gap in (
        Need("costs", "Open its costs", "/costs", _has_unknown_costs, "Cost incomplete"),
        Need("date", "Enter the date", "/edit", _has_no_date, "No purchase date"),
        Need("condition", "Describe it", "/details", _has_no_condition, "No condition"),
        Need("unsold", "Record the sale", "/selling#record-sale", _has_no_sale, "No sale recorded"),
    )
}


# The list on the dashboard


@dataclass(frozen=True)
class Task:
    """One line: how many, what about them, which ones, and where it is done."""

    count: int
    text: str
    detail: str
    path: str
    urgent: bool = False  # somebody else is waiting, or something gone can still be bought


def to_do(
    inventory: Sequence[InventoryRecord], sales: Iterable[SaleReportRow], shelf: Shelf
) -> tuple[Task, ...]:
    """Everything that waits, most pressing first. What is done does not appear."""
    waiting = {
        key: [item for item in inventory if need.applies(item, shelf)]
        for key, need in NEEDS.items()
    }
    tasks = (
        _offers(waiting["answer"], shelf),
        _listings(waiting["ending"], shelf),
        _agreements(waiting["sale"], shelf),
        _unlisted([item for item in inventory if item.status == "acquired"]),
        _items(
            "price", waiting["price"], "item has no purchase price", "items have no purchase price"
        ),
        _sales([row for row in sales if row.to_enter]),
        _values(waiting["value"], shelf),
        _asking_prices(waiting["asking"], shelf),
        _items(
            "files",
            waiting["files"],
            "item has no photos or files",
            "items have no photos or files",
        ),
        _items(
            "ebay",
            waiting["ebay"],
            "listed item is not linked to eBay",
            "listed items are not linked to eBay",
        ),
    )
    return tuple(task for task in tasks if task is not None)


def _offers(items: Sequence[InventoryRecord], shelf: Shelf) -> Task | None:
    offers = [offer for item in items for offer in shelf.offers[item.internal_id]]
    if not offers:
        return None
    if len(offers) == 1:
        (offer,) = offers
        return Task(
            1,
            "offer is waiting for your answer",
            f"{format_money(offer.amount_cents)} for {offer.inventory_id}, on {offer.label}",
            f"/inventory/{offer.inventory_id}/offers/{offer.offer_id}",
            urgent=True,
        )
    return Task(
        len(offers),
        "offers are waiting for your answer",
        _names([item.inventory_id for item in items]),
        _place("answer", items),
        urgent=True,
    )


def _listings(items: Sequence[InventoryRecord], shelf: Shelf) -> Task | None:
    listings = [listing for item in items for listing in shelf.listings[item.internal_id]]
    if not listings:
        return None
    text = (
        "listing is still online for an item that is gone"
        if len(listings) == 1
        else "listings are still online for items that are gone"
    )
    return Task(len(listings), text, _where(items, listings), _place("ending", items), urgent=True)


def _where(items: Sequence[InventoryRecord], listings: Sequence[ListingRecord]) -> str:
    if len(items) == 1:
        return f"{items[0].inventory_id} on {listed([listing.label for listing in listings])}"
    return _names([item.inventory_id for item in items])


def _agreements(items: Sequence[InventoryRecord], shelf: Shelf) -> Task | None:
    """Accepted offers. An item has two of them when the return between them was canceled."""
    agreed = [offer for item in items for offer in shelf.agreed[item.internal_id]]
    if not agreed:
        return None
    if len(agreed) == 1:
        (offer,) = agreed
        detail = f"{format_money(offer.agreed_cents)} for {offer.inventory_id}, on {offer.label}"
        return Task(1, "accepted offer has no sale yet", detail, _place("sale", items))
    if len(items) == 1:
        detail = f"{prices_of(agreed)} for {items[0].inventory_id}"
    else:
        detail = _names([item.inventory_id for item in items])
    return Task(len(agreed), "accepted offers have no sale yet", detail, _place("sale", items))


def _unlisted(items: Sequence[InventoryRecord]) -> Task | None:
    if not items:
        return None
    if len(items) == 1:
        # Its overview knows the next step, which depends on what is already known about it.
        return Task(
            1, "item is not listed yet", _named(items[0]), f"/inventory/{items[0].inventory_id}"
        )
    return Task(
        len(items),
        "items are not listed yet",
        _names([item.inventory_id for item in items]),
        "/inventory?status=acquired",
    )


def _sales(rows: Sequence[SaleReportRow]) -> Task | None:
    if not rows:
        return None
    if len(rows) == 1:
        sale_id = rows[0].sale.sale_id
        return Task(
            1,
            "sale has unknown costs, so its profit is not final",
            f"{sale_id}: {', '.join(rows[0].to_enter)}",
            f"/sales/{sale_id}",
        )
    return Task(
        len(rows),
        "sales have unknown costs, so their profit is not final",
        _names([row.sale.sale_id for row in rows]),
        "/sales?state=to_enter",
    )


def _values(items: Sequence[InventoryRecord], shelf: Shelf) -> Task | None:
    if not items:
        return None
    old = [item for item in items if item.internal_id in shelf.values]
    reasons = [
        shelf.why_no_value[item.internal_id]
        for item in items
        if item.internal_id in shelf.why_no_value
    ]
    if len(items) == 1:
        number, internal_id = items[0].inventory_id, items[0].internal_id
        text, detail = "item has no value yet", _named(items[0])
        if old:
            text = "item needs a newer value"
            detail = f"{number}, last valued on {shelf.values[internal_id].valued_on}"
        elif reasons:
            text, detail = "item needs a value", f"{number}, {reasons[0]}"
        return Task(1, text, detail, _place("value", items))
    if not old:
        text = "items need a value" if reasons else "items have no value yet"
        detail = _names([item.inventory_id for item in items])
    elif len(old) == len(items):
        text = f"items have a value older than {STALE_VALUE_DAYS} days"
        detail = _names([item.inventory_id for item in items])
    else:
        text = "items need a value"
        without = len(items) - len(old)
        detail = (
            f"{without} {'has' if without == 1 else 'have'} none, {len(old)} "
            f"{'is' if len(old) == 1 else 'are'} older than {STALE_VALUE_DAYS} days"
        )
    return Task(len(items), text, detail, _place("value", items))


def _asking_prices(items: Sequence[InventoryRecord], shelf: Shelf) -> Task | None:
    listings = [listing for item in items for listing in _old_prices(item, shelf)]
    if not listings:
        return None
    if len(listings) == 1:
        (listing,) = listings
        return Task(
            1,
            f"listing has had the same price for {listing.days_at_price(shelf.today)} days",
            f"{_where(items, listings)}, {format_money(listing.asking_price_cents)}",
            f"/inventory/{listing.inventory_id}/listings/{listing.listing_id}#price",
        )
    return Task(
        len(listings),
        f"listings have had the same price for more than {PRICE_REVIEW_DAYS} days",
        _where(items, listings),
        _place("asking", items),
    )


def _items(key: str, items: Sequence[InventoryRecord], one: str, many: str) -> Task | None:
    if not items:
        return None
    single = len(items) == 1
    detail = _named(items[0]) if single else _names([item.inventory_id for item in items])
    return Task(len(items), one if single else many, detail, _place(key, items))


def _place(key: str, items: Sequence[InventoryRecord]) -> str:
    """Straight to the right page of a single item, or to the list of exactly these items."""
    if len(items) == 1:
        return f"/inventory/{items[0].inventory_id}{NEEDS[key].place}"
    return f"/inventory?needs={key}"


def _named(item: InventoryRecord) -> str:
    return f"{item.inventory_id}, {item.title}"


def _names(numbers: Sequence[str]) -> str:
    if len(numbers) <= _NAMED + 1:
        return listed(numbers)
    return f"{', '.join(numbers[:_NAMED])} and {len(numbers) - _NAMED} more"
