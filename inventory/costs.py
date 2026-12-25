"""What an inventory item has cost, and how complete that knowledge is.

The purchase price on an item keeps its original meaning: the amount actually paid. By default it
covers everything ("all in"). An item can instead be itemized, which records purchase tax and
inbound shipping separately; a part that has not been entered then stays unknown and keeps every
profit figure provisional. The same goes for a recorded trip whose fuel or other expenses are not
known.

Repairs, parts, supplies, and money received back from the seller go into an expense ledger.
Ledger rows are voided rather than deleted, so a mistake can always be reviewed and restored.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

from inventory.amounts import clean_text, format_money, parse_day, parse_usd, required_usd
from inventory.errors import InventoryValidationError, RecordNotFoundError
from inventory.events import Scalar, changed_fields, record_event

if TYPE_CHECKING:
    from inventory.store import InventoryStore

ALL_IN = "all_in"
ITEMIZED = "itemized"
COST = "cost"
CREDIT = "credit"
EXPENSE_NOTE_MAX = 500

# How the item history names the parts of a purchase.
PURCHASE_FIELD_LABELS = {
    "acquisition_cost_cents": "purchase price",
    "cost_scope": "what the price covers",
    "purchase_tax_cents": "purchase tax",
    "inbound_shipping_cents": "shipping to you",
}

# The parts of what an item cost that can be unknown, and what they are called then.
COST_PARTS = {
    "purchase_price": "purchase price",
    "purchase_tax": "purchase tax",
    "inbound_shipping": "shipping to you",
    "trip_fuel": "fuel for the trip",
    "trip_other": "other expenses of the trip",
}

# Category key -> (label, effect on what the item has cost).
EXPENSE_CATEGORIES: dict[str, tuple[str, str]] = {
    "repair": ("Repair or service", COST),
    "parts": ("Replacement parts", COST),
    "accessories": ("Accessories bought for it", COST),
    "supplies": ("Cleaning and packing supplies", COST),
    "testing": ("Testing", COST),
    "other": ("Other cost", COST),
    "seller_refund": ("Refund from the seller", CREDIT),
    "rebate": ("Rebate or cashback", CREDIT),
}


class ExpenseNotFoundError(RecordNotFoundError):
    """No expense has the requested E-number."""


@dataclass(frozen=True)
class CostBasis:
    """Everything recorded about what one item cost, in exact USD."""

    purchase_price: Decimal | None
    itemized: bool = False
    purchase_tax: Decimal | None = None
    inbound_shipping: Decimal | None = None
    expenses: Decimal = Decimal(0)  # repairs and other costs, less the refunds
    refunds: Decimal = Decimal(0)  # what came back from the seller, already in the expenses
    travel: Decimal = Decimal(0)  # what is known about the trip to fetch it
    unknown_travel: tuple[str, ...] = ()  # expenses of that trip without an amount
    never_known: tuple[str, ...] = ()  # parts that the owner has given up

    @property
    def additions(self) -> Decimal:
        """Known costs beyond the purchase price and sourcing travel."""
        return (
            (self.purchase_tax or Decimal(0))
            + (self.inbound_shipping or Decimal(0))
            + self.expenses
        )

    @property
    def recorded(self) -> Decimal | None:
        """Every known part added up, or ``None`` while the purchase price is unknown."""
        if self.purchase_price is None:
            return None
        return self.purchase_price + self.additions + self.travel

    @property
    def unknown_additions(self) -> tuple[str, ...]:
        """Names of the costs beyond the price that are listed apart and have no amount yet."""
        if not self.itemized:
            return ()
        parts = (
            (COST_PARTS["purchase_tax"], self.purchase_tax),
            (COST_PARTS["inbound_shipping"], self.inbound_shipping),
        )
        return tuple(name for name, amount in parts if amount is None)

    @property
    def missing(self) -> tuple[str, ...]:
        """Plain names of the parts that are still unknown."""
        price = (COST_PARTS["purchase_price"],) if self.purchase_price is None else ()
        return (*price, *self.unknown_additions, *self.unknown_travel)

    @property
    def to_enter(self) -> tuple[str, ...]:
        """The unknown parts that the owner may still find out."""
        return tuple(name for name in self.missing if name not in self.never_known)

    @property
    def given_up(self) -> tuple[str, ...]:
        """The unknown parts that nobody will ever know. No result is final without them."""
        return tuple(name for name in self.missing if name in self.never_known)

    @property
    def price_given_up(self) -> bool:
        """Whether the item can never have a result, because nobody will know its price."""
        return COST_PARTS["purchase_price"] in self.given_up

    @property
    def complete(self) -> bool:
        return not self.missing


@dataclass(frozen=True)
class PurchaseCosts:
    """The purchase side of a cost basis as exact cents. ``None`` is unknown."""

    price_cents: int | None
    itemized: bool = False
    tax_cents: int | None = None
    shipping_cents: int | None = None

    def __post_init__(self) -> None:
        if not self.itemized and (self.tax_cents is not None or self.shipping_cents is not None):
            raise InventoryValidationError(
                "the purchase price is marked as everything you paid, so tax and shipping cannot "
                "be added on top; clear them or enter the price without tax and shipping"
            )


@dataclass(frozen=True)
class ExpenseRecord:
    """One ledger row. A voided row no longer counts but stays readable."""

    internal_id: int
    expense_id: str
    inventory_internal_id: int
    inventory_id: str
    category: str
    effect: str
    amount_cents: int
    incurred_on: str
    note: str
    created_at: str
    voided_at: str | None
    void_reason: str

    @property
    def label(self) -> str:
        return EXPENSE_CATEGORIES.get(self.category, (self.category.replace("_", " "), ""))[0]

    @property
    def signed_cents(self) -> int:
        return self.amount_cents if self.effect == COST else -self.amount_cents


def parse_purchase_costs(
    *, price: str | None, all_in: bool, tax: str | None = None, shipping: str | None = None
) -> PurchaseCosts:
    """Build purchase costs from form or command-line text."""
    return PurchaseCosts(
        price_cents=parse_usd(price, "purchase price"),
        itemized=not all_in,
        tax_cents=parse_usd(tax, "purchase tax"),
        shipping_cents=parse_usd(shipping, "shipping to you"),
    )


def write_purchase_costs(
    connection: sqlite3.Connection, internal_id: int, costs: PurchaseCosts, *, at: str
) -> None:
    """Store the itemization beside an item, inside the caller's transaction."""
    connection.execute(
        """INSERT INTO purchase_costs (
            inventory_internal_id, cost_scope, purchase_tax_cents, inbound_shipping_cents,
            updated_at
        ) VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (inventory_internal_id) DO UPDATE SET
            cost_scope = excluded.cost_scope,
            purchase_tax_cents = excluded.purchase_tax_cents,
            inbound_shipping_cents = excluded.inbound_shipping_cents,
            updated_at = excluded.updated_at""",
        (
            internal_id,
            ITEMIZED if costs.itemized else ALL_IN,
            costs.tax_cents,
            costs.shipping_cents,
            at,
        ),
    )


