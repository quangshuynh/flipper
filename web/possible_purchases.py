"""The list of possible purchases, with what the research on each of them comes down to."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from deals.comparables import ComparableType
from deals.scoring import DealScorePresentation, present_deal_score
from inventory.store import InventoryStore
from research.buying_plan import BuyingPlan, BuyingPlans
from research.evidence import Comparables
from research.prospects import PROSPECT_SOURCES, WATCHING, ProspectRecord
from web.buying_advice import BuyingAdvice, buying_advice
from web.evidence import CONDITION_CHOICES

_CONDITIONS = dict(CONDITION_CHOICES)


@dataclass(frozen=True)
class PossiblePurchase:
    """One row of the list. Left out prices do not count, so they are not in the numbers."""

    plan: BuyingPlan
    advice: BuyingAdvice
    score: DealScorePresentation
    sold: int
    asking: int

    @property
    def prospect(self) -> ProspectRecord:
        return self.plan.prospect

    @property
    def is_open(self) -> bool:
        return self.prospect.status == WATCHING

    @property
    def summary(self) -> str:
        return where_and_condition(self.prospect)


def where_and_condition(prospect: ProspectRecord) -> str:
    """For example "eBay, Boston, open box"."""
    fields = prospect.fields
    where = (PROSPECT_SOURCES[fields["source"]], fields["location_text"])
    condition = _CONDITIONS[fields["condition"]]
    known = () if fields["condition"] == "unknown" else (condition[0].lower() + condition[1:],)
    return ", ".join(part for part in (*where, *known) if part)


def possible_purchases(store: InventoryStore, *, as_of: date) -> list[PossiblePurchase]:
    """Return every possible purchase, newest first."""
    prices = Comparables(store).by_prospect()
    rows = []
    for plan in BuyingPlans(store).list():
        found = prices.get(plan.prospect.prospect_id, [])
        kinds = [record.evidence_type for record in found if not record.excluded]
        rows.append(
            PossiblePurchase(
                plan=plan,
                advice=buying_advice(plan),
                score=present_deal_score(plan.deal_score(found, as_of=as_of)),
                sold=kinds.count(ComparableType.SOLD),
                asking=kinds.count(ComparableType.ACTIVE_ASKING),
            )
        )
    return rows
