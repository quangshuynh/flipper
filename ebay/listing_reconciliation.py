"""Deterministic reconciliation of active listings to local Q inventory."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from enum import Enum

from ebay.listings import EbayActiveListing
from inventory.store import InventoryRecord, q_number_value


class ListingReconciliationState(str, Enum):
    MATCHED = "MATCHED"
    MISSING_LOCAL = "MISSING_LOCAL"
    MISSING_SKU = "MISSING_SKU"
    INVALID_SKU = "INVALID_SKU"
    CONFLICT = "CONFLICT"


@dataclass(frozen=True)
class ListingReconciliation:
    listing: EbayActiveListing
    state: ListingReconciliationState
    inventory: InventoryRecord | None = None
    reason: str | None = None


def reconcile_active_listings(
    listings: list[EbayActiveListing], inventory: list[InventoryRecord]
) -> list[ListingReconciliation]:
    """Match only exact Q-number SKUs and durable eBay identifiers."""
    by_q = {item.inventory_id: item for item in inventory}
    sku_counts = Counter(listing.sku for listing in listings if listing.sku)
    id_counts = Counter(listing.item_id for listing in listings)
    by_item_id: dict[str, list[InventoryRecord]] = {}
    for item in inventory:
        if item.ebay_listing_id:
            by_item_id.setdefault(item.ebay_listing_id, []).append(item)

    results = []
    for listing in listings:
        if listing.sku is None:
            results.append(ListingReconciliation(listing, ListingReconciliationState.MISSING_SKU))
            continue
        if q_number_value(listing.sku) is None:
            results.append(ListingReconciliation(listing, ListingReconciliationState.INVALID_SKU))
            continue
        item = by_q.get(listing.sku)
        if sku_counts[listing.sku] > 1 or id_counts[listing.item_id] > 1:
            results.append(
                ListingReconciliation(
                    listing,
                    ListingReconciliationState.CONFLICT,
                    item,
                    f"More than one active listing has the custom label {listing.sku}. Give each "
                    "item its own.",
                )
            )
            continue
        linked = by_item_id.get(listing.item_id, [])
        if item is None:
            reason = _linked_elsewhere(linked, listing.sku) if linked else None
            state = (
                ListingReconciliationState.CONFLICT
                if linked
                else ListingReconciliationState.MISSING_LOCAL
            )
            results.append(ListingReconciliation(listing, state, reason=reason))
            continue
        others = [other for other in linked if other.inventory_id != item.inventory_id]
        reason = _disagreement(item, listing, others)
        state = (
            ListingReconciliationState.CONFLICT if reason else ListingReconciliationState.MATCHED
        )
        results.append(ListingReconciliation(listing, state, item, reason))
    return results


def _linked_elsewhere(others: list[InventoryRecord], sku: str) -> str:
    return f"This listing is linked to {others[0].inventory_id}, but its custom label says {sku}."


def _disagreement(
    item: InventoryRecord, listing: EbayActiveListing, others: list[InventoryRecord]
) -> str | None:
    """What Flipper knows that contradicts the listing's custom label, and how to correct it."""
    number = item.inventory_id
    if item.status in {"sold", "archived"}:
        return (
            f"{number} is {item.status} in Flipper, but this listing is still active. End it on "
            f"eBay, or correct {number}."
        )
    if others:
        return _linked_elsewhere(others, number)
    if item.marketplace is not None and item.marketplace.casefold() != "ebay":
        return (
            f"{number} is linked to {item.marketplace}, not to eBay. Clear or correct the link on "
            "its Edit page."
        )
    if item.marketplace_sku is not None and item.marketplace_sku != listing.sku:
        return (
            f"{number} is stored with the SKU {item.marketplace_sku}. Correct it on its Edit page."
        )
    if item.ebay_listing_id is not None and item.ebay_listing_id != listing.item_id:
        return (
            f"{number} is linked to eBay listing {item.ebay_listing_id}. If this one replaced it, "
            "correct the listing ID on its Edit page."
        )
    return None


def summarize(results: list[ListingReconciliation]) -> dict[ListingReconciliationState, int]:
    counts = Counter(result.state for result in results)
    return {state: counts[state] for state in ListingReconciliationState}
