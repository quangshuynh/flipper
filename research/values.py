"""What an item was thought to be worth, when, and why.

A value gets here in one of two ways, and the record always says which. It is adopted from an
estimate, together with the sold prices behind it, or it is the owner's own judgement, which claims
no evidence at all. Neither is money received: what an item really brought in is its sale.

Nothing here is ever edited or removed. A new opinion is a new row with the day that it is for. The
latest day gives the current value, and the earlier ones stay readable next to what the item finally
sold for.

A value counts for the condition that the item was in. What a tested one is worth says nothing about
the same item once it is broken, so such a value is passed over until the item is tested again.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

from inventory.amounts import clean_text, format_money, parse_day, parse_usd, required_usd
from inventory.details import details_in
from inventory.errors import InventoryValidationError
from inventory.events import changed_fields, record_event
from research.estimate import METHOD_VERSION, Confidence, MarketEstimate
from research.evidence import (
    ComparableRecord,
    estimate_from,
    item_comparables,
    sold_prices_found,
)

if TYPE_CHECKING:
    from inventory.store import InventoryStore

FROM_COMPARABLES = "comparables"
OWN_JUDGEMENT = "own_judgement"
VALUE_BASES: dict[str, str] = {
    FROM_COMPARABLES: "Estimated from sold prices",
    OWN_JUDGEMENT: "Your own judgement",
}
VALUE_NOTE_MAX = 500

_FOR_PARTS = "for_parts"
# What an item in each condition is called in a sentence about its value.
_ONE = {
    "new": "a new one",
    "open_box": "an open-box one",
    "used_tested": "a tested one",
    "used_untested": "an untested one",
    _FOR_PARTS: "a broken one",
}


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
    condition: str | None  # what the item was in by then, if anybody had said so
    is_outdated: bool  # the item is in another condition now

    @property
    def label(self) -> str:
        """Say where the value comes from, to be shown wherever the value is."""
        return VALUE_BASES[self.basis]

    @property
    def mismatch(self) -> str:
        """Say what an outdated value was for, as in "USD 340.00 was for a tested one"."""
        if not self.is_outdated:
            return ""
        if self.condition is None:
            return "noted without a condition"
        return f"for {_ONE.get(self.condition, 'one in another condition')}"


_VALUE_SELECT = """SELECT market_values.*, inventory_items.inventory_id,
        item_details.condition AS condition_now
    FROM market_values
    JOIN inventory_items ON inventory_items.internal_id = market_values.inventory_internal_id
    LEFT JOIN item_details
      ON item_details.inventory_internal_id = market_values.inventory_internal_id"""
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
        condition=row["condition"],
        is_outdated=_is_for_another(row["condition"], row["condition_now"]),
    )


def _is_for_another(condition: str | None, now: str | None) -> bool:
    """Whether a value was for the item in another condition than it is in now.

    Not knowing one of the two contradicts nothing. Only a broken item needs a value that says so,
    because what others pay is for working ones.
    """
    if now == _FOR_PARTS:
        return condition != _FOR_PARTS
    return None not in (condition, now) and condition != now


def current_of(values: Iterable[ValueRecord]) -> ValueRecord | None:
    """Return the one that counts from a history: the latest for the condition the item is in."""
    return next((value for value in values if not value.is_outdated), None)


def _why_none(values: Sequence[ValueRecord], sold_prices: int | None) -> str:
    """``sold_prices`` is ``None`` while nobody has collected a price."""
    if current_of(values) is not None:
        return ""
    if values:
        return f"{format_money(values[0].value_cents)} was {values[0].mismatch}"
    if sold_prices is None:
        return ""
    if sold_prices == 0:
        return "No sold price counts yet"
    prices = "price" if sold_prices == 1 else "prices"
    return f"{sold_prices} sold {prices} found, no value chosen yet"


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
        """Return the value that counts, or ``None`` while there is none for its condition."""
        return current_of(self.history(inventory_id))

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
        found = {item: current_of(values) for item, values in self.by_item().items()}
        return {item: value for item, value in found.items() if value is not None}

    def why_none(self, inventory_id: str) -> str:
        """Say why an item has no current value although somebody looked into it already.

        Empty when it has one, and when there is not a single price or value to go by.
        """
        with self._store.reading() as connection:
            item = self._store.item_row(connection, inventory_id)["internal_id"]
            found = sold_prices_found(connection, item)
            return _why_none(_history(connection, item), found.get(item))

    def why_none_by_item(self) -> dict[int, str]:
        """Say it for everything in stock that was looked into and has no current value."""
        values = self.by_item()
        with self._store.reading() as connection:
            found = sold_prices_found(connection)
            in_stock = connection.execute(
                "SELECT internal_id FROM inventory_items WHERE status IN ('acquired', 'listed')"
            ).fetchall()
        reasons = {
            item: _why_none(values.get(item, ()), found.get(item))
            for item in (row["internal_id"] for row in in_stock)
        }
        return {item: reason for item, reason in reasons.items() if reason}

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
        previous = current_of(_history(connection, item["internal_id"]))
        details = details_in(connection, item["internal_id"])
        at = self._store.now()
        added = connection.execute(
            """INSERT INTO market_values (
                inventory_internal_id, value_cents, range_low_cents, range_high_cents, basis,
                confidence, evidence_json, note, valued_on, created_at, condition
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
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
                None if details is None else details.condition,
            ),
        )
        values = _history(connection, item["internal_id"])
        recorded = next(value for value in values if value.internal_id == added.lastrowid)
        # A value for an earlier day changes nothing about what the item is worth now.
        is_current = recorded == current_of(values)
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
