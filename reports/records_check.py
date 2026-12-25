"""An independent check of the books.

Every profit in Flipper comes from one shared calculation. That keeps all pages in agreement, and
it also means that one mistake there would be repeated everywhere. This check therefore works out
each sale and each write-off again from the raw stored rows, with whole-number arithmetic and
without using any report code, and compares the two answers. It also looks for records that
contradict each other.

It only reads. Nothing is ever corrected automatically, because only the owner knows which of two
contradicting records is the right one.
"""

from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from math import floor

from inventory.store import InventoryStore
from marketplace.channels import channel_label
from reports.portfolio import month_results, stock_value
from reports.service import (
    ProfitState,
    SalesReport,
    load_sales_report,
    sales_totals,
    utc_date,
)
from research.values import ItemValues

_ATTEMPTS = 3
_RECONCILED = {"fees", "shipping", "refunds", "adjustments"}


class RecordsBusyError(RuntimeError):
    """The records kept changing while they were being checked."""


class Severity(StrEnum):
    PROBLEM = "problem"  # two records contradict each other, or a figure is wrong
    NOTICE = "notice"  # possible, but worth a look


@dataclass(frozen=True)
class Finding:
    severity: Severity
    subject: str
    text: str


@dataclass(frozen=True)
class RecordsCheck:
    findings: tuple[Finding, ...]
    items: int
    sales: int
    costs: int

    @property
    def problems(self) -> tuple[Finding, ...]:
        return tuple(found for found in self.findings if found.severity is Severity.PROBLEM)

    @property
    def notices(self) -> tuple[Finding, ...]:
        return tuple(found for found in self.findings if found.severity is Severity.NOTICE)

    @property
    def ok(self) -> bool:
        return not self.problems


@dataclass(frozen=True)
class _Expected:
    """One sale worked out from raw rows. ``None`` stands for what cannot be known."""

    sale_id: str
    month: str
    currency: str
    state: ProfitState
    paid: Fraction
    item_cost: Fraction | None
    selling_cost: Fraction
    profit: Fraction | None


