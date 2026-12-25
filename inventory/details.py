"""What an item is, what state it is in, and the serial numbers of the unit itself.

The questions come from ``hardware.catalog``. ``None`` and empty text mean that a question was not
answered, which is never the same as "no" or "none". The catalog changes over time, so an answer
can outlive its question. It then stays with the item for as long as the category does.

Serial numbers are kept apart from everything else because they identify one physical unit. Only
``ItemDetailsRepository.reveal_serial`` returns a full number. Lists carry a masked form, and
history says that a serial number was added or removed, never which one.
"""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date
from typing import TYPE_CHECKING

from hardware.attributes import AttributeValidationError, Value, input_value, parse_value
from hardware.catalog import (
    CATEGORIES,
    CategorySpec,
    UnknownCategoryError,
    category,
    parse_attributes,
)
from inventory.amounts import clean_text, parse_day
from inventory.errors import InventoryValidationError, RecordNotFoundError
from inventory.events import Change, Scalar, record_event

if TYPE_CHECKING:
    from inventory.store import InventoryStore

CONDITIONS: dict[str, str] = {
    "new": "New",
    "open_box": "Open box",
    "used_tested": "Used, tested working",
    "used_untested": "Used, not tested",
    "for_parts": "For parts or not working",
}
COSMETIC_GRADES: dict[str, str] = {
    "like_new": "Like new",
    "good": "Good",
    "fair": "Fair",
    "poor": "Poor",
}
WARRANTY_STATUSES: dict[str, str] = {
    "active": "Active",
    "expired": "Expired",
    "none": "No warranty",
}

# What messages and history call each field. Attributes use their label from the catalog.
FIELD_LABELS: dict[str, str] = {
    "category": "category",
    "brand": "brand",
    "model": "model",
    "part_number": "part number",
    "condition": "condition",
    "cosmetic_grade": "cosmetic grade",
    "condition_notes": "condition notes",
    "included": "included accessories",
    "missing": "missing parts",
    "warranty_status": "warranty status",
    "warranty_expires_on": "warranty expiry date",
    "warranty_transferable": "warranty transfer",
    "warranty_note": "warranty note",
}

ACCESSORY_COUNT_MAX = 40
ACCESSORY_LENGTH_MAX = 120
SERIAL_MAX = 100
SERIAL_LABEL_MAX = 60
EXPIRY_NOTICE_DAYS = 60

_DEFAULT_CATEGORY = "general"
_ATTRIBUTE = "attributes."
_TEXT_LIMITS = {
    "brand": 60,
    "model": 120,
    "part_number": 60,
    "condition_notes": 2000,
    "warranty_note": 500,
}
_MULTILINE = frozenset({"condition_notes", "warranty_note"})
_CHOICES = {
    "condition": CONDITIONS,
    "cosmetic_grade": COSMETIC_GRADES,
    "warranty_status": WARRANTY_STATUSES,
}
# Plain text under the same name in ItemDetails, in the form, and in the database.
_PLAIN_FIELDS = (*_TEXT_LIMITS, *_CHOICES, "warranty_expires_on")
_YES_NO = {"": None, "yes": True, "no": False}

_MASK = "****"
_SEPARATORS = re.compile(r"[\s\-\u2010-\u2015\u2212]+")  # spaces and every common hyphen or dash


class SerialNotFoundError(RecordNotFoundError):
    """The item has no serial number under the requested key."""


@dataclass(frozen=True)
class ItemDetails:
    """What is recorded about one item. ``None`` and empty mean that nobody recorded it."""

    category: str = _DEFAULT_CATEGORY
    brand: str = ""
    model: str = ""
    part_number: str = ""
    attributes: Mapping[str, Value] = field(default_factory=dict)
    condition: str | None = None
    cosmetic_grade: str | None = None
    condition_notes: str = ""
    included: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    warranty_status: str | None = None
    warranty_expires_on: str | None = None
    warranty_transferable: bool | None = None
    warranty_note: str = ""


