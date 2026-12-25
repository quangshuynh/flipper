"""Undoing a sale, and taking an item back.

Two different things can go wrong after a sale is recorded:

- It never really happened, or was entered by mistake. The sale is *voided*: it leaves every
  report, the item goes back to where it was, and the sale can be restored.
- It happened, but the buyer sent the item back. The sale is *returned*: the money that was lost on
  it stays in the books, the item is in stock again at its full cost, and it can be sold again. A
  return can be canceled, which takes back exactly what the return had changed.

A buyer who keeps the item and gets some money back is neither. That is a refund, recorded with the
sale's other costs.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import TYPE_CHECKING

from inventory.amounts import clean_text, format_exact, parse_day, parse_usd
from inventory.errors import InventoryValidationError, RecordNotFoundError
from inventory.events import record_event
from inventory.store import CATEGORY_OF_COST, RECONCILIATION_CATEGORIES
from sales.recording import check_order, refuse_what_ebay_reported

if TYPE_CHECKING:
    from inventory.store import InventoryStore, SaleCostRecord, SaleRecord

REASON_MAX = 500


class ReturnNotFoundError(RecordNotFoundError):
    """No return has the requested R-number."""


@dataclass(frozen=True)
class ReturnFacts:
    """What a return cost, in exact cents. ``None`` is unknown and reopens that category."""

    returned_on: str
    refund_cents: int | None = None
    fee_credit_cents: int | None = None
    return_shipping_cents: int | None = None
    reason: str = ""


@dataclass(frozen=True)
class ReturnRecord:
    internal_id: int
    return_id: str
    sale_id: str
    inventory_id: str
    returned_on: str
    reason: str
    sale_cost_ids: tuple[str, ...]
    created_at: str
    cancelled_at: str | None

    @property
    def active(self) -> bool:
        return self.cancelled_at is None


@dataclass(frozen=True)
class CancelledReturn:
    """A sale that stands again, with what happened to its costs while the item was back.

    A return takes back only the amounts it wrote itself. ``still_counted`` are the ones that were
    entered later. They can belong to the return or to the sale, so the owner has to decide.
    ``changed`` are the categories in which something that was there before the return is not the
    same any more. ``to_confirm`` are the ones that had been confirmed and are open now, for one of
    these two reasons.
    """

    sale: SaleRecord
    still_counted: tuple[SaleCostRecord, ...]
    changed: tuple[str, ...]
    to_confirm: tuple[str, ...]


@dataclass(frozen=True)
class _SaleBefore:
    """What a return found and what it did, in the form in which it is stored with it."""

    costs: dict[str, dict[str, str]]  # by category, each amount under its C-number
    never_known: dict[str, str]  # the categories that the owner had given up, with the moment
    own: dict[str, str]  # the C-numbers of what the return itself cost, with their categories
    left_confirmed: list[str]  # the categories that were still confirmed after it


@dataclass(frozen=True)
class _Since:
    """What happened to the costs of a sale after its return, apart from the return's own."""

    entered: tuple[SaleCostRecord, ...]
    changed: frozenset[str]

    @property
    def untouched(self) -> frozenset[str]:
        entered = {CATEGORY_OF_COST[cost.category] for cost in self.entered}
        return frozenset(RECONCILIATION_CATEGORIES) - self.changed - entered


def _amounts(costs: Iterable[SaleCostRecord]) -> dict[str, dict[str, str]]:
    """The amounts of a sale by category, written so that equal ones look the same."""
    found: dict[str, dict[str, str]] = {}
    for cost in costs:
        amount = cost.amount if cost.effect == "increase" else -cost.amount
        category = CATEGORY_OF_COST[cost.category]
        found.setdefault(category, {})[cost.cost_id] = f"{amount.normalize():f}"
    return found


