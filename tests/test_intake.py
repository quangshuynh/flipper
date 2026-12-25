"""Adding an item stores the whole purchase or none of it, and leaves unknown facts unknown."""

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from inventory.costs import CostLedger, PurchaseCosts
from inventory.details import ItemDetails, ItemDetailsRepository
from inventory.errors import InventoryValidationError
from inventory.events import ItemHistory
from inventory.intake import (
    NewItem,
    add_item,
    parse_item_changes,
    parse_new_item,
    parse_quantity,
)
from inventory.store import InventoryStore
from research.evidence import Comparables, parse_comparable
from research.prospects import ProspectNotFoundError, Prospects

NOW = "2026-12-22T15:00:00Z"
FORM = {
    "title": "  Ryzen 7 7700X  ",
    "source": "Facebook Marketplace",
    "acquired_on": "2026-12-20",
    "price": "185.00",
    "tax": "0",
    "shipping": "",
    "quantity": "",
    "notes": "Met at the library.",
    "category": "cpu",
    "condition": "used_tested",
    "attr:cores": "8",
}
PROSPECT = {
    "source": "facebook-marketplace",
    "title": "Ryzen 7 7700X",
    "category": "electronics",
    "base_price": "200",
    "condition": "used_tested",
}


@pytest.fixture
def store(tmp_path):
    return InventoryStore(
        tmp_path / "inventory.db", clock=lambda: datetime(2026, 12, 22, 15, tzinfo=timezone.utc)
    )


def test_a_filled_form_becomes_an_item_with_its_costs_and_details(store):
    record = add_item(store, parse_new_item(FORM, now=NOW))

    assert record.inventory_id == "Q0001"
    assert (record.title, record.source, record.acquired_at) == (
        "Ryzen 7 7700X",
        "Facebook Marketplace",
        "2026-12-20",
    )
    assert (record.status, record.quantity, record.notes) == ("acquired", 1, "Met at the library.")
    assert record.cost_basis.purchase_price == Decimal("185.00")
    assert record.cost_basis.purchase_tax == 0
    assert record.cost_basis.missing == ("shipping to you",)
    details = ItemDetailsRepository(store).get("Q0001")
    assert (details.category, details.condition) == ("cpu", "used_tested")
    assert details.attributes == {"cores": 8}
    [event] = ItemHistory(store).list("Q0001")
    assert (event.kind, event.summary, event.changes) == ("added", "Added to inventory", {})


def test_only_a_title_is_needed_and_everything_else_stays_unknown(store):
    record = add_item(store, parse_new_item({"title": "Box of cables"}, now=NOW))

    assert (record.source, record.acquired_at, record.acquisition_cost_cents) == (None, None, None)
    assert record.cost_basis.recorded is None
    assert record.cost_basis.missing == ("purchase price", "purchase tax", "shipping to you")
    assert ItemDetailsRepository(store).get("Q0001") is None


def test_a_price_that_is_everything_paid_leaves_nothing_unknown(store):
    fields = {"title": "RTX 4080", "price": "$1,050", "all_in": "yes"}
    record = add_item(store, parse_new_item(fields, now=NOW))
    assert record.cost_basis.recorded == Decimal("1050.00")
    assert record.cost_basis.complete


def test_the_highest_quantity_is_accepted():
    assert [parse_quantity(text) for text in ("9999", " 1 ", "", None)] == [9999, 1, 1, 1]


def test_an_edit_reads_the_longest_names_and_takes_a_blank_as_nothing(store):
    item = add_item(store, NewItem(title="Fan"))
    names = {"marketplace": 100, "marketplace_item_id": 200, "marketplace_sku": 200}
    longest = {name: "x" * length for name, length in names.items()}
    assert parse_item_changes(longest, item) == longest
    for name, length in names.items():
        with pytest.raises(InventoryValidationError, match=f"at most {length} characters"):
            parse_item_changes({name: "x" * (length + 1)}, item)

    store.update(item.inventory_id, **longest)
    cleared = parse_item_changes(dict.fromkeys(names, " "), store.get(item.inventory_id))
    assert cleared == dict.fromkeys(names)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"title": "   "}, "title is required"),
        ({"title": "x" * 301}, "title must be at most 300"),
        ({"acquired_on": "20.12.2026"}, "purchase date must be a date"),
        ({"acquired_on": "2026-12-24"}, "purchase date cannot be in the future"),
        ({"price": "185,00"}, "purchase price must be a dollar amount"),
        ({"all_in": "yes", "tax": "5"}, "tax and shipping cannot be added on top"),
        ({"quantity": "0"}, "quantity must be a whole number"),
        ({"quantity": "1.5"}, "quantity must be a whole number"),
        ({"quantity": "\u0661"}, "quantity must be a whole number"),
        ({"quantity": "10000"}, "quantity must be a whole number"),
        ({"quantity": "9" * 5000}, "quantity must be a whole number"),
        ({"category": "toaster"}, "category must be one of"),
        ({"attr:cores": "eight"}, "Cores"),
    ],
)
def test_a_wrong_answer_is_named_and_refused(change, message):
    with pytest.raises(InventoryValidationError, match=message):
        parse_new_item(FORM | change, now=NOW)


def test_buying_a_prospect_links_it_and_moves_its_research(store):
    prospect = Prospects(store).create(PROSPECT)
    comparables = Comparables(store)
    sold = {"evidence_type": "sold", "price": "210", "observed_date": "2026-12-20"}
    found = comparables.add(prospect.prospect_id, parse_comparable(sold, today=date(2026, 12, 22)))

    record = add_item(store, parse_new_item(FORM, now=NOW), prospect_id="p0001")

    bought = Prospects(store).get("P0001")
    assert (bought.status, bought.inventory_id) == ("bought", record.inventory_id)
    assert [row.comparable_id for row in comparables.list(record.inventory_id)] == [
        found.comparable_id
    ]
    [event] = ItemHistory(store).list(record.inventory_id)
    assert (event.summary, event.subject_id) == (
        "Added to inventory from P0001",
        "P0001",
    )


@pytest.mark.parametrize(
    ("prospect_id", "error"),
    [("P0009", ProspectNotFoundError), ("P0001", InventoryValidationError)],
)
def test_nothing_is_added_when_the_prospect_cannot_be_bought(store, prospect_id, error):
    Prospects(store).create(PROSPECT)
    add_item(store, NewItem(title="First purchase"), prospect_id="P0001")

    with pytest.raises(error):
        add_item(store, parse_new_item(FORM, now=NOW), prospect_id=prospect_id)

    assert [item.title for item in store.list()] == ["First purchase"]
    # A refused purchase does not use up a Q-number.
    assert add_item(store, NewItem(title="Next")).inventory_id == "Q0002"


def test_a_failure_while_storing_the_details_leaves_no_item_behind(store):
    unknown_choice = NewItem(title="GPU", details=ItemDetails(category="gpu", condition="mint"))
    with pytest.raises(InventoryValidationError, match="condition must be one of"):
        add_item(store, unknown_choice)
    assert store.list() == []


def test_the_store_still_requires_the_facts_that_its_older_callers_promise(store):
    with pytest.raises(InventoryValidationError, match="source is required"):
        store.add(title="GPU", source="", acquired_at="2026-12-20", acquisition_cost="5")
    record = store.add(title="GPU", source="Shop", acquired_at="2026-12-20", acquisition_cost="5")
    assert record.cost_basis.complete
    CostLedger(store).set_purchase_costs(
        record.inventory_id, PurchaseCosts(500, itemized=True, tax_cents=40)
    )
    assert store.get(record.inventory_id).cost_basis.missing == ("shipping to you",)