@dataclass(frozen=True)
class SerialRecord:
    """One serial number as a list may show it. It never carries the full number."""

    key: int
    label: str
    masked: str
    created_at: str


def parse_details(fields: Mapping[str, str]) -> ItemDetails:
    """Read a submitted form. Blank means not recorded, and fields of other forms are ignored."""
    spec = _chosen_category(fields.get("category", "").strip() or _DEFAULT_CATEGORY)
    answers = {
        name.removeprefix("attr:"): text
        for name, text in fields.items()
        if name.startswith("attr:")
    }
    ticked = [
        name.removeprefix("included:")
        for name, text in fields.items()
        if name.startswith("included:") and text == "on"
    ]
    transferable = fields.get("warranty_transferable", "").strip()
    if transferable not in _YES_NO:
        raise InventoryValidationError(
            f"{FIELD_LABELS['warranty_transferable']} must be yes, no, or left blank"
        )
    return _checked(
        ItemDetails(
            category=spec.key,
            attributes=_read_answers(spec, answers),
            included=(*ticked, *fields.get("included_other", "").splitlines()),
            missing=tuple(fields.get("missing", "").splitlines()),
            warranty_transferable=_YES_NO[transferable],
            **{name: fields.get(name, "") for name in _PLAIN_FIELDS},
        )
    )


def form_fields(details: ItemDetails) -> dict[str, str]:
    """Text for a prefilled form, which :func:`parse_details` reads back as the same details.

    A form has no place for two things: an answer whose question or choice is gone from the
    catalog, and the order of accessories, since ticked ones come first. Saving the form leaves
    both as they were, see :func:`write_details`.
    """
    spec = _category_or_blank(details.category)
    fields = {"category": details.category}
    for name in _PLAIN_FIELDS:
        fields[name] = getattr(details, name) or ""
    for attribute in spec.attributes:
        value = details.attributes.get(attribute.key)
        fields[f"attr:{attribute.key}"] = _form_text(spec, attribute.key, value) or ""
    typed = []
    for name in details.included:
        if name in spec.accessories:
            fields[f"included:{name}"] = "on"
        else:
            typed.append(name)
    fields["included_other"] = "\n".join(typed)
    fields["missing"] = "\n".join(details.missing)
    fields["warranty_transferable"] = next(
        text for text, value in _YES_NO.items() if value == details.warranty_transferable
    )
    return fields


def facts(details: ItemDetails) -> dict[str, Scalar | list[str]]:
    """Flatten details for history. ``None`` marks every field that is not recorded."""
    flat: dict[str, Scalar | list[str]] = {}
    for name in FIELD_LABELS:
        value = getattr(details, name)
        if isinstance(value, tuple):
            flat[name] = list(value) or None
        else:
            flat[name] = None if value == "" else value
    for key, value in details.attributes.items():
        flat[f"{_ATTRIBUTE}{key}"] = value
    return flat


def details_from_facts(facts: Mapping[str, Scalar | list[str]]) -> ItemDetails:
    """Rebuild details from :func:`facts`, also after history has stored them as JSON."""
    values: dict = {}
    attributes: dict[str, Value] = {}
    for name, value in facts.items():
        if not name.startswith(_ATTRIBUTE) and name not in FIELD_LABELS:
            raise InventoryValidationError(f"{name} is not a field of the item details")
        if value is None:
            continue
        if name.startswith(_ATTRIBUTE):
            attributes[name.removeprefix(_ATTRIBUTE)] = value
        else:
            values[name] = tuple(value) if isinstance(value, list) else value
    return ItemDetails(attributes=attributes, **values)


def same_product(model: ItemDetails | None, unit: ItemDetails) -> ItemDetails:
    """Describe another unit of a product that is already described.

    The brand, the model, and what a listing title says about it are the same for every unit.
    Condition, test results, accessories, and warranty belong to one unit and are never copied.
    """
    if model is None or model.category != unit.category:
        return unit
    in_titles = {
        entry.key for entry in _category_or_blank(model.category).attributes if entry.title_format
    }
    return replace(
        unit,
        brand=model.brand,
        model=model.model,
        part_number=model.part_number,
        attributes={key: value for key, value in model.attributes.items() if key in in_titles},
    )