# Each query returns one row per contradiction. ``subject`` names the record to look at, and the
# other columns fill the sentence.
_CONTRADICTIONS: tuple[tuple[Severity, str, str], ...] = (
    (
        Severity.PROBLEM,
        """SELECT item.inventory_id AS subject, item.status, sales.sale_id
        FROM sales JOIN inventory_items AS item ON item.internal_id = sales.inventory_internal_id
        WHERE item.status <> 'sold' AND {open_sale}""",
        "is {status}, but sale {sale_id} still counts. Record a return if the item came back, or "
        "void the sale if it never happened.",
    ),
    (
        Severity.PROBLEM,
        """SELECT item.inventory_id AS subject, count(*) AS total
        FROM sales JOIN inventory_items AS item ON item.internal_id = sales.inventory_internal_id
        WHERE {open_sale} GROUP BY item.internal_id HAVING count(*) > 1""",
        "has {total} sales that count, but it can only be sold once at a time. Record a return "
        "for the earlier one if the item came back, or void the one that never happened.",
    ),
    (
        Severity.PROBLEM,
        """SELECT sales.sale_id AS subject, item.acquired_at, substr(sales.sold_at, 1, 10) AS sold
        FROM sales JOIN inventory_items AS item ON item.internal_id = sales.inventory_internal_id
        WHERE item.acquired_at > substr(sales.sold_at, 1, 10) AND {not_voided}""",
        "was sold on {sold}, before the item was bought on {acquired_at}.",
    ),
    (
        Severity.PROBLEM,
        """SELECT returned.return_id AS subject, returned.returned_on, sales.sale_id,
            substr(sales.sold_at, 1, 10) AS sold
        FROM sale_returns AS returned
        JOIN sales ON sales.internal_id = returned.sale_internal_id
        WHERE returned.cancelled_at IS NULL
          AND returned.returned_on < substr(sales.sold_at, 1, 10)""",
        "is dated {returned_on}, before sale {sale_id} on {sold}.",
    ),
    (  # Two sales of one item overlap. Two that both still count are named above.
        Severity.PROBLEM,
        """SELECT later.sale_id AS subject, substr(later.sold_at, 1, 10) AS sold,
            earlier.sale_id AS other, substr(earlier.sold_at, 1, 10) AS before
        FROM sales AS earlier
        JOIN sales AS later ON later.inventory_internal_id = earlier.inventory_internal_id
          AND (substr(later.sold_at, 1, 10), later.internal_id)
            > (substr(earlier.sold_at, 1, 10), earlier.internal_id)
        LEFT JOIN sale_returns AS back
          ON back.sale_internal_id = earlier.internal_id AND back.cancelled_at IS NULL
        LEFT JOIN sale_returns AS again
          ON again.sale_internal_id = later.internal_id AND again.cancelled_at IS NULL
        WHERE earlier.internal_id NOT IN (SELECT sale_internal_id FROM sale_voids)
          AND later.internal_id NOT IN (SELECT sale_internal_id FROM sale_voids)
          AND (back.returned_on > substr(later.sold_at, 1, 10)
            OR (back.return_id IS NULL AND again.return_id IS NOT NULL))""",
        "is dated {sold}, but the item was sold as {other} on {before} and had not come back by "
        "then.",
    ),
    (
        Severity.PROBLEM,
        """SELECT item.inventory_id AS subject, item.acquired_at,
            substr(item_archives.archived_at, 1, 10) AS left_on
        FROM item_archives JOIN inventory_items AS item
          ON item.internal_id = item_archives.inventory_internal_id
        WHERE item.acquired_at > substr(item_archives.archived_at, 1, 10)""",
        "left your stock on {left_on}, before you bought it on {acquired_at}.",
    ),
    (
        Severity.PROBLEM,
        """SELECT item.inventory_id AS subject, returned.returned_on, sales.sale_id,
            substr(item_archives.archived_at, 1, 10) AS left_on
        FROM item_archives
        JOIN inventory_items AS item ON item.internal_id = item_archives.inventory_internal_id
        JOIN sales ON sales.inventory_internal_id = item.internal_id
        JOIN sale_returns AS returned ON returned.sale_internal_id = sales.internal_id
        WHERE returned.cancelled_at IS NULL AND {not_voided}
          AND returned.returned_on > substr(item_archives.archived_at, 1, 10)""",
        "left your stock on {left_on}, before it came back from {sale_id} on {returned_on}.",
    ),
    (
        Severity.PROBLEM,
        """SELECT cost.cost_id AS subject, cost.currency, sales.sale_id,
            sales.currency AS sale_currency
        FROM sale_costs AS cost JOIN sales ON sales.internal_id = cost.sale_internal_id
        WHERE cost.currency <> sales.currency""",
        "is in {currency}, but sale {sale_id} is in {sale_currency}.",
    ),
    (
        Severity.PROBLEM,
        """SELECT item.inventory_id AS subject, item.status
        FROM item_archives JOIN inventory_items AS item
          ON item.internal_id = item_archives.inventory_internal_id
        WHERE item.status <> 'archived'""",
        "is {status}, but still has a reason for being archived.",
    ),
    (
        Severity.PROBLEM,
        """SELECT item.inventory_id AS subject, listing.listing_id, listing.platform
        FROM marketplace_listings AS listing JOIN inventory_items AS item
          ON item.internal_id = listing.inventory_internal_id
        WHERE listing.ended_on IS NULL AND item.status = 'acquired'""",
        "is not marked as listed, although listing {listing_id} on {platform} is still active.",
    ),
    (
        Severity.PROBLEM,
        """SELECT listing.listing_id AS subject FROM marketplace_listings AS listing
        WHERE listing.asking_price_cents IS NOT (
            SELECT price_cents FROM listing_prices
            WHERE listing_internal_id = listing.internal_id ORDER BY internal_id DESC LIMIT 1)""",
        "has another asking price than its last recorded price change.",
    ),
    (
        Severity.NOTICE,
        """SELECT item.inventory_id AS subject, item.status, listing.listing_id, listing.platform
        FROM marketplace_listings AS listing JOIN inventory_items AS item
          ON item.internal_id = listing.inventory_internal_id
        WHERE listing.ended_on IS NULL AND item.status IN ('sold', 'archived')""",
        "is {status}, but listing {listing_id} on {platform} is still active. Take it down there, "
        "then end it here.",
    ),
    (
        Severity.NOTICE,
        """SELECT entry.subject, entry.day, item.inventory_id, item.acquired_at
        FROM (SELECT listing_id AS subject, listed_on AS day, inventory_internal_id
              FROM marketplace_listings
              UNION ALL
              SELECT offer_id, received_on, inventory_internal_id FROM listing_offers) AS entry
        JOIN inventory_items AS item ON item.internal_id = entry.inventory_internal_id
        WHERE entry.day < item.acquired_at""",
        "is dated {day}, before {inventory_id} was bought on {acquired_at}.",
    ),
    (
        Severity.NOTICE,
        """SELECT item.inventory_id AS subject FROM inventory_items AS item
        WHERE item.status = 'sold' AND NOT EXISTS (
            SELECT 1 FROM sales WHERE sales.inventory_internal_id = item.internal_id
              AND {open_sale})""",
        "is marked as sold, but no sale is recorded, so its profit is missing from every total.",
    ),
    (
        Severity.NOTICE,
        """SELECT item.inventory_id AS subject, item.quantity FROM inventory_items AS item
        WHERE item.quantity > 1 AND item.status IN ('acquired', 'listed')""",
        "stands for {quantity} units. A sale can only be recorded for a single item.",
    ),
    (
        Severity.NOTICE,
        """SELECT item.inventory_id AS subject, item.quantity, sales.sale_id
        FROM inventory_items AS item JOIN sales ON sales.inventory_internal_id = item.internal_id
        WHERE item.quantity > 1 AND item.status = 'sold' AND {open_sale}""",
        "stands for {quantity} units, but {sale_id} is the sale of a single item.",
    ),
)
_NOT_VOIDED = "sales.internal_id NOT IN (SELECT sale_internal_id FROM sale_voids)"
_OPEN_SALE = (
    f"{_NOT_VOIDED} AND sales.internal_id NOT IN "
    "(SELECT sale_internal_id FROM sale_returns WHERE cancelled_at IS NULL)"
)

