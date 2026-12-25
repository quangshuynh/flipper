"""What an item is worth: prices of similar ones, the estimate from them, and the value to keep."""

from __future__ import annotations

from dataclasses import replace
from functools import partial

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from inventory.amounts import format_money
from inventory.details import ItemDetailsRepository
from inventory.errors import InventoryValidationError
from inventory.store import InventoryRecord, InventoryStore
from marketplace.listings import MarketplaceListings
from marketplace.pricing import ItemPricing
from reports.portfolio import STALE_VALUE_DAYS
from research.comparable_import import template_csv
from research.evidence import Comparables
from research.links import search_name
from research.values import FROM_COMPARABLES, ItemValues, ValueRecord, current_of
from web import evidence
from web.context import local_today, open_store, post_fields, redirect, submitted_forms, today
from web.edits import EditForm
from web.item_page import CORRECTABLE, IN_STOCK, explain, find_item, item_page, refusals
from web.price_chart import Mark, asked

router = APIRouter()


def _subject(store: InventoryStore, record: InventoryRecord) -> evidence.Subject:
    details = ItemDetailsRepository(store).get(record.inventory_id)
    return evidence.Subject(
        number=record.inventory_id,
        page=f"/inventory/{record.inventory_id}/research",
        name=search_name(record.title, details),
        condition=None if details is None else details.condition,
    )


def _marks(store: InventoryStore, record: InventoryRecord) -> tuple[Mark, ...]:
    """What the item cost and what is asked for it, as far as either is known."""
    marks = []
    basis = record.cost_basis
    if basis.recorded is not None:
        paid = "It cost you at least" if basis.missing else "It cost you"
        marks.append(Mark(paid, int(basis.recorded * 100)))
    if record.status not in IN_STOCK:
        return tuple(marks)
    listings = MarketplaceListings(store).list(record.inventory_id, active_only=True)
    planned = ItemPricing(store).inputs(record.inventory_id)
    if listings:
        listed = listings[0]
        marks.append(asked("You ask", listed.asking_price_cents, listed.buyer_shipping_cents))
    elif (price := planned.asking_price_cents) is not None:
        marks.append(asked("You plan to ask", price, planned.buyer_shipping_cents))
    return tuple(marks)


def _show(
    request: Request,
    store: InventoryStore,
    record: InventoryRecord,
    *,
    query: str = "",
    added: str = "",
    problems: dict[str, str] | None = None,
    **context,
) -> Response:
    in_stock = record.status in IN_STOCK
    subject = replace(_subject(store, record), marks=_marks(store, record))
    records = Comparables(store).list(record.inventory_id)
    found = evidence.evidence(records, subject, query=query, added=added)
    values = ItemValues(store).history(record.inventory_id)
    value = current_of(values)
    estimate = found["estimate"]
    cost = record.cost_basis.recorded
    return item_page(
        request,
        record,
        "research",
        "research",
        value=value,
        why_no_value=ItemValues(store).why_none(record.inventory_id),
        earlier_values=[old for old in values if old != value],
        value_is_stale=(value is not None and (today() - value.valued_on).days > STALE_VALUE_DAYS),
        # Adopting the same estimate again on the same day would only repeat it.
        is_current=(
            value is not None
            and value.basis == FROM_COMPARABLES
            and value.value_cents == estimate.value_cents
            and value.valued_on >= local_today()
        ),
        gain=None if value is None or cost is None else value.value_cents - int(cost * 100),
        **{
            **found,
            "price": {"observed_date": local_today().isoformat()},
            "pasted": {"observed_date": local_today().isoformat()},
            "own": {"valued_on": local_today().isoformat()},
            "import_problems": (),
            "import_omitted": 0,
            **refusals(problems, own=in_stock, add=in_stock, paste=in_stock),
            **context,
        },
    )


@router.get("/inventory/{inventory_id}/research", response_class=HTMLResponse)
def research_page(request: Request, inventory_id: str, q: str = "", added: str = ""):
    store = open_store()
    return _show(request, store, find_item(store, inventory_id), query=q, added=added)