def purchase_facts(connection: sqlite3.Connection, item: sqlite3.Row) -> dict[str, Scalar]:
    """Return an item's purchase costs under the names that history uses."""
    row = connection.execute(
        "SELECT * FROM purchase_costs WHERE inventory_internal_id = ?", (item["internal_id"],)
    ).fetchone()
    return {
        "acquisition_cost_cents": item["acquisition_cost_cents"],
        "cost_scope": row["cost_scope"] if row else ALL_IN,
        "purchase_tax_cents": row["purchase_tax_cents"] if row else None,
        "inbound_shipping_cents": row["inbound_shipping_cents"] if row else None,
    }


def costs_from_facts(facts: Mapping[str, Scalar]) -> PurchaseCosts:
    """Rebuild purchase costs from :func:`purchase_facts`, also after history stored them."""
    return PurchaseCosts(
        price_cents=facts["acquisition_cost_cents"],
        itemized=facts["cost_scope"] == ITEMIZED,
        tax_cents=facts["purchase_tax_cents"],
        shipping_cents=facts["inbound_shipping_cents"],
    )


def change_purchase_costs(
    connection: sqlite3.Connection,
    item: sqlite3.Row,
    costs: PurchaseCosts,
    *,
    at: str,
    reverts_event_id: int | None = None,
) -> bool:
    """Replace an item's purchase costs and write the event, inside the caller's transaction."""
    before = purchase_facts(connection, item)
    after = {
        "acquisition_cost_cents": costs.price_cents,
        "cost_scope": ITEMIZED if costs.itemized else ALL_IN,
        "purchase_tax_cents": costs.tax_cents,
        "inbound_shipping_cents": costs.shipping_cents,
    }
    changes = changed_fields(before, after)
    connection.execute(
        "UPDATE inventory_items SET acquisition_cost_cents = ? WHERE internal_id = ?",
        (costs.price_cents, item["internal_id"]),
    )
    write_purchase_costs(connection, item["internal_id"], costs, at=at)
    if changes:
        names = ", ".join(PURCHASE_FIELD_LABELS[name] for name in changes)
        record_event(
            connection,
            item["internal_id"],
            at=at,
            kind="costs_edited",
            summary=f"{'Edited' if reverts_event_id is None else 'Undid changes to'} {names}",
            changes=changes,
            reverts_event_id=reverts_event_id,
        )
    return bool(changes)


