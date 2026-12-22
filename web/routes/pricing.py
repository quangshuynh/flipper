"""What to ask for an item: its cost, the owner's assumptions, and what each price would leave."""

from __future__ import annotations

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, Response

from inventory.amounts import parse_usd
from inventory.store import InventoryRecord, InventoryStore
from marketplace.fee_profiles import FeeProfiles
from marketplace.listings import MarketplaceListings
from marketplace.offers import Offers
from marketplace.pricing import ItemPricing, parse_pricing, pricing_fields
from research.values import ItemValues
from web.context import open_store, post_fields, redirect
from web.item_page import CORRECTABLE, IN_STOCK, explain, find_item, item_page
from web.price_ladder import price_ladder

router = APIRouter()

PUBLISHED = "published:"  # marks a choice that becomes one of the owner's profiles when saved


def fee_choices(profiles: FeeProfiles) -> list[tuple[str, str]]:
    """The owner's profiles first, then published fees that are copied once they are chosen."""
    return [
        *((str(profile.internal_id), profile.name) for profile in profiles.list()),
        *(
            (f"{PUBLISHED}{preset.key}", f"{preset.name} (published fees)")
            for preset in profiles.unused_presets()
        ),
    ]


def _show(
    request: Request,
    store: InventoryStore,
    record: InventoryRecord,
    *,
    tried: str = "",
    fields: dict[str, str] | None = None,
    **context,
) -> Response:
    plan = ItemPricing(store).plan(record.inventory_id)
    value = ItemValues(store).current(record.inventory_id)
    profiles = FeeProfiles(store)
    try:
        tried_cents = parse_usd(tried, "price to try")
    except CORRECTABLE as exc:
        tried_cents = None
        context |= {"error_message": explain(exc), "status_code": 400}
    in_stock = record.status in IN_STOCK
    return item_page(
        request,
        record,
        "pricing",
        "pricing",
        plan=plan,
        value=value,
        ladder=price_ladder(
            plan,
            value=value,
            listings=MarketplaceListings(store).list(record.inventory_id) if in_stock else (),
            offers=Offers(store).list(record.inventory_id) if in_stock else (),
            tried=tried_cents,
            profiles=profiles.list(),
        ),
        fee_choices=fee_choices(profiles),
        fields=fields or pricing_fields(plan.inputs),
        tried=tried,
        **context,
    )


@router.get("/inventory/{inventory_id}/pricing", response_class=HTMLResponse)
def pricing_page(request: Request, inventory_id: str, tried: str = Query("", alias="try")):
    store = open_store()
    return _show(request, store, find_item(store, inventory_id), tried=tried)


@router.post("/inventory/{inventory_id}/pricing")
async def save_pricing(request: Request, inventory_id: str):
    fields = await post_fields(request)
    store = open_store()
    record = find_item(store, inventory_id)
    page = f"/inventory/{record.inventory_id}/pricing"
    chosen = fields.get("fee_profile", "")
    message = "Pricing saved."
    try:
        if chosen.startswith(PUBLISHED):
            # Everything else is checked first, so that a mistake leaves no unused profile behind.
            fields["fee_profile"] = ""
            parse_pricing(fields)
            if record.status in IN_STOCK:
                profile = FeeProfiles(store).from_preset(chosen.removeprefix(PUBLISHED))
                fields["fee_profile"] = str(profile.internal_id)
                message += f" {profile.name} is now one of your fee profiles."
        ItemPricing(store).save(record.inventory_id, parse_pricing(fields))
    except CORRECTABLE as exc:
        fields["fee_profile"] = chosen
        return _show(
            request, store, record, fields=fields, error_message=explain(exc), status_code=400
        )
    return redirect(page, message=message)
