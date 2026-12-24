"""Recorded sales: what each one earned, line by line, and how to correct, return, or undo it."""

from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from inventory.amounts import required_usd
from inventory.never_known import ask_again_about_sale, stop_asking_about_sale
from inventory.store import (
    CATEGORY_OF_COST,
    COST_OF_CATEGORY,
    InventoryStore,
    SaleCostNotFoundError,
    SaleCostRecord,
    SaleCostValidationError,
    SaleNotFoundError,
    SaleRecord,
)
from marketplace.channels import CHANNELS
from marketplace.fee_profiles import FeeProfiles
from marketplace.price_ladder import expected_costs
from marketplace.pricing import ItemPricing
from reports.estimates import compare_with_estimates
from reports.sale_receipt import SaleReceipt, sale_receipt
from reports.service import (
    SELLING_COST_NAMES,
    ProfitState,
    SaleReportRow,
    load_sale_row,
    load_sales_report,
)
from sales.corrections import (
    REASON_MAX,
    CancelledReturn,
    SaleCorrections,
    parse_return_facts,
)
from sales.recording import (
    SALE_NOTE_MAX,
    ManualSales,
    add_selling_costs,
    facts_of,
    parse_sale_facts,
    parse_selling_costs,
)
from web.buying_advice import listed
from web.context import (
    amount_input,
    cents_input,
    local_today,
    money,
    open_store,
    post_fields,
    redirect,
    render,
    submitted_forms,
)
from web.edits import EditForm
from web.item_page import CORRECTABLE, asking, explain, refusals

router = APIRouter()

_CORRECTABLE = (*CORRECTABLE, SaleCostValidationError, SaleCostNotFoundError)

# What the list can be narrowed down to. Older links use these names too.
STATES = {
    "": "All sales",
    "to_enter": "Costs still to enter",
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
    if state == "to_enter":
        return bool(row.to_enter)
    if state == "unknown_costs":
        return bool(row.unknown_costs)
    return not state or row.reconciliation_state == state


@router.get("/sales", response_class=HTMLResponse)
def sales_page(request: Request, state: str = ""):
    store = open_store()
    rows = load_sales_report(store).newest_first
    return render(
        request,
        "sale/list.html",
        section="sales",
        title="Sales",
        rows=[row for row in rows if _shown(row, state)],
        any_sales=bool(rows),
        voided=[sale for sale in store.list_sales(include_voided=True) if sale.voided],
        titles={item.internal_id: item.title for item in store.list()},
        states=STATES.items(),
        state=state,
    )


# One sale


def _stays(store: InventoryStore, sale: SaleRecord) -> str:
    """What the item stays if this sale does not count any more, or nothing if it is in stock."""
    if store.get(sale.inventory_id).status == "archived":
        return "archived"
    other = SaleCorrections(store).stays_sold_as(sale)
    return f"sold, because {other} still counts" if other else ""


def _where_it_is(store: InventoryStore, sale: SaleRecord) -> str:
    stays = _stays(store, sale)
    return f"{sale.inventory_id} {f'stays {stays}' if stays else 'is in stock again'}."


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
        stays=_stays(store, sale) if sale.is_open else "",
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
    sent: dict[str, str] | None = None,
    void_reason: str = "",
    problems: dict[str, str] | None = None,
    **context,
) -> Response:
    row = load_sale_row(store, sale)
    costs = store.list_sale_costs(sale.sale_id)
    item = store.get(sale.inventory_id)
    editing = editing and not sale.voided
    edits = _cost_forms(costs, sent) if editing else {}
    on_page = {form: form in edits for form in problems or {}} | {"void": sale.is_open}
    return _sale_page(
        request,
        store,
        sale,
        "page",
        row=row,
        receipt=sale_receipt(row, costs),
        editing=editing,
        edits=edits,
        entered=entered or {},
        hints=(
            expected_costs(
                ItemPricing(store).plan(item.inventory_id), sale, FeeProfiles(store).list()
            )
            if editing
            else {}
        ),
        returns=SaleCorrections(store).list_returns(sale.sale_id),
        # The money of a sale that came back went back too, so it says nothing about an estimate.
        estimated=compare_with_estimates(store, [item], [row]) if sale.is_open else (),
        linked_snapshots=store.list_research_snapshots(sale.inventory_id),
        void_reason=void_reason,
        **refusals(problems, **on_page),
        **context,
    )


