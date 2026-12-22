"""The fees the owner expects to pay, as named profiles that every price estimate can use."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from inventory.errors import RecordNotFoundError
from marketplace.channels import CHANNELS
from marketplace.fee_profiles import FeeProfile, FeeProfiles, parse_profile, profile_fields
from web.context import open_store, post_fields, redirect, render, submitted_forms
from web.item_page import CORRECTABLE, explain

router = APIRouter()

# A new profile starts with typed zeros where most marketplaces charge nothing, but the percentage
# and the fixed fee are left for the owner to fill in.
NEW_PROFILE = {
    "platform": "ebay",
    "minimum": "0",
    "promoted": "0",
    "payment_percent": "0",
    "payment_fixed": "0",
    "on_buyer_shipping": "yes",
}


def _find(profiles: FeeProfiles, profile_id: str) -> FeeProfile:
    try:
        if not (profile_id.isascii() and profile_id.isdigit() and len(profile_id) < 19):
            raise RecordNotFoundError(profile_id)
        return profiles.get(int(profile_id))
    except RecordNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Fee profile not found") from exc


def _show(request: Request, **context) -> Response:
    profiles = FeeProfiles(open_store())
    return render(
        request,
        "fees.html",
        **{
            "section": "settings",
            "title": "Selling fees",
            "message": request.query_params.get("message", ""),
            "error_message": request.query_params.get("error_message", ""),
            "profiles": profiles.list(),
            "published": profiles.unused_presets(),
            "platforms": tuple(CHANNELS.items()),
            "fields": NEW_PROFILE,
            "is_new": False,
            **context,
        },
    )


@router.get("/settings/fees", response_class=HTMLResponse)
def fees_page(request: Request):
    return _show(request)


@router.post("/settings/fees")
async def add_profile(request: Request):
    fields = await post_fields(request)
    if (earlier := submitted_forms.earlier(fields.get("form_token", ""))) is not None:
        return earlier
    try:
        store = open_store()
        profile = FeeProfiles(store).create(parse_profile(fields, now=store.now()))
    except CORRECTABLE as exc:
        return _show(
            request, fields=fields, is_new=True, error_message=explain(exc), status_code=400
        )
    return submitted_forms.remember(
        fields.get("form_token", ""), redirect("/settings/fees", message=f"{profile.name} added.")
    )


@router.post("/settings/fees/published/{preset_key}")
async def copy_published(request: Request, preset_key: str):
    await post_fields(request)
    try:
        profile = FeeProfiles(open_store()).from_preset(preset_key)
    except CORRECTABLE as exc:
        return redirect("/settings/fees", error_message=explain(exc))
    return redirect("/settings/fees", message=f"{profile.name} added.")


def _show_profile(request: Request, profile: FeeProfile, fields, **context) -> Response:
    return render(
        request,
        "fee_profile.html",
        section="settings",
        title=profile.name,
        profile=profile,
        fields=fields,
        platforms=tuple(CHANNELS.items()),
        **context,
    )


@router.get("/settings/fees/{profile_id}", response_class=HTMLResponse)
def profile_page(request: Request, profile_id: str):
    profile = _find(FeeProfiles(open_store()), profile_id)
    return _show_profile(request, profile, profile_fields(profile.facts))


@router.post("/settings/fees/{profile_id}")
async def save_profile(request: Request, profile_id: str):
    fields = await post_fields(request)
    store = open_store()
    profiles = FeeProfiles(store)
    profile = _find(profiles, profile_id)
    try:
        profile = profiles.update(profile.internal_id, parse_profile(fields, now=store.now()))
    except CORRECTABLE as exc:
        return _show_profile(request, profile, fields, error_message=explain(exc), status_code=400)
    return redirect("/settings/fees", message=f"{profile.name} saved.")


@router.post("/settings/fees/{profile_id}/remove")
async def remove_profile(request: Request, profile_id: str):
    await post_fields(request)
    profiles = FeeProfiles(open_store())
    profile = _find(profiles, profile_id)
    profiles.delete(profile.internal_id)
    return redirect("/settings/fees", message=f"{profile.name} removed.")
