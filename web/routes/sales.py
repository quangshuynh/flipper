"""Recorded sales: what each one earned, line by line, and how to correct, return, or undo it."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from inventory.amounts import required_usd
from inventory.store import (
    CATEGORY_OF_COST,
    InventoryRecord,
    InventoryStore,
    SaleCostNotFoundError,
    SaleCostValidationError,
    SaleNotFoundError,
    SaleRecord,
)
from marketplace.channels import CHANNELS, channel_key
from marketplace.fee_profiles import FeeProfiles
from marketplace.pricing import ItemPricing
from reports.service import (
    ProfitState,
    SaleReportRow,
    load_sale_row,
    load_sales_report,
    valuation_accuracy_report,
)
from sales.corrections import REASON_MAX, SaleCorrections, parse_return_facts
from sales.recording import (
    SALE_NOTE_MAX,
    ManualSales,
    add_selling_costs,
    facts_of,
    parse_sale_facts,
    parse_selling_costs,
)
from web.context import (
    cents_input,
    local_today,
    open_store,
    post_fields,
    redirect,
    render,
    submitted_forms,
)
from web.item_page import CORRECTABLE, explain
from web.price_ladder import expected_fees
from web.results_summary import at_most
from web.sale_receipt import SaleReceipt, sale_receipt

router = APIRouter()

COST_OF_CATEGORY = {category: kind for kind, category in CATEGORY_OF_COST.items()}
_CORRECTABLE = (*CORRECTABLE, SaleCostValidationError, SaleCostNotFoundError)

# What the list can be narrowed down to. Older links use these names too.
STATES = {
    "": "All sales",
    "unknown_costs": "Some cost is unknown",
    "incomplete": "No selling cost confirmed yet",
    "partially_reconciled": "Some selling costs confirmed",
    "fully_reconciled": "Every selling cost confirmed",
    "returned": "Returned by the buyer",
}


def _find(store: InventoryStore, sale_id: str) -> SaleRecord:
    """Return the sale of a page address, or answer that there is no such page."""
    try:
        return store.get_sale(sale_id)
    except SaleNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Sale not found") from exc


# The list


def _shown(row: SaleReportRow, state: str) -> bool:
    if state == "returned":
        return row.sale.returned
    if state == "unknown_costs":
        return bool(row.unknown_costs)
    return not state or row.reconciliation_state == state


@router.get("/sales", response_class=HTMLResponse)
def sales_page(request: Request, state: str = ""):
    store = open_store()
    rows = load_sales_report(store).rows
    return render(
        request,
        "sale/list.html",
        section="sales",
        title="Sales",
        rows=[row for row in reversed(rows) if _shown(row, state)],
        any_sales=bool(rows),
        voided=[sale for sale in store.list_sales(include_voided=True) if sale.voided],
        titles={item.internal_id: item.title for item in store.list()},
        states=STATES.items(),
        state=state,
        at_most=at_most,
    )


# One sale


def _sale_page(request: Request, store: InventoryStore, sale: SaleRecord, name: str, **context):
    item = store.get(sale.inventory_id)
    query = request.query_params
    return render(
        request,
        f"sale/{name}.html",
        section="sales",
        title=f"{sale.sale_id} {item.title}",
        sale=sale,
        item=item,
        **{
            "message": query.get("message", ""),
            "error_message": query.get("error_message", ""),
            **context,
        },
    )


def _show(
    request: Request,
    store: InventoryStore,
    sale: SaleRecord,
    *,
    editing: bool = False,
    entered: dict[str, str] | None = None,
    **context,
) -> Response:
    row = load_sale_row(store, sale)
    receipt = sale_receipt(row, store.list_sale_costs(sale.sale_id))
    item = store.get(sale.inventory_id)
    return _sale_page(
        request,
        store,
        sale,
        "page",
        row=row,
        receipt=receipt,
        editing=editing and not sale.voided,
        entered=entered or {},
        hints=_cost_hints(store, item, sale) if editing else {},
        returns=SaleCorrections(store).list_returns(sale.sale_id),
        valuation_row=_valuation(store, item, sale),
        linked_snapshots=store.list_research_snapshots(sale.inventory_id),
        **context,
    )


def _cost_hints(store: InventoryStore, item: InventoryRecord, sale: SaleRecord) -> dict[str, str]:
    """What the plan for this item expected, so that a mistyped cost stands out."""
    if sale.currency != "USD":
        return {}
    plan = ItemPricing(store).plan(item.inventory_id)
    price = sale.gross_amount if sale.item_revenue is None else sale.item_revenue
    try:
        platform = channel_key(sale.marketplace)
    except ValueError:  # an imported name that no fee profile could have
        platform = sale.marketplace
    hints = {
        "fees": expected_fees(
            plan,
            platform,
            FeeProfiles(store).list(),
            _whole_cents(price),
            _whole_cents(sale.gross_amount - price),
        )
    }
    if plan.inputs.seller_shipping_cents is not None:
        planned = cents_input(plan.inputs.seller_shipping_cents)
        hints["shipping"] = f"You planned USD {planned} for the label, box, and packing."
    return hints


def _whole_cents(amount: Decimal) -> int:
    return int((amount * 100).to_integral_value(rounding=ROUND_HALF_UP))


def _valuation(store: InventoryStore, item: InventoryRecord, sale: SaleRecord):
    """The estimate saved before the sale beside its result. A voided sale has no result."""
    if sale.voided or store.baseline_valuation(item.inventory_id) is None:
        return None
    return next(
        (
            result
            for result in valuation_accuracy_report(store).rows
            if result.inventory.internal_id == item.internal_id
        ),
        None,
    )


@router.get("/sales/{sale_id}", response_class=HTMLResponse)
def sale_page(request: Request, sale_id: str, edit_accounting: bool = False):
    store = open_store()
    return _show(request, store, _find(store, sale_id), editing=edit_accounting)


# What selling it cost


def _after_costs(store: InventoryStore, sale_id: str, message: str):
    """Stay with the costs until they are complete, then show the result."""
    row = load_sale_row(store, store.get_sale(sale_id))
    if row.missing_categories:
        return redirect(f"/sales/{sale_id}#accounting", message=message, edit_accounting="true")
    if row.profit_state is ProfitState.REALIZED:
        message += " Every cost is confirmed, so the result is final."
    return redirect(f"/sales/{sale_id}#content", message=message)


@router.post("/sales/{sale_id}/costs")
async def save_selling_costs(request: Request, sale_id: str):
    fields = await post_fields(request)
    if (earlier := submitted_forms.earlier(fields.get("form_token", ""))) is not None:
        return earlier
    store = open_store()
    sale = _find(store, sale_id)
    try:
        add_selling_costs(store, sale.sale_id, parse_selling_costs(fields))
    except _CORRECTABLE as exc:
        return _show(
            request,
            store,
            sale,
            editing=True,
            entered=fields,
            error_message=explain(exc),
            status_code=400,
        )
    return submitted_forms.remember(
        fields.get("form_token", ""),
        _after_costs(store, sale.sale_id, "Selling costs saved."),
    )


@router.post("/sales/{sale_id}/accounting")
async def sale_accounting_update(request: Request, sale_id: str):
    """Add an amount to one kind of selling cost, or confirm or reopen it."""
    fields = await post_fields(request)
    if (earlier := submitted_forms.earlier(fields.get("form_token", ""))) is not None:
        return earlier
    store = open_store()
    sale = _find(store, sale_id)
    category = fields.get("category", "")
    action = fields.get("action", "")
    messages = {
        "record": "Amount added, and this cost is confirmed.",
        "confirm_zero": "Confirmed: there was none.",
        "confirm_existing": "Confirmed: there is nothing more.",
        "unknown": "Open again. The profit is provisional until you confirm it.",
    }
    if category not in COST_OF_CATEGORY or action not in messages:
        return redirect(
            f"/sales/{sale.sale_id}#content", error_message="Invalid accounting action."
        )
    try:
        if action == "record":
            amount = required_usd(fields.get("amount"), "amount")
            if amount == 0:
                raise SaleCostValidationError(
                    "Enter a positive amount, or use Confirm zero when the reviewed amount is zero."
                )
            effect = fields.get("effect", "reduce") if category == "adjustments" else "reduce"
            store.add_sale_cost(
                sale.sale_id,
                category=COST_OF_CATEGORY[category],
                amount=Decimal(amount).scaleb(-2),
                note=fields.get("note", ""),
                effect=effect,
            )
        store.set_reconciliation_confirmation(sale.sale_id, category, confirmed=action != "unknown")
    except _CORRECTABLE as exc:
        return redirect(
            f"/sales/{sale.sale_id}#accounting",
            error_message=explain(exc),
            edit_accounting="true",
        )
    return submitted_forms.remember(
        fields.get("form_token", ""), _after_costs(store, sale.sale_id, messages[action])
    )


@router.post("/sales/{sale_id}/costs/{cost_id}/remove")
async def remove_selling_cost(request: Request, sale_id: str, cost_id: str):
    await post_fields(request)
    store = open_store()
    sale = _find(store, sale_id)
    page = f"/sales/{sale.sale_id}#accounting"
    try:
        cost = store.get_sale_cost(cost_id)
        if cost.sale_internal_id != sale.internal_id:
            raise SaleCostNotFoundError(f"cost {cost_id} was not found on {sale.sale_id}")
        store.remove_sale_cost(cost.cost_id)
    except _CORRECTABLE as exc:
        return redirect(page, error_message=explain(exc), edit_accounting="true")
    return redirect(
        page,
        message=f"{cost.cost_id} removed. Confirm the rest, or enter the right amount.",
        edit_accounting="true",
    )


# Corrections


def _edit_page(request: Request, store: InventoryStore, sale: SaleRecord, fields, **context):
    return _sale_page(
        request,
        store,
        sale,
        "edit",
        fields=fields,
        channels=CHANNELS.values(),
        note_max=SALE_NOTE_MAX,
        **context,
    )


@router.get("/sales/{sale_id}/edit", response_class=HTMLResponse)
def edit_sale_form(request: Request, sale_id: str):
    store = open_store()
    sale = _find(store, sale_id)
    if not sale.is_manual or sale.voided:
        return redirect(
            f"/sales/{sale.sale_id}",
            error_message=(
                f"{sale.sale_id} is voided. Restore it before changing it."
                if sale.voided
                else f"{sale.sale_id} was imported, so its price and date come from "
                f"{sale.marketplace}. Only its costs can be changed here."
            ),
        )
    facts = facts_of(sale)
    return _edit_page(
        request,
        store,
        sale,
        {
            "marketplace": facts.marketplace,
            "sold_on": facts.sold_on,
            "price": cents_input(facts.price_cents),
            "buyer_shipping": cents_input(facts.buyer_shipping_cents),
            "note": facts.note,
        },
    )


@router.post("/sales/{sale_id}/edit")
async def edit_sale(request: Request, sale_id: str):
    fields = await post_fields(request)
    store = open_store()
    sale = _find(store, sale_id)
    try:
        ManualSales(store).edit(sale.sale_id, parse_sale_facts(fields, now=store.now()))
    except _CORRECTABLE as exc:
        return _edit_page(request, store, sale, fields, error_message=explain(exc), status_code=400)
    return redirect(f"/sales/{sale.sale_id}", message=f"{sale.sale_id} corrected.")


def _return_page(request: Request, store: InventoryStore, sale: SaleRecord, fields, **context):
    row = load_sale_row(store, sale)
    receipt: SaleReceipt = sale_receipt(row, store.list_sale_costs(sale.sale_id))
    return _sale_page(
        request,
        store,
        sale,
        "return",
        fields=fields,
        costs={line.category: line for line in receipt.selling},
        reason_max=REASON_MAX,
        **context,
    )


@router.get("/sales/{sale_id}/return", response_class=HTMLResponse)
def return_form(request: Request, sale_id: str):
    store = open_store()
    sale = _find(store, sale_id)
    if not sale.is_open:
        return redirect(
            f"/sales/{sale.sale_id}",
            error_message=f"{sale.sale_id} is already {'voided' if sale.voided else 'returned'}.",
        )
    return _return_page(request, store, sale, {"returned_on": local_today().isoformat()})


@router.post("/sales/{sale_id}/return")
async def record_return(request: Request, sale_id: str):
    fields = await post_fields(request)
    if (earlier := submitted_forms.earlier(fields.get("form_token", ""))) is not None:
        return earlier
    store = open_store()
    sale = _find(store, sale_id)
    try:
        facts = parse_return_facts(fields, now=store.now())
        record = SaleCorrections(store).record_return(sale.sale_id, facts)
    except _CORRECTABLE as exc:
        return _return_page(
            request, store, sale, fields, error_message=explain(exc), status_code=400
        )
    return submitted_forms.remember(
        fields.get("form_token", ""),
        redirect(
            f"/sales/{sale.sale_id}",
            message=f"Return {record.return_id} recorded. {sale.inventory_id} is in stock again.",
        ),
    )


@router.post("/sales/{sale_id}/returns/{return_id}/cancel")
async def cancel_return(request: Request, sale_id: str, return_id: str):
    await post_fields(request)
    store = open_store()
    sale = _find(store, sale_id)
    page = f"/sales/{sale.sale_id}"
    corrections = SaleCorrections(store)
    try:
        if corrections.get_return(return_id).sale_id != sale.sale_id:
            return redirect(page, error_message=f"{return_id} belongs to another sale.")
        corrections.cancel_return(return_id)
    except _CORRECTABLE as exc:
        return redirect(page, error_message=explain(exc))
    return redirect(page, message=f"{return_id} cancelled. The sale stands again as it was.")


@router.post("/sales/{sale_id}/void")
async def void_sale(request: Request, sale_id: str):
    fields = await post_fields(request)
    store = open_store()
    sale = _find(store, sale_id)
    page = f"/sales/{sale.sale_id}"
    try:
        SaleCorrections(store).void(sale.sale_id, reason=fields.get("reason", ""))
    except _CORRECTABLE as exc:
        return redirect(page, error_message=explain(exc))
    return redirect(page, message=f"{sale.sale_id} voided. {sale.inventory_id} is in stock again.")


@router.post("/sales/{sale_id}/restore")
async def restore_sale(request: Request, sale_id: str):
    await post_fields(request)
    store = open_store()
    sale = _find(store, sale_id)
    page = f"/sales/{sale.sale_id}"
    try:
        SaleCorrections(store).restore(sale.sale_id)
    except _CORRECTABLE as exc:
        return redirect(page, error_message=explain(exc))
    return redirect(page, message=f"{sale.sale_id} restored. It counts again.")