def write_expense(
    store: InventoryStore,
    connection: sqlite3.Connection,
    item: sqlite3.Row,
    *,
    category: str,
    cents: int,
    day: str,
    note: str = "",
) -> str:
    """Record a checked cost or credit inside the caller's transaction, and return its number."""
    label, effect = EXPENSE_CATEGORIES[category]
    at = store.now()
    expense_id = store.next_identifier(connection, "expense_id_sequence", "E")
    connection.execute(
        """INSERT INTO item_expenses (
            expense_id, inventory_internal_id, category, effect, amount_cents,
            incurred_on, note, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (expense_id, item["internal_id"], category, effect, cents, day, note, at),
    )
    record_event(
        connection,
        item["internal_id"],
        at=at,
        kind="expense_added",
        subject_id=expense_id,
        summary=f"{expense_id}: {label} {format_money(cents)} on {day}",
    )
    return expense_id


def counted_expenses(connection: sqlite3.Connection, item: sqlite3.Row) -> list[ExpenseRecord]:
    """What was added to the cost of an item and not voided, for the caller's transaction."""
    rows = connection.execute(
        f"{_EXPENSE_SELECT} WHERE inventory_internal_id = ? AND voided_at IS NULL "
        "ORDER BY item_expenses.internal_id",
        (item["internal_id"],),
    )
    return [_expense(row) for row in rows]


def _expense(row: sqlite3.Row) -> ExpenseRecord:
    return ExpenseRecord(
        internal_id=row["internal_id"],
        expense_id=row["expense_id"],
        inventory_internal_id=row["inventory_internal_id"],
        inventory_id=row["inventory_id"],
        category=row["category"],
        effect=row["effect"],
        amount_cents=row["amount_cents"],
        incurred_on=row["incurred_on"],
        note=row["note"],
        created_at=row["created_at"],
        voided_at=row["voided_at"],
        void_reason=row["void_reason"],
    )


_EXPENSE_SELECT = """SELECT item_expenses.*, inventory_items.inventory_id
    FROM item_expenses
    JOIN inventory_items ON inventory_items.internal_id = item_expenses.inventory_internal_id"""


class CostLedger:
    """Reads and changes what items have cost."""

    def __init__(self, store: InventoryStore) -> None:
        self._store = store

    def set_purchase_costs(self, inventory_id: str, costs: PurchaseCosts) -> bool:
        """Replace the purchase price and its itemization. Returns whether anything changed."""
        with self._store.transaction() as connection:
            item = self._store.item_row(connection, inventory_id)
            return change_purchase_costs(connection, item, costs, at=self._store.now())

    def add_expense(
        self,
        inventory_id: str,
        *,
        category: str,
        amount: str | Decimal,
        incurred_on: str | date,
        note: str = "",
    ) -> ExpenseRecord:
        """Record one exact cost, or money received back, for an item."""
        if category not in EXPENSE_CATEGORIES:
            raise InventoryValidationError(
                f"expense category must be one of: {', '.join(EXPENSE_CATEGORIES)}"
            )
        cents = required_usd(amount, "expense amount")
        if cents == 0:
            raise InventoryValidationError("expense amount must be more than zero")
        day = parse_day(incurred_on, "expense date", now=self._store.now())
        text = clean_text(note, "expense note", EXPENSE_NOTE_MAX)
        with self._store.transaction() as connection:
            item = self._store.item_row(connection, inventory_id)
            expense_id = write_expense(
                self._store, connection, item, category=category, cents=cents, day=day, note=text
            )
        return self.get_expense(expense_id)

    def void_expense(self, expense_id: str, *, reason: str = "") -> ExpenseRecord:
        """Stop counting an expense without erasing it."""
        text = clean_text(reason, "reason", EXPENSE_NOTE_MAX)
        return self._set_voided(expense_id, voided=True, reason=text)

    def restore_expense(self, expense_id: str) -> ExpenseRecord:
        """Count a voided expense again."""
        return self._set_voided(expense_id, voided=False, reason="")

    def _set_voided(self, expense_id: str, *, voided: bool, reason: str) -> ExpenseRecord:
        with self._store.transaction() as connection:
            row = connection.execute(
                f"{_EXPENSE_SELECT} WHERE expense_id = ?", (expense_id.upper(),)
            ).fetchone()
            if row is None:
                raise ExpenseNotFoundError(f"expense {expense_id} was not found")
            expense = _expense(row)
            if (expense.voided_at is not None) == voided:
                state = "already voided" if voided else "not voided"
                raise InventoryValidationError(f"expense {expense.expense_id} is {state}")
            at = self._store.now()
            connection.execute(
                "UPDATE item_expenses SET voided_at = ?, void_reason = ? WHERE internal_id = ?",
                (at if voided else None, reason, expense.internal_id),
            )
            action = "voided" if voided else "restored"
            record_event(
                connection,
                expense.inventory_internal_id,
                at=at,
                kind=f"expense_{action}",
                subject_id=expense.expense_id,
                summary=(
                    f"{expense.expense_id}: {expense.label} {format_money(expense.amount_cents)} "
                    f"{action}"
                ),
            )
        return self.get_expense(expense.expense_id)

    def get_expense(self, expense_id: str) -> ExpenseRecord:
        with self._store.reading() as connection:
            row = connection.execute(
                f"{_EXPENSE_SELECT} WHERE expense_id = ?", (expense_id.upper(),)
            ).fetchone()
        if row is None:
            raise ExpenseNotFoundError(f"expense {expense_id} was not found")
        return _expense(row)

    def seller_refunds(self, inventory_id: str) -> list[ExpenseRecord]:
        """What the seller of an item has paid back, without the entries that were voided."""
        return [
            expense
            for expense in self.list_expenses(inventory_id)
            if expense.category == "seller_refund" and expense.voided_at is None
        ]

    def list_expenses(self, inventory_id: str | None = None) -> list[ExpenseRecord]:
        """Every ledger row, voided ones included, for one item or for all of them."""
        where, parameters = "", ()
        if inventory_id is not None:
            where = "WHERE inventory_items.inventory_id = ?"
            parameters = (self._store.get(inventory_id).inventory_id,)
        with self._store.reading() as connection:
            rows = connection.execute(
                f"{_EXPENSE_SELECT} {where} "
                "ORDER BY item_expenses.incurred_on, item_expenses.internal_id",
                parameters,
            ).fetchall()
        return [_expense(row) for row in rows]
