"""Record a purchase in one step: the item, what it cost, what it is, and where it came from.

Everything is stored in one transaction, so a mistake in one answer never leaves half an item
behind. The source, the date and the price may be unknown. They then stay unknown until somebody
enters them, and every figure that needs them says so.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal

from inventory.amounts import clean_text, parse_day, parse_usd
from inventory.costs import PurchaseCosts, parse_purchase_costs, write_purchase_costs
from inventory.details import ItemDetails, parse_details, write_details
from inventory.errors import InventoryValidationError
from inventory.store import InventoryRecord, InventoryStore
from research.buying_plan import start_pricing
from research.prospects import mark_bought, unbought_prospect_row

TITLE_MAX = 300
SOURCE_MAX = 200
NOTES_MAX = 5_000
QUANTITY_MAX = 9_999
MARKETPLACE_MAX = 100
LISTING_ID_MAX = 200
# Whose a listing ID or a SKU is when nobody says so.
LINKED_MARKETPLACE = "eBay"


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
    return NewItem(
        title=_title(fields.get("title")),
        source=_source(fields.get("source")),
        acquired_on=_purchase_date(fields.get("acquired_on"), now),
        costs=parse_purchase_costs(
            price=fields.get("price"),
            all_in=fields.get("all_in", "").strip() == "yes",
            tax=fields.get("tax"),
            shipping=fields.get("shipping"),
        ),
        quantity=parse_quantity(fields.get("quantity")),
        notes=_notes(fields.get("notes")),
        details=parse_details(fields),
    )


@dataclass(frozen=True)
class Purchase:
    """What somebody knows about buying an item that a listing describes. ``None`` is unknown."""

    source: str | None
    acquired_on: str | None
    cost: Decimal | None
    notes: str


def parse_purchase(
    *,
    source: str | None,
    acquired_on: str | None,
    cost: str | Decimal | None,
    notes: str = "",
    now: str | None = None,
) -> Purchase:
    """Read a purchase with the rules of :func:`parse_new_item`. ``cost`` is the whole of it."""
    cents = parse_usd(cost, "what you paid in total")
    return Purchase(
        source=_source(source) or None,
        acquired_on=_purchase_date(acquired_on, now),
        cost=None if cents is None else Decimal(cents).scaleb(-2),
        notes=_notes(notes),
    )


def parse_item_changes(
    fields: Mapping[str, str | None], item: InventoryRecord, *, now: str | None = None
) -> dict[str, object]:
    """Read corrections with the rules of :func:`parse_new_item`, for ``InventoryStore.update``.

    A field that is missing is left alone, and so is one that says what is recorded already: an
    older record can hold a longer text than Flipper takes today, and must stay correctable. A
    blank makes the source, the date, and the listing fields unknown again.
    """
    readers: dict[str, Callable[[str], object]] = {
        "title": _title,
        "source": lambda text: _source(text) or None,
        "acquired_at": lambda text: _purchase_date(text, now),
        "quantity": parse_quantity,
        "notes": _notes,
        "marketplace": lambda text: clean_text(text, "marketplace", MARKETPLACE_MAX) or None,
        "marketplace_item_id": lambda text: clean_text(text, "listing ID", LISTING_ID_MAX) or None,
        "marketplace_sku": lambda text: clean_text(text, "SKU", LISTING_ID_MAX) or None,
    }
    changes = {}
    for name, read in readers.items():
        entered = fields.get(name)
        if entered is None:
            continue
        # A browser sends the line breaks of a text in the form that Windows uses.
        if entered.replace("\r\n", "\n").strip() != str(getattr(item, name) or ""):
            changes[name] = read(entered)
    _name_the_marketplace(changes, item)
    return changes


def _name_the_marketplace(changes: dict[str, object], item: InventoryRecord) -> None:
    """Let a listing ID or a SKU that is entered without a marketplace be one on eBay.

    Flipper reads no other marketplace, and a number of none ties the item to nothing. A record can
    have such a number already. That does not stop the correction of anything else.
    """
    numbers = ("marketplace_item_id", "marketplace_sku")
    if changes.get("marketplace", item.marketplace):
        return
    if "marketplace" in changes and any(changes.get(one, getattr(item, one)) for one in numbers):
        raise InventoryValidationError(
            "clear the listing ID and the SKU too, or name their marketplace"
        )
    if any(changes.get(one) for one in numbers):
        changes["marketplace"] = LINKED_MARKETPLACE


def _title(value: str | None) -> str:
    title = clean_text(value, "title", TITLE_MAX)
    if not title:
        raise InventoryValidationError("title is required")
    return title


def _source(value: str | None) -> str:
    return clean_text(value, "where you bought it", SOURCE_MAX)


def _purchase_date(value: str | None, now: str | None) -> str | None:
    return parse_day(value, "purchase date", now=now, required=False)


def _notes(value: str | None) -> str:
    return clean_text(value, "notes", NOTES_MAX, multiline=True)


def parse_quantity(value: str | None) -> int:
    """Return a whole number of units. A blank means one."""
    text = (value or "").strip() or "1"
    is_number = text.isascii() and text.isdecimal() and len(text) < 10
    if not is_number or not 1 <= int(text) <= QUANTITY_MAX:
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
    with store.transaction() as connection:
        at = store.now()
        prospect = (
            unbought_prospect_row(connection, prospect_id)["prospect_id"] if prospect_id else None
        )
        inventory_id, internal_id = store.insert_item(
            connection,
            title=item.title,
            source=item.source or None,
            acquired_at=item.acquired_on,
            acquisition_cost=None if cents is None else Decimal(cents).scaleb(-2),
            quantity=item.quantity,
            notes=item.notes,
            marketplace=item.marketplace
            or (LINKED_MARKETPLACE if item.marketplace_item_id or item.marketplace_sku else None),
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