def parse_return_facts(fields: Mapping[str, str], *, now: str | None = None) -> ReturnFacts:
    """Build return facts from form or command-line text."""
    day = parse_day(fields.get("returned_on"), "return date", now=now)
    assert day is not None
    return ReturnFacts(
        returned_on=day,
        refund_cents=parse_usd(fields.get("refund"), "refund"),
        fee_credit_cents=parse_usd(fields.get("fee_credit"), "fees credited back"),
        return_shipping_cents=parse_usd(fields.get("return_shipping"), "return shipping"),
        reason=clean_text(fields.get("reason"), "reason", REASON_MAX),
    )


def refund_in_words(cents: int | None, before: Decimal, currency: str) -> str:
    """The refund of a return, with what had been refunded already. Blank while it is unknown."""
    amount = "" if cents is None else format_exact(_usd(cents), currency)
    if not before:
        return amount
    earlier = format_exact(before, currency)
    return (
        f"{amount} on top of {earlier} recorded before" if cents else f"{earlier}, recorded before"
    )


_RETURN_SELECT = """SELECT sale_returns.*, sales.sale_id, inventory_items.inventory_id
    FROM sale_returns
    JOIN sales ON sales.internal_id = sale_returns.sale_internal_id
    JOIN inventory_items ON inventory_items.internal_id = sales.inventory_internal_id"""


def _return_record(row: sqlite3.Row) -> ReturnRecord:
    return ReturnRecord(
        internal_id=row["internal_id"],
        return_id=row["return_id"],
        sale_id=row["sale_id"],
        inventory_id=row["inventory_id"],
        returned_on=row["returned_on"],
        reason=row["reason"],
        sale_cost_ids=tuple(json.loads(row["sale_cost_ids_json"])),
        created_at=row["created_at"],
        cancelled_at=row["cancelled_at"],
    )


def _usd(cents: int) -> Decimal:
    return Decimal(cents).scaleb(-2)


