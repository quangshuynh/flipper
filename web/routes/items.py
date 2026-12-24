"""Inventory: the list, adding an item, its overview, its history, and putting it away."""

from __future__ import annotations

from dataclasses import replace

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response

from hardware.catalog import CATEGORIES, UnknownCategoryError, category, describe
from inventory.amounts import format_money
from inventory.archive import (
    ARCHIVE_REASONS,
    archive_item,
    archive_reason_label,
    bring_back,
    entered_when_it_left,
)
from inventory.corrections import ItemCorrections
from inventory.costs import CostLedger, ExpenseRecord
from inventory.details import (
    CONDITIONS,
    COSMETIC_GRADES,
    ItemDetailsRepository,
    same_product,
    warranty_state,
)
from inventory.errors import InventoryValidationError
from inventory.events import ItemEventNotFoundError, ItemHistory
from inventory.intake import add_item, parse_item_changes, parse_new_item
from inventory.store import (
    AttachmentNotFoundError,
    AttachmentValidationError,
    InventoryNotFoundError,
    InventoryRecord,
    InventoryStore,
)
from marketplace.fee_profiles import FeeProfiles
from marketplace.listing_texts import ListingTexts
from marketplace.listings import MarketplaceListings
from marketplace.offers import Offers
from marketplace.pricing import ItemPricing
from reports.history_text import history_entries
from reports.estimates import EstimateSource, compare_with_estimates
from reports.item_sales import load_item_sales
from reports.service import inventory_report
from research.buying_plan import BuyingPlans
from research.evidence import Comparables
from research.prospects import (
    PROSPECT_SOURCES,
    ProspectNotFoundError,
    ProspectRecord,
    Prospects,
)
from research.values import ItemValues
from web.buying_advice import listed
from web.context import (
    local_today,
    open_attachments,
    open_store,
    post_fields,
    redirect,
    render,
    submitted_forms,
    today,
)
from web.edits import EditForm
from web.item_page import (
    CORRECTABLE,
    IN_STOCK,
    RecordKey,
    explain,
    find_item,
    item_page,
    refusals,
)
from web.item_summary import cost_in_words, cost_when_it_left, item_figures
from web.next_step import next_step
from web.to_do import GAPS, NEEDS, load_shelf

router = APIRouter()

# The list can be sorted by facts of the item itself. Unknown values always come last.
_SORTS = {
    "acquired_desc": "Newest first",
    "acquired_asc": "Oldest first",
    "cost_desc": "Highest cost",
    "cost_asc": "Lowest cost",
    "age_desc": "Held the longest",
    "q_asc": "Q-number, lowest first",
    "q_desc": "Q-number, highest first",
}


@router.get("/inventory", response_class=HTMLResponse)
def inventory_page(
    request: Request,
    status: str = "",
    search: str = "",
    sort: str = "acquired_desc",
    linkage: str = "",
    kind: str = "",
    needs: str = "",
):
    return _list_page(
        request,
        status=status,
        search=search,
        sort=sort,
        linkage=linkage,
        kind=kind,
        needs=needs,
    )


