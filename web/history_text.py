"""An item's history as sentences: what each edit replaced, in the words the forms use."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from hardware.attributes import AttributeSpec, format_value
from hardware.catalog import CATEGORIES, UnknownCategoryError, category
from inventory.amounts import format_money
from inventory.costs import ALL_IN, ITEMIZED, PURCHASE_FIELD_LABELS
from inventory.details import CONDITIONS, COSMETIC_GRADES, FIELD_LABELS, WARRANTY_STATUSES
from inventory.events import ItemEvent
from inventory.store import ITEM_FIELD_LABELS
from marketplace.listings import END_REASONS
from web.context import money

# The summary of any other event already says everything that changed.
_EDITS = frozenset(
    {
        "edited",
        "costs_edited",
        "details_edited",
        "listing_edited",
        "offer_edited",
        "sale_edited",
        "comparable_edited",
        "travel_recorded",
        "travel_cleared",
    }
)
_ATTRIBUTE = "attributes."
_Specs = Mapping[str, AttributeSpec]
# Categories use the same key for the same fact, but name it in their own words: the memory of a
# graphics card is "Video memory".
_SPECS_BY_CATEGORY: dict[str, _Specs] = {
    spec.key: {attribute.key: attribute for attribute in spec.attributes} for spec in CATEGORIES
}
_ANY_SPEC: _Specs = {
    key: spec for specs in _SPECS_BY_CATEGORY.values() for key, spec in specs.items()
}
_LABELS = {
    **ITEM_FIELD_LABELS,
    **PURCHASE_FIELD_LABELS,
    **FIELD_LABELS,
    "asking_price_cents": "asking price",
    "buyer_shipping_cents": "shipping the buyer pays",
    "listed_on": "listing date",
    "ended_on": "end date",
    "end_reason": "why it ended",
    "url": "link",
    "note": "note",
    "price_cents": "price",
    "sold_on": "sale date",
    "amount_cents": "amount",
    "counter_cents": "counter-offer",
    "received_on": "date received",
    "decided_on": "date decided",
    "offer_status": "answer",
}
_CHOICES = {
    "condition": CONDITIONS,
    "cosmetic_grade": COSMETIC_GRADES,
    "warranty_status": WARRANTY_STATUSES,
    "cost_scope": {ALL_IN: "everything I paid", ITEMIZED: "without tax and shipping"},
    "end_reason": END_REASONS,
}
_TRAVEL_AMOUNTS = frozenset({"fuel", "other expenses"})


@dataclass(frozen=True)
class ChangeLine:
    """One field that an edit changed, as text. An empty text says that nothing was recorded."""

    label: str
    before: str
    after: str


@dataclass(frozen=True)
class HistoryEntry:
    """One event with the lines that say what it replaced."""

    event: ItemEvent
    lines: tuple[ChangeLine, ...]


def history_entries(events: Sequence[ItemEvent], category_now: str = "") -> list[HistoryEntry]:
    """Put events into words, newest first as ``ItemHistory`` returns them.

    ``category_now`` is the item's present category. Going back in time from there gives the one
    that held when each edit was made.
    """
    entries = []
    key = category_now
    for event in events:
        before, after = event.changes.get("category", (key, key))
        specs = {**_ANY_SPEC, **_specs(before), **_specs(after)}
        entries.append(HistoryEntry(event, _lines(event, specs)))
        key = before
    return entries


def _specs(category_key: object) -> _Specs:
    return _SPECS_BY_CATEGORY.get(str(category_key), {})


def _lines(event: ItemEvent, specs: _Specs) -> tuple[ChangeLine, ...]:
    if event.kind not in _EDITS:
        return ()
    return tuple(
        ChangeLine(_label(name, specs), _text(name, before, specs), _text(name, after, specs))
        for name, (before, after) in event.changes.items()
    )


def _label(name: str, specs: _Specs) -> str:
    if name.startswith(_ATTRIBUTE):
        key = name.removeprefix(_ATTRIBUTE)
        known = specs.get(key)
        return key.replace("_", " ").capitalize() if known is None else known.label
    label = _LABELS.get(name, name.removesuffix("_cents").replace("_", " "))
    return label[:1].upper() + label[1:]


def _text(name: str, value: object, specs: _Specs) -> str:
    if value is None or value == "" or value == []:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, list):
        return ", ".join(str(entry) for entry in value)
    if isinstance(value, int) and name.endswith("_cents"):
        return format_money(value)
    if name in _TRAVEL_AMOUNTS:
        return money(Decimal(str(value)))
    if name.startswith(_ATTRIBUTE):
        spec = specs.get(name.removeprefix(_ATTRIBUTE))
        return str(value) if spec is None else format_value(spec, value)  # type: ignore[arg-type]
    if name == "category":
        try:
            return category(str(value)).label
        except UnknownCategoryError:
            return str(value)
    if name in _CHOICES:
        return _CHOICES[name].get(str(value), str(value))
    return str(value)