# Items that were thrown away, lost, or sent back. What they cost in the end, after any refund, is a
# loss of the month they left in.
_WRITTEN_OFF = """SELECT item_archives.* FROM item_archives JOIN inventory_items AS item
    ON item.internal_id = item_archives.inventory_internal_id
    WHERE item.status = 'archived' AND item_archives.reason IN ('disposed', 'lost', 'sent_back')"""

# Table and column of every human-facing number, with the counter that hands it out.
_NUMBERED = (
    ("inventory_items", "inventory_id", "inventory_id_sequence"),
    ("sales", "sale_id", "sale_id_sequence"),
    ("sale_costs", "cost_id", "sale_cost_id_sequence"),
    ("item_expenses", "expense_id", "expense_id_sequence"),
    ("sale_returns", "return_id", "return_id_sequence"),
    ("marketplace_listings", "listing_id", "listing_id_sequence"),
    ("listing_offers", "offer_id", "offer_id_sequence"),
    ("prospects", "prospect_id", "prospect_id_sequence"),
    ("market_comparables", "comparable_id", "comparable_id_sequence"),
)


def check_records(store: InventoryStore) -> RecordsCheck:
    """Check everything, on one unchanging state of the records."""
    with store.reading() as connection:
        for _attempt in range(_ATTEMPTS):
            before = connection.execute("PRAGMA data_version").fetchone()[0]
            result = _check(connection, store)
            if connection.execute("PRAGMA data_version").fetchone()[0] == before:
                return result
    raise RecordsBusyError("your records kept changing during the check; try again in a moment")