def warranty_state(details: ItemDetails, *, today: date) -> tuple[str, str]:
    """Return what holds today: "unknown" or a key of ``WARRANTY_STATUSES``, and one sentence.

    The expiry date is the last day of cover. From the next day on, a warranty that was recorded
    as active is reported as expired. What was recorded is not rewritten.
    """
    status, expiry = details.warranty_status, details.warranty_expires_on
    if status is None:
        only = f", only an expiry date of {expiry}" if expiry else ""
        return "unknown", f"Warranty status is not recorded{only}."
    if status == "none":
        return "none", "No warranty."
    if expiry is None:
        if status == "active":
            return "active", "Under warranty, but the expiry date is not recorded."
        return "expired", "Warranty has expired."
    days_left = (date.fromisoformat(expiry) - today).days
    if days_left < 0:
        return "expired", f"Warranty expired on {expiry}."
    if status == "expired":
        return "expired", f"Recorded as expired, although the expiry date is {expiry}."
    if days_left > EXPIRY_NOTICE_DAYS:
        return "active", f"Under warranty until {expiry}."
    if days_left == 0:
        return "active", f"Under warranty until today, {expiry}."
    unit = "day" if days_left == 1 else "days"
    return "active", f"Under warranty until {expiry}, {days_left} {unit} left."


def write_details(
    connection: sqlite3.Connection,
    internal_id: int,
    details: ItemDetails,
    *,
    at: str,
    exact: bool = False,
) -> dict[str, Change]:
    """Store details inside the caller's transaction and return what changed. Writes no event.

    New answers must fit the category. An answer that is already stored but has no place in today's
    form is kept while the category stays the same, since a form without it did not ask for its
    removal. A change of category drops every answer that the new one has no use for.

    ``exact`` skips all of that and stores the answers as given. It is for details that were in the
    database before, such as an undo or a copy from another item.
    """
    details = _checked(details)
    stored = details_in(connection, internal_id)
    if not exact:
        details = _fitted(details, stored)
    before = facts(stored) if stored else {}
    after = facts(details)
    changes = {
        name: (before.get(name), after.get(name))
        for name in {**after, **before}
        # Compared as JSON because 1 == True in Python, but a count of 1 is not a yes.
        if _json(before.get(name)) != _json(after.get(name))
    }
    if changes:
        values = {
            "inventory_internal_id": internal_id,
            "category": details.category,
            **{name: getattr(details, name) for name in _PLAIN_FIELDS},
            "attributes_json": _json(dict(details.attributes)),
            "included_json": _json(details.included),
            "missing_json": _json(details.missing),
            "warranty_transferable": details.warranty_transferable,
            "updated_at": at,
        }
        connection.execute(
            f"""INSERT INTO item_details ({", ".join(values)})
            VALUES ({", ".join("?" for _ in values)})
            ON CONFLICT (inventory_internal_id) DO UPDATE SET
                {", ".join(f"{name} = excluded.{name}" for name in values)}""",
            tuple(values.values()),
        )
    return changes


def change_details(
    connection: sqlite3.Connection,
    item: sqlite3.Row,
    details: ItemDetails,
    *,
    at: str,
    reverts_event_id: int | None = None,
) -> bool:
    """Replace an item's details and write the event, inside the caller's transaction.

    An undo names the event that it reverts, and its details are stored exactly as given.
    """
    undo = reverts_event_id is not None
    changes = write_details(connection, item["internal_id"], details, at=at, exact=undo)
    if changes:
        record_event(
            connection,
            item["internal_id"],
            at=at,
            kind="details_edited",
            summary=(
                f"{'Undid changes to' if undo else 'Edited'} "
                f"{_describe_changes(changes, details.category)}"
            ),
            changes=changes,
            reverts_event_id=reverts_event_id,
        )
    return bool(changes)