def _list_page(
    request: Request,
    *,
    status: str = "",
    search: str = "",
    sort: str = "acquired_desc",
    linkage: str = "",
    kind: str = "",
    needs: str = "",
    serial: str = "",
    problems: dict[str, str] | None = None,
) -> Response:
    """Render the list. ``serial`` is a number that was looked for, with the answer in
    ``problems``."""
    store = open_store()
    every_row = inventory_report(store.list(), store.list_sales(), today=today()).rows
    shelf = load_shelf(store, today=today())
    described = shelf.details
    rows = list(every_row)
    if status:
        rows = [row for row in rows if row.record.status == status]
    if (need := (NEEDS | GAPS).get(needs)) is not None:
        rows = [row for row in rows if need.applies(row.record, shelf)]
    if kind:
        rows = [
            row
            for row in rows
            if (found := described.get(row.record.internal_id)) is not None
            and found.category == kind
        ]
    if search:
        rows = [
            row
            for row in rows
            if _matches(search, row.record, described.get(row.record.internal_id))
        ]
    if linkage == "linked":
        rows = [row for row in rows if row.record.ebay_listing_id]
    elif linkage == "unlinked":
        rows = [row for row in rows if not row.record.ebay_listing_id]
    selected_sort = sort if sort in _SORTS else "acquired_desc"
    rows = _sorted(rows, selected_sort)
    return render(
        request,
        "inventory.html",
        section="inventory",
        title="Inventory",
        rows=rows,
        total=len(every_row),
        details=described,
        values=shelf.values,
        listings=shelf.listings,
        kinds={spec.key: spec for spec in CATEGORIES},
        conditions=CONDITIONS,
        status=status,
        search=search,
        sort=selected_sort,
        sorts=_SORTS,
        kind=kind,
        linkage=linkage if linkage in {"linked", "unlinked"} else "",
        need=need,
        needs=[one for one in NEEDS.values() if shelf.reads_ebay or one.key != "ebay"],
        gaps=GAPS.values(),
        attachment_counts=shelf.files,
        serial=serial,
        problems=problems or {},
    )


def _matches(search: str, record: InventoryRecord, details) -> bool:
    texts = [record.inventory_id, record.marketplace_sku or "", record.title]
    if details is not None:
        texts += [f"{details.brand} {details.model}", details.part_number]
    needle = search.casefold()
    return any(needle in text.casefold() for text in texts)


def _sorted(rows: list, sort: str) -> list:
    if sort in {"q_asc", "q_desc"}:
        return sorted(rows, key=lambda row: row.record.internal_id, reverse=sort == "q_desc")

    def fact(row):
        if sort.startswith("cost"):
            return row.record.cost_basis.recorded
        return row.days_held if sort == "age_desc" else row.record.acquired_at

    known = [row for row in rows if fact(row) is not None]
    known.sort(key=lambda row: (fact(row), row.record.internal_id), reverse=sort.endswith("desc"))
    return known + [row for row in rows if fact(row) is None]


@router.post("/inventory/find-serial")
async def find_serial(request: Request):
    """Tell which item a serial number belongs to.

    This is a form of its own because the search field is part of the address, and addresses are
    kept in browser histories and server logs.
    """
    fields = await post_fields(request)
    number = fields.get("serial_number", "")
    found = ItemDetailsRepository(open_store()).find_serial(number)
    if len(found) == 1:
        return redirect(
            f"/inventory/{found[0]}/details#content",
            message=f"That serial number belongs to {found[0]}.",
        )
    if found:
        return redirect(
            "/inventory#content", message=f"That serial number is recorded for {', '.join(found)}."
        )
    problems = {"serial": "No item has that serial number."}
    return _list_page(request, serial=number, problems=problems)


# Adding an item


def _planned(store: InventoryStore, prospect: ProspectRecord | None) -> str:
    """What the owner planned to spend besides the price of something they are adding now."""
    return "" if prospect is None else BuyingPlans(store).get(prospect.prospect_id).extras


def _taken_over(store: InventoryStore, prospect: ProspectRecord | None) -> str:
    """Name what the new item gets from the research for something the owner is adding now."""
    if prospect is None:
        return ""
    names = BuyingPlans(store).get(prospect.prospect_id).taken_over
    if Comparables(store).list(prospect.prospect_id):
        names = ("the prices you found", *names)
    return listed(names) if names else ""


def _render_new_item(request: Request, values: dict[str, str], **context):
    return render(
        request,
        "item_new.html",
        section="inventory",
        title="Add an item",
        values=values,
        kinds=[(spec.key, spec.label) for spec in CATEGORIES],
        conditions=CONDITIONS,
        **{"prospect": None, "planned": "", **context},
    )


