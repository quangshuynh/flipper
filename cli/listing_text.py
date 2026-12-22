"""The command that prints the text to sell an item with. Nothing is published anywhere."""

from __future__ import annotations

import argparse
import sys

from cli.common import add_command, moment, print_wrapped, today
from inventory.errors import InventoryValidationError
from inventory.store import InventoryStore
from marketplace.assistant import compose
from marketplace.channels import channel_key
from marketplace.listing_texts import EDITABLE_STATUSES, ListingTexts, listing_facts, text_checks
from marketplace.platforms import PLATFORMS, Platform, UnknownPlatformError, platform

_KEYS = ", ".join(entry.key for entry in PLATFORMS)


def add_listing_text_command(inventory) -> None:
    text = add_command(
        inventory,
        "listing-text",
        _listing_text,
        "print a title and a description to sell an item with",
        more="It is your own version if you saved one, else it is written from the records. Notes "
        "about it go to the error output, so the text alone can be sent to a file or a program. "
        "Nothing is published.",
    )
    text.add_argument("inventory_id")
    text.add_argument("marketplace", help=_KEYS)


def _listing_text(store: InventoryStore, args: argparse.Namespace) -> None:
    record = store.get(args.inventory_id)
    chosen = _platform(args.marketplace)
    photos = sum(file.is_photo for file in store.list_attachments(record.inventory_id))
    facts = listing_facts(store, record.inventory_id, chosen.key, today=today(), photo_count=photos)
    written = compose(facts, chosen)
    saved = ListingTexts(store).by_platform(record.inventory_id).get(chosen.key)
    title, body = (saved.title, saved.body) if saved else (written.title, written.body)
    print("\n\n".join(filter(None, (title, body))), flush=True)

    origin = (
        f"Your own version for {chosen.label}, saved {moment(saved.saved_at)}"
        if saved
        else f"Written for {chosen.label} from the records of {record.inventory_id}"
    )
    _note(origin)
    if record.status not in EDITABLE_STATUSES:
        _note(f"{record.inventory_id} is {record.status}, so there is nothing left to check.")
        return
    found = text_checks(facts, chosen, written, title, body)
    required = [check.text for check in found if check.severity == "required"]
    advice = [check for check in found if check.severity != "required"]
    _print_checks("Before you post", required or ["Nothing is missing."])
    _print_checks("Worth a look", [check.text for check in advice if check.field != "test"])
    _print_checks("What to test on it", [check.text for check in advice if check.field == "test"])


def _platform(name: str) -> Platform:
    """Find a marketplace that has rules for its texts, by its key or by its name."""
    try:
        return platform(channel_key(name))
    except (UnknownPlatformError, ValueError) as exc:
        raise InventoryValidationError(
            f"there is no listing text for that marketplace; choose one of: {_KEYS}"
        ) from exc


def _print_checks(heading: str, texts: list[str]) -> None:
    if texts:
        _note(heading)
    for text in texts:
        _note(text, indent="  ")


def _note(text: str, *, indent: str = "") -> None:
    print_wrapped(text, indent=indent, file=sys.stderr)
