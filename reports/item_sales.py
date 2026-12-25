"""Every sale of one item, and what they earned together.

An item that came back can be sold again. Its cost then counts in the sale that stands, and what
the returned sale cost is a result of its own. Neither of the two is what the item earned.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from inventory.archive import WRITE_OFF_REASONS
from inventory.store import InventoryRecord, InventoryStore
from reports.service import SaleReportRow, load_sale_row
from sales.bounds import Bound


@dataclass(frozen=True)
class Result:
    """A profit or a loss in dollars, and what is certain about it."""

    profit: Decimal
    bound: Bound

    @classmethod
    def of(cls, row: SaleReportRow) -> Result | None:
        """What one sale earned, or nothing as long as it has no result."""
        return None if row.economics is None else cls(row.economics.recorded_profit, row.bound)

    @classmethod
    def total(cls, parts: Iterable[Result | None]) -> Result | None:
        """Add results up. A sum without one of its parts would say something else."""
        known = []
        for part in parts:
            if part is None:
                return None
            known.append(part)
        return cls(
            sum((part.profit for part in known), Decimal(0)),
            Bound.of_sum(part.bound for part in known),
        )


@dataclass(frozen=True)
class ItemSales:
    """The sales of one item, oldest first. Voided ones never happened and are left out."""

    rows: tuple[SaleReportRow, ...]

    @property
    def current(self) -> SaleReportRow | None:
        """The sale that holds the item. Versions before returns could leave two that count."""
        return next((row for row in reversed(self.rows) if row.sale.is_open), None)

    @property
    def returned(self) -> tuple[SaleReportRow, ...]:
        return tuple(row for row in self.rows if row.sale.returned)

    @property
    def result(self) -> Result | None:
        """What all of them earned together, unless one of them has no result yet.

        Two sales that both count would take the cost of the item twice.
        """
        if not self.rows or len(self.rows) - len(self.returned) > 1:
            return None
        return Result.total(Result.of(row) for row in self.rows)


def load_item_sales(store: InventoryStore, record: InventoryRecord) -> ItemSales:
    return ItemSales(
        tuple(
            load_sale_row(store, sale)
            for sale in store.list_sales()
            if sale.inventory_internal_id == record.internal_id
        )
    )


def is_written_off(record: InventoryRecord) -> bool:
    """Whether the item left for good without a sale, so that its cost is lost."""
    return record.status == "archived" and record.archive_reason in WRITE_OFF_REASONS


def write_off(record: InventoryRecord) -> Result | None:
    """What was lost with such an item, or nothing without a purchase price."""
    basis = record.cost_basis
    if not is_written_off(record) or basis.recorded is None:
        return None
    return Result(-basis.recorded, Bound.EXACT if basis.complete else Bound.HIGHEST)


def over_all(count: int) -> str:
    """How a sum over all sales of an item is called."""
    return "Over both sales" if count == 2 else f"Over all {count} sales"
