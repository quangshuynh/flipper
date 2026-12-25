from datetime import date
from decimal import Decimal

import pytest

from deals.comparables import Comparable, ComparableType
from deals.manual import USER_SOURCE_PROVENANCE, create_manual_opportunity
from deals.models import AmountStatus, Money, ProvenanceKind, SourceIdentity
from deals.research import MAX_RESEARCH_SESSIONS, EphemeralResearchStore


def _fields(**changes):
    values = {
        "source": "facebook-marketplace",
        "title": "Tested camera kit",
        "category": "electronics",
        "base_price": "12.340",
        "currency": "usd",
        "inbound_shipping": "4.50",
        "condition": "used_tested",
        "source_url": "https://example.test/listing/1",
        "location_text": "Rochester, NY",
        "notes": "Includes charger",
    }
    values.update(changes)
    return values


def test_manual_opportunity_preserves_exact_values_and_user_source_provenance():
    stored = create_manual_opportunity(_fields())

    assert stored.opportunity.source is SourceIdentity.FACEBOOK_MARKETPLACE
    assert stored.opportunity.base_price.amount == Decimal("12.340")
    assert stored.inbound_shipping.money.amount == Decimal("4.50")
    assert stored.opportunity.base_price_provenance == USER_SOURCE_PROVENANCE
    assert stored.opportunity.category_provenance.kind is ProvenanceKind.USER_SOURCE_FACT
    assert stored.notes == "Includes charger"


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("source", "invented", "source"),
        ("category", "invented", "category"),
        ("condition", "mint-ish", "condition"),
        ("base_price", "twelve", "asking price"),
        ("source_url", "http://example.test", "HTTPS"),
        ("source_url", "https://user:pass@example.test", "credentials"),
        ("location_text", "x" * 201, "location"),
        ("notes", "x" * 2001, "notes"),
    ],
)
def test_manual_opportunity_rejects_invalid_input(field, value, message):
    with pytest.raises(ValueError, match=message):
        create_manual_opportunity(_fields(**{field: value}))


def test_blank_shipping_is_unknown_and_url_creation_does_not_fetch(monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("manual URL must never be requested")

    monkeypatch.setattr("requests.sessions.Session.request", forbidden)
    stored = create_manual_opportunity(_fields(inbound_shipping=""))
    assert stored.inbound_shipping.status is AmountStatus.UNKNOWN


def test_working_research_belongs_to_one_browser_and_the_oldest_is_forgotten():
    price = Comparable(ComparableType.SOLD, "Research", Money.of("75"), date(2026, 9, 17))
    store = EphemeralResearchStore()
    for index in range(MAX_RESEARCH_SESSIONS + 1):
        store.add(f"{index:032x}", "ebay:1", price)

    assert store.list(f"{0:032x}", "ebay:1") == ()
    assert [row.comparable for row in store.list(f"{1:032x}", "ebay:1")] == [price]
    assert store.list(f"{1:032x}", "ebay:2") == ()
    assert store.list(None, "ebay:1") == ()