def details_in(connection: sqlite3.Connection, internal_id: int) -> ItemDetails | None:
    """Return an item's details as the open connection sees them, or ``None`` without any."""
    row = connection.execute(
        "SELECT * FROM item_details WHERE inventory_internal_id = ?", (internal_id,)
    ).fetchone()
    return _details(row) if row else None


class ItemDetailsRepository:
    """Reads and changes what is recorded about items, and their serial numbers."""

    def __init__(self, store: InventoryStore) -> None:
        self._store = store

    def get(self, inventory_id: str) -> ItemDetails | None:
        """Return an item's details, or ``None`` when nothing was ever saved."""
        with self._store.reading() as connection:
            item = self._store.item_row(connection, inventory_id)
            return details_in(connection, item["internal_id"])

    def by_item(self) -> dict[int, ItemDetails]:
        """Return the details of every item that has some, keyed by the item's internal ID."""
        with self._store.reading() as connection:
            rows = connection.execute("SELECT * FROM item_details").fetchall()
        return {row["inventory_internal_id"]: _details(row) for row in rows}

    def save(self, inventory_id: str, details: ItemDetails) -> bool:
        """Replace an item's details. Returns whether anything changed."""
        details = _checked(details)  # refused before a transaction is opened
        with self._store.transaction() as connection:
            item = self._store.item_row(connection, inventory_id)
            return change_details(connection, item, details, at=self._store.now())

    def serials(self, inventory_id: str) -> list[SerialRecord]:
        """Return an item's serial numbers in masked form, oldest first."""
        with self._store.reading() as connection:
            item = self._store.item_row(connection, inventory_id)
            rows = _serial_rows(connection, item)
        return [_serial_record(row) for row in rows]

    def add_serial(self, inventory_id: str, serial_number: str, *, label: str = "") -> SerialRecord:
        """Record a serial number. Another item may already have it, for example returned stock."""
        number = clean_text(_visible(serial_number), "serial number", SERIAL_MAX)
        if not _comparable(number):
            raise InventoryValidationError("serial number is required")
        # Also catches broken characters, which SQLite would refuse with an error that quotes the
        # whole number.
        if not number.isprintable():
            raise InventoryValidationError(
                "serial number contains characters that cannot be stored"
            )
        name = clean_text(label, "serial number label", SERIAL_LABEL_MAX)
        if _comparable(number) in _comparable(name):
            raise InventoryValidationError(
                "serial number label must not contain the serial number, "
                "because labels are shown in the item history"
            )
        with self._store.transaction() as connection:
            item = self._store.item_row(connection, inventory_id)
            recorded = {_comparable(row["serial_number"]) for row in _serial_rows(connection, item)}
            if _comparable(number) in recorded:
                raise InventoryValidationError(
                    f"serial number is already recorded for {item['inventory_id']}"
                )
            at = self._store.now()
            key = connection.execute(
                """INSERT INTO item_serials (
                    inventory_internal_id, label, serial_number, created_at
                ) VALUES (?, ?, ?, ?)""",
                (item["internal_id"], name, number, at),
            ).lastrowid
            _record_serial_event(connection, item, name, "added", at=at)
            return _serial_record(_serial_row(connection, item, key))

    def reveal_serial(self, inventory_id: str, serial_key: int) -> str:
        """Return one full serial number, for a person who explicitly asked to see it."""
        with self._store.reading() as connection:
            item = self._store.item_row(connection, inventory_id)
            return _serial_row(connection, item, serial_key)["serial_number"]

    def remove_serial(self, inventory_id: str, serial_key: int) -> None:
        """Erase one serial number. It cannot be restored, because history does not have it.

        The store overwrites what it deletes, so no later backup has it either.
        """
        with self._store.transaction() as connection:
            item = self._store.item_row(connection, inventory_id)
            row = _serial_row(connection, item, serial_key)
            connection.execute(
                "DELETE FROM item_serials WHERE internal_id = ?", (row["internal_id"],)
            )
            _record_serial_event(connection, item, row["label"], "removed", at=self._store.now())

    def find_serial(self, text: str) -> list[str]:
        """Return the Q-numbers of items with exactly this serial number.

        Case, spaces and hyphens do not count, because labels and invoices differ in them.
        """
        wanted = _comparable(text)
        if not wanted:
            return []
        with self._store.reading() as connection:
            rows = connection.execute(
                """SELECT inventory_items.inventory_id, item_serials.serial_number
                FROM item_serials
                JOIN inventory_items
                  ON inventory_items.internal_id = item_serials.inventory_internal_id
                ORDER BY inventory_items.internal_id"""
            ).fetchall()
        return [row["inventory_id"] for row in rows if _comparable(row["serial_number"]) == wanted]