def _known_from(prospect: ProspectRecord) -> dict[str, str]:
    """What is already known about something that was just bought.

    The asking price is not part of it. It is what the seller wanted, not what the owner paid.
    """
    fields = prospect.fields
    link = f"Source URL: {fields['source_url']}" if fields["source_url"] else ""
    return {
        "title": prospect.title,
        "source": "" if fields["source"] == "other" else PROSPECT_SOURCES[fields["source"]],
        "category": prospect.item_category,
        "condition": "" if fields["condition"] == "unknown" else fields["condition"],
        "notes": "\n".join(text for text in (fields["notes"], link) if text),
    }


def _shared_with(record: InventoryRecord) -> dict[str, str]:
    """What things that are entered one after the other usually have in common."""
    return {
        "source": record.source or "",
        "acquired_on": record.acquired_at or "",
        "all_in": "" if record.cost_basis.itemized else "yes",
        "after": record.inventory_id,
    }


def _filled_in(values: dict[str, str]) -> str:
    """Say what the owner did not type on this page, because a wrong day is easy to overlook."""
    known = [word for word, name in (("where", "source"), ("when", "acquired_on")) if values[name]]
    if not known:
        return ""
    verb = "are" if len(known) > 1 else "is"
    return f"{' and '.join(known).capitalize()} you bought it {verb} filled in as before."


@router.get("/inventory/new", response_class=HTMLResponse)
def new_item_form(request: Request, like: str = "", prospect: str = "", after: str = ""):
    """Show the form, filled in as far as somebody already said what belongs there.

    ``prospect`` is the possible purchase that was bought, ``like`` an item of the same product, and
    ``after`` the item that was entered just before this one. Otherwise nothing is filled in, not
    even the day: most of what is entered at the beginning was bought long ago.
    """
    store = open_store()
    if prospect:
        found = _prospect(store, prospect)
        if found is None:
            raise HTTPException(status_code=404, detail="Possible purchase not found")
        if found.inventory_id:
            return redirect(
                f"/inventory/{found.inventory_id}#content",
                message=f"{found.prospect_id} was already added as {found.inventory_id}.",
            )
        return _render_new_item(
            request,
            {"acquired_on": local_today().isoformat()} | _known_from(found),
            prospect=found,
            planned=_planned(store, found),
            taken_over=_taken_over(store, found),
        )
    values = _shared_with(find_item(store, after)) if after else {}
    kept = _filled_in(values) if after else ""
    if like:
        model = find_item(store, like)
        details = ItemDetailsRepository(store).get(model.inventory_id)
        values |= {
            "title": model.title,
            "source": model.source or "",
            "acquired_on": model.acquired_at or "",
            "category": details.category if details is not None else "",
            "like": model.inventory_id,
        }
    return _render_new_item(request, values, kept=kept)


@router.post("/inventory/new")
async def new_item(request: Request):
    fields = await post_fields(request)
    fields["next"] = "yes" if fields.get("next") else ""
    if (earlier := submitted_forms.earlier(fields)) is not None:
        return earlier
    store = open_store()
    prospect_id = fields.get("prospect", "")
    prospect = _prospect(store, prospect_id)
    planned = _planned(store, prospect)
    try:
        item = parse_new_item(fields, now=store.now())
        if fields.get("like"):
            model = ItemDetailsRepository(store).get(fields["like"])
            item = replace(item, details=same_product(model, item.details))
        record = add_item(store, item, prospect_id=prospect_id or None)
    except (*CORRECTABLE, InventoryNotFoundError) as exc:
        return _render_new_item(
            request,
            fields,
            prospect=prospect,
            planned=planned,
            taken_over=_taken_over(store, prospect),
            error_message=explain(exc),
            status_code=400,
        )
    number, message = record.inventory_id, _added(record, planned)
    same = {"like": number} if fields.get("like") else {}
    leads_to = {
        "": redirect(f"/inventory/{number}/details", message=message),
        "yes": redirect("/inventory/new", after=number, **same, message=message),
    }
    # Whoever goes back and presses the other button gets to its page, and adds nothing twice.
    for button, answer in leads_to.items():
        submitted_forms.remember(fields | {"next": button}, answer)
    return leads_to[fields["next"]]


