"""Take back an edit from an item's history.

An edit can be undone while every value it set is still in place. If one of them was changed again
since, that newer edit has to be undone first, so an undo never overwrites something silently. The
undo is an edit in the history like any other, which means that it can be undone as well.

Other mistakes have their own way back: expenses and sales are voided and restored, returns are
canceled, listings and offers are reopened, and archived items are brought back.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection, Mapping
from decimal import Decimal
from typing import TYPE_CHECKING

from inventory.costs import change_purchase_costs, costs_from_facts, purchase_facts
from inventory.details import change_details, details_from_facts, details_in, facts
from inventory.errors import InventoryValidationError
from inventory.events import (
    Change,
    ItemEvent,
    ItemEventNotFoundError,
    events_in,
    record_event,
)
from inventory.store import ITEM_FIELD_LABELS

if TYPE_CHECKING:
    from inventory.store import InventoryStore

ITEM_EDITED = "edited"
COSTS_EDITED = "costs_edited"
DETAILS_EDITED = "details_edited"
UNDOABLE_KINDS = frozenset({ITEM_EDITED, COSTS_EDITED, DETAILS_EDITED})


class ItemCorrections:
    """Undoes edits of an item, its purchase costs, and its details."""

    def __init__(self, store: InventoryStore) -> None:
        self._store = store

    def undoable(self, inventory_id: str) -> frozenset[int]:
        """Return the IDs of the item's events that can be undone as things stand now."""
        with self._store.reading() as connection:
            item = self._store.item_row(connection, inventory_id)
            current = _current_values(connection, item)
            return frozenset(
                event.event_id
                for event in events_in(connection, item["internal_id"])
                if event.kind in UNDOABLE_KINDS and _in_force(event.changes, current)
            )

    def undo(self, inventory_id: str, event_id: int) -> str:
        """Put back what one edit replaced and return the text of the new history entry."""
        with self._store.transaction() as connection:
            item = self._store.item_row(connection, inventory_id)
            events = {event.event_id: event for event in events_in(connection, item["internal_id"])}
            event = events.get(event_id)
            if event is None:
                raise ItemEventNotFoundError(f"history event {event_id} was not found")
            if event.kind not in UNDOABLE_KINDS or not event.changes:
                raise InventoryValidationError(
                    "this history entry is not an edit that can be undone"
                )
            if not _in_force(event.changes, _current_values(connection, item)):
                if _is_undone(event, events.values()):
                    raise InventoryValidationError("this edit was already undone")
                raise InventoryValidationError(
                    "something this edit set was changed again later; undo the newer edit first"
                )
            self._restore(connection, item, event)
            return events_in(connection, item["internal_id"])[0].summary

    def _restore(self, connection: sqlite3.Connection, item: sqlite3.Row, event: ItemEvent) -> None:
        previous = {name: before for name, (before, _) in event.changes.items()}
        at = self._store.now()
        if event.kind == COSTS_EDITED:
            costs = costs_from_facts(purchase_facts(connection, item) | previous)
            change_purchase_costs(connection, item, costs, at=at, reverts_event_id=event.event_id)
        elif event.kind == DETAILS_EDITED:
            stored = details_in(connection, item["internal_id"])
            details = details_from_facts((facts(stored) if stored else {}) | previous)
            change_details(connection, item, details, at=at, reverts_event_id=event.event_id)
        else:
            cents = previous.pop("acquisition_cost_cents", ...)
            if cents is not ...:
                previous["acquisition_cost"] = None if cents is None else Decimal(cents).scaleb(-2)
            changes = self._store.rewrite_item(connection, item, previous)
            names = ", ".join(ITEM_FIELD_LABELS[name] for name in changes)
            record_event(
                connection,
                item["internal_id"],
                at=at,
                kind=ITEM_EDITED,
                summary=f"Undid changes to {names}",
                changes=changes,
                reverts_event_id=event.event_id,
            )


def _current_values(connection: sqlite3.Connection, item: sqlite3.Row) -> dict[str, object]:
    """Return everything an edit can change, under the names that history uses."""
    details = details_in(connection, item["internal_id"])
    return {
        **{name: item[name] for name in ITEM_FIELD_LABELS},
        **purchase_facts(connection, item),
        **(facts(details) if details else {}),
    }


def _is_undone(event: ItemEvent, events: Collection[ItemEvent]) -> bool:
    """Whether an undo of this edit still stands. One that was undone itself put it back."""
    return any(
        later.reverts_event_id == event.event_id and not _is_undone(later, events)
        for later in events
    )


def _in_force(changes: Mapping[str, Change], current: Mapping[str, object]) -> bool:
    # Compared as JSON because 1 == True in Python, but a count of 1 is not a yes.
    return bool(changes) and all(
        json.dumps(current.get(name)) == json.dumps(after) for name, (_, after) in changes.items()
    )