def _chosen_category(key: str) -> CategorySpec:
    try:
        return category(key)
    except UnknownCategoryError as exc:
        known = ", ".join(spec.key for spec in CATEGORIES)
        raise InventoryValidationError(f"category must be one of: {known}") from exc


def _category_or_blank(key: str) -> CategorySpec:
    """Reading must not fail when the catalog no longer has a stored category."""
    try:
        return category(key)
    except UnknownCategoryError:
        return CategorySpec(key=key, label=key, short_label=key, title_noun="")


def _read_answers(spec: CategorySpec, answers: Mapping[str, str]) -> dict[str, Value]:
    try:
        return parse_attributes(spec, answers)
    except AttributeValidationError as exc:
        raise InventoryValidationError(str(exc)) from exc


def _form_text(spec: CategorySpec, key: str, value: Value | None) -> str | None:
    """Return the form text of an answer, or ``None`` when this category's form cannot show it."""
    try:
        attribute = spec.attribute(key)
        text = input_value(attribute, value)
        return text if parse_value(attribute, text) == value else None
    except (KeyError, AttributeValidationError):
        return None


def _checked(details: ItemDetails) -> ItemDetails:
    """Clean and check everything that does not depend on the category."""
    clean: dict = {}
    for name, limit in _TEXT_LIMITS.items():
        clean[name] = clean_text(
            getattr(details, name), FIELD_LABELS[name], limit, multiline=name in _MULTILINE
        )
    for name, choices in _CHOICES.items():
        clean[name] = (getattr(details, name) or "").strip() or None
        if clean[name] is not None and clean[name] not in choices:
            raise InventoryValidationError(
                f"{FIELD_LABELS[name]} must be one of: {', '.join(choices)}"
            )
    label = FIELD_LABELS["warranty_expires_on"]
    clean["warranty_expires_on"] = parse_day(details.warranty_expires_on, label, required=False)
    if clean["warranty_status"] == "none" and clean["warranty_expires_on"]:
        raise InventoryValidationError(f"{label} must be blank when there is no warranty")
    for name in ("included", "missing"):
        clean[name] = _accessories(getattr(details, name), FIELD_LABELS[name])
    return replace(details, **clean)


def _accessories(names: Iterable[str], label: str) -> tuple[str, ...]:
    """Clean a list of names, drop blanks, and keep the first of any that differ only in case."""
    unique: dict[str, str] = {}
    for name in names:
        text = clean_text(name, f"{label}: each entry", ACCESSORY_LENGTH_MAX)
        if text:
            unique.setdefault(text.casefold(), text)
    if len(unique) > ACCESSORY_COUNT_MAX:
        raise InventoryValidationError(f"{label} must have at most {ACCESSORY_COUNT_MAX} entries")
    return tuple(unique.values())


