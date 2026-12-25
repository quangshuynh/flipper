"""Deterministic sale economics, independent of persistence and presentation."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class EconomicComponent:
    """A nonnegative amount with an explicit effect on sale proceeds."""

    category: str
    amount: Decimal
    currency: str
    effect: str = "reduce"


@dataclass(frozen=True)
class SaleEconomics:
    """A calculation based on the economic components recorded locally."""

    gross: Decimal
    acquisition_cost: Decimal
    sourcing_travel_cost: Decimal
    recorded_profit: Decimal
    currency: str
    additional_cost: Decimal = Decimal(0)


def calculate_sale_economics(
    *,
    gross: Decimal,
    acquisition_cost: Decimal,
    currency: str,
    acquisition_currency: str,
    components: list[EconomicComponent],
    sourcing_travel_cost: Decimal = Decimal(0),
    additional_cost: Decimal = Decimal(0),
) -> SaleEconomics:
    """Calculate recorded profit without conversion or completeness claims.

    Amounts are nonnegative; effect carries the sign to avoid double negatives.
    ``additional_cost`` is what the item cost beyond its purchase price and sourcing travel: tax,
    inbound shipping, and repairs, less any money received back. Only that net figure may be
    negative.
    """
    if currency != acquisition_currency:
        raise ValueError(
            f"sale currency {currency} does not match acquisition currency "
            f"{acquisition_currency}; currency conversion is not supported"
        )
    paid = received = Decimal(0)
    for component in components:
        if component.currency != currency:
            raise ValueError(
                f"component currency {component.currency} does not match sale currency {currency}"
            )
        if not component.amount.is_finite() or component.amount < 0:
            raise ValueError("component amounts must be finite and nonnegative")
        if component.effect not in {"reduce", "increase"}:
            raise ValueError("component effect must be reduce or increase")
        if component.effect == "reduce":
            paid += component.amount
        else:
            received += component.amount
    if not sourcing_travel_cost.is_finite() or sourcing_travel_cost < 0:
        raise ValueError("sourcing travel cost must be finite and nonnegative")
    if not additional_cost.is_finite():
        raise ValueError("additional item cost must be finite")
    recorded_profit = (
        gross - acquisition_cost - sourcing_travel_cost - additional_cost - paid + received
    )
    return SaleEconomics(
        gross,
        acquisition_cost,
        sourcing_travel_cost,
        recorded_profit,
        currency,
        additional_cost,
    )
