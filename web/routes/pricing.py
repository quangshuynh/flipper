"""What to ask for an item: its cost, the owner's assumptions, and what each price would leave."""

from __future__ import annotations

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, Response

from inventory.amounts import parse_usd
from inventory.store import InventoryRecord, InventoryStore
from marketplace.fee_profiles import FeeProfiles
from marketplace.listings import MarketplaceListings
from marketplace.offers import Offers
from marketplace.price_ladder import price_ladder
from marketplace.pricing import ItemPricing, PricingPlan, parse_pricing, pricing_fields
from reports.item_sales import load_item_sales
from research.values import ItemValues
from web.context import open_store, post_fields, redirect
from web.edits import EditForm
from web.fee_choices import fee_choices, own_fees
from web.item_page import CORRECTABLE, IN_STOCK, explain, find_item, item_page, refusals

router = APIRouter()


def _form(plan: PricingPlan, sent: dict[str, str] | None) -> EditForm:
    return EditForm("plan", pricing_fields(plan.inputs), sent)


def _show(
    request: Request,
    store: InventoryStore,
    record: InventoryRecord,
    *,
    tried: str = "",
    fields: dict[str, str] | None = None,
    problems: dict[str, str] | None = None,
    **context,
) -> Response:
    in_stock = record.status in IN_STOCK
    plan = ItemPricing(store).plan(record.inventory_id)
    value = ItemValues(store).current(record.inventory_id)
    why_no_value = ItemValues(store).why_none(record.inventory_id) if in_stock else ""
    profiles = FeeProfiles(store)
    try:
        tried_cents = parse_usd(tried, "price to try")
    except CORRECTABLE as exc:
        tried_cents = None
        context |= {"error_message": explain(exc), "status_code": 400}
    form = _form(plan, fields)
    return item_page(
        request,
        record,
        "pricing",
        "pricing",
        plan=plan,
        value=value,
        why_no_value=why_no_value,
        ladder=price_ladder(
            plan,
            value=value,
            why_no_value=why_no_value,
            listings=MarketplaceListings(store).list(record.inventory_id) if in_stock else (),
            offers=Offers(store).list(record.inventory_id) if in_stock else (),
            tried=tried_cents,
            profiles=profiles.list(),
        ),
        fee_choices=fee_choices(profiles),
        fields=form.values,
        edits={form.scope: form},
        tried=tried,
        has_sale=load_item_sales(store, record).current is not None,
        **refusals(problems, plan=in_stock),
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
    pricing = ItemPricing(store)
    try:
        _form(pricing.plan(record.inventory_id), fields).check()
        form, copied = own_fees(
            FeeProfiles(store), fields, parse_pricing, can_change=record.status in IN_STOCK
        )
        pricing.save(record.inventory_id, parse_pricing(form))
    except CORRECTABLE as exc:
        problems = {"plan": explain(exc)}
        return _show(request, store, record, fields=fields, problems=problems, status_code=400)
    page = f"/inventory/{record.inventory_id}/pricing#content"
    return redirect(page, message=f"Pricing saved.{copied}")
