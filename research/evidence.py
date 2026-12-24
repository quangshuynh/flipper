"""Comparable prices the owner collected for one prospect or one inventory item.

Every row is typed by the owner or imported from the owner's own file. Values from eBay's API must
never be stored here: its licence does not allow eBay content to be used to suggest or model
prices, and that is all these rows are for. Research on live eBay results stays in memory, in
``deals/research.py``, and has no way into these tables.

Three kinds of numbers are kept apart. A sold price is what a buyer paid. An asking price is only
what a seller wants, so it is shown as context and never becomes part of an estimate. An adjustment
is the owner's own judgement of how a listing differs from the item being priced, stored beside the
price instead of being worked into it. Prices are never converted between currencies.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from functools import partial
from typing import TYPE_CHECKING

from deals.comparables import (
    MAX_COMPARABLES,
    MAX_NOTES_LENGTH,
    MAX_SOURCE_LENGTH,
    MAX_TITLE_LENGTH,
    Comparable,
    ComparableCondition,
    ComparableEvidenceSet,
    ComparableType,
    EvidenceSummary,
)
from deals.models import Money, SourceIdentity
from inventory.amounts import (
    clean_text,
    currency_name,
    format_money,
    format_percent,
    parse_day,
    parse_percent,
    parse_usd,
    required_usd,
)
from inventory.errors import InventoryValidationError, RecordNotFoundError
from inventory.events import Change, Scalar, changed_fields, record_event
from research.estimate import MarketEstimate, Observation, estimate_market
from research.prospects import (
    USD,
    parse_currency,
    parse_source_url,
    prospect_row,
    unbought_prospect_row,
)

if TYPE_CHECKING:
    from inventory.store import InventoryStore
    from research.comparable_import import ImportedComparable

MAX_COMPARABLES_PER_OWNER = 100
ADJUSTMENT_NOTE_MAX = 200
MIN_ADJUSTMENT_BPS = -10_000  # -100 %
MAX_ADJUSTMENT_BPS = 100_000  # +1000 %
NO_MARKETPLACE = "Marketplace not recorded"
EVIDENCE_LABELS: dict[ComparableType, str] = {
    ComparableType.SOLD: "sold price",
    ComparableType.ACTIVE_ASKING: "asking price",
}
# How the item history names each stored column.
_COLUMN_LABELS = {
    "evidence_type": "kind of price",
    "price_cents": "price",
    "buyer_shipping_cents": "shipping",
    "currency": "currency",
    "event_date": "sale or listing date",
    "observed_on": "observed date",
    "condition": "condition",
    "marketplace": "marketplace",
    "title": "title",
    "url": "link",
    "notes": "notes",
    "adjustment_bps": "percentage adjustment",
    "adjustment_cents": "amount adjustment",
    "adjustment_note": "adjustment note",
}
_ITEM_COLUMN = "inventory_internal_id"
_PROSPECT_COLUMN = "prospect_internal_id"


class ComparableNotFoundError(RecordNotFoundError):
    """No comparable has the requested M-number."""


@dataclass(frozen=True, kw_only=True)
class ComparableInput:
    """One price as the owner found it. Amounts are exact hundredths of ``currency``."""

    evidence_type: ComparableType
    price_cents: int
    buyer_shipping_cents: int | None = None  # None = not recorded, 0 = known to be free
    currency: str = USD
    event_date: date | None = None  # when it sold, or when an asking price was listed
    observed_on: date
    condition: ComparableCondition = ComparableCondition.UNKNOWN
    marketplace: str = ""
    title: str = ""
    url: str | None = None
    notes: str = ""
    adjustment_bps: int = 0
    adjustment_cents: int = 0
    adjustment_note: str = ""

    def __post_init__(self) -> None:
        # Every row has to be readable as both kinds of evidence later, so they decide what is
        # valid now. That also applies the field lengths of deals/comparables.py.
        try:
            self.comparable()
            self._observation()
        except ValueError as exc:
            raise InventoryValidationError(str(exc)) from exc
        if not MIN_ADJUSTMENT_BPS <= self.adjustment_bps <= MAX_ADJUSTMENT_BPS:
            raise InventoryValidationError("percentage adjustment must be between -100 and 1000")

    def comparable(self) -> Comparable:
        """Return the row as a saved copy of the research keeps it.

        A copy has the price of the thing as it was observed, and what it counted as with shipping
        and adjustments. It has no place for exclusion, so leaving out excluded rows is up to the
        caller.
        """
        counted = self._observation().adjusted_cents
        return Comparable(
            evidence_type=self.evidence_type,
            source=self.marketplace or NO_MARKETPLACE,
            price=Money(Decimal(self.price_cents).scaleb(-2), self.currency),
            counted=Money(Decimal(counted).scaleb(-2), self.currency),
            observed_date=self.observed_on,
            condition=self.condition,
            event_date=self.event_date,
            source_identity=_source_identity(self.marketplace),
            title=self.title or None,
            source_url=self.url or None,
            notes=self.notes or None,
        )

    def _observation(self, reference: str = "", *, excluded: bool = False) -> Observation:
        return Observation(
            reference=reference,
            evidence_type=self.evidence_type,
            price_cents=self.price_cents,
            buyer_shipping_cents=self.buyer_shipping_cents,
            condition=self.condition,
            # Estimates read this as the day it sold, and an asking price has not sold.
            event_date=self.event_date if self.evidence_type is ComparableType.SOLD else None,
            observed_date=self.observed_on,
            adjustment_bps=self.adjustment_bps,
            adjustment_cents=self.adjustment_cents,
            adjustment_note=self.adjustment_note,
            excluded=excluded,
        )


@dataclass(frozen=True, kw_only=True)
class ComparableRecord(ComparableInput):
    """A stored comparable: what was entered, whose it is, and whether it counts."""

    comparable_id: str
    owner: str  # "P0001" or "Q0001"
    excluded: bool
    origin: str  # "manual" when typed, "import" when it came from the owner's file
    created_at: str
    updated_at: str

    def observation(self) -> Observation:
        """Return the row for an estimate. It carries no currency, so never mix currencies."""
        return self._observation(self.comparable_id, excluded=self.excluded)


def _source_identity(marketplace: str) -> SourceIdentity:
    """Recognize a typed name such as "Facebook Marketplace"; anything else is another source."""
    name = marketplace.casefold().removeprefix("r/")  # the name of a community on Reddit
    try:
        return SourceIdentity("-".join(name.split()))
    except ValueError:
        return SourceIdentity.OTHER


def parse_comparable(fields: Mapping[str, str], *, today: date) -> ComparableInput:
    """Build a comparable from form or command-line text. Blank shipping and dates stay unknown."""
    try:
        evidence_type = ComparableType((fields.get("evidence_type") or "").strip())
    except ValueError as exc:
        raise InventoryValidationError("evidence type must be sold or active asking") from exc
    try:
        condition = ComparableCondition((fields.get("condition") or "").strip() or "unknown")
    except ValueError as exc:
        raise InventoryValidationError("condition must be a recognized value or unknown") from exc
    event_name = "sold date" if evidence_type is ComparableType.SOLD else "listing date"
    now = today.isoformat()
    event_date = _day(fields.get("event_date"), event_name, now=now, required=False)
    observed_on = _day(fields.get("observed_date"), "observed date", now=now)
    if event_date is not None and event_date > observed_on:
        raise InventoryValidationError(f"{event_name} cannot be after the observed date")
    return ComparableInput(
        evidence_type=evidence_type,
        price_cents=required_usd(fields.get("price"), "price"),
        buyer_shipping_cents=parse_usd(fields.get("shipping"), "shipping"),
        currency=parse_currency(fields.get("currency", USD)),
        event_date=event_date,
        observed_on=observed_on,
        condition=condition,
        marketplace=clean_text(fields.get("source"), "marketplace", MAX_SOURCE_LENGTH),
        title=clean_text(fields.get("title"), "title", MAX_TITLE_LENGTH),
        url=parse_source_url(fields.get("source_url")),
        notes=clean_text(fields.get("notes"), "notes", MAX_NOTES_LENGTH, multiline=True),
        adjustment_bps=_signed(
            fields.get("adjustment_percent"),
            partial(parse_percent, highest=MAX_ADJUSTMENT_BPS // 100),
            "percentage adjustment",
        ),
        adjustment_cents=_signed(fields.get("adjustment_amount"), parse_usd, "amount adjustment"),
        adjustment_note=clean_text(
            fields.get("adjustment_note"), "adjustment note", ADJUSTMENT_NOTE_MAX
        ),
    )


def comparable_fields(item: ComparableInput) -> dict[str, str]:
    """The form text that ``parse_comparable`` turns back into the same comparable."""
    return {
        "evidence_type": item.evidence_type.value,
        "price": _amount(item.price_cents),
        "shipping": "" if item.buyer_shipping_cents is None else _amount(item.buyer_shipping_cents),
        "currency": item.currency,
        "event_date": "" if item.event_date is None else item.event_date.isoformat(),
        "observed_date": item.observed_on.isoformat(),
        "condition": item.condition.value,
        "source": item.marketplace,
        "title": item.title,
        "source_url": item.url or "",
        "notes": item.notes,
        "adjustment_percent": format_percent(item.adjustment_bps) if item.adjustment_bps else "",
        "adjustment_amount": _amount(item.adjustment_cents) if item.adjustment_cents else "",
        "adjustment_note": item.adjustment_note,
    }


def _amount(cents: int) -> str:
    return f"{Decimal(cents).scaleb(-2):.2f}"


def _day(value: str | date | None, label: str, *, now: str, required: bool = True) -> date | None:
    text = parse_day(value, label, now=now, required=required)
    return None if text is None else date.fromisoformat(text)


def _signed(value: str | None, parse: Callable[[str, str], int | None], label: str) -> int:
    """Read an adjustment such as "-10" or "+15.00", which may have a sign. Blank is none."""
    text = (value or "").strip()
    if not text:
        return 0
    size = parse(text[1:] if text[0] in "+-" else text, label)
    if size is None:
        raise InventoryValidationError(f"{label} needs a number after its sign")
    return -size if text[0] == "-" else size


def estimate_from(
    records: Sequence[ComparableRecord],
    *,
    condition: ComparableCondition | str | None,
    today: date,
    currency: str = USD,
) -> MarketEstimate:
    """Estimate from the rows in one currency, and say how many others were left out."""
    observations = [record.observation() for record in records if record.currency == currency]
    # A sale may be dated one day ahead of ``today`` where the owner's calendar is ahead of UTC.
    newest = max((row.event_date for row in observations if row.event_date), default=today)
    estimate = estimate_market(
        observations,
        # The estimate compares members of the enumeration, and an item stores plain text.
        condition=ComparableCondition(condition) if condition else None,
        today=max(today, newest),
    )
    foreign = Counter(
        (record.currency, record.evidence_type) for record in records if record.currency != currency
    )
    if not foreign:
        return estimate
    left_out = [
        f"{_counted(foreign[other, kind], kind)} in {other} "
        f"{'is' if foreign[other, kind] == 1 else 'are'} left out, because Flipper never "
        "converts currencies."
        for other in sorted({code for code, _ in foreign})
        for kind in ComparableType
        if foreign[other, kind]
    ]
    if estimate.value_cents is None:
        # The estimate never saw the other currencies and may say that nothing is recorded.
        reason = (
            f"No sold price in {currency_name(currency)} counts, so there is no price to estimate."
        )
        estimate = replace(estimate, reasons=(reason,))
    return replace(estimate, limitations=(*estimate.limitations, *left_out))


@dataclass(frozen=True)
class _SoldTotals(ComparableEvidenceSet):
    """Sold prices that were added up elsewhere, for a reader that only asks for their summary."""

    summary: EvidenceSummary | None = None

    def summaries(self, evidence_type: ComparableType) -> tuple[EvidenceSummary, ...]:
        if self.summary is None or evidence_type is not ComparableType.SOLD:
            return ()
        return (self.summary,)


def sold_totals(estimate: MarketEstimate, currency: str) -> ComparableEvidenceSet:
    """Return the sold prices of an estimate in the form the Deal Score reads.

    The score then judges by the same median that the estimate shows: what buyers paid in all, with
    the owner's adjustments. The conditions and the weak points stay with the estimate.
    """
    sold = estimate.sold
    if sold is None:
        return _SoldTotals()
    low, high, median = (
        Money(Decimal(cents).scaleb(-2), currency)
        for cents in (sold.low_cents, sold.high_cents, sold.median_cents)
    )
    return _SoldTotals(
        summary=EvidenceSummary(
            evidence_type=ComparableType.SOLD,
            currency=currency,
            count=sold.count,
            minimum=low,
            maximum=high,
            median=median,
            earliest_event_date=sold.earliest,
            latest_event_date=sold.latest,
            unknown_event_dates=sold.undated,
            condition_counts=(),
            limitations=(),
        )
    )


def evidence_set(records: Sequence[ComparableRecord], *, as_of: date) -> ComparableEvidenceSet:
    """Return the prices that count, as they were entered, to keep in a saved copy.

    It holds a limited number, so the newest ones come first: they say the most about today.
    """
    counted = [record for record in records if not record.excluded]
    counted.sort(key=lambda record: record.event_date or record.observed_on, reverse=True)
    return ComparableEvidenceSet(
        tuple(record.comparable() for record in counted[:MAX_COMPARABLES]), as_of=as_of
    )


def _counted(count: int, kind: ComparableType) -> str:
    return f"{count} {EVIDENCE_LABELS[kind]}{'' if count == 1 else 's'}"


def _describe(item: ComparableInput) -> str:
    """Name the amount by its kind, so nobody can take an asking price for a sale."""
    return f"{EVIDENCE_LABELS[item.evidence_type]} {format_money(item.price_cents, item.currency)}"


def _columns(item: ComparableInput) -> dict[str, Scalar]:
    """Return what was entered as it is stored, and as the item history compares it."""
    return {
        "evidence_type": item.evidence_type.value,
        "price_cents": item.price_cents,
        "buyer_shipping_cents": item.buyer_shipping_cents,
        "currency": item.currency,
        "event_date": item.event_date.isoformat() if item.event_date else None,
        "observed_on": item.observed_on.isoformat(),
        "condition": item.condition.value,
        "marketplace": item.marketplace,
        "title": item.title,
        "url": item.url or None,
        "notes": item.notes,
        "adjustment_bps": item.adjustment_bps,
        "adjustment_cents": item.adjustment_cents,
        "adjustment_note": item.adjustment_note,
    }


_COMPARABLE_SELECT = """SELECT market_comparables.*,
        COALESCE(prospects.prospect_id, inventory_items.inventory_id) AS owner
    FROM market_comparables
    LEFT JOIN prospects ON prospects.internal_id = market_comparables.prospect_internal_id
    LEFT JOIN inventory_items
      ON inventory_items.internal_id = market_comparables.inventory_internal_id"""


def _comparable(row: sqlite3.Row) -> ComparableRecord:
    return ComparableRecord(
        comparable_id=row["comparable_id"],
        owner=row["owner"],
        evidence_type=ComparableType(row["evidence_type"]),
        price_cents=row["price_cents"],
        buyer_shipping_cents=row["buyer_shipping_cents"],
        currency=row["currency"],
        event_date=date.fromisoformat(row["event_date"]) if row["event_date"] else None,
        observed_on=date.fromisoformat(row["observed_on"]),
        condition=ComparableCondition(row["condition"]),
        marketplace=row["marketplace"],
        title=row["title"],
        url=row["url"],
        notes=row["notes"],
        adjustment_bps=row["adjustment_bps"],
        adjustment_cents=row["adjustment_cents"],
        adjustment_note=row["adjustment_note"],
        excluded=bool(row["excluded"]),
        origin=row["origin"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


@dataclass(frozen=True)
class _Owner:
    """The prospect or item that comparables belong to, and the column that says so."""

    label: str
    column: str
    internal_id: int


def _find(connection: sqlite3.Connection, comparable_id: str) -> ComparableRecord:
    row = connection.execute(
        f"{_COMPARABLE_SELECT} WHERE market_comparables.comparable_id = ?",
        (comparable_id.strip().upper(),),
    ).fetchone()
    if row is None:
        raise ComparableNotFoundError(f"comparable {comparable_id} was not found")
    return _comparable(row)


def _owned(connection: sqlite3.Connection, column: str, internal_id: int) -> list[ComparableRecord]:
    rows = connection.execute(
        f"{_COMPARABLE_SELECT} WHERE market_comparables.{column} = ? "
        "ORDER BY market_comparables.internal_id",
        (internal_id,),
    ).fetchall()
    return [_comparable(row) for row in rows]


def item_comparables(
    connection: sqlite3.Connection, inventory_internal_id: int
) -> list[ComparableRecord]:
    """Return an item's comparables as the open connection sees them."""
    return _owned(connection, _ITEM_COLUMN, inventory_internal_id)