def _check(connection: sqlite3.Connection, store: InventoryStore) -> RecordsCheck:
    unreadable = [*_broken_links(connection), *_impossible_dates(connection)]
    findings = [
        *_damage(connection),
        *unreadable,
        *_contradictions(connection),
        *_amounts(connection),
        *_counters(connection),
    ]
    if unreadable:
        # The reports would stop at such a record too, so there is nothing to compare with.
        findings.append(
            Finding(
                Severity.PROBLEM,
                "Reports",
                "No profit can be calculated while a record cannot be read. Your newest backup "
                "may still have it.",
            )
        )
    else:
        findings += _recalculate(connection, store)
    items, sales, costs = (
        connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        for table in ("inventory_items", "sales", "sale_costs")
    )
    return RecordsCheck(
        tuple(sorted(findings, key=lambda found: found.severity is Severity.NOTICE)),
        items,
        sales,
        costs,
    )


def _damage(connection: sqlite3.Connection) -> list[Finding]:
    """Let SQLite check the file itself."""
    report = [row[0] for row in connection.execute("PRAGMA integrity_check(5)")]
    return [
        Finding(Severity.PROBLEM, "Database", f"SQLite reports damage: {line}")
        for line in report
        if line != "ok"
    ]


def _broken_links(connection: sqlite3.Connection) -> list[Finding]:
    broken = Counter(row[0] for row in connection.execute("PRAGMA foreign_key_check"))
    return [
        Finding(
            Severity.PROBLEM,
            "Database",
            f"In {table}, {count} {'entry refers' if count == 1 else 'entries refer'} to a record "
            "that does not exist.",
        )
        for table, count in sorted(broken.items())
    ]


def _impossible_dates(connection: sqlite3.Connection) -> list[Finding]:
    """Find sale dates like 2026-11-31, which have the right form but are no day at all."""
    found = []
    for row in connection.execute("SELECT sale_id, sold_at FROM sales"):
        try:
            utc_date(row["sold_at"])
        except (AttributeError, TypeError, ValueError):
            found.append(
                Finding(
                    Severity.PROBLEM,
                    row["sale_id"],
                    f"has a sale date that does not exist: {row['sold_at']}.",
                )
            )
    return found


def _contradictions(connection: sqlite3.Connection) -> list[Finding]:
    found = []
    for severity, query, sentence in _CONTRADICTIONS:
        sql = query.format(open_sale=_OPEN_SALE, not_voided=_NOT_VOIDED)
        for row in connection.execute(sql):
            facts = dict(row)
            if "platform" in facts:
                facts["platform"] = channel_label(facts["platform"])
            found.append(Finding(severity, facts["subject"], sentence.format(**facts)))
    return found


def _exact(minor: int, scale: int) -> Fraction:
    return Fraction(minor, 10**scale)


def _amounts(connection: sqlite3.Connection) -> list[Finding]:
    """Compare amounts that must agree, whatever precision each one is stored in."""
    found = []
    for row in connection.execute(
        """SELECT * FROM sales
        WHERE item_revenue_minor IS NOT NULL AND buyer_shipping_minor IS NOT NULL"""
    ):
        parts = _exact(row["item_revenue_minor"], row["item_revenue_scale"]) + _exact(
            row["buyer_shipping_minor"], row["buyer_shipping_scale"]
        )
        if parts != _exact(row["gross_amount_minor"], row["gross_amount_scale"]):
            found.append(
                Finding(
                    Severity.PROBLEM,
                    row["sale_id"],
                    "does not add up: price and shipping differ from what the buyer paid in total.",
                )
            )
    refunds: dict[int, Fraction] = defaultdict(Fraction)
    for row in connection.execute("SELECT * FROM sale_costs WHERE category = 'refund'"):
        sign = 1 if row["effect"] == "reduce" else -1
        refunds[row["sale_internal_id"]] += sign * _exact(row["amount_minor"], row["amount_scale"])
    for row in connection.execute(f"SELECT * FROM sales WHERE {_NOT_VOIDED}"):
        if refunds[row["internal_id"]] > _exact(
            row["gross_amount_minor"], row["gross_amount_scale"]
        ):
            found.append(
                Finding(
                    Severity.NOTICE,
                    row["sale_id"],
                    "has more refunded than the buyer paid. Check the refund entries.",
                )
            )
    return found


