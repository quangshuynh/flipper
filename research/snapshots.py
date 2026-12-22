"""Saving a dated copy of the research on one deal, for a live listing and for a prospect alike.

A copy keeps what was known, assumed, and calculated on that day. Nothing changes it later, so it
can be compared with how the purchase turned out.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

from deals.analysis import analyze_deal, assumption_components, score_deal
from deals.comparables import ComparableEvidenceSet
from deals.models import CostComponent, DealOpportunity, Money
from deals.snapshots import build_snapshot_payload
from research.buying_plan import BuyingPlans
from research.evidence import Comparables, evidence_set
from research.prospects import Prospects

if TYPE_CHECKING:
    from inventory.store import InventoryStore, ResearchSnapshotRecord


def save_snapshot(
    store: InventoryStore,
    key: str,
    opportunity: DealOpportunity,
    shipping: CostComponent,
    *,
    notes: str | None,
    values: Mapping[str, str],
    evidence: ComparableEvidenceSet,
    save_token: str,
) -> ResearchSnapshotRecord:
    """Work the deal out once more and keep everything. The same token saves only one copy."""
    evaluation, trip = analyze_deal(opportunity, shipping, values)
    currency = opportunity.base_price.currency
    assumptions = assumption_components(values, currency)
    payload = build_snapshot_payload(
        opportunity=opportunity,
        shipping=shipping,
        notes=notes,
        assumption_components=assumptions,
        evaluation=evaluation,
        trip=trip,
        evidence=evidence,
        deal_score=score_deal(opportunity, evaluation, evidence),
    )
    return store.save_research_snapshot(
        opportunity_identity=key,
        source=opportunity.source.value,
        title=opportunity.title,
        category=opportunity.category.slug,
        currency=currency,
        asking_price=opportunity.base_price.amount,
        expected_resale=_amount(assumptions["expected_resale"].money),
        expected_profit=_amount(evaluation.economics.expected_net_profit),
        payload=payload,
        save_token=save_token,
    )


def save_prospect_snapshot(
    store: InventoryStore, prospect_id: str, *, as_of: date, save_token: str
) -> ResearchSnapshotRecord:
    """Keep what is known and assumed about a possible purchase. Its saved plan counts."""
    prospect = Prospects(store).get(prospect_id)
    source = prospect.opportunity()
    return save_snapshot(
        store,
        prospect.research_key,
        source.opportunity,
        source.inbound_shipping,
        notes=source.notes,
        values=BuyingPlans(store).get(prospect.prospect_id).deal_values,
        evidence=evidence_set(Comparables(store).list(prospect.prospect_id), as_of=as_of),
        save_token=save_token,
    )


def _amount(money: Money | None) -> Decimal | None:
    return None if money is None else money.amount
