"""Prices of similar things, for something the owner has and for something they may buy.

Both kinds of page show the same evidence and take the same forms. What differs is the page around
them, so a route passes a :class:`Subject` and a function that shows its page again.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from fastapi import HTTPException, Request
from fastapi.responses import Response

from deals.comparables import ComparableCondition, ComparableType
from hardware.catalog import UnknownCategoryError, category, title_details
from inventory.amounts import format_money, format_percent
from inventory.details import CONDITIONS, ItemDetails
from inventory.errors import RecordNotFoundError
from inventory.store import InventoryStore
from marketplace.channels import CHANNELS
from research.comparable_import import (
    IMPORT_COLUMNS,
    ComparableImportError,
    parse_comparables,
)
from research.estimate import Confidence
from research.evidence import (
    EVIDENCE_LABELS,
    USD,
    ComparableRecord,
    Comparables,
    comparable_fields,
    estimate_from,
    parse_comparable,
)
from research.links import MAX_QUERY_LENGTH, search_links
from web.context import (
    local_today,
    post_fields,
    redirect,
    submitted_forms,
    today,
)
from web.edits import EditForm
from web.item_page import CORRECTABLE, explain
from web.price_chart import Mark, price_chart

KINDS = (
    (ComparableType.SOLD.value, "Sold for"),
    (ComparableType.ACTIVE_ASKING.value, "Asking price"),
)
CONDITION_CHOICES = (*CONDITIONS.items(), (ComparableCondition.UNKNOWN.value, "Not stated"))
CONFIDENCE_LABELS = {
    Confidence.NONE: "No estimate yet",
    Confidence.LOW: "Low confidence",
    Confidence.MEDIUM: "Medium confidence",
    Confidence.HIGH: "High confidence",
}

Show = Callable[..., Response]


@dataclass(frozen=True)
class Subject:
    """What is being priced."""

    number: str  # Q0001 for an item, P0001 for something to buy
    page: str  # the address of the page with its prices
    name: str  # what to search for
    condition: str | None
    currency: str = USD  # prices in any other currency are listed, but never counted
    marks: tuple[Mark, ...] = field(default=())  # own amounts to show beside the prices


@dataclass(frozen=True)
class FoundPrice:
    """One comparable the way the list shows it."""

    record: ComparableRecord
    amount: str  # what the estimate uses
    origin: str  # how that amount came together
    when: str
    condition: str


def search_name(title: str, details: ItemDetails | None) -> str:
    """Brand, model and capacity, or the title of something without a model."""
    if details is None or not details.model:
        return title[:MAX_QUERY_LENGTH]
    words = [details.brand, details.model]
    try:
        known = title_details(category(details.category), details.attributes)
        # A capacity makes another product of it. A socket or a color does not.
        words += [text for text in known[:1] if text.endswith(("GB", "TB"))]
    except UnknownCategoryError:
        pass
    said, name = set(), []
    for word in " ".join(filter(None, words)).split():
        if word.casefold() not in said:
            said.add(word.casefold())
            name.append(word)
    return " ".join(name)[:MAX_QUERY_LENGTH]


def evidence(
    records: Sequence[ComparableRecord], subject: Subject, *, query: str = "", added: str = ""
) -> dict[str, object]:
    """Everything the evidence parts of a page show, under the names their template uses.

    ``added`` is the number of the price that was entered just before, to confirm it beside the
    form for the next one.
    """
    estimate = estimate_from(
        records, condition=subject.condition, today=today(), currency=subject.currency
    )
    counted = [record for record in records if not record.excluded]
    query = " ".join((query or subject.name).split())[:MAX_QUERY_LENGTH]
    return {
        "estimate": estimate,
        "confidence": CONFIDENCE_LABELS[estimate.confidence],
        "chart": price_chart(
            [record.observation() for record in records if record.currency == subject.currency],
            estimate,
            subject.marks,
            subject.currency,
        ),
        "sold": _listed(counted, subject.currency, ComparableType.SOLD),
        "asking": _listed(counted, subject.currency, ComparableType.ACTIVE_ASKING),
        "left_out": _listed([record for record in records if record.excluded], subject.currency),
        "links": search_links(query) if query else (),
        "query": query,
        "just_added": next((_name(row) for row in records if row.comparable_id == added), ""),
        "prices_page": subject.page,
        "price_currency": subject.currency,
        **choices(),
    }


def choices() -> dict[str, object]:
    """What the form for one price offers."""
    return {
        "price_kinds": KINDS,
        "price_conditions": CONDITION_CHOICES,
        "price_sites": tuple(CHANNELS.values()),
        "import_columns": IMPORT_COLUMNS,
        "local_today": local_today().isoformat(),
    }


def _listed(
    records: Sequence[ComparableRecord], currency: str, kind: ComparableType | None = None
) -> list[FoundPrice]:
    """Newest first, because an old price says less about today."""
    chosen = [record for record in records if kind is None or record.evidence_type is kind]
    chosen.sort(key=lambda record: record.event_date or record.observed_on, reverse=True)
    # A list of both kinds has no heading that says which prices somebody really paid.
    return [_found(record, currency, name_asking=kind is None) for record in chosen]


def _found(record: ComparableRecord, currency: str, *, name_asking: bool) -> FoundPrice:
    seen = f"seen {record.observed_on}"
    if record.evidence_type is ComparableType.SOLD:
        when = f"sold {record.event_date}" if record.event_date else f"sold, date unknown, {seen}"
    else:
        since = f"listed {record.event_date}, " if record.event_date else ""
        when = f"{'asking price, ' if name_asking else ''}{since}{seen}"
    unknown = record.condition is ComparableCondition.UNKNOWN
    return FoundPrice(
        record=record,
        amount=format_money(record.observation().adjusted_cents, record.currency),
        origin=_origin(record, currency),
        when=when,
        condition="Condition not stated" if unknown else CONDITIONS[record.condition.value],
    )


def _origin(record: ComparableRecord, currency: str) -> str:
    text = format_money(record.price_cents, record.currency)
    if record.buyer_shipping_cents is None:
        text += ", shipping not recorded"
    elif record.buyer_shipping_cents:
        text += f" plus {format_money(record.buyer_shipping_cents, record.currency)} shipping"
    else:
        text += " with free shipping"
    changes = []
    if record.adjustment_bps:
        sign = "-" if record.adjustment_bps < 0 else "+"
        changes.append(f"{sign}{format_percent(abs(record.adjustment_bps))}%")
    if record.adjustment_cents:
        changes.append(format_money(record.adjustment_cents, record.currency))
    if changes:
        text += f", adjusted by {' and '.join(changes)}"
        text += f": {record.adjustment_note}" if record.adjustment_note else ""
    if record.currency != currency:
        text += ". Not used, because Flipper never converts currencies"
    return text


# Forms


def own_price(store: InventoryStore, subject: Subject, comparable_id: str) -> ComparableRecord:
    """Return a price only on the page of the thing it was collected for."""
    try:
        record = Comparables(store).get(comparable_id)
    except RecordNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Price not found") from exc
    if record.owner != subject.number:
        raise HTTPException(status_code=404, detail="Price not found")
    return record


async def add_price(
    request: Request, store: InventoryStore, subject: Subject, show: Show
) -> Response:
    fields = await post_fields(request)
    if (earlier := submitted_forms.earlier(fields)) is not None:
        return earlier
    try:
        # The form has no field for a currency. Its labels name the one that counts here.
        entered = parse_comparable({"currency": subject.currency, **fields}, today=local_today())
        record = Comparables(store).add(subject.number, entered)
    except CORRECTABLE as exc:
        return show(price=fields, error_message=explain(exc), status_code=400)
    return submitted_forms.remember(
        fields,
        redirect(f"{subject.page}#add", added=record.comparable_id),
    )


async def import_prices(
    request: Request, store: InventoryStore, subject: Subject, show: Show
) -> Response:
    fields = await post_fields(request, strip=False)
    text = fields.get("rows", "")
    pasted = {"rows": text, "observed_date": fields.get("observed_date", "").strip()}
    try:
        rows = parse_comparables(text, today=local_today())
        added = Comparables(store).add_imported(
            subject.number, rows, observed_on=pasted["observed_date"]
        )
    except ComparableImportError as exc:
        return show(
            pasted=pasted,
            import_problems=exc.problems,
            import_omitted=exc.omitted,
            error_message="Nothing was added yet. Correct these rows and paste them again.",
            status_code=400,
        )
    except CORRECTABLE as exc:
        return show(pasted=pasted, error_message=explain(exc), status_code=400)
    known = len(rows) - len(added)
    message = f"{len(added)} {'price' if len(added) == 1 else 'prices'} added."
    if known:
        message += f" {known} {'was' if known == 1 else 'were'} already there."
    return redirect(subject.page, message=message)


def price_form(price: ComparableRecord, sent: Mapping[str, str] | None = None) -> EditForm:
    return EditForm("price", comparable_fields(price), sent)


async def save_price(
    request: Request, store: InventoryStore, subject: Subject, comparable_id: str, show: Show
) -> Response:
    before = own_price(store, subject, comparable_id)
    # The labels name the currency of this price, which saving the form never changes.
    fields = {"currency": before.currency} | await post_fields(request)
    form = price_form(before, fields)
    try:
        form.check()
        entered = parse_comparable(fields, today=local_today())
        record = Comparables(store).update(before.comparable_id, entered)
    except CORRECTABLE as exc:
        return show(form, error_message=explain(exc), status_code=400)
    return redirect(subject.page, message=f"{_name(record)} saved.")


async def leave_out(
    request: Request, store: InventoryStore, subject: Subject, comparable_id: str, excluded: bool
) -> Response:
    await post_fields(request)
    record = own_price(store, subject, comparable_id)
    try:
        Comparables(store).set_excluded(record.comparable_id, excluded)
    except CORRECTABLE as exc:
        return redirect(subject.page, error_message=explain(exc))
    outcome = "left out. The estimate no longer uses it" if excluded else "counts again"
    return redirect(subject.page, message=f"{_name(record)} {outcome}.")


async def remove_price(
    request: Request, store: InventoryStore, subject: Subject, comparable_id: str
) -> Response:
    await post_fields(request)
    record = own_price(store, subject, comparable_id)
    try:
        Comparables(store).remove(record.comparable_id)
    except CORRECTABLE as exc:
        return redirect(subject.page, error_message=explain(exc))
    return redirect(subject.page, message=f"{_name(record)} removed.")


def _name(record: ComparableRecord) -> str:
    kind = EVIDENCE_LABELS[record.evidence_type]
    return f"{kind.capitalize()} {format_money(record.price_cents, record.currency)}"