def _counters(connection: sqlite3.Connection) -> list[Finding]:
    """A counter behind its own numbers would hand out a number that was already used."""
    found = []
    for table, column, sequence in _NUMBERED:
        highest = connection.execute(
            f"SELECT max(CAST(substr({column}, 2) AS INTEGER)) FROM {table}"
        ).fetchone()[0]
        row = connection.execute(f"SELECT last_value FROM {sequence}").fetchone()
        name = f"The counter for {column.replace('_', ' ')}s"
        if row is None:
            text = f"{name} is missing, so no new number can be given out."
        elif highest is not None and highest > row[0]:
            text = f"{name} is at {row[0]}, below the highest number in use, {highest}."
        else:
            continue
        found.append(Finding(Severity.PROBLEM, "Database", text))
    return found


def _expected_sales(connection: sqlite3.Connection) -> dict[str, _Expected]:
    """Work out every sale from raw rows. Shares no code with the reports on purpose."""
    selling: dict[int, Fraction] = defaultdict(Fraction)
    refunded: dict[int, Fraction] = defaultdict(Fraction)
    for row in connection.execute("SELECT * FROM sale_costs"):
        sign = 1 if row["effect"] == "reduce" else -1
        amount = sign * _exact(row["amount_minor"], row["amount_scale"])
        selling[row["sale_internal_id"]] += amount
        if row["category"] == "refund":
            refunded[row["sale_internal_id"]] += amount
    reviewed: dict[int, set[str]] = defaultdict(set)
    for row in connection.execute("SELECT * FROM sale_reconciliation_confirmations"):
        reviewed[row["sale_internal_id"]].add(row["category"])
    owned = _item_costs(connection)
    returned = {
        row[0]
        for row in connection.execute(
            "SELECT sale_internal_id FROM sale_returns WHERE cancelled_at IS NULL"
        )
    }
    expected = {}
    for row in connection.execute(f"SELECT * FROM sales WHERE {_NOT_VOIDED}"):
        key = row["internal_id"]
        cost, known = (
            (Fraction(0), True) if key in returned else owned[row["inventory_internal_id"]]
        )
        revenue = _exact(row["gross_amount_minor"], row["gross_amount_scale"])
        settled = key not in returned or "refunds" in reviewed[key] or refunded[key] >= revenue
        if cost is None or row["currency"] != "USD" or not settled:
            state, profit = ProfitState.UNAVAILABLE, None
        else:
            final = known and reviewed[key] == _RECONCILED
            state = ProfitState.REALIZED if final else ProfitState.PROVISIONAL
            profit = revenue - selling[key] - cost
        expected[row["sale_id"]] = _Expected(
            sale_id=row["sale_id"],
            month=f"{utc_date(row['sold_at']):%Y-%m}",
            currency=row["currency"],
            state=state,
            paid=revenue,
            item_cost=cost,
            selling_cost=selling[key],
            profit=profit,
        )
    return expected