def _prospect(store: InventoryStore, prospect_id: str) -> ProspectRecord | None:
    if not prospect_id:
        return None
    try:
        return Prospects(store).get(prospect_id)
    except ProspectNotFoundError:
        return None


def _added(record: InventoryRecord, planned: str) -> str:
    missing = [*record.cost_basis.missing, *([] if record.acquired_at else ["purchase date"])]
    text = f"{record.inventory_id} added."
    if missing:
        text += f" Still unknown: {', '.join(missing)}."
    if planned:
        text += f" You planned {planned}. Enter what you really spent under Costs."
    return text


# One item


@router.get("/inventory/{inventory_id}", response_class=HTMLResponse)
def overview(request: Request, inventory_id: str, edit_notes: bool = False):
    store = open_store()
    return _overview(request, store, find_item(store, inventory_id), edit_notes=edit_notes)


def _notes_form(record: InventoryRecord, sent: dict[str, str] | None = None) -> EditForm:
    return EditForm("notes", {"notes": record.notes}, sent)


def _archive_form(record: InventoryRecord, sent: dict[str, str] | None = None) -> EditForm:
    """When and why an item left. Nothing of it is stored while the item is in stock."""
    stored = {
        "reason": record.archive_reason or "",
        "left_on": record.left_on or "",
        "note": record.archive_note,
    }
    return EditForm("archive", stored, sent)


def _refunded_cents(expenses: list[ExpenseRecord]) -> int:
    return sum(cost.amount_cents for cost in expenses if cost.category == "seller_refund")


def _entered_before(expenses: list[ExpenseRecord]) -> str:
    """Name what still counts since the item left before, up to the verb."""
    refunded = _refunded_cents(expenses)
    sending = sum(expense.amount_cents for expense in expenses) - refunded
    parts = []
    if refunded:
        parts.append(f"the refund of {format_money(refunded)}")
    if sending:
        parts.append(f"{format_money(sending)} for sending it back")
    words = " and ".join(parts)
    return f"{words[:1].upper()}{words[1:]} {'is' if len(parts) == 1 else 'are'}" if parts else ""


