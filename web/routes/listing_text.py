"""The text that sells an item: one for each marketplace, to edit, copy, and post by hand."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response

from inventory.store import InventoryRecord, InventoryStore
from marketplace.assistant import (
    Check,
    ListingFacts,
    PlatformDraft,
    checks,
    compose,
    photo_checklist,
    text_problems,
    undisclosed,
)
from marketplace.listing_texts import ListingTexts, SavedText, listing_facts
from marketplace.listings import MarketplaceListings
from marketplace.platforms import PLATFORMS, Platform, UnknownPlatformError, platform
from marketplace.pricing import ItemPricing
from web.context import (
    TEXT_FORM_LIMIT_BYTES,
    local_today,
    open_attachments,
    open_store,
    post_fields,
    redirect,
)
from web.item_page import CORRECTABLE, explain, find_item, item_page

router = APIRouter()


@router.get("/inventory/{inventory_id}/listing", response_class=HTMLResponse)
def listing_text(request: Request, inventory_id: str, wanted: str = Query("", alias="for")):
    store = open_store()
    record = find_item(store, inventory_id)
    texts = ListingTexts(store).by_platform(record.inventory_id)
    return _show(request, store, record, _platform(wanted or _usual_platform(store, record, texts)))


@router.post("/inventory/{inventory_id}/listing")
async def save_listing_text(request: Request, inventory_id: str):
    fields = await post_fields(request, limit=TEXT_FORM_LIMIT_BYTES)
    store = open_store()
    record = find_item(store, inventory_id)
    chosen = _platform(fields.get("platform", ""))
    texts = ListingTexts(store)
    typed = (fields.get("title", ""), fields.get("description", ""))
    written = compose(_facts(store, record, chosen), chosen)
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
        if _lines(*typed) == _lines(written.title, written.body):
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
            typed=typed,
            error_message=explain(exc),
            status_code=400,
        )
    return _back(record, chosen, message=message)


@router.post("/inventory/{inventory_id}/listing/flaws")
async def save_flaws(request: Request, inventory_id: str):
    fields = await post_fields(request, limit=TEXT_FORM_LIMIT_BYTES)
    store = open_store()
    record = find_item(store, inventory_id)
    chosen = _platform(fields.get("platform", ""))
    flaws = fields.get("flaws", "")
    try:
        ListingTexts(store).save_flaws(record.inventory_id, flaws)
    except CORRECTABLE as exc:
        return _show(
            request,
            store,
            record,
            chosen,
            typed_flaws=flaws,
            error_message=explain(exc),
            status_code=400,
        )
    return _back(record, chosen, message="Flaws saved.")


def _show(
    request: Request,
    store: InventoryStore,
    record: InventoryRecord,
    chosen: Platform,
    *,
    typed: tuple[str, str] | None = None,
    typed_flaws: str | None = None,
    **context,
) -> Response:
    facts = _facts(store, record, chosen)
    written = compose(facts, chosen)
    saved = ListingTexts(store).by_platform(record.inventory_id).get(chosen.key)
    title, body = typed or ((saved.title, saved.body) if saved else (written.title, written.body))
    found = _checks(facts, chosen, written, title, body)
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
        is_unsaved=typed is not None,
        draft=written,
        facts=facts,
        flaws=facts.defects if typed_flaws is None else typed_flaws,
        required=[check for check in found if check.severity == "required"],
        advice=[check for check in found if check.severity != "required" and check.field != "test"],
        tests=[check for check in found if check.field == "test"],
        photos=_photos(store, record),
        photo_ideas=photo_checklist(facts, chosen),
        **context,
    )


def _checks(
    facts: ListingFacts, chosen: Platform, written: PlatformDraft, title: str, body: str
) -> list[Check]:
    """What to settle before posting the text that is on the page, edited or not."""
    found = list(checks(facts, chosen))
    if _lines(title, body) != _lines(written.title, written.body):
        # These are about the text that Flipper would write, which is not the one on the page.
        found = [check for check in found if check.field != "text"]
        found += [Check("required", text, "text") for text in undisclosed(facts, title, body)]
    known = {check.text for check in found}
    found += [
        Check("required", text, "text")
        for text in text_problems(title, body, chosen)
        if text not in known
    ]
    return found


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
        if attachment.media_type.startswith("image/")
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


def _lines(title: str, body: str) -> list[str]:
    """A title and text in the form a browser sends them back, for comparing."""
    return [" ".join(title.split()), *(line.rstrip() for line in body.strip().splitlines())]


def _back(record: InventoryRecord, chosen: Platform, *, message: str) -> Response:
    page = f"/inventory/{record.inventory_id}/listing"
    return redirect(page, **{"for": chosen.key, "message": message})