def _item_costs(connection: sqlite3.Connection) -> dict[int, tuple[Fraction | None, bool]]:
    """Cost of every item, and whether every part of it is known."""
    extra: dict[int, Fraction] = defaultdict(Fraction)
    for row in connection.execute("SELECT * FROM item_expenses WHERE voided_at IS NULL"):
        sign = 1 if row["effect"] == "cost" else -1
        extra[row["inventory_internal_id"]] += sign * Fraction(row["amount_cents"], 100)
    open_trips = set()
    for row in connection.execute("SELECT * FROM sourcing_travel"):
        for name in ("fuel_cost", "additional_expense"):
            if row[f"{name}_minor"] is None:
                open_trips.add(row["inventory_internal_id"])
            else:
                # Earlier versions took fractions of a cent, and every sum counts whole cents.
                exact = _exact(row[f"{name}_minor"], row[f"{name}_scale"])
                extra[row["inventory_internal_id"]] += Fraction(
                    floor(exact * 100 + Fraction(1, 2)), 100
                )
    itemized = {
        row["inventory_internal_id"]: row
        for row in connection.execute("SELECT * FROM purchase_costs WHERE cost_scope = 'itemized'")
    }
    costs: dict[int, tuple[Fraction | None, bool]] = {}
    for row in connection.execute("SELECT * FROM inventory_items"):
        key = row["internal_id"]
        if row["acquisition_cost_cents"] is None:
            costs[key] = (None, False)
            continue
        cost = Fraction(row["acquisition_cost_cents"], 100) + extra[key]
        known = key not in open_trips
        if key in itemized:
            for name in ("purchase_tax_cents", "inbound_shipping_cents"):
                part = itemized[key][name]
                known = known and part is not None
                cost += Fraction(part or 0, 100)
        costs[key] = (cost, known)
    return costs


def _recalculate(connection: sqlite3.Connection, store: InventoryStore) -> list[Finding]:
    expected = _expected_sales(connection)
    remaining = dict(expected)
    try:
        report = load_sales_report(store)
    except ValueError as exc:
        return [Finding(Severity.PROBLEM, "Reports", f"No profit can be calculated: {exc}.")]
    found = []
    for row in report.rows:
        ours = remaining.pop(row.sale.sale_id, None)
        profit = row.economics.recorded_profit if row.economics is not None else None
        if ours is None or ours.state is not row.profit_state or not _equal(ours.profit, profit):
            found.append(
                Finding(
                    Severity.PROBLEM,
                    row.sale.sale_id,
                    f"is reported with {_result(row.profit_state, profit)}, but its records add "
                    f"up to {_result(ours.state, ours.profit) if ours else 'a different sale'}.",
                )
            )
    found += [
        Finding(Severity.PROBLEM, sale_id, "is missing from the sales report.")
        for sale_id in remaining
    ]
    return found + _check_totals(connection, store, expected, report)


def _check_totals(
    connection: sqlite3.Connection,
    store: InventoryStore,
    expected: dict[str, _Expected],
    report: SalesReport,
) -> list[Finding]:
    """Every total must equal the sum of the records behind it, however it is grouped."""
    costs = _item_costs(connection)
    by_month: dict[tuple[str, ProfitState], Fraction] = defaultdict(Fraction)
    written_off: dict[str, Fraction] = defaultdict(Fraction)
    for sale in expected.values():
        by_month[sale.month, sale.state] += sale.profit or 0
    for row in connection.execute(_WRITTEN_OFF):
        month, (cost, known) = row["archived_at"][:7], costs[row["inventory_internal_id"]]
        if known:
            written_off[month] += cost or 0
        else:
            by_month[month, ProfitState.PROVISIONAL] -= cost or 0
    inventory = store.list()
    months = month_results(report.rows, inventory)
    in_stock = [item.internal_id for item in inventory if item.status in {"acquired", "listed"}]
    # A value counts for the condition it was made for. The latest day comes last, so its value is
    # the one that stays for each item.
    values = {
        row["inventory_internal_id"]: Fraction(row["value_cents"], 100)
        for row in connection.execute(
            """SELECT value.* FROM market_values AS value
            LEFT JOIN item_details AS details
              ON details.inventory_internal_id = value.inventory_internal_id
            WHERE details.condition IS NULL
               OR details.condition = value.condition
               OR (value.condition IS NULL AND details.condition != 'for_parts')
            ORDER BY value.valued_on, value.internal_id"""
        )
    }
    zero = Decimal(0)
    stock = stock_value(inventory, ItemValues(store).current_by_item(), today=utc_date(store.now()))
    pairs = [
        (
            "Money in current stock",
            sum((costs[key][0] or Fraction(0) for key in in_stock), Fraction(0)),
            stock.cost_usd,
        ),
        (
            "The estimated value of current stock",
            sum((values.get(key, Fraction(0)) for key in in_stock), Fraction(0)),
            stock.value_usd or zero,
        ),
    ]
    for month in sorted({month for month, _state in by_month} | set(written_off) | set(months)):
        result = months.get(month)
        for state, name in (
            (ProfitState.REALIZED, "realized"),
            (ProfitState.PROVISIONAL, "provisional"),
        ):
            shown = getattr(result, f"{name}_usd") if result is not None else zero
            pairs.append((f"The {name} profit of {month}", by_month[month, state], shown))
        lost = result.written_off_usd if result is not None else zero
        pairs.append((f"What was written off in {month}", written_off[month], lost))
    return _sale_totals(expected, report) + [
        _wrong_total(name, Fraction(ours), shown)
        for name, ours, shown in pairs
        if not _equal(Fraction(ours), shown)
    ]


