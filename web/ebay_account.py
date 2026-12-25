"""The owner's own eBay account, in the words of its pages.

Nothing that eBay reports is stored here. When there is nothing to show, the page says why and what
helps: an account that was never connected, one that eBay no longer accepts, and an eBay that does
not answer each need something else.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ebay.active_listings import ActiveListingsAccessError
from ebay.fulfillment import FulfillmentAccessError
from ebay.listing_reconciliation import ListingReconciliation, ListingReconciliationState
from ebay.listing_workflow import ListingSyncSummary
from ebay.orders import EbayOrder, EbayOrderLineItem, Money
from ebay.reconciliation import ReconciliationStatus
from ebay.sale_import import SaleImportResult, SaleImportStatus, import_obstacle, shipping_of
from ebay.seller_oauth import (
    SellerConnectionStatus,
    SellerNotConfiguredError,
    SellerNotConnectedError,
    SellerOAuthConfig,
    SellerOAuthError,
    SellerReconnectError,
    SellerUnreachableError,
)
from inventory.store import InventoryRecord, SaleRecord
from web.context import money
from web.item_page import IN_STOCK, explain
from web.results_summary import counted

# What eBay calls the states of an order. One that is not named here is shown in eBay's own words.
_PAYMENTS = {
    "PAID": "Paid",
    "PENDING": "Payment pending",
    "FAILED": "Payment failed",
    "PARTIALLY_REFUNDED": "Partly refunded",
    "FULLY_REFUNDED": "Refunded",
}
_SHIPMENTS = {
    "NOT_STARTED": "Not shipped yet",
    "IN_PROGRESS": "Partly shipped",
    "FULFILLED": "Shipped",
}
_CANCELLATIONS = {
    "NONE_REQUESTED": "",
    "IN_PROGRESS": "Cancellation requested",
    "CANCELED": "Canceled",
}
_OBSTACLES = {
    SaleImportStatus.UNSUPPORTED_QUANTITY: "Flipper records only single units as a sale",
    SaleImportStatus.MISSING_GROSS: "eBay does not name the price of this item",
    SaleImportStatus.MISSING_SELLER_REVENUE: (
        "eBay does not say what the buyer paid to ship this one item"
    ),
}


# What cannot be shown


@dataclass(frozen=True)
class Obstacle:
    """Why nothing from eBay can be shown, and what helps."""

    title: str
    text: str
    connects: bool = False  # what helps is to connect the account
    missing: tuple[str, ...] = ()  # the settings that have to be there first
    status_code: int = 503


def obstacle(error: Exception) -> Obstacle:
    """Tell apart what the owner has to do about each kind of failure."""
    if isinstance(error, (SellerNotConfiguredError, SellerNotConnectedError)):
        return Obstacle(
            "eBay is not connected",
            "Once it is, Flipper shows your active listings and lets you import your orders. It "
            "only reads them, and everything else works without it.",
            connects=True,
            missing=error.missing if isinstance(error, SellerNotConfiguredError) else (),
            status_code=200,
        )
    refusals = (SellerReconnectError, ActiveListingsAccessError, FulfillmentAccessError)
    if isinstance(error, refusals):
        return Obstacle(
            "Connect eBay again",
            "eBay no longer accepts the permission that it gave to Flipper. It has expired, or it "
            "was taken back.",
            connects=True,
        )
    if isinstance(error, SellerOAuthError) and not isinstance(error, SellerUnreachableError):
        return Obstacle("Flipper cannot sign in to eBay", explain(error))
    return Obstacle(
        "eBay did not answer",
        "It may be busy, or your internet connection may be down. Try again in a few minutes.",
    )


def nothing_changed(error: Exception) -> str:
    """What to say after an action that needed eBay."""
    return f"{obstacle(error).title}. Nothing was changed."


def connection_needs(status: SellerConnectionStatus) -> Obstacle | None:
    """What the settings say about the connection, without asking eBay. ``None`` if it stands."""
    if status.connected:
        return None
    if status.connected is None:
        return Obstacle(
            "Flipper cannot read the connection to eBay",
            "The credential store of this computer did not answer. Nothing is lost, and everything "
            "else works without it.",
        )
    try:
        SellerOAuthConfig.from_environment()
    except SellerOAuthError as exc:
        return obstacle(exc)
    return obstacle(SellerNotConnectedError())


# The listings


@dataclass(frozen=True)
class ListingRow:
    """One active listing beside the inventory. A row with a ``badge`` needs the owner."""

    title: str
    url: str | None
    item_id: str
    price: str | None
    available: int | None
    note: str
    badge: str = ""
    tone: str = ""  # how the badge looks
    item: InventoryRecord | None = None
    can_link: bool = False
    adds: str = ""  # the Q-number under which it can be added to the inventory


def listing_rows(results: Iterable[ListingReconciliation]) -> tuple[ListingRow, ...]:
    return tuple(_listing_row(result) for result in results)


def _listing_row(result: ListingReconciliation) -> ListingRow:
    listing, item, state = result.listing, result.inventory, result.state
    says: dict[str, Any]
    if state is ListingReconciliationState.MATCHED:
        assert item is not None
        linked = item.ebay_listing_id == listing.item_id and item.status == "listed"
        says = {"note": "Linked to" if linked else "Can be linked to", "can_link": not linked}
    elif state is ListingReconciliationState.MISSING_LOCAL:
        says = {
            "badge": "Not in Flipper",
            "tone": "warning",
            "note": f"{listing.sku} is not in your inventory.",
            "adds": listing.sku or "",
        }
    elif state is ListingReconciliationState.MISSING_SKU:
        says = {
            "badge": "No label",
            "tone": "unknown",
            "note": "It has no custom label. Enter the Q-number of the item there.",
        }
    elif state is ListingReconciliationState.INVALID_SKU:
        says = {
            "badge": "Unknown label",
            "tone": "warning",
            "note": f"“{listing.sku}” is not a Q-number, such as Q0001. Correct it on eBay.",
        }
    else:
        says = {"badge": "Conflict", "tone": "conflict", "note": result.reason or ""}
    return ListingRow(
        title=listing.title,
        url=listing.listing_url,
        item_id=listing.item_id,
        price=_shown(listing.asking_price),
        available=listing.quantity_available,
        item=item,
        **says,
    )


def what_was_linked(summary: ListingSyncSummary) -> str:
    """Confirm a linking in one or two sentences."""
    if not summary.updated:
        return "Every item with a matching label was already linked."
    listings = "its listing" if summary.updated == 1 else "their listings"
    return (
        f"Linked {counted(summary.updated, 'item', 'items')} to {listings}. "
        "Nothing was changed on eBay."
    )


# The orders


@dataclass(frozen=True)
class OrderRow:
    """One line of an order, and what became of it in Flipper."""

    order_id: str
    line_item_id: str
    title: str
    sold_on: str
    quantity: int
    states: tuple[str, ...]
    cancellation: str
    price: str | None
    shipping: str | None  # what the buyer paid to ship it, or None if that is not certain
    free_shipping: bool
    received: str | None  # both together
    total: str | None  # what the buyer paid with sales tax
    tax: str | None
    note: str
    sale: SaleRecord | None = None  # the sale that the note leads to
    after: str = ""  # what there is to say about that sale
    action: str = ""  # what the button does, or nothing when there is nothing to import
    way_out: tuple[str, str] | None = None  # the address and the words of what helps instead


def order_rows(
    reviewed: Iterable[Mapping[str, Any]],
    items: Iterable[InventoryRecord],
    sales: Sequence[SaleRecord],
) -> tuple[OrderRow, ...]:
    """Set each order beside the books. ``sales`` include the voided ones."""
    by_number = {item.inventory_id: item for item in items}
    imported = {
        (sale.external_order_id, sale.external_line_item_id): sale
        for sale in sales
        if not sale.is_manual
    }
    sold: dict[str, list[SaleRecord]] = {}
    for sale in sales:
        if not sale.voided:
            sold.setdefault(sale.inventory_id, []).append(sale)
    rows = []
    for review in reviewed:
        order, match = review["order"], review["match"]
        line = match.line_item
        found = match.inventory_matches[0] if len(match.inventory_matches) == 1 else None
        known = imported.get((order.order_id, line.line_item_id))
        if known is not None:
            says = _recorded(known, line, order.canceled)
        elif order.canceled:
            says = {"note": "The order was canceled, so there is nothing to import."}
        elif found is not None:
            became = _sale_from(order, sold.get(found.inventory_id, ()))
            says = _matched(order, line, found, became)
        else:
            says = _unmatched(match.status, line, by_number.get(line.sku or ""))
        rows.append(_order_row(order, line, says))
    return tuple(rows)


def _sale_from(order: EbayOrder, sales: Sequence[SaleRecord]) -> SaleRecord | None:
    """The sale of an item that an order stands for: the one that counts, or one since returned."""
    current = [sale for sale in sales if not sale.returned]
    if current:
        return current[-1]
    returned = [sale for sale in sales if (sale.returned_on or "") > _day_of(order)]
    return min(returned, key=lambda sale: sale.returned_on or "", default=None)


def _day_of(order: EbayOrder) -> str:
    return order.creation_date.date().isoformat()


def _recorded(sale: SaleRecord, line: EbayOrderLineItem, canceled: bool) -> dict[str, Any]:
    if sale.voided:
        return {"note": "You voided", "sale": sale}
    after, action = _came_back(sale), ""
    if canceled:
        after = after or "The order was canceled, so void that sale."
    elif sale.item_revenue is None and line.line_item_cost is not None:
        # Imports from before Flipper kept the parts of a price can still get them.
        action = f"Complete {sale.sale_id}"
    return {"note": "Imported as", "sale": sale, "after": after, "action": action}


def _came_back(sale: SaleRecord) -> str:
    return f"It came back on {sale.returned_on}." if sale.returned else ""


def _matched(
    order: EbayOrder, line: EbayOrderLineItem, item: InventoryRecord, sale: SaleRecord | None
) -> dict[str, Any]:
    if sale is not None:
        sold_as = f"{item.inventory_id} was already sold as"
        return {"note": sold_as, "sale": sale, "after": _came_back(sale)}
    page = f"/inventory/{item.inventory_id}"
    if item.status not in IN_STOCK:
        return {
            "note": f"{item.inventory_id} is {item.status} in Flipper.",
            "way_out": (page, f"Open {item.inventory_id}"),
        }
    stop = import_obstacle(order, line, item)
    if stop is not None:
        return {
            "note": f"{_obstacle_text(stop, order)}.",
            "way_out": (f"{page}/selling#record-sale", "Enter the sale yourself"),
        }
    return {"note": f"It was {item.inventory_id}, {item.title}.", "action": "Import this sale"}


def _obstacle_text(stop: SaleImportStatus, order: EbayOrder) -> str:
    shipping, count = order.pricing.shipping, order.source_line_count or len(order.line_items)
    if stop is SaleImportStatus.MISSING_SELLER_REVENUE and shipping is not None and count > 1:
        items = "both items" if count == 2 else f"all {count} items"
        return f"The buyer paid {_shown(shipping)} to ship {items} together"
    return _OBSTACLES[stop]


def _unmatched(
    status: ReconciliationStatus, line: EbayOrderLineItem, item: InventoryRecord | None
) -> dict[str, Any]:
    if status is ReconciliationStatus.MISSING_SKU:
        return {
            "note": "It had no custom label, so Flipper cannot tell which item it was.",
            "way_out": ("/inventory", "Find the item and enter the sale there"),
        }
    if status is ReconciliationStatus.AMBIGUOUS:
        return {"note": f"Several items have the label {line.sku}."}
    if item is not None:
        return {
            "note": f"{item.inventory_id} is not linked to eBay yet.",
            "way_out": (f"/inventory/{item.inventory_id}/edit", f"Link {item.inventory_id}"),
        }
    return {"note": f"No item has the label {line.sku}."}


def _order_row(order: EbayOrder, line: EbayOrderLineItem, says: Mapping[str, Any]) -> OrderRow:
    price, shipping, total = line.line_item_cost, shipping_of(order, line), order.pricing.total
    received = None
    if price is not None and shipping is not None:
        received = Money(price.value + shipping.value, price.currency)
    return OrderRow(
        order_id=order.order_id,
        line_item_id=line.line_item_id,
        title=line.title,
        sold_on=_day_of(order),
        quantity=line.quantity,
        states=tuple(
            _in_words(names, state)
            for names, state in (
                (_PAYMENTS, order.payment_status),
                (_SHIPMENTS, order.fulfillment_status),
            )
            if state
        ),
        cancellation=_in_words(_CANCELLATIONS, order.cancellation_status or ""),
        price=_shown(price),
        shipping=_shown(shipping),
        free_shipping=shipping is not None and not shipping.value,
        received=_shown(received),
        total=_shown(total),
        tax=_shown(order.pricing.tax),
        **says,
    )


def _in_words(names: Mapping[str, str], state: str) -> str:
    return names.get(state, state.replace("_", " ").capitalize())


def _shown(amount: Money | None) -> str | None:
    return None if amount is None else money(amount.value, amount.currency)


def why_not_imported(result: SaleImportResult) -> str:
    """Say in a sentence why an order did not become a sale."""
    if result.status is SaleImportStatus.CANCELED:
        known = result.still_counts_as
        advice = f" {known} is recorded for it, so void that sale." if known else ""
        return f"Nothing was imported, because the order was canceled.{advice}"
    if result.status in _OBSTACLES:
        return f"Nothing was imported, because {_OBSTACLES[result.status]}."
    if result.status is SaleImportStatus.CONFLICT:
        return (
            "Nothing was imported, because eBay now reports other facts about this order than your "
            "records hold."
        )
    if result.detail:
        return f"Nothing was imported. {explain(ValueError(result.detail))}"
    return "Nothing was imported, because no item in your inventory matches this order."