def _overview(
    request: Request,
    store: InventoryStore,
    record: InventoryRecord,
    *,
    edit_notes: bool = False,
    notes: dict[str, str] | None = None,
    archiving: dict[str, str] | None = None,
    problems: dict[str, str] | None = None,
) -> Response:
    """Render the page. ``notes`` and ``archiving`` are forms that came back, ``problems`` why."""
    form = _notes_form(record, notes)
    leaving = _archive_form(record, archiving)
    if archiving is None and record.status in IN_STOCK:
        leaving.values["left_on"] = local_today().isoformat()
    sales = load_item_sales(store, record)
    sale_row = sales.current
    row = inventory_report([record], [sold.sale for sold in sales.rows], today=today()).rows[0]
    details = ItemDetailsRepository(store).get(record.inventory_id)
    plan = ItemPricing(store).plan(record.inventory_id)
    value = ItemValues(store).current(record.inventory_id)
    why_no_value = ItemValues(store).why_none(record.inventory_id)
    listings = MarketplaceListings(store).list(record.inventory_id)
    offers = Offers(store).list(record.inventory_id)
    valuation = store.baseline_valuation(record.inventory_id)
    history = ItemHistory(store).list(record.inventory_id)
    entered = entered_when_it_left(store, record.inventory_id)
    came_from = Prospects(store).bought_as(record.internal_id)
    return item_page(
        request,
        record,
        "overview",
        "overview",
        row=row,
        step=next_step(
            record,
            details=details,
            plan=plan,
            value=value,
            why_no_value=why_no_value,
            listings=listings,
            offers=offers,
            has_listing_text=bool(ListingTexts(store).by_platform(record.inventory_id)),
            sale=sale_row,
            today=today(),
            open_sales=[sold.sale.sale_id for sold in sales.rows if sold.sale.is_open],
            came_from=came_from,
        ),
        figures=item_figures(
            record,
            plan=plan,
            value=value,
            why_no_value=why_no_value,
            listings=listings,
            sale=sale_row,
            returned=sales.returned,
            today=today(),
            profiles=FeeProfiles(store).list(),
        ),
        details=details,
        specifications=_specifications(details),
        kind=_kind_label(details),
        conditions=CONDITIONS,
        warranty=warranty_state(details, today=local_today()) if details is not None else None,
        grades=COSMETIC_GRADES,
        archive_reason=archive_reason_label(record.archive_reason),
        archive_reasons=ARCHIVE_REASONS,
        edit_notes=edit_notes or notes is not None,
        notes=form.values["notes"],
        edits={form.scope: form, leaving.scope: leaving},
        attachments=open_attachments(store).list(record.inventory_id),
        recent=history[:4],
        event_count=len(history),
        valuation=valuation,
        valuation_comparison=next(
            (
                found.comparison
                for found in compare_with_estimates(store, [record], [sale_row] if sale_row else [])
                if found.estimate.source is EstimateSource.ANALYSIS
            ),
            None,
        ),
        linked_snapshots=store.list_research_snapshots(record.inventory_id),
        came_from=came_from,
        archiving=leaving.values,
        item_cost=cost_in_words(record.cost_basis),
        refunded_cents=_refunded_cents(CostLedger(store).seller_refunds(record.inventory_id)),
        entered_before=_entered_before(entered),
        already_entered={
            "refund" if expense.category == "seller_refund" else "return_shipping"
            for expense in entered
        },
        status_code=400 if problems else 200,
        **refusals(problems, notes=True, archive=record.status != "sold"),
    )


def _specifications(details) -> tuple[tuple[str, str], ...]:
    if details is None:
        return ()
    try:
        return describe(category(details.category), details.attributes)
    except UnknownCategoryError:
        return ()


def _kind_label(details) -> str:
    if details is None:
        return ""
    try:
        return category(details.category).label
    except UnknownCategoryError:
        return details.category


def _facts_form(record: InventoryRecord, sent: dict[str, str] | None = None) -> EditForm:
    stored = {
        "title": record.title,
        "source": record.source or "",
        "acquired_at": record.acquired_at or "",
        "notes": record.notes,
        "marketplace": record.marketplace or "",
        "marketplace_item_id": record.marketplace_item_id or "",
        "marketplace_sku": record.marketplace_sku or "",
    }
    if record.quantity != 1:  # the only case in which the form asks for it
        stored["quantity"] = str(record.quantity)
    return EditForm("edit", stored, sent)


def _edit_page(request: Request, record: InventoryRecord, form: EditForm, **context) -> Response:
    return item_page(
        request,
        record,
        "overview",
        "edit",
        values=form.values,
        edits={form.scope: form},
        **context,
    )


@router.get("/inventory/{inventory_id}/edit", response_class=HTMLResponse)
def edit_item_form(request: Request, inventory_id: str):
    record = find_item(open_store(), inventory_id)
    return _edit_page(request, record, _facts_form(record))


@router.post("/inventory/{inventory_id}/edit")
async def edit_item(request: Request, inventory_id: str):
    fields = await post_fields(request)
    store = open_store()
    record = find_item(store, inventory_id)
    form = _facts_form(record, fields)
    try:
        form.check()
        store.update(record.inventory_id, **parse_item_changes(fields, record, now=store.now()))
    except CORRECTABLE as exc:
        return _edit_page(request, record, form, error_message=explain(exc), status_code=400)
    return redirect(f"/inventory/{record.inventory_id}", message="Changes saved.")


