"""What an item is: category, specifications, condition, accessories, warranty, serial numbers."""

from __future__ import annotations

from dataclasses import replace

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from hardware.catalog import CATEGORIES, CategorySpec, UnknownCategoryError, category
from inventory.details import (
    CONDITIONS,
    COSMETIC_GRADES,
    WARRANTY_STATUSES,
    ItemDetails,
    ItemDetailsRepository,
    SerialNotFoundError,
    form_fields,
    parse_details,
)
from inventory.store import InventoryRecord, InventoryStore
from web.context import (
    TEXT_FORM_LIMIT_BYTES,
    open_store,
    post_fields,
    redirect,
    submitted_forms,
)
from web.item_page import CORRECTABLE, explain, find_item, item_page

router = APIRouter()


def _spec(key: str) -> CategorySpec:
    try:
        return category(key)
    except UnknownCategoryError:
        return category("general")


def _render(
    request: Request,
    store: InventoryStore,
    record: InventoryRecord,
    values: dict[str, str],
    **context,
):
    return item_page(
        request,
        record,
        "details",
        "details",
        values=values,
        spec=_spec(values.get("category", "")),
        categories=CATEGORIES,
        conditions=CONDITIONS,
        grades=COSMETIC_GRADES,
        warranties=WARRANTY_STATUSES,
        serials=ItemDetailsRepository(store).serials(record.inventory_id),
        **context,
    )


@router.get("/inventory/{inventory_id}/details", response_class=HTMLResponse)
def details_form(request: Request, inventory_id: str, category: str = ""):
    """Show the form. ``category`` previews another category's questions without saving it."""
    store = open_store()
    record = find_item(store, inventory_id)
    details = ItemDetailsRepository(store).get(record.inventory_id) or ItemDetails()
    if category and category != details.category:
        details = replace(details, category=_spec(category).key)
    return _render(request, store, record, form_fields(details))


@router.post("/inventory/{inventory_id}/details")
async def save_details(request: Request, inventory_id: str):
    fields = await post_fields(request, limit=TEXT_FORM_LIMIT_BYTES)
    store = open_store()
    record = find_item(store, inventory_id)
    try:
        changed = ItemDetailsRepository(store).save(record.inventory_id, parse_details(fields))
    except CORRECTABLE as exc:
        return _render(request, store, record, fields, error_message=explain(exc), status_code=400)
    return redirect(
        f"/inventory/{record.inventory_id}",
        message="Details saved." if changed else "Nothing was changed.",
    )


@router.post("/inventory/{inventory_id}/serials")
async def add_serial(request: Request, inventory_id: str):
    fields = await post_fields(request)
    if (earlier := submitted_forms.earlier(fields.get("form_token", ""))) is not None:
        return earlier
    store = open_store()
    record = find_item(store, inventory_id)
    path = f"/inventory/{record.inventory_id}/details#content"
    try:
        serial = ItemDetailsRepository(store).add_serial(
            record.inventory_id, fields.get("serial_number", ""), label=fields.get("label", "")
        )
    except CORRECTABLE as exc:
        # The typed number is not sent back through the address, which browsers remember.
        return redirect(path, error_message=explain(exc))
    return submitted_forms.remember(
        fields.get("form_token", ""),
        redirect(path, message=f"Serial number {serial.masked} saved."),
    )


@router.post("/inventory/{inventory_id}/serials/{serial_key}/show", response_class=HTMLResponse)
async def show_serial(request: Request, inventory_id: str, serial_key: int):
    """Show one full number. It is a form so that the number is never part of an address."""
    await post_fields(request)
    store = open_store()
    record = find_item(store, inventory_id)
    repository = ItemDetailsRepository(store)
    try:
        number = repository.reveal_serial(record.inventory_id, serial_key)
    except SerialNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Serial number not found") from exc
    details = repository.get(record.inventory_id) or ItemDetails()
    return _render(
        request,
        store,
        record,
        form_fields(details),
        shown_key=serial_key,
        shown_number=number,
    )


@router.post("/inventory/{inventory_id}/serials/{serial_key}/remove")
async def remove_serial(request: Request, inventory_id: str, serial_key: int):
    await post_fields(request)
    store = open_store()
    record = find_item(store, inventory_id)
    path = f"/inventory/{record.inventory_id}/details#content"
    try:
        ItemDetailsRepository(store).remove_serial(record.inventory_id, serial_key)
    except CORRECTABLE as exc:
        return redirect(path, error_message=explain(exc))
    return redirect(path, message="Serial number removed.")
