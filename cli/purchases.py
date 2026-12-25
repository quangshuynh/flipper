"""Commands that put an item into stock: one typed in, or a possible purchase that was bought."""

from __future__ import annotations

import argparse
from dataclasses import replace

from cli.common import (
    add_command,
    day_or_today,
    heading,
    print_cost_so_far,
    print_unknown,
    print_wrapped,
    typed,
)
from cli.research import asking_price
from deals.models import SourceIdentity
from inventory.details import CONDITIONS
from inventory.intake import NewItem, add_item, parse_new_item
from inventory.store import InventoryRecord, InventoryStore
from research.buying_plan import BuyingPlans
from research.evidence import Comparables
from research.prospects import PROSPECT_SOURCES, ProspectRecord, Prospects


def add_new_item_command(inventory) -> None:
    """Add ``inventory add``. It is separate because it comes first in the help of its group."""
    add = add_command(
        inventory,
        "add",
        _add,
        "record an acquired item",
        more="What you leave out stays unknown until you enter it.",
    )
    add.add_argument("--title", required=True, help="what it is, such as Ryzen 7 7700X")
    add.add_argument("--source", help="where you bought it")
    add.add_argument(
        "--acquired-at", "--date", metavar="DATE", help="day you bought it (YYYY-MM-DD)"
    )
    _add_purchase_options(add, cost_required=False)
    add_listing_link_options(add)


def add_listing_link_options(parser: argparse.ArgumentParser) -> None:
    """Add what ties an item to a listing on eBay. ``inventory update`` takes the same."""
    parser.add_argument("--marketplace", help="where the listing below is (default ebay)")
    parser.add_argument("--marketplace-item-id", help="number of that listing")
    parser.add_argument(
        "--marketplace-sku", help="its SKU, which ties an order on eBay to this item"
    )


def add_buy_command(prospects) -> None:
    buy = add_command(
        prospects,
        "buy",
        _buy,
        "record that you bought it, as a new inventory item",
        more="The prices you found move to the item. From a plan in US dollars it takes over the "
        "fees you chose, the shipping you pay, other selling costs, and what you want to earn. "
        "Title, category, source, condition, and notes are taken over unless you name others. If "
        "it was a mistake, archive the item as entered_in_error, and watch the purchase again.",
    )
    buy.add_argument("prospect_id")
    buy.add_argument("--title", help="what it is")
    buy.add_argument("--source", help="where you bought it")
    buy.add_argument(
        "--acquired-at",
        "--date",
        metavar="DATE",
        help="day you bought it (YYYY-MM-DD, default today)",
    )
    _add_purchase_options(buy, cost_required=True)
    buy.set_defaults(notes=None)


def _add_purchase_options(parser: argparse.ArgumentParser, *, cost_required: bool) -> None:
    parser.add_argument(
        "--cost",
        required=cost_required,
        help="what you paid in USD. It covers everything, unless --tax or --inbound-shipping is "
        "given too: then it is the price without them",
    )
    parser.add_argument("--tax", help="purchase tax on top of --cost")
    parser.add_argument("--inbound-shipping", help="shipping you paid on top of --cost")
    parser.add_argument("--quantity", help="how many of them (default 1)")
    parser.add_argument("--category", help="see: inventory categories")
    parser.add_argument("--condition", help=", ".join(CONDITIONS))
    parser.add_argument("--notes", default="", help="notes for yourself")


def _new_item(store: InventoryStore, args: argparse.Namespace, **chosen: str | None) -> NewItem:
    """Read the options as the form for a new item. ``chosen`` holds the answers with a default."""
    itemized = args.tax is not None or args.inbound_shipping is not None
    return parse_new_item(
        {
            "title": args.title,
            "source": typed(args.source),
            "acquired_on": typed(args.acquired_at),
            "price": typed(args.cost),
            "all_in": "" if itemized else "yes",
            "tax": typed(args.tax),
            "shipping": typed(args.inbound_shipping),
            "quantity": args.quantity or "",
            "notes": args.notes,
            "category": typed(args.category),
            "condition": typed(args.condition),
            **chosen,
        },
        now=store.now(),
    )


def _add(store: InventoryStore, args: argparse.Namespace) -> None:
    item = replace(
        _new_item(store, args),
        marketplace=args.marketplace,
        marketplace_item_id=args.marketplace_item_id,
        marketplace_sku=args.marketplace_sku,
    )
    record = add_item(store, item)
    print(f"Created inventory item {record.inventory_id}")
    print_unknown((*_unknown_origin(record), *record.cost_basis.missing))


def _unknown_origin(record: InventoryRecord) -> tuple[str, ...]:
    facts = (("source", record.source), ("purchase date", record.acquired_at))
    return tuple(name for name, value in facts if not value)


def _known_source(prospect: ProspectRecord) -> str:
    source = prospect.fields["source"]
    return "" if source == SourceIdentity.OTHER.value else PROSPECT_SOURCES[source]


def _said_by_the_seller(prospect: ProspectRecord) -> str:
    """The notes that the form for a new item starts with in the browser."""
    notes, url = prospect.fields["notes"], prospect.fields["source_url"]
    return "\n".join(filter(None, (notes, f"Source URL: {url}" if url else "")))


def _buy(store: InventoryStore, args: argparse.Namespace) -> None:
    prospect = Prospects(store).get(args.prospect_id)
    condition = prospect.fields["condition"] if args.condition is None else args.condition
    item = _new_item(
        store,
        args,
        title=prospect.title if args.title is None else args.title,
        source=_known_source(prospect) if args.source is None else typed(args.source),
        acquired_on=typed(day_or_today(args.acquired_at)),
        category=prospect.item_category if args.category is None else typed(args.category),
        condition=typed(condition),
        notes=_said_by_the_seller(prospect) if args.notes is None else args.notes,
    )
    record = add_item(store, item, prospect_id=prospect.prospect_id)
    print(f"Bought {prospect.prospect_id} as {heading(record)}")
    print(f"Acquired on: {record.acquired_at or 'unknown'}")
    print(f"Asking price: {asking_price(prospect)}")
    print_cost_so_far(record)
    plan = BuyingPlans(store).get(prospect.prospect_id)
    if plan.extras:
        print_wrapped(
            f"You planned {plan.extras}. This is not copied. Enter what you really spent with "
            "inventory travel and inventory expense add."
        )
    if moved := Comparables(store).list(record.inventory_id):
        print(f"Prices moved to {record.inventory_id}: {len(moved)}")
    if plan.taken_over:
        print_wrapped(f"Taken over from your plan: {', '.join(plan.taken_over)}")
