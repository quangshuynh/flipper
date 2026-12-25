"""An undo puts back exactly what one edit replaced, and never overwrites a newer change."""

from dataclasses import replace
from decimal import Decimal

import pytest

from inventory.corrections import ItemCorrections
from inventory.costs import CostLedger, PurchaseCosts
from inventory.details import ItemDetails, ItemDetailsRepository
from inventory.errors import InventoryNotFoundError, InventoryValidationError
from inventory.events import ItemEventNotFoundError, ItemHistory
from inventory.intake import NewItem, add_item
from inventory.store import InventoryStore
from marketplace.pricing import ItemPricing, parse_pricing
from sales.recording import ManualSales, SaleFacts

CPU = ItemDetails(category="cpu", brand="AMD", attributes={"cores": 8}, included=("Box", "Cooler"))


@pytest.fixture
def store(tmp_path):
    store = InventoryStore(tmp_path / "inventory.db")
    store.add(
        title="Ryzen 7 7700X",
        source="Facebook Marketplace",
        acquired_at="2026-11-02",
        acquisition_cost="185.00",
        notes="First owner",
    )
    return store


@pytest.fixture
def corrections(store):
    return ItemCorrections(store)


def newest(store, inventory_id="Q0001"):
    return ItemHistory(store).list(inventory_id)[0]


def test_an_edit_of_the_item_is_undone_field_by_field(store, corrections):
    store.update("Q0001", title="Ryzen 7 9700X", acquisition_cost="158.00", quantity=2)
    edit = newest(store)

    summary = corrections.undo("Q0001", edit.event_id)

    record = store.get("Q0001")
    assert (record.title, record.acquisition_cost_cents, record.quantity) == (
        "Ryzen 7 7700X",
        18500,
        1,
    )
    undo = newest(store)
    assert summary == undo.summary == "Undid changes to title, purchase price, quantity"
    assert (undo.kind, undo.reverts_event_id) == ("edited", edit.event_id)
    assert undo.changes == {name: (new, old) for name, (old, new) in edit.changes.items()}
    assert ItemHistory(store).get("Q0001", edit.event_id).reverted_by_event_id == undo.event_id


def test_an_undo_can_make_a_fact_unknown_again(store, corrections):
    add_item(store, NewItem(title="Mystery box"))
    store.update("Q0002", source="Garage sale", acquired_at="2026-12-01", acquisition_cost="10")

    corrections.undo("Q0002", newest(store, "Q0002").event_id)

    record = store.get("Q0002")
    assert (record.source, record.acquired_at, record.acquisition_cost_cents) == (None, None, None)


def test_an_undo_does_not_take_a_number_from_the_item_that_has_it_now(store, corrections):
    add_item(store, NewItem(title="Another one"))
    store.update("Q0001", marketplace="eBay", marketplace_sku="SKU-1")
    store.update("Q0001", marketplace_sku=None)
    edit = newest(store)
    store.update("Q0002", marketplace="eBay", marketplace_sku="SKU-1")

    with pytest.raises(InventoryValidationError, match="the SKU SKU-1 already belongs to Q0002"):
        corrections.undo("Q0001", edit.event_id)

    assert store.get("Q0001").marketplace_sku is None
    assert newest(store) == edit
    store.update("Q0002", marketplace_sku="SKU-2")
    corrections.undo("Q0001", edit.event_id)
    assert store.get("Q0001").marketplace_sku == "SKU-1"


def test_an_edit_of_the_purchase_costs_is_undone_with_what_the_price_covers(store, corrections):
    ledger = CostLedger(store)
    ledger.set_purchase_costs("Q0001", PurchaseCosts(17000, True, tax_cents=1500))
    edit = newest(store)
    assert store.get("Q0001").cost_basis.missing == ("shipping to you",)

    summary = corrections.undo("Q0001", edit.event_id)

    basis = store.get("Q0001").cost_basis
    assert (basis.recorded, basis.complete) == (Decimal("185.00"), True)
    assert summary == "Undid changes to purchase price, what the price covers, purchase tax"
    assert newest(store).reverts_event_id == edit.event_id


def test_an_edit_of_the_details_is_undone_and_can_be_done_again(store, corrections):
    details = ItemDetailsRepository(store)
    details.save("Q0001", CPU)
    details.save("Q0001", ItemDetails(category="gpu", attributes={"memory_gb": 16}))
    mistake = newest(store)

    corrections.undo("Q0001", mistake.event_id)
    assert details.get("Q0001") == CPU

    corrections.undo("Q0001", newest(store).event_id)
    assert details.get("Q0001").attributes == {"memory_gb": 16}


def test_undoing_one_detail_leaves_the_others_alone(store, corrections):
    details = ItemDetailsRepository(store)
    details.save("Q0001", CPU)
    details.save("Q0001", replace(CPU, brand="Intel"))
    mistake = newest(store).event_id
    details.save("Q0001", replace(CPU, brand="Intel", model="7700X", included=("Box",)))

    corrections.undo("Q0001", mistake)
    assert details.get("Q0001") == replace(CPU, model="7700X", included=("Box",))


def test_undoing_the_first_details_leaves_nothing_recorded(store, corrections):
    details = ItemDetailsRepository(store)
    details.save("Q0001", CPU)
    corrections.undo("Q0001", newest(store).event_id)
    assert details.get("Q0001") == ItemDetails()


