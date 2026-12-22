"""What an item cost: the purchase, everything spent on it since, and the trip to fetch it."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from inventory.costs import (
    ALL_IN,
    CREDIT,
    EXPENSE_CATEGORIES,
    CostLedger,
    ExpenseRecord,
    parse_purchase_costs,
)
from inventory.errors import InventoryValidationError, RecordNotFoundError
from inventory.store import (
    InventoryRecord,
    InventoryStore,
    SourcingTravelRecord,
    SourcingTravelValidationError,
)
from web.context import (
    amount_input,
    cents_input,
    local_today,
    open_store,
    post_fields,
    redirect,
    submitted_forms,
)
from web.item_page import CORRECTABLE, explain, find_item, item_page

router = APIRouter()


def _purchase_values(record: InventoryRecord) -> dict[str, str]:
    return {
        "price": cents_input(record.acquisition_cost_cents),
        # An item without a price has no scope yet, so nothing is claimed about tax and shipping.
        "all_in": (
            "yes"
            if record.cost_scope == ALL_IN and record.acquisition_cost_cents is not None
            else ""
        ),
        "tax": cents_input(record.purchase_tax_cents),
        "shipping": cents_input(record.inbound_shipping_cents),
    }


def _trip_values(travel: SourcingTravelRecord | None) -> dict[str, object]:
    if travel is None:
        return {}
    known = {
        "round_trip_miles": travel.round_trip_miles,
        "travel_minutes": travel.travel_minutes,
        "fuel_cost": amount_input(travel.fuel_cost),
        "additional_expense": amount_input(travel.additional_expense),
        "note": travel.note,
    }
    return {name: value for name, value in known.items() if value is not None}


def _render(
    request: Request,
    store: InventoryStore,
    record: InventoryRecord,
    *,
    purchase: dict[str, str] | None = None,
    expense: dict[str, str] | None = None,
    trip: dict[str, str] | None = None,
    **context,
):
    expenses = CostLedger(store).list_expenses(record.inventory_id)
    travel = store.get_sourcing_travel(record.inventory_id)
    return item_page(
        request,
        record,
        "costs",
        "costs",
        basis=record.cost_basis,
        purchase=purchase or _purchase_values(record),
        expense=expense or {"incurred_on": local_today().isoformat()},
        categories=[(key, label) for key, (label, _) in EXPENSE_CATEGORIES.items()],
        credits=[label for label, effect in EXPENSE_CATEGORIES.values() if effect == CREDIT],
        expenses=[row for row in expenses if row.voided_at is None],
        voided=[row for row in expenses if row.voided_at is not None],
        travel=travel,
        trip=trip or _trip_values(travel),
        linked_snapshots=store.list_research_snapshots(record.inventory_id),
        **context,
    )


@router.get("/inventory/{inventory_id}/costs", response_class=HTMLResponse)
def costs_page(request: Request, inventory_id: str):
    store = open_store()
    return _render(request, store, find_item(store, inventory_id))


@router.post("/inventory/{inventory_id}/costs")
async def save_purchase_costs(request: Request, inventory_id: str):
    fields = await post_fields(request)
    store = open_store()
    record = find_item(store, inventory_id)
    try:
        costs = parse_purchase_costs(
            price=fields.get("price"),
            all_in=fields.get("all_in") == "yes",
            tax=fields.get("tax"),
            shipping=fields.get("shipping"),
        )
        CostLedger(store).set_purchase_costs(record.inventory_id, costs)
    except CORRECTABLE as exc:
        return _render(
            request, store, record, purchase=fields, error_message=explain(exc), status_code=400
        )
    return redirect(f"/inventory/{record.inventory_id}/costs", message="Purchase costs saved.")


@router.post("/inventory/{inventory_id}/expenses")
async def add_expense(request: Request, inventory_id: str):
    fields = await post_fields(request)
    if (earlier := submitted_forms.earlier(fields.get("form_token", ""))) is not None:
        return earlier
    store = open_store()
    record = find_item(store, inventory_id)
    try:
        expense = CostLedger(store).add_expense(
            record.inventory_id,
            category=fields.get("category", ""),
            amount=fields.get("amount", ""),
            incurred_on=fields.get("incurred_on", ""),
            note=fields.get("note", ""),
        )
    except CORRECTABLE as exc:
        return _render(
            request, store, record, expense=fields, error_message=explain(exc), status_code=400
        )
    return submitted_forms.remember(
        fields.get("form_token", ""),
        redirect(
            f"/inventory/{record.inventory_id}/costs#content",
            message=f"{expense.label} added as {expense.expense_id}.",
        ),
    )


def _own_expense(store: InventoryStore, record: InventoryRecord, expense_id: str) -> ExpenseRecord:
    """The expense in the address has to belong to the item in the address."""
    expense = CostLedger(store).get_expense(expense_id)
    if expense.inventory_internal_id != record.internal_id:
        raise RecordNotFoundError(f"expense {expense_id} was not found on {record.inventory_id}")
    return expense


@router.post("/inventory/{inventory_id}/expenses/{expense_id}/void")
async def void_expense(request: Request, inventory_id: str, expense_id: str):
    fields = await post_fields(request)
    store = open_store()
    record = find_item(store, inventory_id)
    path = f"/inventory/{record.inventory_id}/costs#content"
    try:
        expense = _own_expense(store, record, expense_id)
        CostLedger(store).void_expense(expense.expense_id, reason=fields.get("reason", ""))
    except CORRECTABLE as exc:
        return redirect(path, error_message=explain(exc))
    return redirect(path, message=f"{expense.expense_id} no longer counts. You can restore it.")


@router.post("/inventory/{inventory_id}/expenses/{expense_id}/restore")
async def restore_expense(request: Request, inventory_id: str, expense_id: str):
    await post_fields(request)
    store = open_store()
    record = find_item(store, inventory_id)
    path = f"/inventory/{record.inventory_id}/costs#content"
    try:
        expense = _own_expense(store, record, expense_id)
        CostLedger(store).restore_expense(expense.expense_id)
    except CORRECTABLE as exc:
        return redirect(path, error_message=explain(exc))
    return redirect(path, message=f"{expense.expense_id} counts again.")


@router.post("/inventory/{inventory_id}/sourcing-travel")
async def save_sourcing_travel(request: Request, inventory_id: str):
    fields = await post_fields(request)
    store = open_store()
    record = find_item(store, inventory_id)
    try:
        store.set_sourcing_travel(
            record.inventory_id,
            round_trip_miles=fields.get("round_trip_miles"),
            fuel_cost=fields.get("fuel_cost"),
            additional_expense=fields.get("additional_expense"),
            travel_minutes=fields.get("travel_minutes"),
            note=fields.get("note", ""),
        )
    except (InventoryValidationError, SourcingTravelValidationError) as exc:
        return _render(
            request, store, record, trip=fields, error_message=explain(exc), status_code=400
        )
    path = f"/inventory/{record.inventory_id}/costs#content"
    return redirect(path, message="Actual sourcing travel saved.")


@router.post("/inventory/{inventory_id}/sourcing-travel/clear")
async def clear_sourcing_travel(request: Request, inventory_id: str):
    await post_fields(request)
    store = open_store()
    record = find_item(store, inventory_id)
    path = f"/inventory/{record.inventory_id}/costs#content"
    try:
        store.clear_sourcing_travel(record.inventory_id)
    except (InventoryValidationError, SourcingTravelValidationError) as exc:
        return redirect(path, error_message=explain(exc))
    return redirect(path, message="Actual sourcing travel cleared.")
