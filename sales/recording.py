"""Sales recorded by hand, for every way of selling that has no import.

A manual sale stores what the buyer paid for the item and for shipping, and the day it was sold.
Fees and postage can be entered with it or added later. A cost that was left blank stays unknown
and keeps the profit provisional. Typing 0 records that there was none.

No buyer name, address, or contact detail belongs in a sale. Flipper has no field for one.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING

from inventory.amounts import (
    clean_text,
    format_exact,
    format_money,
    parse_day,
    parse_usd,
    required_usd,
)
from inventory.errors import InventoryValidationError
from inventory.events import changed_fields, record_event
from inventory.store import CATEGORY_OF_COST
from marketplace.channels import channel_key, channel_label

if TYPE_CHECKING:
    from inventory.store import InventoryStore, SaleCostRecord, SaleRecord

SALE_NOTE_MAX = 500
# What messages call an amount that the seller enters, by how it is stored: the kind of cost, and
# whether it reduces or increases what the sale brought in.
_COST_NAMES = {
    ("marketplace_fee", "reduce"): "marketplace fees",
    ("marketplace_fee", "increase"): "fees you got back",
    ("shipping_cost", "reduce"): "shipping you paid",
    ("refund", "reduce"): "refund",
    ("other_adjustment", "reduce"): "other costs",
}


class CostRecordedError(InventoryValidationError):
    """An amount of a kind that is recorded already, so it is most likely the same money again.

    ``recorded`` are the amounts of that kind. There are none if the owner confirmed that there was
    no such cost. ``fact`` says what is known, without the way out that fits a page.
    """

    def __init__(
        self,
        sale: SaleRecord,
        kind: tuple[str, str],
        recorded: Sequence[SaleCostRecord],
        *,
        confirmed: bool,
    ) -> None:
        self.kind, self.recorded, self.confirmed = kind, tuple(recorded), confirmed
        known = format_exact(sum((cost.amount for cost in recorded), Decimal(0)), sale.currency)
        if not recorded:
            known = "you confirmed that there was none"
        elif all(cost.source != "manual" for cost in recorded):
            known = f"eBay already reported {known}"
        else:
            known = f"{known} is already recorded"
        self.fact = f"{_COST_NAMES[kind]}: {known} for {sale.sale_id}"
        way_out = (
            ", so nothing was changed"
            if confirmed
            else "; enter 0 if that was all, or leave it out here and add it as another amount"
        )
        super().__init__(self.fact + way_out)


@dataclass(frozen=True)
class SaleFacts:
    """What was sold where, when, and for how much. Amounts are exact USD cents."""

    marketplace: str
    sold_on: str
    price_cents: int
    buyer_shipping_cents: int
    note: str = ""

    @property
    def gross_cents(self) -> int:
        return self.price_cents + self.buyer_shipping_cents


@dataclass(frozen=True)
class SellingCosts:
    """What the seller knows about the cost of selling. ``None`` is unknown, 0 is none."""

    fees_cents: int | None = None
    shipping_cents: int | None = None
    nothing_else: bool = False  # no refund and no other cost, beyond the ones named here
    refund_cents: int | None = None
    other_cents: int | None = None
    fee_credit_cents: int | None = None  # fees that the marketplace gave back

    @property
    def amounts(self) -> dict[tuple[str, str], int | None]:
        """Every amount under the kind of cost and the effect that it is stored with."""
        return {
            ("marketplace_fee", "reduce"): self.fees_cents,
            ("marketplace_fee", "increase"): self.fee_credit_cents,
            ("shipping_cost", "reduce"): self.shipping_cents,
            ("refund", "reduce"): self.refund_cents,
            ("other_adjustment", "reduce"): self.other_cents,
        }

    @property
    def answered(self) -> frozenset[str]:
        """Reconciliation categories the seller has said something about, even if it is zero."""
        answered = {
            CATEGORY_OF_COST[kind] for (kind, _), cents in self.amounts.items() if cents is not None
        }
        if self.nothing_else:
            answered |= {"refunds", "adjustments"}
        return frozenset(answered)


def parse_sale_facts(fields: Mapping[str, str], *, now: str | None = None) -> SaleFacts:
    """Build sale facts from form or command-line text."""
    try:
        marketplace = channel_label(channel_key(fields.get("marketplace", "")))
    except ValueError as exc:
        raise InventoryValidationError(str(exc)) from exc
    day = parse_day(fields.get("sold_on"), "sale date", now=now)
    assert day is not None
    shipping = parse_usd(fields.get("buyer_shipping"), "shipping the buyer paid")
    if shipping is None:
        raise InventoryValidationError(
            "shipping the buyer paid is required; enter 0 if there was none"
        )
    return SaleFacts(
        marketplace=marketplace,
        sold_on=day,
        price_cents=required_usd(fields.get("price"), "sale price"),
        buyer_shipping_cents=shipping,
        note=clean_text(fields.get("note"), "sale note", SALE_NOTE_MAX),
    )


def parse_selling_costs(fields: Mapping[str, str]) -> SellingCosts:
    """Build selling costs from form or command-line text."""

    def cents(field: str, kind: str, effect: str = "reduce") -> int | None:
        return parse_usd(fields.get(field), _COST_NAMES[kind, effect])

    no_others = fields.get("no_other_costs") == "yes"
    return SellingCosts(
        fees_cents=cents("fees", "marketplace_fee"),
        shipping_cents=cents("shipping_cost", "shipping_cost"),
        nothing_else=fields.get("nothing_else") == "yes",
        refund_cents=cents("refund", "refund"),
        other_cents=0 if no_others else cents("other_costs", "other_adjustment"),
        fee_credit_cents=cents("fee_credit", "marketplace_fee", "increase"),
    )


def _usd(cents: int) -> Decimal:
    return Decimal(cents).scaleb(-2)


def _sold_at(day: str) -> str:
    # Noon UTC keeps the entered calendar day in every report, which all filter on the UTC date.
    return f"{day}T12:00:00Z"


def check_order(
    store: InventoryStore,
    connection: sqlite3.Connection,
    item: sqlite3.Row,
    sold_on: str,
    sale: SaleRecord | None = None,
) -> None:
    """Refuse a day on which nobody could sell the item: not bought yet, or still sold.

    ``sale`` is the one whose day changes. If its days disagree already, any other day is fine.
    """
    acquired = item["acquired_at"]
    if acquired is not None and sold_on < acquired:
        raise InventoryValidationError(
            f"sale date {sold_on} is before {item['inventory_id']} was bought on {acquired}; "
            "correct one of the two dates"
        )
    returned_on, itself = (sale.returned_on, sale.internal_id) if sale else (None, 0)

    def came_back(day: str) -> list[sqlite3.Row]:
        return store.came_back_after(
            connection, item["internal_id"], day, until=returned_on, but_not=itself
        )

    still_sold = came_back(sold_on)
    if still_sold and not (sale and came_back(sale.sold_on)):
        last = still_sold[-1]
        raise InventoryValidationError(
            f"{item['inventory_id']} came back from {last['sale_id']} on {last['returned_on']}, so "
            f"it cannot have been sold on {sold_on}; correct one of the two dates"
        )


def _write_costs(
    store: InventoryStore, connection: sqlite3.Connection, sale: SaleRecord, costs: SellingCosts
) -> frozenset[str]:
    """Store every amount and return the categories that nothing is missing from any more.

    Fees have two sides once an item came back: what was charged, and what was given back. An
    answer to one of them says nothing about the other, unless nothing was charged at all.
    """
    for (kind, effect), cents in costs.amounts.items():
        if cents:
            amount = _usd(cents)
            store.write_sale_cost(connection, sale, category=kind, amount=amount, effect=effect)
    store.require_possible_costs(connection, sale, costs.answered)
    complete = set(costs.answered)
    charged = connection.execute(
        "SELECT 1 FROM sale_costs WHERE sale_internal_id = ? AND category = 'marketplace_fee' "
        "AND effect = 'reduce' LIMIT 1",
        (sale.internal_id,),
    ).fetchone()
    if charged is None and costs.fees_cents is None:
        complete.discard("fees")
    if charged is not None and sale.returned and costs.fee_credit_cents is None:
        complete.discard("fees")
    return frozenset(complete)


def _of_kind(costs: Sequence[SaleCostRecord], kind: tuple[str, str]) -> list[SaleCostRecord]:
    return [cost for cost in costs if (cost.category, cost.effect) == kind]


def refuse_what_ebay_reported(
    sale: SaleRecord, recorded: Sequence[SaleCostRecord], kind: tuple[str, str], cents: int | None
) -> None:
    """Refuse exactly the amount that eBay has reported for a kind of cost.

    The owner reads it on eBay and does not see that it was imported.
    """
    reported = [cost for cost in _of_kind(recorded, kind) if cost.source != "manual"]
    if cents and sum(cost.amount for cost in reported) == _usd(cents):
        raise CostRecordedError(sale, kind, reported, confirmed=False)


def add_selling_costs(
    store: InventoryStore, sale_id: str, costs: SellingCosts, *, on_top: bool = False
) -> SaleRecord:
    """Record what became known after the sale, for sales entered by hand and imported ones.

    Every amount given completes its category, so 0 says that there was nothing, or nothing more
    than what is already recorded. A cost that is left out stays as it is. An amount for a category
    that is complete already is refused, because it would most likely be the same one again.

    ``on_top`` says that the owner was asked for what comes on top of the amounts that are recorded.
    Otherwise a second amount of the same kind is refused too, because it is as likely to be a
    correction. The way back of an item is a cost of its own, which often equals the way there.
    """
    if not costs.answered:
        raise InventoryValidationError(
            "enter at least one amount, with 0 where there was none; nothing was changed"
        )
    with store.transaction() as connection:
        sale = store.sale_in(connection, sale_id)
        if sale.voided:
            raise InventoryValidationError(
                f"{sale.sale_id} is voided; restore it before changing its costs"
            )
        if sale.currency != "USD":
            raise InventoryValidationError(
                f"{sale.sale_id} was paid in {sale.currency}; enter each cost in that currency"
            )
        confirmed = store.confirmed_categories(connection, sale.internal_id)
        recorded = store.sale_costs_in(connection, sale.internal_id)
        for kind, cents in costs.amounts.items():
            if not cents:
                continue
            same_kind = _of_kind(recorded, kind)
            is_complete = CATEGORY_OF_COST[kind[0]] in confirmed
            way_back = sale.returned and kind[0] == "shipping_cost"
            if is_complete or (same_kind and not on_top and not way_back):
                raise CostRecordedError(sale, kind, same_kind, confirmed=is_complete)
            if not way_back:
                refuse_what_ebay_reported(sale, recorded, kind, cents)
        complete = _write_costs(store, connection, sale, costs)
        store.review(connection, sale, complete, confirmed=True)
    return store.get_sale(sale_id)


class ManualSales:
    """Records and corrects sales that were entered by hand."""

    def __init__(self, store: InventoryStore) -> None:
        self._store = store

    def record(
        self,
        inventory_id: str,
        facts: SaleFacts,
        costs: SellingCosts = SellingCosts(),
        *,
        listing_id: str | None = None,
    ) -> SaleRecord:
        """Record a completed sale and mark its item as sold, in one step.

        ``listing_id`` names the listing that sold, which is then closed as sold. Listings on
        other marketplaces stay active, because they really are until the user removes them.
        """
        store = self._store
        with store.transaction() as connection:
            item = store.item_row(connection, inventory_id)
            self._require_in_stock(connection, item)
            if item["quantity"] != 1:
                raise InventoryValidationError(
                    f"{item['inventory_id']} stands for {item['quantity']} units; split it into "
                    "single items before recording a sale"
                )
            check_order(store, connection, item, facts.sold_on)
            at = store.now()
            sale_id = store.next_identifier(connection, "sale_id_sequence", "S")
            self._insert(connection, item, sale_id, facts, at)
            sold_at = _sold_at(facts.sold_on)
            if item["status"] == "sold":
                # Marked as sold earlier without any proceeds; this sale supplies the facts.
                connection.execute(
                    "UPDATE inventory_items SET sold_at = ? WHERE internal_id = ?",
                    (sold_at, item["internal_id"]),
                )
            else:
                store.mark_sold(connection, item, sold_at)
            record_event(
                connection,
                item["internal_id"],
                at=at,
                kind="sale_recorded",
                subject_id=sale_id,
                summary=(
                    f"Sale {sale_id} recorded: {format_money(facts.gross_cents)} on "
                    f"{facts.marketplace}, sold {facts.sold_on}"
                ),
                changes={"status": (item["status"], "sold")},
            )
            sale = store.sale_in(connection, sale_id)
            complete = _write_costs(store, connection, sale, costs)
            store.write_confirmations(connection, sale.internal_id, complete)
            if listing_id is not None:
                from marketplace.listings import end_for_sale

                end_for_sale(
                    connection,
                    listing_id,
                    inventory_internal_id=item["internal_id"],
                    sale_internal_id=sale.internal_id,
                    sale_id=sale_id,
                    on=facts.sold_on,
                    at=at,
                )
        return store.get_sale(sale_id)

    def require_in_stock(self, inventory_id: str) -> None:
        """Refuse an item that is sold or archived, before anything about a new sale is asked."""
        with self._store.reading() as connection:
            self._require_in_stock(connection, self._store.item_row(connection, inventory_id))

    def _require_in_stock(self, connection: sqlite3.Connection, item: sqlite3.Row) -> None:
        existing = self._store.open_sale_in(connection, item["internal_id"])
        if existing is not None:
            raise InventoryValidationError(
                f"{item['inventory_id']} already has sale {existing.sale_id}; void that sale "
                "if it was recorded by mistake, or record a return if the item came back"
            )
        if item["status"] == "archived":
            raise InventoryValidationError(
                f"{item['inventory_id']} is archived; bring it back to inventory before "
                "recording a sale"
            )

    def _insert(
        self,
        connection: sqlite3.Connection,
        item: sqlite3.Row,
        sale_id: str,
        facts: SaleFacts,
        at: str,
    ) -> None:
        scaled = self._store.scaled_amount
        connection.execute(
            """INSERT INTO sales (
                sale_id, inventory_internal_id, marketplace, external_order_id,
                external_line_item_id, marketplace_sku, quantity, gross_amount_minor,
                gross_amount_scale, item_revenue_minor, item_revenue_scale,
                buyer_shipping_minor, buyer_shipping_scale, currency, sold_at, imported_at
            ) VALUES (?, ?, ?, ?, '1', ?, 1, ?, ?, ?, ?, ?, ?, 'USD', ?, ?)""",
            (
                sale_id,
                item["internal_id"],
                facts.marketplace,
                # No marketplace issued this number. It only keeps the sale's identity unique.
                f"manual:{sale_id}",
                item["inventory_id"],
                *scaled(_usd(facts.gross_cents)),
                *scaled(_usd(facts.price_cents)),
                *scaled(_usd(facts.buyer_shipping_cents)),
                _sold_at(facts.sold_on),
                at,
            ),
        )
        connection.execute(
            "INSERT INTO manual_sales (sale_internal_id, note, updated_at) "
            "SELECT internal_id, ?, ? FROM sales WHERE sale_id = ?",
            (facts.note, at, sale_id),
        )

    def edit(self, sale_id: str, facts: SaleFacts) -> SaleRecord:
        """Correct the facts of a sale that was entered by hand.

        The history keeps both values, except for the note.
        """
        store = self._store
        with store.transaction() as connection:
            sale = store.sale_in(connection, sale_id)
            if not sale.is_manual:
                raise InventoryValidationError(
                    f"{sale.sale_id} was imported, so its facts come from {sale.marketplace}; "
                    "only its costs can be changed here"
                )
            if sale.voided:
                raise InventoryValidationError(
                    f"{sale.sale_id} is voided; restore it before changing it"
                )
            item = connection.execute(
                "SELECT * FROM inventory_items WHERE internal_id = ?",
                (sale.inventory_internal_id,),
            ).fetchone()
            check_order(store, connection, item, facts.sold_on, sale)
            if sale.returned_on is not None and facts.sold_on > sale.returned_on:
                raise InventoryValidationError(
                    f"sale date {facts.sold_on} is after the return on {sale.returned_on}"
                )
            changes = changed_fields(_stored_facts(sale), vars(facts))
            if not changes:
                return sale
            at = store.now()
            scaled = store.scaled_amount
            connection.execute(
                """UPDATE sales SET marketplace = ?, gross_amount_minor = ?,
                    gross_amount_scale = ?, item_revenue_minor = ?, item_revenue_scale = ?,
                    buyer_shipping_minor = ?, buyer_shipping_scale = ?, sold_at = ?
                WHERE internal_id = ?""",
                (
                    facts.marketplace,
                    *scaled(_usd(facts.gross_cents)),
                    *scaled(_usd(facts.price_cents)),
                    *scaled(_usd(facts.buyer_shipping_cents)),
                    _sold_at(facts.sold_on),
                    sale.internal_id,
                ),
            )
            if facts.gross_cents != _cents(sale.gross_amount):
                changed = store.sale_in(connection, sale.sale_id)
                store.require_possible_costs(connection, changed, {"refunds"})
            connection.execute(
                "UPDATE manual_sales SET note = ?, updated_at = ? WHERE sale_internal_id = ?",
                (facts.note, at, sale.internal_id),
            )
            if sale.is_open:
                connection.execute(
                    "UPDATE inventory_items SET sold_at = ? WHERE internal_id = ?",
                    (_sold_at(facts.sold_on), sale.inventory_internal_id),
                )
            names = {
                "marketplace": "marketplace",
                "sold_on": "sale date",
                "price_cents": "price",
                "buyer_shipping_cents": "shipping the buyer paid",
                "note": "note",
            }
            edited = ", ".join(names[name] for name in changes)
            # History can never be edited, so it says that a note changed but not what it said.
            changes.pop("note", None)
            record_event(
                connection,
                sale.inventory_internal_id,
                at=at,
                kind="sale_edited",
                subject_id=sale.sale_id,
                summary=f"{sale.sale_id}: edited {edited}",
                changes=changes,
            )
        return store.get_sale(sale_id)


def _cents(amount: Decimal | None) -> int | None:
    return None if amount is None else int(amount.scaleb(2))


def _stored_facts(sale: SaleRecord) -> dict[str, str | int | None]:
    return {
        "marketplace": sale.marketplace,
        "sold_on": sale.sold_on,
        "price_cents": _cents(sale.item_revenue),
        "buyer_shipping_cents": _cents(sale.buyer_shipping),
        "note": sale.manual_note,
    }


def facts_of(sale: SaleRecord) -> SaleFacts:
    """Return the editable facts of a manual sale, for a prefilled form."""
    return SaleFacts(**_stored_facts(sale))  # type: ignore[arg-type]
