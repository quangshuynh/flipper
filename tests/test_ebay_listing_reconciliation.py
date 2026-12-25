from datetime import datetime, timezone
from decimal import Decimal

import pytest

from ebay.listing_reconciliation import ListingReconciliationState, reconcile_active_listings
from ebay.listing_workflow import import_listing, sync_listings
from ebay.listings import EbayActiveListing
from ebay.orders import Money
from inventory.events import ItemHistory
from inventory.store import InventoryStore, InventoryValidationError


def listing(sku="Q0001", item_id="123", title="Exact title does not matter"):
    return EbayActiveListing(item_id, sku, title, "Active", Money(Decimal("75"), "USD"), 1)


def add(store, **overrides):
    values = dict(title="Local", source="actual", acquired_at="2026-03-01", acquisition_cost="10")
    values.update(overrides)
    return store.add(**values)


def test_all_states_and_no_fuzzy_matching(tmp_path):
    store = InventoryStore(tmp_path / "i.db")
    add(store)
    rows = reconcile_active_listings(
        [listing(), listing("Q0002", "2", "Local"), listing(None, "3"), listing("Q0000", "4")],
        store.list(),
    )
    assert [row.state for row in rows] == [
        ListingReconciliationState.MATCHED,
        ListingReconciliationState.MISSING_LOCAL,
        ListingReconciliationState.MISSING_SKU,
        ListingReconciliationState.INVALID_SKU,
    ]


@pytest.mark.parametrize("status", ["sold", "archived"])
def test_historical_lifecycle_is_conflict(tmp_path, status):
    store = InventoryStore(tmp_path / f"{status}.db")
    add(store, marketplace="ebay", marketplace_item_id="123", marketplace_sku="Q0001")
    store.transition_status("Q0001", "listed")
    if status == "sold":
        store.transition_status("Q0001", "sold")
    else:
        store.transition_status("Q0001", "archived")
    result = reconcile_active_listings([listing()], store.list())[0]
    assert result.state is ListingReconciliationState.CONFLICT
    assert result.reason == (
        f"Q0001 is {status} in Flipper, but this listing is still active. End it on eBay, or "
        "correct Q0001."
    )


def test_the_listing_an_item_was_bought_from_is_not_the_owners_own(tmp_path):
    """Flipper used to store it in the same field, the way eBay's search writes it."""
    store = InventoryStore(tmp_path / "i.db")
    bought = add(store, marketplace="ebay", marketplace_item_id="v1|999|0")
    assert bought.ebay_listing_id is None

    result = reconcile_active_listings([listing()], store.list())[0]
    assert result.state is ListingReconciliationState.MATCHED
    linked, changed = store.sync_ebay_listing(
        "Q0001", marketplace_item_id="123", marketplace_sku="Q0001"
    )
    assert changed and linked.status == "listed"
    assert linked.ebay_listing_id == linked.marketplace_item_id == "123"
    replaced = [event.changes for event in ItemHistory(store).list("Q0001") if event.changes]
    assert {"marketplace_item_id": ("v1|999|0", "123")}.items() <= replaced[-1].items()


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        (
            {"marketplace": "craigslist", "marketplace_item_id": "abc"},
            "Q0001 is linked to craigslist, not to eBay. Clear or correct the link on its Edit "
            "page.",
        ),
        (
            {"marketplace": "eBay", "marketplace_item_id": "456"},
            "Q0001 is linked to eBay listing 456. If this one replaced it, correct the listing ID "
            "on its Edit page.",
        ),
        (
            {"marketplace": "eBay", "marketplace_sku": "SHELF-4"},
            "Q0001 is stored with the SKU SHELF-4. Correct it on its Edit page.",
        ),
    ],
)
def test_a_conflict_says_what_disagrees_and_where_to_correct_it(tmp_path, fields, reason):
    store = InventoryStore(tmp_path / "i.db")
    add(store, **fields)
    result = reconcile_active_listings([listing()], store.list())[0]
    assert (result.state, result.reason) == (ListingReconciliationState.CONFLICT, reason)


def test_a_conflict_names_the_other_item_or_the_repeated_label(tmp_path):
    store = InventoryStore(tmp_path / "i.db")
    add(store)
    add(store, marketplace="ebay", marketplace_item_id="123")
    result = reconcile_active_listings([listing()], store.list())[0]
    assert result.reason == "This listing is linked to Q0002, but its custom label says Q0001."
    missing = reconcile_active_listings([listing("Q0009")], store.list())[0]
    assert missing.reason == "This listing is linked to Q0002, but its custom label says Q0009."
    twice = reconcile_active_listings([listing(), listing(item_id="124")], store.list())
    assert {result.reason for result in twice} == {
        "More than one active listing has the custom label Q0001. Give each item its own."
    }


