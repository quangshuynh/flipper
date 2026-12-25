"""Commands for the history of an item: what changed, what it replaced, and taking an edit back."""

from __future__ import annotations

import argparse

from cli.common import add_command, heading, line, moment, whole_number
from inventory.corrections import ItemCorrections
from inventory.details import ItemDetailsRepository
from inventory.events import ItemHistory
from inventory.store import InventoryRecord, InventoryStore
from reports.history_text import HistoryEntry, history_entries


def add_commands(inventory) -> None:
    history = add_command(
        inventory, "history", _history, "show everything that changed on an item, newest first"
    )
    history.add_argument("inventory_id")
    undo = add_command(
        inventory,
        "undo",
        _undo,
        "take back one edit from the history",
        more="The undo is an entry in the history too, so it can be undone itself.",
    )
    undo.add_argument("inventory_id")
    undo.add_argument("event", type=whole_number, help="number of the entry in inventory history")


def _history(store: InventoryStore, args: argparse.Namespace) -> None:
    record = store.get(args.inventory_id)
    undoable = ItemCorrections(store).undoable(record.inventory_id)
    print(heading(record))
    for entry in _entries(store, record):
        event = entry.event
        mark = "can be undone" if event.event_id in undoable else ""
        print(line(event.event_id, moment(event.occurred_at), event.summary, mark))
        _print_changes(entry)


def _undo(store: InventoryStore, args: argparse.Namespace) -> None:
    record = store.get(args.inventory_id)
    summary = ItemCorrections(store).undo(record.inventory_id, args.event)
    print(f"{record.inventory_id}: {summary}")
    _print_changes(_entries(store, record)[0])


def _entries(store: InventoryStore, record: InventoryRecord) -> list[HistoryEntry]:
    details = ItemDetailsRepository(store).get(record.inventory_id)
    events = ItemHistory(store).list(record.inventory_id)
    return history_entries(events, details.category if details else "")


def _print_changes(entry: HistoryEntry) -> None:
    for change in entry.lines:
        before, after = (text or "not recorded" for text in (change.before, change.after))
        print(f"    {change.label}: {before} -> {after}")
