"""Costs that the owner will never find out.

Such a cost stays unknown. It is never counted as zero, and no result becomes final without it. The
owner's statement only ends the asking, so that the list of things to do can get empty. It covers
what is unknown at that moment, and something that turns out to be missing later is asked for again.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable

from inventory.costs import COST_PARTS
from inventory.errors import InventoryValidationError
from inventory.events import record_event
from inventory.store import (
    RECONCILIATION_CATEGORIES,
    SELLING_COST_NAMES,
    InventoryStore,
    SaleRecord,
)


def stop_asking(store: InventoryStore, inventory_id: str) -> tuple[str, ...]:
    """Give up what is unknown about the cost of an item. Returns the names of those parts."""
    with store.transaction() as connection:
        return _about_item(store, connection, inventory_id, asked=False)


def ask_again(store: InventoryStore, inventory_id: str) -> tuple[str, ...]:
    """Take :func:`stop_asking` back. Returns the names of the parts that are asked for again."""
    with store.transaction() as connection:
        return _about_item(store, connection, inventory_id, asked=True)


def stop_asking_about_sale(store: InventoryStore, sale_id: str) -> tuple[str, ...]:
    """Give up every unknown cost that keeps the result of a sale from being final."""
    return _about_sale(store, sale_id, asked=False)


def ask_again_about_sale(store: InventoryStore, sale_id: str) -> tuple[str, ...]:
    """Take :func:`stop_asking_about_sale` back."""
    return _about_sale(store, sale_id, asked=True)


def _about_sale(store: InventoryStore, sale_id: str, *, asked: bool) -> tuple[str, ...]:
    with store.transaction() as connection:
        sale = store.sale_in(connection, sale_id)
        if sale.voided:
            raise InventoryValidationError(f"{sale.sale_id} is voided, so none of its costs count")
        # What the item cost is no part of a sale that it came back from.
        of_item = (
            () if sale.returned else _about_item(store, connection, sale.inventory_id, asked=asked)
        )
        return of_item + _about_selling(store, connection, sale, asked=asked)


def _about_item(
    store: InventoryStore, connection: sqlite3.Connection, inventory_id: str, *, asked: bool
) -> tuple[str, ...]:
    item = store.item_in(connection, inventory_id)
    names = item.cost_basis.given_up if asked else item.cost_basis.to_enter
    parts = [part for part, name in COST_PARTS.items() if name in names]
    _write(connection, "inventory_internal_id", item.internal_id, parts, asked, store.now())
    _tell(connection, item.internal_id, names, asked, store.now())
    return names


def _about_selling(
    store: InventoryStore, connection: sqlite3.Connection, sale: SaleRecord, *, asked: bool
) -> tuple[str, ...]:
    confirmed = store.confirmed_categories(connection, sale.internal_id)
    parts = [
        category
        for category in RECONCILIATION_CATEGORIES
        if category not in confirmed and (category in sale.never_known) == asked
    ]
    names = tuple(SELLING_COST_NAMES[category] for category in parts)
    _write(connection, "sale_internal_id", sale.internal_id, parts, asked, store.now())
    _tell(connection, sale.inventory_internal_id, names, asked, store.now(), sale.sale_id)
    return names


def _write(
    connection: sqlite3.Connection,
    owner_column: str,
    owner: int,
    parts: Iterable[str],
    asked: bool,
    at: str,
) -> None:
    if asked:
        connection.executemany(
            f"DELETE FROM costs_never_known WHERE {owner_column} = ? AND part = ?",
            [(owner, part) for part in parts],
        )
        return
    connection.executemany(
        f"INSERT INTO costs_never_known ({owner_column}, part, noted_at) VALUES (?, ?, ?)",
        [(owner, part, at) for part in parts],
    )


def _tell(
    connection: sqlite3.Connection,
    item: int,
    names: tuple[str, ...],
    asked: bool,
    at: str,
    sale_id: str | None = None,
) -> None:
    if not names:
        return
    summary = f"{'Asked for again' if asked else 'Not asked for any more'}: {', '.join(names)}"
    if sale_id is not None:
        summary = f"{sale_id}: {summary[0].lower()}{summary[1:]}"
    record_event(
        connection,
        item,
        at=at,
        kind="costs_asked_again" if asked else "costs_not_asked",
        subject_id=sale_id,
        summary=summary,
    )