def sold_prices_found(
    connection: sqlite3.Connection, inventory_internal_id: int | None = None
) -> dict[int, int]:
    """Count the sold prices that an estimate uses, for one item or for all of them.

    An item with no price at all is left out. One that only has others, such as asking prices,
    counts zero.
    """
    rows = connection.execute(
        f"""SELECT {_ITEM_COLUMN} AS item,
            SUM(evidence_type = ? AND NOT excluded AND currency = ?) AS sold
        FROM market_comparables
        WHERE {_ITEM_COLUMN} = COALESCE(?, {_ITEM_COLUMN})
        GROUP BY {_ITEM_COLUMN}""",
        (ComparableType.SOLD.value, USD, inventory_internal_id),
    ).fetchall()
    return {row["item"]: row["sold"] for row in rows}


class Comparables:
    """Keeps the prices the owner compares a prospect or an item with.

    An owner is given as a P-number or a Q-number. A bought prospect is read-only; its comparables
    belong to the item by then.
    """

    def __init__(self, store: InventoryStore) -> None:
        self._store = store

    def add(self, owner: str, item: ComparableInput) -> ComparableRecord:
        """Add one typed comparable."""
        with self._store.transaction() as connection:
            target = self._owner(connection, owner, to_change=True)
            _require_room(connection, target, 1)
            at = self._store.now()
            comparable_id = self._insert(connection, target, item, origin="manual", at=at)
            _write_history(
                connection,
                target,
                at=at,
                kind="comparable_added",
                subject_id=comparable_id,
                summary=f"{comparable_id}: {_describe(item)} added",
            )
            return _find(connection, comparable_id)

    def add_imported(
        self, owner: str, rows: Sequence[ImportedComparable], *, observed_on: str | date
    ) -> list[ComparableRecord]:
        """Add the rows of an import that are not recorded yet: all of them, or none on an error.

        A sheet is pasted again once it has grown, and a sale that counted twice would make the
        estimate look better supported than it is. Only the added rows are returned, so the caller
        can say how many were skipped. The import reads US dollars only.
        """
        if not rows:
            raise InventoryValidationError("import has no rows to add")
        observed = _day(observed_on, "observed date", now=self._store.now())
        newest = max((row.event_date for row in rows if row.event_date), default=observed)
        if newest > observed:
            raise InventoryValidationError(
                f"observed date {observed} is before the newest price in the import, from {newest}"
            )
        items = [ComparableInput(**vars(row), observed_on=observed) for row in rows]
        with self._store.transaction() as connection:
            target = self._owner(connection, owner, to_change=True)
            new = _not_recorded(items, _owned(connection, target.column, target.internal_id))
            if not new:
                return []
            _require_room(connection, target, len(new))
            at = self._store.now()
            numbers = [
                self._insert(connection, target, item, origin="import", at=at) for item in new
            ]
            kinds = Counter(item.evidence_type for item in new)
            counted = " and ".join(
                _counted(kinds[kind], kind) for kind in ComparableType if kinds[kind]
            )
            span = numbers[0] if len(numbers) == 1 else f"{numbers[0]} to {numbers[-1]}"
            _write_history(
                connection,
                target,
                at=at,
                kind="comparables_imported",
                summary=f"Imported {counted}: {span}",
            )
            return [_find(connection, number) for number in numbers]

    def update(self, comparable_id: str, item: ComparableInput) -> ComparableRecord:
        """Replace what was entered. Whether the row is excluded stays as it is."""
        with self._store.transaction() as connection:
            before = _find(connection, comparable_id)
            changes = changed_fields(_columns(before), _columns(item))
            edited = ", ".join(_COLUMN_LABELS[name] for name in changes)
            return self._change(
                connection, before, changes, f"edited {edited}, now {_describe(item)}"
            )

    def set_excluded(self, comparable_id: str, excluded: bool) -> ComparableRecord:
        """Leave a comparable out of estimates without deleting it, or count it again."""
        with self._store.transaction() as connection:
            before = _find(connection, comparable_id)
            changes = changed_fields({"excluded": before.excluded}, {"excluded": excluded})
            outcome = "left out" if excluded else "counted again"
            return self._change(connection, before, changes, f"{_describe(before)} {outcome}")

    def remove(self, comparable_id: str) -> None:
        """Delete a comparable. The history of an item keeps what the row said."""
        with self._store.transaction() as connection:
            record = _find(connection, comparable_id)
            connection.execute(
                "DELETE FROM market_comparables WHERE comparable_id = ?", (record.comparable_id,)
            )
            facts = {**_columns(record), "excluded": record.excluded}
            _write_history(
                connection,
                self._owner(connection, record.owner),
                at=self._store.now(),
                kind="comparable_removed",
                subject_id=record.comparable_id,
                summary=f"{record.comparable_id}: {_describe(record)} removed",
                changes={
                    name: (value, None) for name, value in facts.items() if value not in (None, "")
                },
            )

    def get(self, comparable_id: str) -> ComparableRecord:
        with self._store.reading() as connection:
            return _find(connection, comparable_id)

    def list(self, owner: str) -> list[ComparableRecord]:
        """Return an owner's comparables in the order they were entered, excluded ones included."""
        with self._store.reading() as connection:
            target = self._owner(connection, owner)
            return _owned(connection, target.column, target.internal_id)

    def by_prospect(self) -> dict[str, list[ComparableRecord]]:
        """Return the comparables of every prospect that has any, under its P-number."""
        with self._store.reading() as connection:
            rows = connection.execute(
                f"{_COMPARABLE_SELECT} WHERE market_comparables.{_PROSPECT_COLUMN} IS NOT NULL "
                "ORDER BY market_comparables.internal_id"
            ).fetchall()
        found: dict[str, list[ComparableRecord]] = {}
        for record in map(_comparable, rows):
            found.setdefault(record.owner, []).append(record)
        return found

    def estimate(
        self,
        owner: str,
        *,
        condition: ComparableCondition | str | None,
        today: date,
        currency: str = USD,
    ) -> MarketEstimate:
        """Estimate a price from the sold prices that count in one currency.

        ``condition`` is that of the prospect or item itself. Nothing is stored; adopting the
        result as an item's value is a separate step.
        """
        return estimate_from(self.list(owner), condition=condition, today=today, currency=currency)

    def _owner(
        self, connection: sqlite3.Connection, owner: str, *, to_change: bool = False
    ) -> _Owner:
        number = owner.strip().upper()
        if number.startswith("P"):
            find = unbought_prospect_row if to_change else prospect_row
            row = find(connection, number)
            return _Owner(row["prospect_id"], _PROSPECT_COLUMN, row["internal_id"])
        row = self._store.item_row(connection, number)
        return _Owner(row["inventory_id"], _ITEM_COLUMN, row["internal_id"])

    def _insert(
        self,
        connection: sqlite3.Connection,
        owner: _Owner,
        item: ComparableInput,
        *,
        origin: str,
        at: str,
    ) -> str:
        comparable_id = self._store.next_identifier(connection, "comparable_id_sequence", "M")
        values = {
            "comparable_id": comparable_id,
            owner.column: owner.internal_id,
            **_columns(item),
            "origin": origin,
            "created_at": at,
            "updated_at": at,
        }
        connection.execute(
            f"INSERT INTO market_comparables ({', '.join(values)}) "
            f"VALUES ({', '.join('?' * len(values))})",
            tuple(values.values()),
        )
        return comparable_id

    def _change(
        self,
        connection: sqlite3.Connection,
        before: ComparableRecord,
        changes: Mapping[str, Change],
        outcome: str,
    ) -> ComparableRecord:
        """Store changed columns with one history event. Saving without a change does nothing."""
        if not changes:
            return before
        at = self._store.now()
        connection.execute(
            f"UPDATE market_comparables SET {', '.join(f'{name} = ?' for name in changes)}, "
            "updated_at = ? WHERE comparable_id = ?",
            (*(new for _, new in changes.values()), at, before.comparable_id),
        )
        _write_history(
            connection,
            self._owner(connection, before.owner),
            at=at,
            kind="comparable_edited",
            subject_id=before.comparable_id,
            summary=f"{before.comparable_id}: {outcome}",
            changes=changes,
        )
        return _find(connection, before.comparable_id)