def _cost_forms(costs: list[SaleCostRecord], sent: dict[str, str] | None) -> dict[str, EditForm]:
    """One form for every amount that was typed. ``sent`` came back from one of them."""
    forms = {}
    for cost in costs:
        if cost.source == "manual":
            scope = f"cost-{cost.cost_id}"
            stored = {"amount": amount_input(cost.amount), "effect": cost.effect, "note": cost.note}
            came_back = sent if sent and sent["cost"] == cost.cost_id else None
            forms[scope] = EditForm(scope, stored, came_back)
    return forms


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
    if (earlier := submitted_forms.earlier(fields)) is not None:
        return earlier
    store = open_store()
    sale = _find(store, sale_id)
    try:
        # The page says what is recorded already and asks for more.
        add_selling_costs(store, sale.sale_id, parse_selling_costs(fields), on_top=True)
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
        fields,
        _after_costs(store, sale.sale_id, "Selling costs saved."),
    )


@router.post("/sales/{sale_id}/costs/never-known")
async def stop_asking_for_selling_costs(request: Request, sale_id: str):
    """Take a sale off the list of things to do although some of its costs stay unknown."""
    return await _ask(request, sale_id, again=False)


@router.post("/sales/{sale_id}/costs/ask-again")
async def ask_for_selling_costs_again(request: Request, sale_id: str):
    return await _ask(request, sale_id, again=True)


async def _ask(request: Request, sale_id: str, *, again: bool):
    await post_fields(request)
    store = open_store()
    sale = _find(store, sale_id).sale_id
    page = f"/sales/{sale}"
    change = ask_again_about_sale if again else stop_asking_about_sale
    try:
        names = change(store, sale)
    except CORRECTABLE as exc:
        return redirect(page, error_message=explain(exc))
    return redirect(page, message=asking(names, sale, again=again))


@router.post("/sales/{sale_id}/accounting")
async def sale_accounting_update(request: Request, sale_id: str):
    """Add an amount to one kind of selling cost, or confirm or reopen it."""
    fields = await post_fields(request)
    if (earlier := submitted_forms.earlier(fields)) is not None:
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
                    "Enter a positive amount, or choose There was none if it was zero."
                )
            store.add_sale_cost(
                sale.sale_id,
                category=COST_OF_CATEGORY[category],
                amount=Decimal(amount).scaleb(-2),
                note=fields.get("note", ""),
                effect=fields.get("effect", "reduce"),
                confirm=True,
            )
        else:
            store.set_reconciliation_confirmation(
                sale.sale_id, category, confirmed=action != "unknown"
            )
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
    return submitted_forms.remember(fields, _after_costs(store, sale.sale_id, messages[action]))


def _cost_of(store: InventoryStore, sale: SaleRecord, cost_id: str) -> SaleCostRecord:
    cost = store.get_sale_cost(cost_id)
    if cost.sale_internal_id != sale.internal_id:
        raise SaleCostNotFoundError(f"cost {cost_id} was not found on {sale.sale_id}")
    return cost


@router.post("/sales/{sale_id}/costs/{cost_id}/change")
async def change_selling_cost(request: Request, sale_id: str, cost_id: str):
    """Correct one amount in its place. Adding the right one as well would count both."""
    fields = await post_fields(request)
    store = open_store()
    sale = _find(store, sale_id)
    sent = {**fields, "cost": cost_id.upper()}
    scope = f"cost-{sent['cost']}"
    try:
        cost = _cost_of(store, sale, cost_id)
        if (form := _cost_forms([cost], sent).get(scope)) is not None:
            form.check()
        store.change_sale_cost(
            cost.cost_id,
            amount=_corrected_amount(cost, fields.get("amount", "")),
            effect=fields.get("effect"),
            note=fields.get("note", ""),
        )
    except _CORRECTABLE as exc:
        return _show(
            request,
            store,
            sale,
            editing=True,
            sent=sent,
            problems={scope: explain(exc)},
            status_code=400,
        )
    return _after_costs(store, sale.sale_id, f"{cost.cost_id} changed.")


def _corrected_amount(cost: SaleCostRecord, typed: str) -> Decimal | None:
    """Read the amount, or nothing if it is the stored one. An old one can have more decimals."""
    if typed == amount_input(cost.amount):
        return None
    cents = required_usd(typed, "amount")
    if cents == 0:
        raise SaleCostValidationError(
            f"enter a positive amount, or remove {cost.cost_id} if there was no such cost"
        )
    return Decimal(cents).scaleb(-2)


