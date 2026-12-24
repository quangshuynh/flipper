"""One active eBay listing, in the words of its page.

eBay is asked again each time. What the owner assumes stands in the address of the page, and the
prices they note stay in memory, so nothing about the listing is stored until they save it.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from urllib.parse import urlencode

from deals.comparables import (
    MAX_REFERENCE_LENGTH,
    Comparable,
    ComparableEvidenceSet,
    ComparableType,
)
from deals.models import CostComponent, DealOpportunity
from deals.research import ResearchComparable
from inventory.amounts import currency_name
from inventory.errors import InventoryValidationError
from research.buying_plan import parse_buying
from research.evidence import NO_MARKETPLACE, parse_comparable
from research.snapshots import research_payload
from web.buying_advice import listed
from web.context import money_to_cents
from web.deal_comparison import missing_amounts
from web.ebay_account import Obstacle
from web.item_page import explain
from web.saved_research import SavedPrice, described

# What eBay calls the conditions that say the same as Flipper's. "Used" could be tested or not.
_CONDITIONS = {
    "new": "new",
    "open box": "open_box",
    "for parts or not working": "for_parts",
}


@dataclass(frozen=True)
class NotedPrice:
    """A price that the owner noted here, with the text of the form that corrects it."""

    number: str
    shown: SavedPrice
    fields: Mapping[str, str]


def unavailable(error: Exception) -> Obstacle:
    """Say why nothing about the listing can be shown, and what helps."""
    reason = str(error).casefold()
    if isinstance(error, ValueError):
        return Obstacle(
            "This listing cannot be shown",
            "Flipper cannot read what eBay says about it, such as its price.",
        )
    if "http 404" in reason:
        return Obstacle(
            "eBay no longer shows this listing",
            "It may have ended. Anything you saved about it is still in your research history.",
            status_code=404,
        )
    if "not configured" in reason or "ebay_discovery_env" in reason:
        return Obstacle(
            "eBay search is not set up",
            "It needs your own eBay developer keys. The guide about searching eBay says how to "
            "get them, and everything else works without it.",
        )
    if "http 4" in reason or "authentication" in reason and "unavailable" not in reason:
        return Obstacle(
            "eBay does not accept your developer keys",
            "Check the settings whose names start with EBAY_DISCOVERY.",
        )
    return Obstacle(
        "eBay did not answer",
        "It may be busy, or your internet connection may be down. Try again in a few minutes.",
    )


def no_results(error: Exception) -> str:
    """Say why a search on eBay brought nothing back, beside the form of the search."""
    if isinstance(error, ValueError) or "http 400" in str(error).casefold():
        return (
            "eBay cannot search for that. Use at most 100 characters, and prices such as 249.99 "
            "with the lower one first."
        )
    stop = unavailable(error)
    return f"{stop.title}. {stop.text}"


def view(
    opportunity: DealOpportunity,
    shipping: CostComponent,
    rows: Sequence[ResearchComparable],
    typed: Mapping[str, str],
    *,
    as_of: date,
) -> dict[str, object]:
    """Everything the page shows, under the names its template uses.

    ``typed`` are the assumptions as they were typed. One that makes no sense is named, and the
    rest of the page is worked out without any of them.
    """
    currency = opportunity.base_price.currency
    problem, values = "", {}
    try:
        values = parse_buying(typed, currency=currency).assumptions
    except InventoryValidationError as exc:
        problem = explain(exc)
    evidence = ComparableEvidenceSet(tuple(row.comparable for row in rows), as_of=as_of)
    payload = research_payload(opportunity, shipping, notes=None, values=values, evidence=evidence)
    research = described(payload, opportunity.base_price, opportunity.source.value)
    missing = missing_amounts(values, currency)
    return {
        "listing": opportunity,
        "currency": currency,
        "research": research,
        "typed": typed,
        "kept": f"?{urlencode(typed)}" if typed else "",
        "assumption_problem": problem,
        "missing": "" if problem or not missing else _named(missing),
        "knows_shipping": shipping.money is not None,
        "prices": [
            NotedPrice(row.comparable_id, shown, price_fields(row.comparable))
            for row, shown in zip(rows, research.prices, strict=True)
        ],
        "sums": list(_summed_up(evidence)),
        "needs_for_score": _needs_for_score(evidence, currency, missing, shipping),
        "possible_purchase": possible_purchase_address(opportunity),
    }


def _named(names: Sequence[str]) -> str:
    return listed([name if name.startswith("your ") else f"the {name}" for name in names])


def _needs_for_score(
    evidence: ComparableEvidenceSet, currency: str, missing: Sequence[str], shipping: CostComponent
) -> list[str]:
    """What is still missing for a Deal Score, in the words of a possible purchase."""
    has_sold = any(row.price.currency == currency for row in evidence.sold)
    needs = [] if has_sold else [f"a sold price in {currency_name(currency)}"]
    if missing:
        needs.append("all of your assumptions")
    if shipping.money is None:
        needs.append("what shipping to you costs")
    return needs


def _summed_up(evidence: ComparableEvidenceSet) -> Iterator[str]:
    """How many prices there are of a kind, and their range. One alone needs no summary."""
    for kind, many in (
        (ComparableType.SOLD, "sold"),
        (ComparableType.ACTIVE_ASKING, "asking prices"),
    ):
        for found in evidence.summaries(kind):
            if found.count == 1:
                continue
            low, middle, high = (
                money_to_cents(price.amount, price.currency)
                for price in (found.minimum, found.median, found.maximum)
            )
            span = f"from {low} to {high}, with {middle} in the middle"
            yield f"{found.count} {many}, {span if low != high else f'all at {low}'}."


def possible_purchase_address(opportunity: DealOpportunity) -> str:
    """The form for a possible purchase, with what the listing says about itself filled in.

    Its price is left out. What Flipper works out about a possible purchase rests on what the owner
    entered, never on a price from eBay's API.
    """
    known = {
        "title": opportunity.title,
        "category": opportunity.category.slug,
        "condition": _CONDITIONS.get((opportunity.condition or "").casefold()),
        "source": opportunity.source.value,
        "location_text": opportunity.location_text,
        "source_url": opportunity.url,
    }
    filled = {name: value for name, value in known.items() if value}
    return f"/deals/opportunities/new?{urlencode(filled)}"


# The form for one price


def read_price(
    fields: Mapping[str, str], opportunity: DealOpportunity, *, today: date
) -> Comparable:
    """Read a noted price by the rules that prices of a possible purchase follow."""
    noted = parse_comparable({"currency": opportunity.base_price.currency, **fields}, today=today)
    reference = (fields.get("source_reference_id") or "").strip()
    if len(reference) > MAX_REFERENCE_LENGTH:
        raise InventoryValidationError(
            f"item number must be at most {MAX_REFERENCE_LENGTH} characters"
        )
    return replace(
        noted.comparable(),
        source_reference_id=reference or None,
        category=opportunity.category,
    )


def price_fields(noted: Comparable) -> dict[str, str]:
    """Prefill the form: the inverse of :func:`read_price`."""
    return {
        "evidence_type": noted.evidence_type.value,
        "price": f"{noted.price.amount:.2f}",
        "currency": noted.price.currency,
        "event_date": noted.event_date.isoformat() if noted.event_date else "",
        "observed_date": noted.observed_date.isoformat(),
        "condition": noted.condition.value,
        "source": "" if noted.source == NO_MARKETPLACE else noted.source,
        "source_reference_id": noted.source_reference_id or "",
        "title": noted.title or "",
        "source_url": noted.source_url or "",
        "notes": noted.notes or "",
    }
