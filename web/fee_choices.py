"""Choosing fees for an estimate, on the pricing page of an item and for a possible purchase."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from marketplace.fee_profiles import FeeProfiles

PUBLISHED = "published:"  # marks a choice that becomes one of the owner's profiles when saved


def fee_choices(profiles: FeeProfiles) -> list[tuple[str, str]]:
    """The owner's profiles first, then published fees that are copied once they are chosen."""
    return [
        *((str(profile.internal_id), profile.name) for profile in profiles.list()),
        *(
            (f"{PUBLISHED}{preset.key}", f"{preset.name} (published fees)")
            for preset in profiles.unused_presets()
        ),
    ]


def own_fees(
    profiles: FeeProfiles,
    fields: dict[str, str],
    check: Callable[[dict[str, str]], Any],
    *,
    can_change: bool,
) -> tuple[dict[str, str], str]:
    """Replace a choice of published fees by a copy that belongs to the owner.

    Returns the form to store, and what to tell the owner about the copy. A form that will be
    refused leaves no unused profile behind: ``check`` reads everything else in it first, and
    nothing is copied for something that can no longer be changed.
    """
    chosen = fields.get("fee_profile", "")
    if not chosen.startswith(PUBLISHED):
        return fields, ""
    form = fields | {"fee_profile": ""}
    check(form)
    if not can_change:
        return form, ""
    profile = profiles.from_preset(chosen.removeprefix(PUBLISHED))
    return (
        form | {"fee_profile": str(profile.internal_id)},
        f" {profile.name} is now one of your fee profiles.",
    )