@router.post("/sales/{sale_id}/costs/{cost_id}/remove")
async def remove_selling_cost(request: Request, sale_id: str, cost_id: str):
    await post_fields(request)
    store = open_store()
    sale = _find(store, sale_id)
    page = f"/sales/{sale.sale_id}#accounting"
    try:
        cost = _cost_of(store, sale, cost_id)
        store.remove_sale_cost(cost.cost_id)
    except _CORRECTABLE as exc:
        return redirect(page, error_message=explain(exc), edit_accounting="true")
    return redirect(
        page,
        message=f"{cost.cost_id} removed. Confirm the rest, or enter the right amount.",
        edit_accounting="true",
    )


# Corrections


def _facts_form(sale: SaleRecord, sent: dict[str, str] | None = None) -> EditForm:
    facts = facts_of(sale)
    stored = {
        "marketplace": facts.marketplace,
        "sold_on": facts.sold_on,
        "price": cents_input(facts.price_cents),
        "buyer_shipping": cents_input(facts.buyer_shipping_cents),
        "note": facts.note,
    }
    return EditForm("sale", stored, sent)


def _edit_page(
    request: Request, store: InventoryStore, sale: SaleRecord, form: EditForm, **context
) -> Response:
    return _sale_page(
        request,
        store,
        sale,
        "edit",
        fields=form.values,
        edits={form.scope: form},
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
    return _edit_page(request, store, sale, _facts_form(sale))


@router.post("/sales/{sale_id}/edit")
async def edit_sale(request: Request, sale_id: str):
    fields = await post_fields(request)
    store = open_store()
    sale = _find(store, sale_id)
    form = _facts_form(sale, fields)
    try:
        form.check()
        ManualSales(store).edit(sale.sale_id, parse_sale_facts(fields, now=store.now()))
    except _CORRECTABLE as exc:
        return _edit_page(request, store, sale, form, error_message=explain(exc), status_code=400)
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
    if (earlier := submitted_forms.earlier(fields)) is not None:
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
        fields,
        redirect(
            f"/sales/{sale.sale_id}",
            message=f"Return {record.return_id} recorded. {_where_it_is(store, sale)}",
        ),
    )


def _named(cost: SaleCostRecord) -> str:
    name = SELLING_COST_NAMES[CATEGORY_OF_COST[cost.category]]
    amount = cost.amount if cost.effect == "increase" else -cost.amount
    return f"{name} {money(amount, cost.currency)} ({cost.cost_id})"


def _stands_again(canceled: CancelledReturn) -> str:
    """Say what the sale looks like now. A return takes back only what it had entered itself."""
    if not canceled.still_counted and not canceled.to_confirm:
        return "The sale stands again as it was."
    text = "The sale stands again."
    if canceled.still_counted:
        costs = listed([_named(cost) for cost in canceled.still_counted])
        text += (
            f" Entered after the return and still counted: {costs}. "
            "Remove what belonged to the return."
        )
    if canceled.removed_from:
        names = listed([SELLING_COST_NAMES[category] for category in canceled.removed_from])
        text += f" Changed since, so confirm again: {names}."
    return text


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
        canceled = corrections.cancel_return(return_id)
    except _CORRECTABLE as exc:
        return redirect(page, error_message=explain(exc))
    message = f"{return_id} canceled. {_stands_again(canceled)}"
    if canceled.still_counted or canceled.to_confirm:
        return redirect(f"{page}#accounting", message=message, edit_accounting="true")
    return redirect(page, message=message)


@router.post("/sales/{sale_id}/void")
async def void_sale(request: Request, sale_id: str):
    fields = await post_fields(request)
    store = open_store()
    sale = _find(store, sale_id)
    page = f"/sales/{sale.sale_id}"
    reason = fields.get("reason", "")
    try:
        SaleCorrections(store).void(sale.sale_id, reason=reason)
    except _CORRECTABLE as exc:
        problems = {"void": explain(exc)}
        return _show(request, store, sale, void_reason=reason, problems=problems, status_code=400)
    message = f"{sale.sale_id} voided. {_where_it_is(store, sale)}"
    return redirect(f"{page}#content", message=message)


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
