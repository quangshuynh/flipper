"""What an item was thought to be worth, when, and why.

A value gets here in one of two ways, and the record always says which. It is adopted from an
estimate, together with the sold prices behind it, or it is the owner's own judgement, which claims
no evidence at all. Neither is money received: what an item really brought in is its sale.

Nothing here is ever edited or removed. A new opinion is a new row with the day that it is for. The
latest day gives the current value, and the earlier ones stay readable next to what the item finally
sold for.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

from inventory.amounts import clean_text, format_money, parse_day, parse_usd, required_usd
from inventory.errors import InventoryValidationError
from inventory.events import changed_fields, record_event
from research.estimate import METHOD_VERSION, Confidence, MarketEstimate
from research.evidence import ComparableRecord, estimate_from, item_comparables

if TYPE_CHECKING:
    from inventory.store import InventoryStore

FROM_COMPARABLES = "comparables"
OWN_JUDGEMENT = "own_judgement"
VALUE_BASES: dict[str, str] = {
    FROM_COMPARABLES: "Estimated from sold prices",
    OWN_JUDGEMENT: "Your own judgement",
}
VALUE_NOTE_MAX = 500


@dataclass(frozen=True)
class ValueRecord:
    """One opinion of what an item is worth, in exact USD cents.

    ``evidence`` is empty for the owner's own judgement. For an adopted estimate it holds
    ``method_version``, ``reasons``, ``limitations``, and ``sold_comparables``: for each one its
    ``comparable_id``, ``base_cents`` (what the buyer paid), ``adjusted_cents`` (after the owner's
    adjustment), ``event_date``, and ``condition``, all as they were on the day of adoption.
    """

    internal_id: int
    inventory_internal_id: int
    inventory_id: str
    value_cents: int
    range_low_cents: int | None
    range_high_cents: int | None
    basis: str
    confidence: Confidence
    evidence: Mapping[str, Any]
    note: str
    valued_on: date
    created_at: str

    @property
    def label(self) -> str:
        """Say where the value comes from, to be shown wherever the value is."""
        return VALUE_BASES[self.basis]


_VALUE_SELECT = """SELECT market_values.*, inventory_items.inventory_id
    FROM market_values
    JOIN inventory_items ON inventory_items.internal_id = market_values.inventory_internal_id"""
# A value can be entered late, for example from paper. For the same day, the last entry counts.
_NEWEST_FIRST = "ORDER BY market_values.valued_on DESC, market_values.internal_id DESC"


def _value(row: sqlite3.Row) -> ValueRecord:
    return ValueRecord(
        internal_id=row["internal_id"],
        inventory_internal_id=row["inventory_internal_id"],
        inventory_id=row["inventory_id"],
        value_cents=row["value_cents"],
        range_low_cents=row["range_low_cents"],
        range_high_cents=row["range_high_cents"],
        basis=row["basis"],
        confidence=Confidence(row["confidence"]),
        evidence=json.loads(row["evidence_json"]),
        note=row["note"],
        valued_on=date.fromisoformat(row["valued_on"]),
        created_at=row["created_at"],
    )


def _history(connection: sqlite3.Connection, inventory_internal_id: int) -> list[ValueRecord]:
    rows = connection.execute(
        f"{_VALUE_SELECT} WHERE market_values.inventory_internal_id = ? {_NEWEST_FIRST}",
        (inventory_internal_id,),
    ).fetchall()
    return [_value(row) for row in rows]


def _evidence(estimate: MarketEstimate, records: list[ComparableRecord]) -> dict[str, object]:
    observations = [
        record.observation() for record in records if record.comparable_id in estimate.used
    ]
    return {
        "method_version": METHOD_VERSION,
        "reasons": estimate.reasons,
        "limitations": estimate.limitations,
        "sold_comparables": [
            {
                "comparable_id": row.reference,
                "base_cents": row.base_cents,
                "adjusted_cents": row.adjusted_cents,
                "event_date": row.event_date.isoformat() if row.event_date else None,
                "condition": row.condition.value,
            }
            for row in observations
        ],
    }


class ItemValues:
    """Records what items are thought to be worth and reads it back."""

    def __init__(self, store: InventoryStore) -> None:
        self._store = store

    def adopt(
        self,
        inventory_id: str,
        estimate: MarketEstimate,
        *,
        valued_on: str | date,
        note: str = "",
    ) -> ValueRecord:
        """Make an estimate the item's value, and keep the sold prices it was calculated from.

        The evidence can never be corrected later, so an estimate that the item's comparables no
        longer lead to is refused instead of being stored beside prices that do not explain it.
        """
        if estimate.value_cents is None:
            raise InventoryValidationError(
                "estimate has no value to adopt; add a sold price, or enter your own value"
            )
        day, text = self._day_and_note(valued_on, note)
        with self._store.transaction() as connection:
            item = self._store.item_row(connection, inventory_id)
            records = item_comparables(connection, item["internal_id"])
            # The sold prices and their dates do not depend on the condition or on today's date.
            latest = estimate_from(records, condition=None, today=day)
            if (estimate.used, estimate.sold) != (latest.used, latest.sold):
                raise InventoryValidationError(
                    f"estimate no longer matches the comparables of {item['inventory_id']}; "
                    "calculate it again"
                )
            newest_sale = latest.sold.latest if latest.sold else None
            # One day of slack, because a sale may be dated by a calendar that is ahead of UTC.
            if newest_sale and newest_sale > day + timedelta(days=1):
                raise InventoryValidationError(
                    f"value date cannot be before the newest sale behind it, from {newest_sale}"
                )
            sales = len(estimate.used)
            return self._insert(
                connection,
                item,
                value_cents=estimate.value_cents,
                range_low_cents=estimate.range_low_cents,
                range_high_cents=estimate.range_high_cents,
                basis=FROM_COMPARABLES,
                confidence=estimate.confidence,
                evidence=_evidence(estimate, records),
                note=text,
                valued_on=day,
                how=(
                    f"estimated at {format_money(estimate.value_cents)} from {sales} sold "
                    f"{'price' if sales == 1 else 'prices'}, {estimate.confidence} confidence"
                ),
            )

    def set_own(
        self,
        inventory_id: str,
        *,
        value: str,
        valued_on: str | date,
        note: str = "",
        low: str = "",
        high: str = "",
    ) -> ValueRecord:
        """Record the owner's own judgement. It carries no confidence, because nothing backs it."""
        value_cents = required_usd(value, "value")
        low_cents = parse_usd(low, "lowest value")
        high_cents = parse_usd(high, "highest value")
        if low_cents is not None and low_cents > value_cents:
            raise InventoryValidationError("lowest value cannot be more than the value itself")
        if high_cents is not None and high_cents < value_cents:
            raise InventoryValidationError("highest value cannot be less than the value itself")
        day, text = self._day_and_note(valued_on, note)
        with self._store.transaction() as connection:
            return self._insert(
                connection,
                self._store.item_row(connection, inventory_id),
                value_cents=value_cents,
                range_low_cents=low_cents,
                range_high_cents=high_cents,
                basis=OWN_JUDGEMENT,
                confidence=Confidence.NONE,
                evidence={},
                note=text,
                valued_on=day,
                how=f"set to {format_money(value_cents)} by your own judgement",
            )

    def current(self, inventory_id: str) -> ValueRecord | None:
        """Return the value of the latest day, or ``None`` while nobody has given one."""
        values = self.history(inventory_id)
        return values[0] if values else None

    def history(self, inventory_id: str) -> list[ValueRecord]:
        """Return every value an item was given, the one of the latest day first."""
        with self._store.reading() as connection:
            item = self._store.item_row(connection, inventory_id)
            return _history(connection, item["internal_id"])

    def by_item(self) -> dict[int, list[ValueRecord]]:
        """Return the history of every item that has a value, by the item's internal id."""
        with self._store.reading() as connection:
            rows = connection.execute(f"{_VALUE_SELECT} {_NEWEST_FIRST}").fetchall()
        found: dict[int, list[ValueRecord]] = defaultdict(list)
        for row in rows:
            found[row["inventory_internal_id"]].append(_value(row))
        return dict(found)

    def current_by_item(self) -> dict[int, ValueRecord]:
        """Return the current value of every item that has one, by the item's internal id."""
        return {item: values[0] for item, values in self.by_item().items()}

    def _day_and_note(self, valued_on: str | date, note: str) -> tuple[date, str]:
        day = parse_day(valued_on, "value date", now=self._store.now())
        assert day is not None
        return date.fromisoformat(day), clean_text(note, "note", VALUE_NOTE_MAX)

    def _insert(
        self,
        connection: sqlite3.Connection,
        item: sqlite3.Row,
        *,
        value_cents: int,
        range_low_cents: int | None,
        range_high_cents: int | None,
        basis: str,
        confidence: Confidence,
        evidence: Mapping[str, object],
        note: str,
        valued_on: date,
        how: str,
    ) -> ValueRecord:
        previous = next(iter(_history(connection, item["internal_id"])), None)
        at = self._store.now()
        added = connection.execute(
            """INSERT INTO market_values (
                inventory_internal_id, value_cents, range_low_cents, range_high_cents, basis,
                confidence, evidence_json, note, valued_on, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                item["internal_id"],
                value_cents,
                range_low_cents,
                range_high_cents,
                basis,
                confidence.value,
                json.dumps(evidence, ensure_ascii=False),
                note,
                valued_on.isoformat(),
                at,
            ),
        )
        values = _history(connection, item["internal_id"])
        recorded = next(value for value in values if value.internal_id == added.lastrowid)
        # A value for an earlier day changes nothing about what the item is worth now.
        is_current = recorded == values[0]
        before = {"value_cents": previous.value_cents, "basis": previous.basis} if previous else {}
        after = {"value_cents": value_cents, "basis": basis}
        record_event(
            connection,
            item["internal_id"],
            at=at,
            kind="value_recorded",
            summary=f"Value {how}" if is_current else f"Value on {valued_on} {how}",
            changes=changed_fields(before, after) if is_current else {},
        )
        return recorded
