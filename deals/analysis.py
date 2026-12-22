"""One deal worked out from what the source says and what the owner assumes about it.

Assumptions arrive as text, the way a form or a stored plan holds them. A blank is unknown, and it
stays unknown in every result that needs it.
"""

from __future__ import annotations

from collections.abc import Mapping

from deals.economics import calculate_economics
from deals.evaluation import DealEvaluation
from deals.models import (
    AmountStatus,
    ConfidenceEvidence,
    CostComponent,
    DealOpportunity,
    EvidenceLevel,
    EvidenceProvenance,
    ProvenanceKind,
    RiskFactor,
    TimeToSale,
)
from deals.travel import TripEstimate, trip_from_values

TRIP_NAMES = (
    "one_way_miles",
    "vehicle_mpg",
    "gas_price",
    "additional_travel_cost",
    "round_trip_minutes",
)
_COST_NAMES = (
    "tax",
    "other_acquisition_cost",
    "expected_resale",
    "selling_fees",
    "outbound_shipping",
    "other_selling_cost",
)
ASSUMPTION_NAMES = (
    *_COST_NAMES,
    "travel_cost",
    "minimum_sale_days",
    "maximum_sale_days",
    *TRIP_NAMES,
)
MAX_VALUE_LENGTH = 64
USER_ASSUMPTION = EvidenceProvenance(ProvenanceKind.USER_ASSUMPTION, "User assumption")


def _estimated(value: str, currency: str) -> CostComponent:
    if not value:
        return CostComponent.unknown()
    return CostComponent.estimated(value, currency, provenance=USER_ASSUMPTION)


def analyze_trip(
    values: Mapping[str, str], currency: str
) -> tuple[CostComponent, TripEstimate | None]:
    """Return what fetching the item costs, and the trip it was worked out from, if any.

    The cost is either typed as one amount or worked out from distance, fuel and other expenses.
    Both together would count the trip twice, so that is refused.
    """
    has_parts = any(values.get(name) for name in TRIP_NAMES if name != "round_trip_minutes")
    if values.get("travel_cost") and has_parts:
        raise ValueError("direct travel cost cannot be combined with component trip assumptions")
    trip = None
    if has_parts or values.get("round_trip_minutes"):
        trip = trip_from_values(
            currency=currency,
            one_way_miles=values.get("one_way_miles", ""),
            vehicle_mpg=values.get("vehicle_mpg", ""),
            gas_price_per_gallon=values.get("gas_price", ""),
            additional_travel_cost=values.get("additional_travel_cost", ""),
            round_trip_minutes=values.get("round_trip_minutes", ""),
        )
    if trip is not None and has_parts:
        return trip.total_travel_cost, trip
    return _estimated(values.get("travel_cost", ""), currency), trip


def analyze_deal(
    opportunity: DealOpportunity, shipping: CostComponent, values: Mapping[str, str]
) -> tuple[DealEvaluation, TripEstimate | None]:
    """Evaluate one deal. An assumption that makes no sense raises ``ValueError``."""
    if any(len(value) > MAX_VALUE_LENGTH for value in values.values()):
        raise ValueError("assumption value is too long")
    minimum = values.get("minimum_sale_days", "")
    maximum = values.get("maximum_sale_days", "")
    time_to_sale = None
    if minimum or maximum:
        if not minimum or not maximum:
            raise ValueError("both minimum and maximum sale days are required")
        time_to_sale = TimeToSale(int(minimum), int(maximum), "user estimate", USER_ASSUMPTION)
    currency = opportunity.base_price.currency
    travel_cost, trip = analyze_trip(values, currency)
    amounts = {name: _estimated(values.get(name, ""), currency) for name in _COST_NAMES}
    economics = calculate_economics(
        base_price=opportunity.base_price,
        acquisition_tax=amounts["tax"],
        inbound_shipping=shipping,
        pickup_travel_cost=travel_cost,
        other_acquisition_cost=amounts["other_acquisition_cost"],
        expected_resale=amounts["expected_resale"],
        selling_fees=amounts["selling_fees"],
        outbound_shipping=amounts["outbound_shipping"],
        other_selling_cost=amounts["other_selling_cost"],
        time_to_sale=time_to_sale,
    )
    from_api = opportunity.base_price_provenance.kind is ProvenanceKind.SOURCE_API
    risks = [
        RiskFactor(
            "no-sold-evidence",
            "Browse supplies active listings, not sold comparables."
            if from_api
            else "Manual source facts do not establish sold comparable evidence.",
        )
    ]
    if shipping.status is AmountStatus.UNKNOWN:
        risks.append(RiskFactor("unknown-inbound-shipping", "Inbound shipping is unknown."))
    if time_to_sale is None:
        risks.append(RiskFactor("unknown-time-to-sale", "Time-to-sale is unknown."))
    evaluation = DealEvaluation(
        economics=economics,
        time_to_sale=time_to_sale,
        confidence=ConfidenceEvidence(category_match=_category_match(opportunity)),
        risks=tuple(risks),
    )
    return evaluation, trip


def _category_match(opportunity: DealOpportunity) -> EvidenceLevel | None:
    if opportunity.category_provenance.label == "eBay Taxonomy ancestry":
        return EvidenceLevel.STRONG
    if opportunity.category_provenance.kind is ProvenanceKind.SOURCE_API:
        return EvidenceLevel.WEAK
    return None


def assumption_components(
    values: Mapping[str, str], currency: str, trip: TripEstimate | None
) -> dict[str, CostComponent]:
    """Every assumed amount under its own name, to keep with a saved copy of the research."""
    components = {name: _estimated(values.get(name, ""), currency) for name in _COST_NAMES}
    components["travel_cost"] = (
        trip.total_travel_cost
        if trip is not None
        else _estimated(values.get("travel_cost", ""), currency)
    )
    return components
