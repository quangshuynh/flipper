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
from inventory.never_known import ask_again, stop_asking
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
from web.edits import EditForm
from web.item_page import CORRECTABLE, asking, explain, find_item, item_page, refusals

router = APIRouter()


def _purchase_form(record: InventoryRecord, sent: dict[str, str] | None = None) -> EditForm:
    stored = {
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
    return EditForm("purchase", stored, sent)


def _trip_form(travel: SourcingTravelRecord | None, sent: dict[str, str] | None = None) -> EditForm:
    if travel is None:
        return EditForm("travel", {}, sent)
    known = {
        "round_trip_miles": travel.round_trip_miles,
        "travel_minutes": travel.travel_minutes,
        "fuel_cost": amount_input(travel.fuel_cost),
        "additional_expense": amount_input(travel.additional_expense),
        "note": travel.note,
    }
    stored = {name: str(value) for name, value in known.items() if value is not None}
    return EditForm("travel", stored, sent)


def _render(
    request: Request,
    store: InventoryStore,
    record: InventoryRecord,
    *,
    purchase: dict[str, str] | None = None,
    expense: dict[str, str] | None = None,
    trip: dict[str, str] | None = None,
    problems: dict[str, str] | None = None,
    **context,
):
    expenses = CostLedger(store).list_expenses(record.inventory_id)
    travel = store.get_sourcing_travel(record.inventory_id)
    paid, fetched = _purchase_form(record, purchase), _trip_form(travel, trip)
    return item_page(
        request,
        record,
        "costs",
        "costs",
        basis=record.cost_basis,
        edits={paid.scope: paid, fetched.scope: fetched},
        purchase=paid.values,
        expense=expense or {"incurred_on": local_today().isoformat()},
        categories=[(key, label) for key, (label, _) in EXPENSE_CATEGORIES.items()],
        credits=[label for label, effect in EXPENSE_CATEGORIES.values() if effect == CREDIT],
        expenses=[row for row in expenses if row.voided_at is None],
        voided=[row for row in expenses if row.voided_at is not None],
        travel=travel,
        trip=fetched.values,
        linked_snapshots=store.list_research_snapshots(record.inventory_id),
        **refusals(problems, purchase=True, expense=True, travel=True),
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
        _purchase_form(record, fields).check()
        costs = parse_purchase_costs(
            price=fields.get("price"),
            all_in=fields.get("all_in") == "yes",
            tax=fields.get("tax"),
            shipping=fields.get("shipping"),
        )
        CostLedger(store).set_purchase_costs(record.inventory_id, costs)
    except CORRECTABLE as exc:
        problems = {"purchase": explain(exc)}
        return _render(request, store, record, purchase=fields, problems=problems, status_code=400)
    path = f"/inventory/{record.inventory_id}/costs#content"
    return redirect(path, message="Purchase costs saved.")


@router.post("/inventory/{inventory_id}/costs/never-known")
async def stop_asking_for_costs(request: Request, inventory_id: str):
    """Take a cost that nobody will ever know off the list of things to do. It stays unknown."""
    return await _ask(request, inventory_id, again=False)


@router.post("/inventory/{inventory_id}/costs/ask-again")
async def ask_for_costs_again(request: Request, inventory_id: str):
    return await _ask(request, inventory_id, again=True)


async def _ask(request: Request, inventory_id: str, *, again: bool):
    await post_fields(request)
    store = open_store()
    item = find_item(store, inventory_id).inventory_id
    names = ask_again(store, item) if again else stop_asking(store, item)
    return redirect(f"/inventory/{item}/costs", message=asking(names, item, again=again))


@router.post("/inventory/{inventory_id}/expenses")
async def add_expense(request: Request, inventory_id: str):
    fields = await post_fields(request)
    if (earlier := submitted_forms.earlier(fields)) is not None:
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
        problems = {"expense": explain(exc)}
        return _render(request, store, record, expense=fields, problems=problems, status_code=400)
    return submitted_forms.remember(
        fields,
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
        _trip_form(store.get_sourcing_travel(record.inventory_id), fields).check()
        store.set_sourcing_travel(
            record.inventory_id,
            round_trip_miles=fields.get("round_trip_miles"),
            fuel_cost=fields.get("fuel_cost"),
            additional_expense=fields.get("additional_expense"),
            travel_minutes=fields.get("travel_minutes"),
            note=fields.get("note", ""),
        )
    except (InventoryValidationError, SourcingTravelValidationError) as exc:
        problems = {"travel": explain(exc)}
        return _render(request, store, record, trip=fields, problems=problems, status_code=400)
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
