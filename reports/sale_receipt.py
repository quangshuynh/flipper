"""How the result of one sale adds up, line by line.

The amounts are the ones every report counts. This only puts them in the order in which the money
moved: what the buyer paid, what selling took, and what the item had cost. A line that nobody has
filled in yet is unknown, which is something else than a line that is known to be zero.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from inventory.costs import CostBasis
from inventory.store import CATEGORY_OF_COST, SaleCostRecord, SaleRecord
from reports.service import SELLING_COST_NAMES, SaleReportRow
from utils.wording import capital


@dataclass(frozen=True)
class Line:
    """One amount as it changes the result: costs are negative. ``None`` is unknown."""

    label: str
    amount: Decimal | None


@dataclass(frozen=True)
class CostLine(Line):
    """A kind of selling cost with its entries. ``confirmed`` says that there are no more."""

    category: str
    confirmed: bool
    entries: tuple[SaleCostRecord, ...]


@dataclass(frozen=True)
class SaleReceipt:
    paid: tuple[Line, ...]
    selling: tuple[CostLine, ...]
    received: Decimal  # what was left of the payment after every known selling cost
    item: tuple[Line, ...]

    @property
    def is_open(self) -> bool:
        """Whether some selling cost may still be missing."""
        return any(not line.confirmed for line in self.selling)


def sale_receipt(row: SaleReportRow, costs: Sequence[SaleCostRecord]) -> SaleReceipt:
    """Lay out one sale. ``received`` and the lines of the item always add up to its profit."""
    selling = tuple(
        _cost_line(
            category,
            [cost for cost in costs if cost.category == kind],
            confirmed=category not in row.missing_categories,
        )
        for kind, category in CATEGORY_OF_COST.items()
    )
    known = sum((line.amount for line in selling if line.amount is not None), Decimal(0))
    return SaleReceipt(
        paid=_paid(row.sale),
        selling=selling,
        received=row.sale.gross_amount + known,
        # The item of a returned sale is in stock again, and its cost counts when it is sold.
        item=() if row.sale.returned else _item(row.cost_basis),
    )


def _paid(sale: SaleRecord) -> tuple[Line, ...]:
    if sale.item_revenue is None:
        # Sales from early versions kept only the total.
        return (Line("Paid by the buyer", sale.gross_amount),)
    lines = [Line("Price", sale.item_revenue)]
    if sale.buyer_shipping != 0:
        lines.append(Line("Shipping the buyer paid", sale.buyer_shipping))
    rest = sale.gross_amount - sale.item_revenue - (sale.buyer_shipping or Decimal(0))
    if rest:
        lines.append(Line("Rest of the payment", rest))
    return tuple(lines)


def _cost_line(category: str, entries: list[SaleCostRecord], *, confirmed: bool) -> CostLine:
    amount = sum(
        (cost.amount if cost.effect == "increase" else -cost.amount for cost in entries),
        Decimal(0),
    )
    return CostLine(
        capital(SELLING_COST_NAMES[category]),
        amount if entries or confirmed else None,
        category,
        confirmed,
        tuple(entries),
    )


def _item(basis: CostBasis) -> tuple[Line, ...]:
    def less(amount: Decimal | None) -> Decimal | None:
        return None if amount is None else Decimal(0) - amount

    lines = [Line("Purchase price", less(basis.purchase_price))]
    if basis.itemized:
        lines += [
            Line("Purchase tax", less(basis.purchase_tax)),
            Line("Shipping to you", less(basis.inbound_shipping)),
        ]
    added = basis.expenses + basis.refunds
    if added:
        lines.append(Line("Repairs and other costs", less(added)))
    if basis.refunds:
        lines.append(Line("Money you got back", basis.refunds))
    if basis.travel:
        lines.append(Line("Trip to fetch it", less(basis.travel)))
    lines += [Line(capital(name), None) for name in basis.unknown_travel]
    return tuple(lines)