@router.post("/inventory/{inventory_id}/notes")
async def inventory_notes_update(request: Request, inventory_id: str):
    fields = await post_fields(request)
    store = open_store()
    record = find_item(store, inventory_id)
    try:
        _notes_form(record, fields).check()
        notes = {"notes": fields.get("notes", "")}
        store.update(record.inventory_id, **parse_item_changes(notes, record))
    except CORRECTABLE as exc:
        problems = {"notes": explain(exc)}
        return _overview(request, store, record, notes=fields, problems=problems)
    return redirect(f"/inventory/{record.inventory_id}#content", message="Notes saved.")


@router.post("/inventory/{inventory_id}/archive")
async def archive(request: Request, inventory_id: str):
    fields = await post_fields(request)
    if (earlier := submitted_forms.earlier(fields)) is not None:
        return earlier
    store = open_store()
    record = find_item(store, inventory_id)
    reason = fields.get("reason", "")
    try:
        _archive_form(record, fields).check()
        if not reason:
            raise InventoryValidationError("choose what happened to it")
        archived = archive_item(
            store,
            record.inventory_id,
            reason=reason,
            note=fields.get("note"),
            left_on=fields.get("left_on"),
            refund=fields.get("refund"),
            return_shipping=fields.get("return_shipping"),
        )
    except CORRECTABLE as exc:
        problems = {"archive": explain(exc)}
        return _overview(request, store, record, archiving=fields, problems=problems)
    message = "Changes saved."
    if record.status != "archived":
        message = f"{record.inventory_id} archived."
    if archived.archive_reason != record.archive_reason:
        message = f"{message} {cost_when_it_left(archived)}".strip()
    return submitted_forms.remember(
        fields, redirect(f"/inventory/{record.inventory_id}#content", message=message)
    )


@router.post("/inventory/{inventory_id}/bring-back")
async def bring_back_item(request: Request, inventory_id: str):
    await post_fields(request)
    store = open_store()
    record = find_item(store, inventory_id)
    try:
        bring_back(store, record.inventory_id)
    except CORRECTABLE as exc:
        return redirect(f"/inventory/{record.inventory_id}", error_message=explain(exc))
    message = f"{record.inventory_id} is back in stock."
    entered = _entered_before(entered_when_it_left(store, record.inventory_id))
    if entered:
        message += f" {entered} still among its costs."
    return redirect(f"/inventory/{record.inventory_id}", message=message)


@router.get("/inventory/{inventory_id}/history", response_class=HTMLResponse)
def history(request: Request, inventory_id: str):
    store = open_store()
    record = find_item(store, inventory_id)
    details = ItemDetailsRepository(store).get(record.inventory_id)
    return item_page(
        request,
        record,
        "history",
        "history",
        entries=history_entries(
            ItemHistory(store).list(record.inventory_id),
            details.category if details is not None else "",
        ),
        undoable=ItemCorrections(store).undoable(record.inventory_id),
    )


@router.post("/inventory/{inventory_id}/history/{event_id}/undo")
async def undo_edit(request: Request, inventory_id: str, event_id: RecordKey):
    await post_fields(request)
    store = open_store()
    record = find_item(store, inventory_id)
    path = f"/inventory/{record.inventory_id}/history"
    try:
        text = ItemCorrections(store).undo(record.inventory_id, event_id)
    except (*CORRECTABLE, ItemEventNotFoundError) as exc:
        return redirect(path, error_message=explain(exc))
    return redirect(path, message=text if text.endswith(".") else f"{text}.")


@router.get("/inventory/{inventory_id}/attachments/{attachment_id}", response_class=FileResponse)
def inventory_attachment(inventory_id: str, attachment_id: str):
    """Serve only a database-owned attachment resolved inside Flipper's local root."""
    store = open_store()
    service = open_attachments(store)
    try:
        attachment = store.get_attachment(attachment_id, inventory_id=inventory_id)
        path = service.path_for(attachment)
    except (AttachmentNotFoundError, AttachmentValidationError) as exc:
        raise HTTPException(status_code=404, detail="Attachment not found") from exc
    return FileResponse(
        path,
        media_type=attachment.media_type,
        headers={"X-Content-Type-Options": "nosniff"},
    )