def _not_recorded(
    items: Sequence[ComparableInput], recorded: Sequence[ComparableRecord]
) -> list[ComparableInput]:
    """Return the pasted rows that are new to the owner.

    Identical rows in one paste are separate sales, so each recorded row accounts for one pasted
    row and not for all that look like it. An excluded row is recorded too and does not come back.
    """
    unmatched = Counter(_listing(record) for record in recorded)
    new = []
    for item in items:
        if unmatched[_listing(item)]:
            unmatched[_listing(item)] -= 1
        else:
            new.append(item)
    return new


def _listing(item: ComparableInput) -> tuple[object, ...]:
    """What a pasted row must have in common with a recorded one to be the same listing.

    Everything else is left out, such as the condition and the adjustments, because the owner may
    have corrected it here since the first import.
    """
    return (
        item.evidence_type,
        item.price_cents,
        item.buyer_shipping_cents,
        item.event_date,
        item.marketplace,
        item.title,
        item.url or None,
    )


def _require_room(connection: sqlite3.Connection, owner: _Owner, extra: int) -> None:
    count = connection.execute(
        f"SELECT COUNT(*) FROM market_comparables WHERE {owner.column} = ?", (owner.internal_id,)
    ).fetchone()[0]
    if count + extra > MAX_COMPARABLES_PER_OWNER:
        raise InventoryValidationError(
            f"comparables are limited to {MAX_COMPARABLES_PER_OWNER} for each prospect or item; "
            f"{owner.label} already has {count}"
        )


def _write_history(
    connection: sqlite3.Connection,
    owner: _Owner,
    *,
    at: str,
    kind: str,
    summary: str,
    subject_id: str | None = None,
    changes: Mapping[str, Change] | None = None,
) -> None:
    """Record an item event. Prospects have no history, so theirs is skipped."""
    if owner.column == _ITEM_COLUMN:
        record_event(
            connection,
            owner.internal_id,
            at=at,
            kind=kind,
            summary=summary,
            subject_id=subject_id,
            changes=changes,
        )