def _fitted(details: ItemDetails, stored: ItemDetails | None) -> ItemDetails:
    """Check new answers against the catalog and restore what a form has no place for."""
    spec = _chosen_category(details.category)
    old = stored.attributes if stored else {}
    given: dict[str, str] = {}
    for key, value in details.attributes.items():
        text = _form_text(spec, key, value)
        if text is None and old.get(key) == value:
            continue  # an old answer that was passed along, not a new one
        given[key] = str(value) if text is None else text
    answers = _read_answers(spec, given)
    if stored is None:
        return replace(details, attributes=answers)
    if stored.category == details.category:
        for key, value in old.items():
            if key not in answers and _form_text(spec, key, value) is None:
                answers[key] = value
    included = details.included
    if _form_order(spec, included) == _form_order(spec, stored.included):
        included = stored.included  # reordered by the form, not by the user
    return replace(details, attributes=answers, included=included)


def _form_order(spec: CategorySpec, included: Iterable[str]) -> list[str]:
    """Order accessories as a form returns them: ticked suggestions, then what was typed."""
    position = {name: index for index, name in enumerate(spec.accessories)}
    return sorted(included, key=lambda name: position.get(name, len(position)))


def _describe_changes(changes: Mapping[str, Change], current_category: str) -> str:
    """Name the changed fields. A dropped attribute keeps the label of its former category."""
    labels = dict(FIELD_LABELS)
    former_category, _ = changes.get("category", (None, None))
    for key in (current_category, former_category or current_category):
        for attribute in _category_or_blank(key).attributes:
            labels.setdefault(f"{_ATTRIBUTE}{attribute.key}", _in_a_sentence(attribute.label))
    return ", ".join(
        labels.get(name) or name.removeprefix(_ATTRIBUTE).replace("_", " ") for name in changes
    )


def _in_a_sentence(label: str) -> str:
    """Boost clock is a boost clock there, but TDP stays TDP."""
    return label[0].lower() + label[1:] if label[1:2].islower() else label


def _details(row: sqlite3.Row) -> ItemDetails:
    transferable = row["warranty_transferable"]
    return ItemDetails(
        category=row["category"],
        attributes=json.loads(row["attributes_json"]),
        included=tuple(json.loads(row["included_json"])),
        missing=tuple(json.loads(row["missing_json"])),
        warranty_transferable=None if transferable is None else bool(transferable),
        **{name: row[name] for name in _PLAIN_FIELDS},
    )


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _visible(text: str) -> str:
    """Drop invisible marks that copied text can carry. Nobody could see why it does not match."""
    return "".join(char for char in text if unicodedata.category(char) != "Cf")


def _comparable(serial_number: str) -> str:
    return _SEPARATORS.sub("", _visible(serial_number)).casefold()


def _masked(serial_number: str) -> str:
    """Show the last 4 characters, and only while at least 4 others stay hidden."""
    characters = _SEPARATORS.sub("", serial_number)  # a space or a hyphen hides nothing
    return _MASK + (characters[-4:] if len(characters) >= 8 else "")


def _serial_rows(connection: sqlite3.Connection, item: sqlite3.Row) -> list[sqlite3.Row]:
    return connection.execute(
        "SELECT * FROM item_serials WHERE inventory_internal_id = ? ORDER BY internal_id",
        (item["internal_id"],),
    ).fetchall()


def _serial_row(connection: sqlite3.Connection, item: sqlite3.Row, key: int | None) -> sqlite3.Row:
    row = connection.execute(
        "SELECT * FROM item_serials WHERE inventory_internal_id = ? AND internal_id = ?",
        (item["internal_id"], key),
    ).fetchone()
    if row is None:
        # The key is not repeated: someone may have typed the serial number itself.
        raise SerialNotFoundError(f"serial number was not found for {item['inventory_id']}")
    return row


def _serial_record(row: sqlite3.Row) -> SerialRecord:
    return SerialRecord(
        key=row["internal_id"],
        label=row["label"],
        masked=_masked(row["serial_number"]),
        created_at=row["created_at"],
    )


def _record_serial_event(
    connection: sqlite3.Connection, item: sqlite3.Row, label: str, action: str, *, at: str
) -> None:
    record_event(
        connection,
        item["internal_id"],
        at=at,
        kind=f"serial_{action}",
        summary=f"Serial number {action}{f': {label}' if label else ''}",
    )