def _sale_totals(expected: dict[str, _Expected], report: SalesReport) -> list[Finding]:
    """The table of all sales, with a line for every currency and kind of result."""
    kinds = {
        ProfitState.REALIZED: "realized sales",
        ProfitState.PROVISIONAL: "provisional sales",
        ProfitState.UNAVAILABLE: "sales without a result",
    }
    groups: dict[tuple[str, ProfitState], list[_Expected]] = defaultdict(list)
    for sale in expected.values():
        groups[sale.currency, sale.state].append(sale)
    table = {(line.currency, line.state): line for line in sales_totals(report.rows)}
    found = []
    for (currency, state), sales in groups.items():
        line = table.get((currency, state))
        if line is None:
            continue  # every sale behind it was already reported as missing or different
        for name, ours, shown, unit in (
            ("The amount that buyers paid", _sum(s.paid for s in sales), line.gross, currency),
            ("The cost of the items", _sum(s.item_cost for s in sales), line.item_costs_usd, "USD"),
            (
                "The cost of selling",
                _sum(s.selling_cost for s in sales),
                line.selling_costs - line.credits,
                currency,
            ),
            ("The profit", _sum(s.profit for s in sales), line.profit, currency),
        ):
            if not _equal(ours, shown):
                found.append(_wrong_total(f"{name} in all {kinds[state]}", ours, shown, unit))
    return found


def _sum(amounts: Iterable[Fraction | None]) -> Fraction | None:
    """An amount that nobody knows makes the total unknown."""
    known = list(amounts)
    return None if None in known else sum(known, Fraction(0))


def _wrong_total(
    name: str, ours: Fraction | None, shown: Decimal | None, currency: str = "USD"
) -> Finding:
    return Finding(
        Severity.PROBLEM,
        "Totals",
        f"{name} is reported as {_money(shown, currency)}, but the records add up to "
        f"{_money(ours, currency)}.",
    )


def _equal(ours: Fraction | None, shown: Decimal | None) -> bool:
    if ours is None or shown is None:
        return ours is None and shown is None
    return ours == Fraction(shown)


def _money(amount: Fraction | Decimal | None, currency: str = "USD") -> str:
    """Two decimals, or every stored one when the difference is smaller than a cent."""
    if amount is None:
        return "unknown"
    exact = Fraction(amount)
    value = Decimal(exact.numerator) / exact.denominator
    return f"{currency} {value:,.2f}" if value == round(value, 2) else f"{currency} {value:,f}"


def _result(state: ProfitState, profit: Fraction | Decimal | None) -> str:
    return "no result" if profit is None else f"a {state} profit of {_money(profit)}"
