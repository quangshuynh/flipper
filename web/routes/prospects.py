"""Possible purchases: what the seller says, what similar ones sell for, and what to pay at most.

What is entered here is stored, unlike the research on a live eBay listing, and none of it is a
cost. Only the form for a new item asks what was paid.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from functools import partial
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response

from deals.categories import DealCategory
from deals.comparables import ComparableType
from inventory.amounts import currency_name, format_money, parse_usd
from inventory.errors import InventoryValidationError
from inventory.store import InventoryStore
from marketplace.fee_profiles import FeeProfiles
from research.buying_plan import (
    SHIPPING_TO_YOU,
    BuyingPlan,
    BuyingPlans,
    buying_fields,
    parse_buying,
)
from research.evidence import ComparableRecord, Comparables
from research.links import search_name
from research.prospects import (
    BOUGHT,
    PASSED,
    PROSPECT_CATEGORIES,
    PROSPECT_NOTE_MAX,
    PROSPECT_SOURCES,
    PROSPECT_STATUSES,
    USD,
    WATCHING,
    ProspectNotFoundError,
    ProspectRecord,
    Prospects,
)
from research.snapshots import save_prospect_snapshot
from web import evidence
from web.buying_advice import buying_advice
from web.context import (
    cents_input,
    local_today,
    open_store,
    post_fields,
    redirect,
    render,
    submitted_forms,
    today,
)
from web.edits import EditForm
from web.fee_choices import fee_choices, own_fees
from web.item_page import CORRECTABLE, explain
from web.price_chart import Mark, asked

router = APIRouter()

_CONDITIONS = dict(evidence.CONDITION_CHOICES)
_TRIP_PARTS = (
    "one_way_miles",
    "vehicle_mpg",
    "gas_price",
    "additional_travel_cost",
    "round_trip_minutes",
)
# What the page of a live listing hands over to the form. A price is never among it.
_LISTED_FACTS = ("title", "category", "condition", "source", "location_text", "source_url")
_Fields = Mapping[str, str]


def _find(store: InventoryStore, prospect_id: str) -> ProspectRecord:
    """Return the prospect of a page address, or answer that there is no such page."""
    try:
        return Prospects(store).get(prospect_id)
    except ProspectNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Possible purchase not found") from exc


def _address(prospect: ProspectRecord) -> str:
    return f"/deals/opportunities/{prospect.prospect_id}"


def _top(prospect: ProspectRecord, **params: str) -> Response:
    """Go back to the page and show its top, which is where messages appear."""
    return redirect(f"{_address(prospect)}#content", **params)


def _page(request: Request, prospect: ProspectRecord, template: str, **context) -> Response:
    query = request.query_params
    return render(
        request,
        f"prospect/{template}.html",
        section="deals",
        title=f"{prospect.prospect_id} {prospect.title}",
        prospect=prospect,
        page=_address(prospect),
        status_label=PROSPECT_STATUSES[prospect.status],
        can_change=prospect.status != BOUGHT,
        **{
            "message": query.get("message", ""),
            "error_message": query.get("error_message", ""),
            **context,
        },
    )


# The page itself


def _subject(prospect: ProspectRecord) -> evidence.Subject:
    return evidence.Subject(
        number=prospect.prospect_id,
        page=_address(prospect),
        name=search_name(prospect.title, None),
        condition=prospect.fields["condition"],
        currency=prospect.fields["currency"],
    )


def _marks(plan: BuyingPlan) -> tuple[Mark, ...]:
    """The seller's price and the owner's limit, to draw beside what similar ones cost.

    Those are counted with their shipping, so both of these are, too. Their names are short then,
    because the text of a mark has to fit on a phone.
    """
    shipping = plan.shipping_cents
    asks, limit = ("The seller asks", "Pay at most") if shipping == 0 else ("Asked", "At most")
    marks = [asked(asks, plan.asking_cents, shipping)]
    if plan.limit is not None and plan.limit.price_cents is not None:
        marks.append(asked(limit, plan.limit.price_cents, shipping))
    return tuple(marks)


def _needs_for_score(plan: BuyingPlan, records: Sequence[ComparableRecord]) -> list[str]:
    """What the owner can still add to get a Deal Score."""
    has_sold = any(
        record.evidence_type is ComparableType.SOLD
        and record.currency == plan.currency
        and not record.excluded
        for record in records
    )
    needs = [] if has_sold else [f"a sold price in {currency_name(plan.currency)}"]
    return [*needs, "all of your assumptions"] if plan.missing else needs


def _plan_form(plan: BuyingPlan, sent: _Fields | None) -> EditForm:
    return EditForm("plan", buying_fields(plan.inputs), sent)


def _show(
    request: Request,
    store: InventoryStore,
    prospect: ProspectRecord,
    *,
    query: str = "",
    added: str = "",
    tried: str = "",
    fields: _Fields | None = None,
    **context,
) -> Response:
    """Render the page. ``fields`` is a refused plan, which comes back with everything typed."""
    plan = BuyingPlans(store).get(prospect.prospect_id)
    records = Comparables(store).list(prospect.prospect_id)
    found = evidence.evidence(
        records, replace(_subject(prospect), marks=_marks(plan)), query=query, added=added
    )
    try:
        tried_cents = parse_usd(tried, "price to try")
    except CORRECTABLE as exc:
        tried_cents = None
        context |= {"error_message": explain(exc), "status_code": 400}
    # A form that the page no longer has cannot show its own problem, so the top of the page does.
    for name, has_form in (
        ("plan_problem", prospect.status != BOUGHT),
        ("pass_problem", prospect.status == WATCHING),
    ):
        if name in context and not has_form:
            context["error_message"] = context.pop(name)
    outcome = plan.at_asking if tried_cents is None else plan.at(tried_cents)
    estimate = found["estimate"].value_cents
    form = _plan_form(plan, fields)
    return _page(
        request,
        prospect,
        "page",
        plan=plan,
        advice=buying_advice(plan),
        needs_shipping=SHIPPING_TO_YOU in plan.missing,
        outcome=outcome,
        tried=tried,
        is_tried=tried_cents is not None,
        per_day=plan.daily_profit(outcome),
        trip=plan.trip,
        trip_parts=_TRIP_PARTS,
        has_trip_parts=any(form.values.get(name) for name in _TRIP_PARTS),
        can_expect=estimate is not None and estimate != plan.expected_cents,
        score=plan.deal_score(records, as_of=today()),
        needs_for_score=_needs_for_score(plan, records),
        source=PROSPECT_SOURCES[prospect.fields["source"]],
        condition=_CONDITIONS[prospect.fields["condition"]],
        in_dollars=plan.currency == USD,  # as are fee profiles and pasted spreadsheets
        fee_choices=fee_choices(FeeProfiles(store)),
        fields=form.values,
        edits={form.scope: form},
        saved_copy=store.latest_research_snapshots_by_opportunity((prospect.research_key,)).get(
            prospect.research_key
        ),
        save_token=uuid4().hex,
        note_max=PROSPECT_NOTE_MAX,
        **{
            **found,
            "price": {"observed_date": local_today().isoformat()},
            "pasted": {"observed_date": local_today().isoformat()},
            "import_problems": (),
            "import_omitted": 0,
            "plan_problem": "",
            "pass_problem": "",
            "reason": "",
            **context,
        },
    )


# Adding one, and correcting what was typed


def _form(request: Request, fields: _Fields, prospect: ProspectRecord | None, **context):
    return render(
        request,
        "prospect/form.html",
        section="deals",
        title=f"Edit {prospect.prospect_id}" if prospect else "Add a possible purchase",
        prospect=prospect,
        page=_address(prospect) if prospect else "",
        fields=fields,
        sources=PROSPECT_SOURCES.items(),
        categories=PROSPECT_CATEGORIES.items(),
        conditions=evidence.CONDITION_CHOICES,
        **context,
    )


@router.get("/deals/opportunities/new", response_class=HTMLResponse)
def new_prospect_form(request: Request):
    """Start with what a link to this form says about the listing. Nothing is saved until later."""
    start = {"currency": USD, "category": DealCategory.ELECTRONICS.slug, "condition": "unknown"}
    query = request.query_params
    known = {name: query[name] for name in _LISTED_FACTS if query.get(name)}
    return _form(request, start | known, None, from_ebay=known.get("source") == "ebay")


@router.post("/deals/opportunities")
async def new_prospect(request: Request):
    fields = await post_fields(request)
    if (earlier := submitted_forms.earlier(fields)) is not None:
        return earlier
    try:
        prospect = Prospects(open_store()).create(fields)
    except CORRECTABLE as exc:
        return _form(request, fields, None, error_message=explain(exc), status_code=400)
    return submitted_forms.remember(
        fields,
        _top(prospect, message=f"{prospect.prospect_id} added. Now find out what it sells for."),
    )


@router.get("/deals/opportunities/{prospect_id}", response_class=HTMLResponse)
def prospect_page(
    request: Request,
    prospect_id: str,
    q: str = "",
    added: str = "",
    tried: str = Query("", alias="try"),
):
    store = open_store()
    return _show(request, store, _find(store, prospect_id), query=q, added=added, tried=tried)


def _facts_form(prospect: ProspectRecord, sent: _Fields | None = None) -> EditForm:
    return EditForm("deal", prospect.fields, sent)


def _edit_page(request: Request, prospect: ProspectRecord, form: EditForm, **context) -> Response:
    return _form(request, form.values, prospect, edits={form.scope: form}, **context)


@router.get("/deals/opportunities/{prospect_id}/edit", response_class=HTMLResponse)
def edit_prospect_form(request: Request, prospect_id: str):
    prospect = _find(open_store(), prospect_id)
    if prospect.status == BOUGHT:
        return _top(
            prospect,
            error_message=f"{prospect.prospect_id} was already bought, so it stays as it was.",
        )
    return _edit_page(request, prospect, _facts_form(prospect))


@router.post("/deals/opportunities/{prospect_id}/edit")
async def edit_prospect(request: Request, prospect_id: str):
    fields = await post_fields(request)
    store = open_store()
    prospect = _find(store, prospect_id)
    form = _facts_form(prospect, fields)
    try:
        form.check()
        Prospects(store).update(prospect.prospect_id, fields)
    except CORRECTABLE as exc:
        return _edit_page(request, prospect, form, error_message=explain(exc), status_code=400)
    return _top(prospect, message="Changes saved.")


# What the owner expects


@router.post("/deals/opportunities/{prospect_id}/plan")
async def save_plan(request: Request, prospect_id: str):
    fields = await post_fields(request)
    store = open_store()
    prospect = _find(store, prospect_id)
    read = partial(parse_buying, currency=prospect.fields["currency"])
    plans = BuyingPlans(store)
    try:
        _plan_form(plans.get(prospect.prospect_id), fields).check()
        form, copied = own_fees(
            FeeProfiles(store), fields, read, can_change=prospect.status != BOUGHT
        )
        plan = plans.save(prospect.prospect_id, read(form))
    except CORRECTABLE as exc:
        return _show(
            request, store, prospect, fields=fields, plan_problem=explain(exc), status_code=400
        )
    return _top(prospect, message=f"Assumptions saved.{_advice(plan)}{copied}")


def _advice(plan: BuyingPlan) -> str:
    """What follows from the plan in a few words, or nothing while something is missing."""
    if plan.limit is None or plan.limit.price_cents is None:
        return ""
    return f" Pay at most {format_money(plan.limit.price_cents, plan.currency)}."


@router.post("/deals/opportunities/{prospect_id}/expected-price")
async def expect_estimate(request: Request, prospect_id: str):
    """Expect the estimated price for the later sale, but only the one that was on the page."""
    fields = await post_fields(request)
    store = open_store()
    prospect = _find(store, prospect_id)
    currency = prospect.fields["currency"]
    estimate = Comparables(store).estimate(
        prospect.prospect_id,
        condition=prospect.fields["condition"],
        today=today(),
        currency=currency,
    )
    try:
        if fields.get("shown") != str(estimate.value_cents) or estimate.value_cents is None:
            raise InventoryValidationError(
                "the sold prices have changed since you opened the page, so look at the new "
                "estimate first"
            )
        inputs = BuyingPlans(store).get(prospect.prospect_id).inputs
        expected = {"expected_resale": cents_input(estimate.value_cents)}
        plan = BuyingPlans(store).save(
            prospect.prospect_id, replace(inputs, assumptions=dict(inputs.assumptions) | expected)
        )
    except CORRECTABLE as exc:
        return _top(prospect, error_message=explain(exc))
    return _top(
        prospect,
        message=f"You now expect it to sell for {format_money(estimate.value_cents, currency)}."
        f"{_advice(plan)}",
    )


# Deciding


@router.post("/deals/opportunities/{prospect_id}/pass")
async def pass_on(request: Request, prospect_id: str):
    fields = await post_fields(request)
    store = open_store()
    prospect = _find(store, prospect_id)
    try:
        Prospects(store).set_status(prospect.prospect_id, PASSED, note=fields.get("note", ""))
    except CORRECTABLE as exc:
        return _show(
            request,
            store,
            prospect,
            reason=fields.get("note", ""),
            pass_problem=explain(exc),
            status_code=400,
        )
    return _top(prospect, message=f"You passed on {prospect.prospect_id}. Its research is kept.")


@router.post("/deals/opportunities/{prospect_id}/watch")
async def watch_again(request: Request, prospect_id: str):
    await post_fields(request)
    store = open_store()
    prospect = _find(store, prospect_id)
    try:
        Prospects(store).set_status(prospect.prospect_id, WATCHING)
    except CORRECTABLE as exc:
        return _top(prospect, error_message=explain(exc))
    return _top(prospect, message=f"You are watching {prospect.prospect_id} again.")


@router.post("/deals/opportunities/{prospect_id}/snapshot")
async def keep_copy(request: Request, prospect_id: str):
    """Save what is known and assumed today. The stored plan counts, not what the form holds."""
    fields = await post_fields(request)
    store = open_store()
    prospect = _find(store, prospect_id)
    try:
        snapshot = save_prospect_snapshot(
            store,
            prospect.prospect_id,
            as_of=today(),
            save_token=fields.get("save_token", ""),
        )
    except ValueError as exc:
        return _top(prospect, error_message=explain(exc))
    return redirect(f"/deals/history/{snapshot.snapshot_id}", message="Research snapshot saved.")


# Prices of similar ones


@router.post("/deals/opportunities/{prospect_id}/comparables")
async def add_price(request: Request, prospect_id: str):
    store = open_store()
    prospect = _find(store, prospect_id)
    return await evidence.add_price(
        request, store, _subject(prospect), partial(_show, request, store, prospect)
    )


@router.post("/deals/opportunities/{prospect_id}/comparables/import")
async def import_prices(request: Request, prospect_id: str):
    store = open_store()
    prospect = _find(store, prospect_id)
    return await evidence.import_prices(
        request, store, _subject(prospect), partial(_show, request, store, prospect)
    )


def _show_price(
    request: Request, prospect: ProspectRecord, comparable_id: str, form: EditForm, **context
) -> Response:
    return _page(
        request,
        prospect,
        "comparable",
        prices_page=_address(prospect),
        comparable_id=comparable_id,
        price=form.values,
        edits={form.scope: form},
        **evidence.choices(),
        **context,
    )


@router.get(
    "/deals/opportunities/{prospect_id}/comparables/{comparable_id}", response_class=HTMLResponse
)
def price_page(request: Request, prospect_id: str, comparable_id: str):
    store = open_store()
    prospect = _find(store, prospect_id)
    found = evidence.own_price(store, _subject(prospect), comparable_id)
    return _show_price(request, prospect, found.comparable_id, evidence.price_form(found))


@router.post("/deals/opportunities/{prospect_id}/comparables/{comparable_id}/edit")
async def save_price(request: Request, prospect_id: str, comparable_id: str):
    store = open_store()
    prospect = _find(store, prospect_id)
    return await evidence.save_price(
        request,
        store,
        _subject(prospect),
        comparable_id,
        partial(_show_price, request, prospect, comparable_id),
    )


@router.post("/deals/opportunities/{prospect_id}/comparables/{comparable_id}/leave-out")
async def leave_out_price(request: Request, prospect_id: str, comparable_id: str):
    store = open_store()
    subject = _subject(_find(store, prospect_id))
    return await evidence.leave_out(request, store, subject, comparable_id, True)


@router.post("/deals/opportunities/{prospect_id}/comparables/{comparable_id}/count-again")
async def count_price_again(request: Request, prospect_id: str, comparable_id: str):
    store = open_store()
    subject = _subject(_find(store, prospect_id))
    return await evidence.leave_out(request, store, subject, comparable_id, False)


@router.post("/deals/opportunities/{prospect_id}/comparables/{comparable_id}/remove")
async def remove_price(request: Request, prospect_id: str, comparable_id: str):
    store = open_store()
    subject = _subject(_find(store, prospect_id))
    return await evidence.remove_price(request, store, subject, comparable_id)