@router.get("/research/prices-template.csv")
def prices_template():
    """An empty spreadsheet with the columns that the import reads."""
    return Response(
        template_csv(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="flipper-prices.csv"'},
    )


@router.post("/inventory/{inventory_id}/research/comparables")
async def add_price(request: Request, inventory_id: str):
    store = open_store()
    record = find_item(store, inventory_id)
    return await evidence.add_price(
        request,
        store,
        _subject(store, record),
        lambda **context: _show(request, store, record, **context),
    )


@router.post("/inventory/{inventory_id}/research/comparables/import")
async def import_prices(request: Request, inventory_id: str):
    store = open_store()
    record = find_item(store, inventory_id)
    return await evidence.import_prices(
        request,
        store,
        _subject(store, record),
        lambda **context: _show(request, store, record, **context),
    )


def _show_price(
    request: Request, record: InventoryRecord, comparable_id: str, form: EditForm, **context
) -> Response:
    return item_page(
        request,
        record,
        "research",
        "comparable",
        prices_page=f"/inventory/{record.inventory_id}/research",
        comparable_id=comparable_id,
        price=form.values,
        edits={form.scope: form},
        **evidence.choices(),
        **context,
    )


@router.get(
    "/inventory/{inventory_id}/research/comparables/{comparable_id}", response_class=HTMLResponse
)
def price_page(request: Request, inventory_id: str, comparable_id: str):
    store = open_store()
    record = find_item(store, inventory_id)
    found = evidence.own_price(store, _subject(store, record), comparable_id)
    return _show_price(request, record, found.comparable_id, evidence.price_form(found))


@router.post("/inventory/{inventory_id}/research/comparables/{comparable_id}/edit")
async def save_price(request: Request, inventory_id: str, comparable_id: str):
    store = open_store()
    record = find_item(store, inventory_id)
    return await evidence.save_price(
        request,
        store,
        _subject(store, record),
        comparable_id,
        partial(_show_price, request, record, comparable_id),
    )


@router.post("/inventory/{inventory_id}/research/comparables/{comparable_id}/leave-out")
async def leave_out_price(request: Request, inventory_id: str, comparable_id: str):
    store = open_store()
    subject = _subject(store, find_item(store, inventory_id))
    return await evidence.leave_out(request, store, subject, comparable_id, True)


@router.post("/inventory/{inventory_id}/research/comparables/{comparable_id}/count-again")
async def count_price_again(request: Request, inventory_id: str, comparable_id: str):
    store = open_store()
    subject = _subject(store, find_item(store, inventory_id))
    return await evidence.leave_out(request, store, subject, comparable_id, False)


@router.post("/inventory/{inventory_id}/research/comparables/{comparable_id}/remove")
async def remove_price(request: Request, inventory_id: str, comparable_id: str):
    store = open_store()
    subject = _subject(store, find_item(store, inventory_id))
    return await evidence.remove_price(request, store, subject, comparable_id)


def _recorded(values: ItemValues, value: ValueRecord) -> str:
    """Say what became of a value, which only counts now if there is none for a later day."""
    current = values.current(value.inventory_id)
    amount = format_money(value.value_cents)
    if current is None or current == value:
        return f"{amount} is now its value."
    return (
        f"{amount} is kept under the earlier values. Its value is still "
        f"{format_money(current.value_cents)}, of {current.valued_on}."
    )


@router.post("/inventory/{inventory_id}/research/value")
async def adopt_estimate(request: Request, inventory_id: str):
    """Keep the estimate as the item's value, but only the one that was on the page."""
    fields = await post_fields(request)
    if (earlier := submitted_forms.earlier(fields)) is not None:
        return earlier
    store = open_store()
    record = find_item(store, inventory_id)
    page = f"/inventory/{record.inventory_id}/research"
    estimate = Comparables(store).estimate(
        record.inventory_id, condition=_subject(store, record).condition, today=today()
    )
    try:
        if fields.get("shown") != str(estimate.value_cents):
            raise InventoryValidationError(
                "the sold prices have changed since you opened the page, so look at the new "
                "estimate first"
            )
        values = ItemValues(store)
        value = values.adopt(record.inventory_id, estimate, valued_on=local_today())
    except CORRECTABLE as exc:
        return redirect(page, error_message=explain(exc))
    return submitted_forms.remember(fields, redirect(page, message=_recorded(values, value)))


@router.post("/inventory/{inventory_id}/research/own-value")
async def set_own_value(request: Request, inventory_id: str):
    fields = await post_fields(request)
    if (earlier := submitted_forms.earlier(fields)) is not None:
        return earlier
    store = open_store()
    record = find_item(store, inventory_id)
    values = ItemValues(store)
    try:
        value = values.set_own(
            record.inventory_id,
            value=fields.get("value", ""),
            low=fields.get("low", ""),
            high=fields.get("high", ""),
            valued_on=fields.get("valued_on", ""),
            note=fields.get("note", ""),
        )
    except CORRECTABLE as exc:
        problems = {"own": explain(exc)}
        return _show(request, store, record, own=fields, problems=problems, status_code=400)
    page = f"/inventory/{record.inventory_id}/research#content"
    return submitted_forms.remember(fields, redirect(page, message=_recorded(values, value)))
