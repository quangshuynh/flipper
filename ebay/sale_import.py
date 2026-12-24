"""Explicit import of deterministically reconciled eBay lines into local sales."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from ebay.orders import EbayOrder, EbayOrderLineItem, Money
from ebay.reconciliation import ReconciliationStatus, reconcile_ebay_orders
from inventory.profile import require_own_records
from inventory.store import (
    InventoryRecord,
    InventoryStore,
    SaleConflictError,
    SaleImportError,
    SaleRecord,
)


class SaleImportStatus(str, Enum):
    IMPORTED = "imported"
    ALREADY_IMPORTED = "already_imported"
    CANCELED = "canceled"
    UNMATCHED = "unmatched"
    MISSING_SKU = "missing_sku"
    AMBIGUOUS = "ambiguous"
    MISSING_GROSS = "missing_gross"
    MISSING_SELLER_REVENUE = "missing_seller_revenue"
    UNSUPPORTED_QUANTITY = "unsupported_quantity"
    INCOMPATIBLE_INVENTORY = "incompatible_inventory"
    CONFLICT = "conflict"


@dataclass(frozen=True)
class SaleImportResult:
    order_id: str
    line_item_id: str
    sku: str | None
    status: SaleImportStatus
    inventory_id: str | None = None
    sale: SaleRecord | None = None
    detail: str | None = None
    still_counts_as: str | None = None  # the sale that a canceled order had become before


def shipping_of(order: EbayOrder, line: EbayOrderLineItem) -> Money | None:
    """What the buyer paid to ship this one line, if eBay's answer leaves no doubt about it.

    eBay names one amount for the whole order. Splitting it between several lines would be a guess.
    """
    shipping = order.pricing.shipping
    line_count = order.source_line_count or len(order.line_items)
    if shipping is None or (line_count != 1 and shipping.value != 0):
        return None
    if line.line_item_cost is not None and shipping.currency != line.line_item_cost.currency:
        return None
    return shipping


def import_obstacle(
    order: EbayOrder, line: EbayOrderLineItem, item: InventoryRecord
) -> SaleImportStatus | None:
    """What stops a matched line from becoming a sale, before the books are asked."""
    if line.quantity != 1 or item.quantity != 1:
        return SaleImportStatus.UNSUPPORTED_QUANTITY
    if line.line_item_cost is None:
        return SaleImportStatus.MISSING_GROSS
    if shipping_of(order, line) is None:
        return SaleImportStatus.MISSING_SELLER_REVENUE
    return None


_OBSTACLE_DETAILS = {
    SaleImportStatus.UNSUPPORTED_QUANTITY: (
        "both order-line and local inventory quantities must equal 1"
    ),
    SaleImportStatus.MISSING_SELLER_REVENUE: (
        "buyer-paid shipping is missing or cannot be attributed to this line"
    ),
}


def import_ebay_sales(orders: list[EbayOrder], store: InventoryStore) -> list[SaleImportResult]:
    """Reconcile and import eligible lines one at a time with explicit outcomes."""
    require_own_records(store)
    reconciled = reconcile_ebay_orders(orders, store.list())
    results = []
    recorded = {
        (sale.external_order_id, sale.external_line_item_id): sale.sale_id
        for sale in store.list_sales()
        if not sale.returned
    }
    direct_statuses = {
        ReconciliationStatus.UNMATCHED: SaleImportStatus.UNMATCHED,
        ReconciliationStatus.MISSING_SKU: SaleImportStatus.MISSING_SKU,
        ReconciliationStatus.AMBIGUOUS: SaleImportStatus.AMBIGUOUS,
    }
    orders_by_id = {order.order_id: order for order in orders}
    for match in reconciled:
        line = match.line_item
        order = orders_by_id[match.order_id]
        if order.canceled:
            known = recorded.get((match.order_id, line.line_item_id))
            found = match.inventory_matches[0] if len(match.inventory_matches) == 1 else None
            results.append(
                SaleImportResult(
                    match.order_id,
                    line.line_item_id,
                    line.sku,
                    SaleImportStatus.CANCELED,
                    found.inventory_id if found else None,
                    still_counts_as=known,
                )
            )
            continue
        if match.status is not ReconciliationStatus.MATCHED:
            results.append(
                SaleImportResult(
                    match.order_id,
                    line.line_item_id,
                    line.sku,
                    direct_statuses[match.status],
                )
            )
            continue
        inventory = match.inventory_matches[0]
        obstacle = import_obstacle(order, line, inventory)
        if obstacle is not None:
            results.append(
                SaleImportResult(
                    match.order_id,
                    line.line_item_id,
                    line.sku,
                    obstacle,
                    inventory.inventory_id,
                    detail=_OBSTACLE_DETAILS.get(obstacle),
                )
            )
            continue
        shipping = shipping_of(order, line)
        assert line.line_item_cost is not None and shipping is not None
        tax = order.pricing.tax
        total = order.pricing.total
        if tax is not None and tax.currency != line.line_item_cost.currency:
            tax = None
        if total is not None and total.currency != line.line_item_cost.currency:
            total = None
        seller_revenue = line.line_item_cost.value + shipping.value
        try:
            sale, created = store.import_sale(
                inventory_id=inventory.inventory_id,
                marketplace="eBay",
                external_order_id=match.order_id,
                external_line_item_id=line.line_item_id,
                marketplace_sku=line.sku or "",
                quantity=line.quantity,
                gross_amount=seller_revenue,
                currency=line.line_item_cost.currency,
                sold_at=match.order_creation_date,
                item_revenue=line.line_item_cost.value,
                buyer_shipping=shipping.value,
                marketplace_tax=tax.value if tax is not None else None,
                checkout_total=total.value if total is not None else None,
            )
        except SaleConflictError as exc:
            results.append(
                SaleImportResult(
                    match.order_id,
                    line.line_item_id,
                    line.sku,
                    SaleImportStatus.CONFLICT,
                    inventory.inventory_id,
                    detail=str(exc),
                )
            )
        except SaleImportError as exc:
            results.append(
                SaleImportResult(
                    match.order_id,
                    line.line_item_id,
                    line.sku,
                    SaleImportStatus.INCOMPATIBLE_INVENTORY,
                    inventory.inventory_id,
                    detail=str(exc),
                )
            )
        else:
            results.append(
                SaleImportResult(
                    match.order_id,
                    line.line_item_id,
                    line.sku,
                    SaleImportStatus.IMPORTED if created else SaleImportStatus.ALREADY_IMPORTED,
                    inventory.inventory_id,
                    sale,
                )
            )
    return results
