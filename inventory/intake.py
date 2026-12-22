"""Record a purchase in one step: the item, what it cost, what it is, and where it came from.

Everything is stored in one transaction, so a mistake in one answer never leaves half an item
behind. The source, the date and the price may be unknown. They then stay unknown until somebody
enters them, and every figure that needs them says so.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal

from inventory.amounts import clean_text, parse_day
from inventory.costs import PurchaseCosts, parse_purchase_costs, write_purchase_costs
from inventory.details import ItemDetails, parse_details, write_details
from inventory.errors import InventoryValidationError
from inventory.store import InventoryRecord, InventoryStore
from research.buying_plan import start_pricing
from research.prospects import mark_bought

TITLE_MAX = 300
SOURCE_MAX = 200
NOTES_MAX = 5_000
QUANTITY_MAX = 9_999


@dataclass(frozen=True)
class NewItem:
    """One purchase as it was entered. ``None`` and empty text mean not recorded."""

    title: str
    source: str = ""
    acquired_on: str | None = None
    costs: PurchaseCosts = PurchaseCosts(price_cents=None)
    quantity: int = 1
    notes: str = ""
    marketplace: str | None = None  # where the seller listed it, if it was a marketplace
    marketplace_item_id: str | None = None
    marketplace_sku: str | None = None
    details: ItemDetails = field(default_factory=ItemDetails)


def parse_new_item(fields: Mapping[str, str], *, now: str | None = None) -> NewItem:
    """Read a submitted form. ``now`` is a UTC timestamp, and later purchase dates are refused.

    The price is taken as the price alone unless ``all_in`` is ``"yes"``, so tax and shipping that
    were not entered are reported as unknown instead of being assumed to be zero.
    """
    title = clean_text(fields.get("title"), "title", TITLE_MAX)
    if not title:
        raise InventoryValidationError("title is required")
    return NewItem(
        title=title,
        source=clean_text(fields.get("source"), "where you bought it", SOURCE_MAX),
        acquired_on=parse_day(fields.get("acquired_on"), "purchase date", now=now, required=False),
        costs=parse_purchase_costs(
            price=fields.get("price"),
            all_in=fields.get("all_in", "").strip() == "yes",
            tax=fields.get("tax"),
            shipping=fields.get("shipping"),
        ),
        quantity=parse_quantity(fields.get("quantity")),
        notes=clean_text(fields.get("notes"), "notes", NOTES_MAX, multiline=True),
        details=parse_details(fields),
    )


def parse_quantity(value: str | None) -> int:
    """Return a whole number of units. A blank means one."""
    text = (value or "").strip() or "1"
    if not (text.isascii() and text.isdecimal()) or not 1 <= int(text) <= QUANTITY_MAX:
        raise InventoryValidationError(
            f"quantity must be a whole number from 1 to {QUANTITY_MAX:,}"
        )
    return int(text)


def add_item(
    store: InventoryStore, item: NewItem, *, prospect_id: str | None = None
) -> InventoryRecord:
    """Store one purchase.

    A prospect it came from is marked as bought. Its research, and what was planned for selling it,
    move to the item.
    """
    cents = item.costs.price_cents
    prospect = prospect_id.strip().upper() if prospect_id else None
    with store.transaction() as connection:
        at = store.now()
        inventory_id, internal_id = store.insert_item(
            connection,
            title=item.title,
            source=item.source or None,
            acquired_at=item.acquired_on,
            acquisition_cost=None if cents is None else Decimal(cents).scaleb(-2),
            quantity=item.quantity,
            notes=item.notes,
            marketplace=item.marketplace,
            marketplace_item_id=item.marketplace_item_id,
            marketplace_sku=item.marketplace_sku,
            summary=f"Added to inventory{f' from {prospect}' if prospect else ''}",
            subject_id=prospect,
        )
        write_purchase_costs(connection, internal_id, item.costs, at=at)
        if item.details != ItemDetails():
            write_details(connection, internal_id, item.details, at=at)
        if prospect:
            mark_bought(connection, prospect, inventory_internal_id=internal_id, at=at)
            start_pricing(connection, prospect, inventory_internal_id=internal_id, at=at)
    return store.get(inventory_id)
