"""The text that sells an item: one for each marketplace, to edit, copy, and post by hand."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response

from inventory.store import InventoryRecord, InventoryStore
from marketplace.assistant import ListingFacts, PlatformDraft, compose, photo_checklist
from marketplace.listing_texts import (
    ListingTexts,
    SavedText,
    listing_facts,
    text_checks,
    text_lines,
)
from marketplace.listings import MarketplaceListings
from marketplace.platforms import PLATFORMS, Platform, UnknownPlatformError, platform
from marketplace.pricing import ItemPricing
from web.context import (
    local_today,
    open_attachments,
    open_store,
    post_fields,
    redirect,
)
from web.edits import EditForm
from web.item_page import CORRECTABLE, IN_STOCK, explain, find_item, item_page, refusals

router = APIRouter()


@router.get("/inventory/{inventory_id}/listing", response_class=HTMLResponse)
def listing_text(request: Request, inventory_id: str, wanted: str = Query("", alias="for")):
    store = open_store()
    record = find_item(store, inventory_id)
    texts = ListingTexts(store).by_platform(record.inventory_id)
    return _show(request, store, record, _platform(wanted or _usual_platform(store, record, texts)))


@router.post("/inventory/{inventory_id}/listing")
async def save_listing_text(request: Request, inventory_id: str):
    fields = await post_fields(request)
    store = open_store()
    record = find_item(store, inventory_id)
    chosen = _platform(fields.get("platform", ""))
    texts = ListingTexts(store)
    typed = (fields.get("title", ""), fields.get("description", ""))
    written = compose(_facts(store, record, chosen), chosen)
    saved = texts.by_platform(record.inventory_id).get(chosen.key)
    if fields.get("action") == "rewrite":
        return _show(
            request,
            store,
            record,
            chosen,
            typed=(written.title, written.body),
            message=f"Written from the records of {record.inventory_id} again. "
            "Save the text to keep it.",
        )
    try:
        _text_form(saved, written, fields).check()
        if text_lines(*typed) == text_lines(written.title, written.body):
            texts.remove(record.inventory_id, chosen.key)
            message = "This is the text from the records, so it keeps following them."
        else:
            texts.save(record.inventory_id, chosen.key, title=typed[0], body=typed[1])
            message = f"Your text for {chosen.label} is saved."
    except CORRECTABLE as exc:
        return _show(
            request,
            store,
            record,
            chosen,
            sent=fields,
            error_message=explain(exc),
            status_code=400,
        )
    return _back(record, chosen, message=message)


@router.post("/inventory/{inventory_id}/listing/flaws")
async def save_flaws(request: Request, inventory_id: str):
    fields = await post_fields(request)
    store = open_store()
    record = find_item(store, inventory_id)
    chosen = _platform(fields.get("platform", ""))
    try:
        _flaws_form(_facts(store, record, chosen), fields).check()
        ListingTexts(store).save_flaws(record.inventory_id, fields.get("flaws", ""))
    except CORRECTABLE as exc:
        return _show(
            request,
            store,
            record,
            chosen,
            sent_flaws=fields,
            problems={"flaws": explain(exc)},
            status_code=400,
        )
    return _back(record, chosen, message="Flaws saved.")


def _text_form(
    saved: SavedText | None, written: PlatformDraft, sent: dict[str, str] | None = None
) -> EditForm:
    """The form holds the owner's own version, or the text that is written from the records."""
    title, body = (saved.title, saved.body) if saved else (written.title, written.body)
    return EditForm("text", {"title": title, "description": body}, sent)


def _flaws_form(facts: ListingFacts, sent: dict[str, str] | None = None) -> EditForm:
    return EditForm("flaws", {"flaws": facts.defects}, sent)


def _show(
    request: Request,
    store: InventoryStore,
    record: InventoryRecord,
    chosen: Platform,
    *,
    typed: tuple[str, str] | None = None,
    sent: dict[str, str] | None = None,
    sent_flaws: dict[str, str] | None = None,
    problems: dict[str, str] | None = None,
    **context,
) -> Response:
    """Render the page. ``typed`` is a text to look at first, and what was sent came back."""
    facts = _facts(store, record, chosen)
    written = compose(facts, chosen)
    saved = ListingTexts(store).by_platform(record.inventory_id).get(chosen.key)
    text, flaws = _text_form(saved, written, sent), _flaws_form(facts, sent_flaws)
    title, body = typed or (text.values.get("title", ""), text.values.get("description", ""))
    found = text_checks(facts, chosen, written, title, body)
    return item_page(
        request,
        record,
        "listing",
        "listing",
        platform=chosen,
        platforms=PLATFORMS,
        listing_title=title,
        body=body,
        saved=saved,
        is_unsaved=typed is not None or sent is not None,
        edits={text.scope: text, flaws.scope: flaws},
        draft=written,
        facts=facts,
        flaws=flaws.values.get("flaws", ""),
        required=[check for check in found if check.severity == "required"],
        advice=[check for check in found if check.severity != "required" and check.field != "test"],
        tests=[check for check in found if check.field == "test"],
        photos=_photos(store, record),
        photo_ideas=photo_checklist(facts, chosen),
        earlier_condition=ListingTexts(store).earlier_condition(record.inventory_id),
        **refusals(problems, flaws=record.status in IN_STOCK),
        **context,
    )


def _facts(store: InventoryStore, record: InventoryRecord, chosen: Platform) -> ListingFacts:
    return listing_facts(
        store,
        record.inventory_id,
        chosen.key,
        today=local_today(),
        photo_count=len(_photos(store, record)),
    )


def _photos(store: InventoryStore, record: InventoryRecord) -> list:
    return [
        attachment
        for attachment in open_attachments(store).list(record.inventory_id)
        if attachment.is_photo
    ]


def _platform(key: str) -> Platform:
    try:
        return platform(key)
    except UnknownPlatformError as exc:
        raise HTTPException(status_code=404, detail="Unknown marketplace") from exc


def _usual_platform(
    store: InventoryStore, record: InventoryRecord, texts: dict[str, SavedText]
) -> str:
    """Where the owner sells this item, as far as the records tell. Otherwise eBay."""
    known = {entry.key for entry in PLATFORMS}
    active = MarketplaceListings(store).list(record.inventory_id, active_only=True)
    fees = ItemPricing(store).plan(record.inventory_id).profile
    likely = [
        *(listing.platform for listing in active),
        *texts,
        *((fees.facts.platform,) if fees is not None else ()),
    ]
    return next((key for key in likely if key in known), "ebay")


def _back(record: InventoryRecord, chosen: Platform, *, message: str) -> Response:
    page = f"/inventory/{record.inventory_id}/listing#content"
    return redirect(page, **{"for": chosen.key, "message": message})