def test_sync_is_explicit_atomic_and_idempotent(tmp_path):
    store = InventoryStore(
        tmp_path / "i.db", clock=lambda: datetime(2026, 9, 16, tzinfo=timezone.utc)
    )
    add(store)
    before = store.get("Q0001")
    assert before.status == "acquired"  # discovery itself did not mutate
    first, changed = store.sync_ebay_listing(
        "Q0001", marketplace_item_id="123", marketplace_sku="Q0001"
    )
    second, changed_again = store.sync_ebay_listing(
        "Q0001", marketplace_item_id="123", marketplace_sku="Q0001"
    )
    assert first.status == second.status == "listed"
    assert changed is True and changed_again is False


def test_a_listing_is_not_linked_with_a_number_of_another_item(tmp_path):
    store = InventoryStore(tmp_path / "i.db")
    add(store)
    add(store, marketplace="ebay", marketplace_sku="Q0001")  # typed on the wrong item
    [result] = reconcile_active_listings([listing()], store.list())
    assert result.state is ListingReconciliationState.MATCHED
    before = store.list()

    with pytest.raises(InventoryValidationError, match="the SKU Q0001 already belongs to Q0002"):
        sync_listings(store, [result])

    assert store.list() == before


def test_a_listing_is_not_adopted_with_a_number_of_another_item(tmp_path):
    store = InventoryStore(tmp_path / "i.db")
    add(store, marketplace="ebay", marketplace_sku="Q0005")  # typed on the wrong item
    results = reconcile_active_listings([listing("Q0005")], store.list())
    assert results[0].state is ListingReconciliationState.MISSING_LOCAL

    with pytest.raises(InventoryValidationError, match="the SKU Q0005 already belongs to Q0001"):
        import_listing(
            store,
            results,
            item_id="123",
            sku="Q0005",
            source=None,
            acquired_at=None,
            acquisition_cost=None,
        )

    assert [record.inventory_id for record in store.list()] == ["Q0001"]
    assert add(store).inventory_id == "Q0002"


def test_adopt_high_q_advances_allocator_and_reimport_conflicts(tmp_path):
    store = InventoryStore(tmp_path / "i.db")
    adopted, created = store.adopt_ebay_listing(
        "Q0007",
        title="Listing",
        source="gift",
        acquired_at="2026-03-01",
        acquisition_cost="0.00",
        marketplace_item_id="123",
        marketplace_sku="Q0007",
    )
    assert adopted.status == "listed" and adopted.acquisition_cost == Decimal("0") and created
    _, repeated = store.adopt_ebay_listing(
        "Q0007",
        title="Listing",
        source="gift",
        acquired_at="2026-03-01",
        acquisition_cost="0.00",
        marketplace_item_id="123",
        marketplace_sku="Q0007",
    )
    assert repeated is False
    assert add(store).inventory_id == "Q0008"
    with pytest.raises(InventoryValidationError, match="conflicts"):
        store.adopt_ebay_listing(
            "Q0007",
            title="Listing",
            source="invented",
            acquired_at="2026-03-01",
            acquisition_cost="75",
            marketplace_item_id="123",
            marketplace_sku="Q0007",
        )


def test_adopt_listing_preserves_unknown_and_known_zero_acquisition(tmp_path):
    store = InventoryStore(tmp_path / "i.db")
    unknown, _ = store.adopt_ebay_listing(
        "Q0002",
        title="Unknown history",
        source=None,
        acquired_at=None,
        acquisition_cost=None,
        marketplace_item_id="item-2",
        marketplace_sku="Q0002",
    )
    free, _ = store.adopt_ebay_listing(
        "Q0003",
        title="Known free",
        source="gift",
        acquired_at="2026-09-01",
        acquisition_cost="0.00",
        marketplace_item_id="item-3",
        marketplace_sku="Q0003",
    )
    assert unknown.acquisition_cost is None
    assert unknown.source is None and unknown.acquired_at is None
    assert free.acquisition_cost == Decimal(0)
    assert free.acquisition_cost_cents == 0
    noted = store.update("Q0002", notes="history unavailable")
    assert noted.notes == "history unavailable"
    assert (noted.source, noted.acquired_at, noted.acquisition_cost) == (None, None, None)
