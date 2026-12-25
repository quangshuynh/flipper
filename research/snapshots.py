"""Saving a dated copy of the research on one deal, for a live listing and for a prospect alike.

A copy keeps what was known, assumed, and calculated on that day. Nothing changes it later, so it
can be compared with how the purchase turned out.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from deals.analysis import analyze_deal, assumption_components, score_deal
from deals.comparables import ComparableEvidenceSet
from deals.models import CostComponent, DealOpportunity
from deals.scoring import DealScore
from deals.snapshots import build_snapshot_payload
from research.buying_plan import BuyingPlans
from research.evidence import Comparables, evidence_set
from research.prospects import Prospects

if TYPE_CHECKING:
    from inventory.store import InventoryStore, ResearchSnapshotRecord


def research_payload(
    opportunity: DealOpportunity,
    shipping: CostComponent,
    *,
    notes: str | None,
    values: Mapping[str, str],
    evidence: ComparableEvidenceSet,
    score: DealScore | None = None,
) -> dict[str, Any]:
    """Work a deal out, and return what a copy of it keeps. This saves nothing.

    Without a ``score`` the asking price is weighed against the prices of ``evidence``.
    """
    evaluation, trip = analyze_deal(opportunity, shipping, values)
    return build_snapshot_payload(
        opportunity=opportunity,
        shipping=shipping,
        notes=notes,
        assumption_components=assumption_components(values, opportunity.base_price.currency),
        evaluation=evaluation,
        trip=trip,
        evidence=evidence,
        deal_score=score or score_deal(opportunity, evaluation, evidence),
    )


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
    score: DealScore | None = None,
) -> ResearchSnapshotRecord:
    """Work the deal out once more and keep everything. The same token saves only one copy."""
    payload = research_payload(
        opportunity, shipping, notes=notes, values=values, evidence=evidence, score=score
    )
    return store.save_research_snapshot(
        opportunity_identity=key,
        source=opportunity.source.value,
        title=opportunity.title,
        category=opportunity.category.slug,
        currency=opportunity.base_price.currency,
        asking_price=opportunity.base_price.amount,
        expected_resale=_amount(payload["assumptions"]["expected_resale"]["money"]),
        expected_profit=_amount(payload["derived"]["expected_net_profit"]),
        payload=payload,
        save_token=save_token,
    )


def save_prospect_snapshot(
    store: InventoryStore, prospect_id: str, *, as_of: date, save_token: str
) -> ResearchSnapshotRecord:
    """Keep what is known and assumed about a possible purchase. Its saved plan counts."""
    prospect = Prospects(store).get(prospect_id)
    source = prospect.opportunity()
    plan = BuyingPlans(store).get(prospect.prospect_id)
    records = Comparables(store).list(prospect.prospect_id)
    return save_snapshot(
        store,
        prospect.research_key,
        source.opportunity,
        source.inbound_shipping,
        notes=source.notes,
        values=plan.deal_values,
        evidence=evidence_set(records, as_of=as_of),
        save_token=save_token,
        score=plan.deal_score(records, as_of=as_of),
    )


def _amount(money: Mapping[str, str] | None) -> Decimal | None:
    """The exact amount of one that the copy keeps, which is text there."""
    return None if money is None else Decimal(money["amount"])