class SaleCorrections:
    """Voids, restores, and returns sales. Every step has a way back."""

    def __init__(self, store: InventoryStore) -> None:
        self._store = store

    def void(self, sale_id: str, *, reason: str = "") -> SaleRecord:
        """Take a sale that never happened out of the books and put its item back in stock.

        The reason can name a buyer, so it stands with the sale and not in the history, which
        can never be edited.
        """
        text = clean_text(reason, "reason", REASON_MAX)
        store = self._store
        with store.transaction() as connection:
            sale = store.sale_in(connection, sale_id)
            if sale.voided:
                raise InventoryValidationError(f"{sale.sale_id} is already voided")
            if sale.returned:
                raise InventoryValidationError(
                    f"{sale.sale_id} was returned as {sale.return_id}; cancel that return before "
                    "voiding the sale"
                )
            item = self._item(connection, sale)
            at = store.now()
            connection.execute(
                "INSERT INTO sale_voids (sale_internal_id, voided_at, reason) VALUES (?, ?, ?)",
                (sale.internal_id, at, text),
            )
            from marketplace.listings import reopen_for_voided_sale

            reopen_for_voided_sale(connection, sale.internal_id, at=at)
            status = self._without_this_sale(connection, item, never_sold=True)
            record_event(
                connection,
                item["internal_id"],
                at=at,
                kind="sale_voided",
                subject_id=sale.sale_id,
                summary=f"Sale {sale.sale_id} voided",
                changes=_status_change(item["status"], status),
            )
        return store.get_sale(sale_id)

    def restore(self, sale_id: str) -> SaleRecord:
        """Bring a voided sale back, with its costs and reviews as they were."""
        store = self._store
        with store.transaction() as connection:
            sale = store.sale_in(connection, sale_id)
            if not sale.voided:
                raise InventoryValidationError(f"{sale.sale_id} is not voided")
            item = self._item(connection, sale)
            self._require_in_stock(connection, item, f"restoring {sale.sale_id}")
            check_order(store, connection, item, sale.sold_on)
            at = store.now()
            connection.execute(
                "DELETE FROM sale_voids WHERE sale_internal_id = ?", (sale.internal_id,)
            )
            store.mark_sold(connection, item, sale.sold_at)
            record_event(
                connection,
                item["internal_id"],
                at=at,
                kind="sale_restored",
                subject_id=sale.sale_id,
                summary=f"Sale {sale.sale_id} restored",
                changes={"status": (item["status"], "sold")},
            )
            from marketplace.listings import end_again_for_restored_sale

            end_again_for_restored_sale(connection, sale.internal_id, on=sale.sold_on, at=at)
        return store.get_sale(sale_id)

    def record_return(self, sale_id: str, facts: ReturnFacts) -> ReturnRecord:
        """Take a sold item back into stock and record what the return cost."""
        store = self._store
        with store.transaction() as connection:
            sale = store.sale_in(connection, sale_id)
            if sale.voided:
                raise InventoryValidationError(f"{sale.sale_id} is voided, so nothing was returned")
            if sale.returned:
                raise InventoryValidationError(
                    f"{sale.sale_id} was already returned as {sale.return_id}"
                )
            if facts.returned_on < sale.sold_on:
                raise InventoryValidationError(
                    f"return date {facts.returned_on} is before the sale on {sale.sold_on}"
                )
            self._require_back_before_the_next_sale(connection, sale, facts.returned_on)
            if sale.currency != "USD" and any(
                (facts.refund_cents, facts.fee_credit_cents, facts.return_shipping_cents)
            ):
                raise InventoryValidationError(
                    f"{sale.sale_id} was paid in {sale.currency}; record the return without "
                    "amounts and enter them as sale costs in that currency"
                )
            recorded = store.sale_costs_in(connection, sale.internal_id)
            for kind, cents in (
                (("refund", "reduce"), facts.refund_cents),
                (("marketplace_fee", "increase"), facts.fee_credit_cents),
            ):
                refuse_what_ebay_reported(sale, recorded, kind, cents)
            self._check_amounts(connection, sale, facts)
            refunded = self._recorded(connection, sale, "refund") or Decimal(0)
            item = self._item(connection, sale)
            at = store.now()
            return_id = store.next_identifier(connection, "return_id_sequence", "R")
            confirmed = store.confirmed_categories(connection, sale.internal_id)
            own = self._write_costs(connection, sale, return_id, facts)
            reviewed = self._reviewed_after(connection, sale, confirmed, facts)
            store.write_confirmations(connection, sale.internal_id, reviewed)
            # The return has costs of its own, which nobody has given up yet.
            given_up = connection.execute(
                "DELETE FROM costs_never_known WHERE sale_internal_id = ? RETURNING part, noted_at",
                (sale.internal_id,),
            ).fetchall()
            before = _SaleBefore(
                _amounts(recorded), dict(map(tuple, given_up)), own, sorted(reviewed)
            )
            connection.execute(
                """INSERT INTO sale_returns (
                    return_id, sale_internal_id, returned_on, reason, sale_cost_ids_json,
                    prior_confirmations_json, prior_costs_json, prior_listed_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    return_id,
                    sale.internal_id,
                    facts.returned_on,
                    facts.reason,
                    json.dumps(list(own)),
                    json.dumps(sorted(confirmed)),
                    json.dumps(asdict(before)),
                    item["listed_at"],
                    at,
                ),
            )
            status = self._without_this_sale(connection, item)
            refund = refund_in_words(facts.refund_cents, refunded, sale.currency)
            # The reason stands on the return. History can never be edited, so it leaves it out.
            record_event(
                connection,
                item["internal_id"],
                at=at,
                kind="sale_returned",
                subject_id=return_id,
                summary=(
                    f"{return_id}: sale {sale.sale_id} returned on {facts.returned_on}, "
                    + (f"refund {refund}" if refund else "refund not recorded yet")
                ),
                changes=_status_change(item["status"], status),
            )
        return self.get_return(return_id)

    def cancel_return(self, return_id: str) -> CancelledReturn:
        """Undo a return: the sale stands again, without what the return itself had cost.

        A category is confirmed again only if it holds the same amounts as when it was confirmed,
        and only if the owner has not taken the confirmation back. A refund that was entered later,
        or a fee that was changed, would otherwise become final. In the same way, a category that
        the owner had given up is given up again only if nothing was entered for it since.
        """
        store = self._store
        with store.transaction() as connection:
            row = connection.execute(
                f"{_RETURN_SELECT} WHERE sale_returns.return_id = ?", (return_id.upper(),)
            ).fetchone()
            if row is None:
                raise ReturnNotFoundError(f"return {return_id} was not found")
            record = _return_record(row)
            if not record.active:
                raise InventoryValidationError(f"{record.return_id} is already canceled")
            sale = store.sale_in(connection, record.sale_id)
            item = self._item(connection, sale)
            self._require_in_stock(connection, item, f"canceling {record.return_id}")
            at = store.now()
            confirmed = frozenset(json.loads(row["prior_confirmations_json"]))
            # A return from before version 24 of the schema does not know what it found.
            stored = json.loads(row["prior_costs_json"] or "null")
            before = None if stored is None else _SaleBefore(**stored)
            since = self._since(connection, sale, before, confirmed)
            for cost_id in record.sale_cost_ids:
                still_there = connection.execute(
                    "SELECT 1 FROM sale_costs WHERE cost_id = ?", (cost_id,)
                ).fetchone()
                if still_there:
                    store.delete_sale_cost(connection, cost_id)
            confirmed_again = confirmed & since.untouched
            store.write_confirmations(connection, sale.internal_id, confirmed_again)
            given_up = {} if before is None else before.never_known
            connection.executemany(
                "INSERT OR IGNORE INTO costs_never_known (sale_internal_id, part, noted_at) "
                "VALUES (?, ?, ?)",
                [
                    (sale.internal_id, part, noted_at)
                    for part, noted_at in given_up.items()
                    if part in since.untouched
                ],
            )
            connection.execute(
                "UPDATE sale_returns SET cancelled_at = ? WHERE internal_id = ?",
                (at, record.internal_id),
            )
            connection.execute(
                "UPDATE inventory_items SET status = 'sold', listed_at = ?, sold_at = ? "
                "WHERE internal_id = ?",
                (row["prior_listed_at"], sale.sold_at, item["internal_id"]),
            )
            record_event(
                connection,
                item["internal_id"],
                at=at,
                kind="return_cancelled",
                subject_id=record.return_id,
                summary=f"{record.return_id} canceled; sale {sale.sale_id} stands again",
                changes={"status": (item["status"], "sold")},
            )
        to_confirm = confirmed - confirmed_again
        return CancelledReturn(
            sale=store.get_sale(record.sale_id),
            still_counted=since.entered,
            changed=tuple(one for one in RECONCILIATION_CATEGORIES if one in since.changed),
            to_confirm=tuple(one for one in RECONCILIATION_CATEGORIES if one in to_confirm),
        )

    def _since(
        self,
        connection: sqlite3.Connection,
        sale: SaleRecord,
        before: _SaleBefore | None,
        confirmed: frozenset[str],
    ) -> _Since:
        """Compare the costs of a returned sale with the ones that its return had found.

        ``confirmed`` are the categories that had been confirmed by then.
        """
        if before is None:
            return _Since((), confirmed)
        costs = self._store.sale_costs_in(connection, sale.internal_id)
        known = {number for amounts in before.costs.values() for number in amounts}
        now = _amounts(cost for cost in costs if cost.cost_id in known)
        changed = {
            category
            for category in RECONCILIATION_CATEGORIES
            if before.costs.get(category) != now.get(category)
        }
        # Taking out a cost opens its category. For one of the return itself that means nothing.
        there = {cost.cost_id for cost in costs}
        opened = {category for number, category in before.own.items() if number not in there}
        still_confirmed = self._store.confirmed_categories(connection, sale.internal_id)
        taken_back = confirmed.intersection(before.left_confirmed) - still_confirmed - opened
        entered = tuple(cost for cost in costs if cost.cost_id not in known.union(before.own))
        return _Since(entered, frozenset(changed | taken_back))

    def get_return(self, return_id: str) -> ReturnRecord:
        with self._store.reading() as connection:
            row = connection.execute(
                f"{_RETURN_SELECT} WHERE sale_returns.return_id = ?", (return_id.upper(),)
            ).fetchone()
        if row is None:
            raise ReturnNotFoundError(f"return {return_id} was not found")
        return _return_record(row)

    def list_returns(self, sale_id: str | None = None) -> list[ReturnRecord]:
        """Every return, canceled ones included, for one sale or for all of them."""
        where, parameters = "", ()
        if sale_id is not None:
            where, parameters = "WHERE sales.sale_id = ?", (sale_id.upper(),)
        with self._store.reading() as connection:
            rows = connection.execute(
                f"{_RETURN_SELECT} {where} ORDER BY sale_returns.internal_id", parameters
            ).fetchall()
        return [_return_record(row) for row in rows]

    def stays_sold_as(self, sale: SaleRecord) -> str | None:
        """Another sale of the same item that counts, so this one coming back frees nothing."""
        others = [
            other.sale_id
            for other in self._store.list_sales()
            if other.is_open
            and other.inventory_internal_id == sale.inventory_internal_id
            and other.sale_id != sale.sale_id
        ]
        return others[-1] if others else None

    @staticmethod
    def _item(connection: sqlite3.Connection, sale: SaleRecord) -> sqlite3.Row:
        return connection.execute(
            "SELECT * FROM inventory_items WHERE internal_id = ?", (sale.inventory_internal_id,)
        ).fetchone()

    def _without_this_sale(
        self, connection: sqlite3.Connection, item: sqlite3.Row, *, never_sold: bool = False
    ) -> str:
        """Put the item of a sale that has just stopped counting in stock, and say its status.

        Versions before returns let a sold item go back on sale while its sale stayed attached.
        Such an item is in stock already, or it was sold a second time. Then the other sale still
        counts, and the item stays sold.
        """
        if item["status"] != "sold":
            return item["status"]
        other = self._store.open_sale_in(connection, item["internal_id"])
        if other is None:
            return self._store.return_to_stock(connection, item, never_sold=never_sold)
        connection.execute(
            "UPDATE inventory_items SET sold_at = ? WHERE internal_id = ?",
            (other.sold_at, item["internal_id"]),
        )
        return "sold"

    def _require_in_stock(
        self, connection: sqlite3.Connection, item: sqlite3.Row, action: str
    ) -> None:
        """Refuse a second open sale, and the sale of a lot or of something that is archived."""
        current = self._store.open_sale_in(connection, item["internal_id"])
        if current is not None:
            raise InventoryValidationError(
                f"{item['inventory_id']} has since been sold as {current.sale_id}; void it or "
                f"record its return before {action}"
            )
        if item["status"] not in {"acquired", "listed"}:
            raise InventoryValidationError(
                f"{item['inventory_id']} is {item['status']}; bring it back to inventory before "
                f"{action}"
            )
        if item["quantity"] != 1:
            raise InventoryValidationError(
                f"{item['inventory_id']} stands for {item['quantity']} units now; correct its "
                f"quantity before {action}"
            )

    @staticmethod
    def _require_back_before_the_next_sale(
        connection: sqlite3.Connection, sale: SaleRecord, returned_on: str
    ) -> None:
        again = connection.execute(
            """SELECT sale_id, substr(sold_at, 1, 10) AS sold_on FROM sales
            WHERE inventory_internal_id = ? AND internal_id <> ?
              AND substr(sold_at, 1, 10) >= ? AND substr(sold_at, 1, 10) < ?
              AND internal_id NOT IN (SELECT sale_internal_id FROM sale_voids)
            ORDER BY sold_at, internal_id LIMIT 1""",
            (sale.inventory_internal_id, sale.internal_id, sale.sold_on, returned_on),
        ).fetchone()
        if again is not None:
            raise InventoryValidationError(
                f"{sale.inventory_id} was sold again as {again['sale_id']} on {again['sold_on']}, "
                f"so it cannot have come back on {returned_on}; correct one of the two dates"
            )

    def _recorded(
        self, connection: sqlite3.Connection, sale: SaleRecord, category: str
    ) -> Decimal | None:
        """Net amount already recorded in a category, or ``None`` when it has no rows."""
        rows = connection.execute(
            "SELECT amount_minor, amount_scale, effect FROM sale_costs "
            "WHERE sale_internal_id = ? AND category = ?",
            (sale.internal_id, category),
        ).fetchall()
        if not rows:
            return None
        return sum(
            (
                Decimal(row["amount_minor"]).scaleb(-row["amount_scale"])
                * (1 if row["effect"] == "reduce" else -1)
                for row in rows
            ),
            Decimal(0),
        )

    def _check_amounts(
        self, connection: sqlite3.Connection, sale: SaleRecord, facts: ReturnFacts
    ) -> None:
        if facts.refund_cents:
            refunded = self._recorded(connection, sale, "refund") or Decimal(0)
            left = sale.gross_amount - refunded
            if not left:
                raise InventoryValidationError(
                    f"{sale.sale_id} is refunded in full already, so enter 0 as the refund"
                )
            if _usd(facts.refund_cents) > left:
                raise InventoryValidationError(
                    f"refund is more than the {format_exact(left)} of this sale that has not been "
                    "refunded yet"
                )
        if facts.fee_credit_cents:
            fees = self._recorded(connection, sale, "marketplace_fee")
            if fees is None or _usd(facts.fee_credit_cents) > fees:
                raise InventoryValidationError(
                    f"fees credited back is more than the {format_exact(fees or Decimal(0))} of "
                    "fees recorded for this sale; record the fees first"
                )

    def _write_costs(
        self,
        connection: sqlite3.Connection,
        sale: SaleRecord,
        return_id: str,
        facts: ReturnFacts,
    ) -> dict[str, str]:
        """Record what the return cost. Returns the new C-numbers with their categories."""
        rows = (
            ("refund", facts.refund_cents, "reduce", "Refund"),
            ("marketplace_fee", facts.fee_credit_cents, "increase", "Fees credited back"),
            ("shipping_cost", facts.return_shipping_cents, "reduce", "Return shipping"),
        )
        return {
            self._store.write_sale_cost(
                connection,
                sale,
                category=kind,
                amount=_usd(cents),
                note=f"{name} for {return_id}",
                effect=effect,
            ): CATEGORY_OF_COST[kind]
            for kind, cents, effect, name in rows
            if cents
        }

    def _reviewed_after(
        self,
        connection: sqlite3.Connection,
        sale: SaleRecord,
        before: frozenset[str],
        facts: ReturnFacts,
    ) -> frozenset[str]:
        """Decide which categories are still fully known after the return.

        A return can change all three again, so a category that was reviewed stays reviewed only
        if the return's own amount for it is known too. Without fees, none can come back. The
        refund is reviewed once it is entered. Left open, it stays reviewed only if the buyer
        already had the whole payment back.
        """
        reviewed = set(before)
        if facts.fee_credit_cents is None and self._recorded(connection, sale, "marketplace_fee"):
            reviewed.discard("fees")
        if facts.return_shipping_cents is None:
            reviewed.discard("shipping")
        if facts.refund_cents is not None:
            reviewed.add("refunds")
        elif (self._recorded(connection, sale, "refund") or Decimal(0)) < sale.gross_amount:
            reviewed.discard("refunds")
        return frozenset(reviewed)


def _status_change(before: str, after: str) -> dict[str, tuple[str, str]] | None:
    return {"status": (before, after)} if before != after else None