def test_a_newer_edit_of_the_same_field_has_to_be_undone_first(store, corrections):
    store.update("Q0001", title="Second title")
    second = newest(store).event_id
    store.update("Q0001", title="Third title", notes="Changed too")
    third = newest(store).event_id
    assert corrections.undoable("Q0001") == {third}

    with pytest.raises(InventoryValidationError, match="undo the newer edit first"):
        corrections.undo("Q0001", second)
    assert store.get("Q0001").title == "Third title"

    corrections.undo("Q0001", third)
    corrections.undo("Q0001", second)
    record = store.get("Q0001")
    assert (record.title, record.notes) == ("Ryzen 7 7700X", "First owner")


def test_an_edit_of_another_field_does_not_stand_in_the_way(store, corrections):
    store.update("Q0001", title="Wrong title")
    first = newest(store).event_id
    store.update("Q0001", notes="Tested in my own PC")

    corrections.undo("Q0001", first)

    record = store.get("Q0001")
    assert (record.title, record.notes) == ("Ryzen 7 7700X", "Tested in my own PC")


def test_an_edit_that_was_undone_says_so_instead_of_naming_a_newer_one(store, corrections):
    store.update("Q0001", title="Second title")
    edit = newest(store).event_id
    corrections.undo("Q0001", edit)
    undo = newest(store).event_id
    with pytest.raises(InventoryValidationError, match="this edit was already undone"):
        corrections.undo("Q0001", edit)
    store.update("Q0001", title="Third title")
    with pytest.raises(InventoryValidationError, match="this edit was already undone"):
        corrections.undo("Q0001", edit)

    # Taking the undo back puts the edit in force again, until a newer one stands in its way.
    corrections.undo("Q0001", newest(store).event_id)
    corrections.undo("Q0001", undo)
    store.update("Q0001", title="Fourth title")
    with pytest.raises(InventoryValidationError, match="undo the newer edit first"):
        corrections.undo("Q0001", edit)


def test_a_price_changed_on_the_costs_page_counts_as_a_newer_edit(store, corrections):
    store.update("Q0001", acquisition_cost="190.00")
    edit = newest(store).event_id
    CostLedger(store).set_purchase_costs("Q0001", PurchaseCosts(17500))
    with pytest.raises(InventoryValidationError, match="undo the newer edit first"):
        corrections.undo("Q0001", edit)


def test_an_undo_that_would_leave_impossible_costs_is_refused(store, corrections):
    ledger = CostLedger(store)
    ledger.set_purchase_costs("Q0001", PurchaseCosts(18500, itemized=True))
    itemized = newest(store).event_id
    ledger.set_purchase_costs("Q0001", PurchaseCosts(18500, itemized=True, tax_cents=900))

    with pytest.raises(InventoryValidationError, match="tax and shipping cannot"):
        corrections.undo("Q0001", itemized)
    assert store.get("Q0001").cost_basis.purchase_tax == Decimal("9.00")


def test_an_undo_that_would_date_the_purchase_after_the_sale_is_refused(store, corrections):
    store.update("Q0001", acquired_at="2026-10-02")
    edit = newest(store)
    ManualSales(store).record("Q0001", SaleFacts("Local sale", "2026-10-15", 21000, 0))
    with pytest.raises(InventoryValidationError, match="sold on 2026-10-15 as S000001"):
        corrections.undo("Q0001", edit.event_id)
    assert store.get("Q0001").acquired_at == "2026-10-02"


def test_only_edits_can_be_undone(store, corrections):
    added = newest(store).event_id
    store.transition_status("Q0001", "listed")
    listed = newest(store).event_id
    assert corrections.undoable("Q0001") == frozenset()
    for event_id in (added, listed):
        with pytest.raises(InventoryValidationError, match="not an edit that can be undone"):
            corrections.undo("Q0001", event_id)


def test_a_planned_price_that_was_cleared_is_planned_anew_and_not_undone(store, corrections):
    """Its entry names what was cleared, but it is no edit of the item, its costs, or details."""
    pricing = ItemPricing(store)
    pricing.save("Q0001", parse_pricing({"target_profit": "50"}))
    pricing.save("Q0001", parse_pricing({}))
    assert newest(store).kind == "pricing_edited"
    assert corrections.undoable("Q0001") == frozenset()


def test_an_event_of_another_item_is_not_found(store, corrections):
    add_item(store, NewItem(title="Other"))
    store.update("Q0002", title="Other, renamed")
    other = newest(store, "Q0002").event_id
    with pytest.raises(ItemEventNotFoundError):
        corrections.undo("Q0001", other)
    with pytest.raises(InventoryNotFoundError):
        corrections.undoable("Q0099")


def test_the_number_one_is_not_a_yes(store, corrections):
    details = ItemDetailsRepository(store)
    details.save("Q0001", ItemDetails(category="cpu", attributes={"integrated_graphics": True}))
    edit = newest(store).event_id
    with store.transaction() as connection:
        connection.execute(
            "UPDATE item_details SET attributes_json = '{\"integrated_graphics\":1}'"
        )
    assert edit not in corrections.undoable("Q0001")
