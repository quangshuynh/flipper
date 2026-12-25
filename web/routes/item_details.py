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
from marketplace.listing_texts import ListingTexts
from web.context import (
    open_store,
    post_fields,
    redirect,
    submitted_forms,
)
from web.edits import EditForm
from web.item_page import CORRECTABLE, RecordKey, explain, find_item, item_page

router = APIRouter()


def _spec(key: str) -> CategorySpec:
    try:
        return category(key)
    except UnknownCategoryError:
        return category("general")


def _form(details: ItemDetails, sent: dict[str, str] | None) -> EditForm:
    return EditForm("details", form_fields(details), sent)


def _render(
    request: Request,
    store: InventoryStore,
    record: InventoryRecord,
    *,
    sent: dict[str, str] | None = None,
    asked: str = "",
    offered: str = "",
    **context,
):
    """Render the form. ``sent`` came back.

    ``asked`` is another category to preview, and ``offered`` a condition for an item that has none.
    """
    details = ItemDetailsRepository(store).get(record.inventory_id) or ItemDetails()
    form = _form(details, sent)
    shown = details
    if asked and asked != details.category:
        shown = replace(shown, category=_spec(asked).key)
    if details.condition is None and offered in CONDITIONS:
        shown = replace(shown, condition=offered)
    values = form.values if shown is details else form_fields(shown)
    return item_page(
        request,
        record,
        "details",
        "details",
        values=values,
        edits={form.scope: form},
        spec=_spec(values.get("category", "")),
        categories=CATEGORIES,
        category_names=[(entry.key, entry.label) for entry in CATEGORIES],
        conditions=CONDITIONS,
        grades=COSMETIC_GRADES,
        warranties=WARRANTY_STATUSES,
        serials=ItemDetailsRepository(store).serials(record.inventory_id),
        earlier_condition=ListingTexts(store).earlier_condition(record.inventory_id),
        **context,
    )


@router.get("/inventory/{inventory_id}/details", response_class=HTMLResponse)
def details_form(request: Request, inventory_id: str, category: str = "", condition: str = ""):
    """Show the form, and save nothing.

    ``category`` previews another category's questions, and ``condition`` fills in a condition that
    the item does not have yet.
    """
    store = open_store()
    record = find_item(store, inventory_id)
    return _render(request, store, record, asked=category, offered=condition)


@router.post("/inventory/{inventory_id}/details")
async def save_details(request: Request, inventory_id: str):
    fields = await post_fields(request)
    store = open_store()
    record = find_item(store, inventory_id)
    repository = ItemDetailsRepository(store)
    try:
        _form(repository.get(record.inventory_id) or ItemDetails(), fields).check()
        changed = repository.save(record.inventory_id, parse_details(fields))
    except CORRECTABLE as exc:
        return _render(
            request, store, record, sent=fields, error_message=explain(exc), status_code=400
        )
    return redirect(
        f"/inventory/{record.inventory_id}",
        message="Details saved." if changed else "Nothing was changed.",
    )


@router.post("/inventory/{inventory_id}/serials")
async def add_serial(request: Request, inventory_id: str):
    fields = await post_fields(request)
    if (earlier := submitted_forms.earlier(fields)) is not None:
        return earlier
    store = open_store()
    record = find_item(store, inventory_id)
    path = f"/inventory/{record.inventory_id}/details#content"
    try:
        serial = ItemDetailsRepository(store).add_serial(
            record.inventory_id, fields.get("serial_number", ""), label=fields.get("label", "")
        )
    except CORRECTABLE as exc:
        # The page itself shows what was typed. An address with it would stay in the browser.
        return _render(
            request,
            store,
            record,
            serial=fields,
            problems={"serial": explain(exc)},
            status_code=400,
        )
    return submitted_forms.remember(
        fields,
        redirect(path, message=f"Serial number {serial.masked} saved."),
    )


@router.post("/inventory/{inventory_id}/serials/{serial_key}/show", response_class=HTMLResponse)
async def show_serial(request: Request, inventory_id: str, serial_key: RecordKey):
    """Show one full number. It is a form so that the number is never part of an address."""
    await post_fields(request)
    store = open_store()
    record = find_item(store, inventory_id)
    try:
        number = ItemDetailsRepository(store).reveal_serial(record.inventory_id, serial_key)
    except SerialNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Serial number not found") from exc
    return _render(request, store, record, shown_key=serial_key, shown_number=number)


@router.post("/inventory/{inventory_id}/serials/{serial_key}/remove")
async def remove_serial(request: Request, inventory_id: str, serial_key: RecordKey):
    await post_fields(request)
    store = open_store()
    record = find_item(store, inventory_id)
    path = f"/inventory/{record.inventory_id}/details#content"
    try:
        ItemDetailsRepository(store).remove_serial(record.inventory_id, serial_key)
    except CORRECTABLE as exc:
        return redirect(path, error_message=explain(exc))
    return redirect(path, message="Serial number removed.")
