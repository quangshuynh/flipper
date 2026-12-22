"""The history of an item in words: what each edit replaced."""

from datetime import date, datetime, timezone

import pytest

from inventory.costs import CostLedger, parse_purchase_costs
from inventory.details import ItemDetailsRepository, parse_details
from inventory.events import ItemHistory
from inventory.intake import add_item, parse_new_item
from inventory.store import InventoryStore
from reports.history_text import history_entries
from research.evidence import Comparables, parse_comparable

PRICE = {
    "evidence_type": "sold",
    "price": "400",
    "currency": "EUR",
    "event_date": "2026-12-10",
    "observed_date": "2026-12-11",
    "condition": "unknown",
    "source": "eBay",
}


@pytest.fixture
def store(tmp_path):
    store = InventoryStore(
        tmp_path / "history.db", clock=lambda: datetime(2026, 12, 22, 15, tzinfo=timezone.utc)
    )
    store.initialize()
    return store


def _add(store):
    fields = {"title": "RTX 4080", "price": "560", "all_in": "yes"}
    return add_item(store, parse_new_item(fields, now=store.now())).inventory_id


def _lines(store, category=""):
    return {
        (line.label, line.before, line.after)
        for entry in history_entries(ItemHistory(store).list("Q0001"), category)
        for line in entry.lines
    }


def test_history_words_every_edit_like_the_forms(store):
    _add(store)
    store.update("Q0001", title="RTX 4080 FE", source="Facebook")
    details = ItemDetailsRepository(store)
    details.save("Q0001", parse_details({"category": "gpu", "attr:memory_gb": "16"}))
    details.save(
        "Q0001",
        parse_details({"category": "gpu", "attr:memory_gb": "24", "condition": "used_tested"}),
    )
    CostLedger(store).set_purchase_costs(
        "Q0001", parse_purchase_costs(price="550", all_in=False, tax="4", shipping="")
    )
    store.set_sourcing_travel("Q0001", round_trip_miles="38", fuel_cost="5.2")
    store.clear_sourcing_travel("Q0001")

    lines = _lines(store, "gpu")
    assert ("Title", "RTX 4080", "RTX 4080 FE") in lines
    assert ("Video memory", "16 GB", "24 GB") in lines
    assert ("Condition", "", "Used, tested working") in lines
    assert any(before == "USD 560.00" and after == "USD 550.00" for _, before, after in lines)
    assert ("Fuel", "", "USD 5.20") in lines and ("Fuel", "USD 5.20", "") in lines
    # Nothing internal shows through: no field names, no raw choices, no cents.
    for label, before, after in lines:
        assert "_" not in label + before + after, (label, before, after)


def test_history_names_a_specification_like_the_category_it_had_at_the_time(store):
    _add(store)
    details = ItemDetailsRepository(store)
    details.save("Q0001", parse_details({"category": "gpu", "attr:memory_gb": "16"}))
    details.save("Q0001", parse_details({"category": "computer", "attr:memory_gb": "32"}))
    details.save("Q0001", parse_details({"category": "computer", "attr:memory_gb": "64"}))

    entries = history_entries(ItemHistory(store).list("Q0001"), "computer")
    labels = [line.label for entry in entries for line in entry.lines if line.after.endswith(" GB")]
    assert labels == ["Memory", "Memory", "Video memory"]


def _edit_price(store, **fields):
    comparables = Comparables(store)
    today = date(2026, 12, 22)
    found = comparables.add("Q0001", parse_comparable(PRICE, today=today))
    comparables.update(found.comparable_id, parse_comparable(PRICE | fields, today=today))


def test_a_found_price_in_another_currency_is_not_called_dollars(store):
    _add(store)
    _edit_price(store, price="1380", shipping="12.50")
    # Only the price itself knows its currency, and it may have been removed since.
    assert _lines(store) == {
        ("Price", "400.00", "1,380.00"),
        ("Shipping the buyer paid", "", "12.50"),
    }


def test_the_corrections_of_a_found_price_are_worded_like_its_form(store):
    _add(store)
    _edit_price(
        store,
        evidence_type="active_asking",
        event_date="2026-12-09",
        observed_date="2026-12-12",
        condition="used_tested",
        source_url="https://example.com/1",
        adjustment_percent="-10.5",
        adjustment_amount="-5",
        adjustment_note="Came without its box",
    )
    assert _lines(store) == {
        ("Kind of price", "sold price", "asking price"),
        ("Sold or listed on", "2026-12-10", "2026-12-09"),
        ("Seen on", "2026-12-11", "2026-12-12"),
        ("Condition", "not stated", "Used, tested working"),
        ("Link", "", "https://example.com/1"),
        ("Adjusted by percent", "", "-10.5%"),
        ("Adjusted by amount", "", "-5.00"),
        ("Why it was adjusted", "", "Came without its box"),
    }
