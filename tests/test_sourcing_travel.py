from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from deals.outcomes import build_decision_outcome
from inventory.events import ItemHistory
from inventory.store import (
    CURRENT_SCHEMA_VERSION,
    InventoryNotFoundError,
    InventoryStore,
    InventoryValidationError,
    SourcingTravelValidationError,
)
from reports.service import load_sale_row


def _item(store):
    return store.add(
        title="Camera", source="estate", acquired_at="2026-09-01", acquisition_cost="50"
    )


def test_actual_travel_exact_partial_zero_update_and_clear(tmp_path):
    store = InventoryStore(tmp_path / "inventory.db")
    item = _item(store)
    record = store.set_sourcing_travel(
        item.inventory_id,
        round_trip_miles="12.125",
        fuel_cost="0",
        additional_expense=None,
        travel_minutes="0",
        note="  receipt checked  ",
    )
    assert record.round_trip_miles == Decimal("12.125")
    assert record.fuel_cost == Decimal("0")
    assert record.additional_expense is None
    assert record.travel_minutes == 0
    assert record.total_expense is None
    assert record.recorded_expense == Decimal("0")
    assert record.note == "receipt checked"

    updated = store.set_sourcing_travel(
        item.inventory_id, fuel_cost="3.40", additional_expense="2.10"
    )
    assert updated.total_expense == Decimal("5.5")
    assert store.clear_sourcing_travel(item.inventory_id) == updated
    assert store.get_sourcing_travel(item.inventory_id) is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("round_trip_miles", "-1"),
        ("fuel_cost", "wat"),
        ("additional_expense", "-0.01"),
        ("travel_minutes", "1.5"),
        ("travel_minutes", "-1"),
        # More than a database can hold, or than any other amount in Flipper may have.
        ("round_trip_miles", "9" * 20),
        ("fuel_cost", "100000000"),
        ("additional_expense", "9" * 20),
        ("travel_minutes", "100000000"),
        ("travel_minutes", "9" * 5000),
        # Not clear enough to be stored as an exact amount.
        ("fuel_cost", "1e5"),
        ("fuel_cost", "12,5"),
        ("fuel_cost", f"1.{'0' * 30}1"),
    ],
)
def test_actual_travel_rejects_invalid_values(tmp_path, field, value):
    store = InventoryStore(tmp_path / "inventory.db")
    item = _item(store)
    with pytest.raises(SourcingTravelValidationError):
        store.set_sourcing_travel(item.inventory_id, **{field: value})
    assert store.get_sourcing_travel(item.inventory_id) is None


@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        ("$15.60", "15.60"),
        ("1,200.50", "1200.50"),
        ("99999999.99", "99999999.99"),
        (".5", "0.5"),
        (Decimal("8.25"), "8.25"),
        (Decimal("3.000"), "3"),
    ],
)
def test_the_costs_of_a_trip_are_typed_like_every_other_amount(tmp_path, typed, stored):
    store = InventoryStore(tmp_path / "inventory.db")
    record = store.set_sourcing_travel(_item(store).inventory_id, fuel_cost=typed)
    assert record.fuel_cost == Decimal(stored)


@pytest.mark.parametrize("field", ["fuel_cost", "additional_expense"])
def test_a_trip_is_paid_in_whole_cents_like_everything_else(tmp_path, field):
    store = InventoryStore(tmp_path / "inventory.db")
    item = _item(store)
    for typed in ("7.125", "0.001", "1.250", "3.000", Decimal("7.123456789")):
        with pytest.raises(SourcingTravelValidationError, match="at most two decimal places$"):
            store.set_sourcing_travel(item.inventory_id, **{field: typed})
    assert store.get_sourcing_travel(item.inventory_id) is None
    # Miles are not money.
    trip = store.set_sourcing_travel(item.inventory_id, round_trip_miles="12.123456789")
    assert trip.round_trip_miles == Decimal("12.123456789")
    trip = store.set_sourcing_travel(item.inventory_id, round_trip_miles="12.500")
    assert trip.round_trip_miles == Decimal("12.5")


@pytest.fixture
def old_trip(tmp_path):
    """An item for USD 50 with a trip from an earlier version, which took fractions of a cent."""
    store = InventoryStore(tmp_path / "inventory.db")
    store.set_sourcing_travel(_item(store).inventory_id, fuel_cost="7", additional_expense="0")
    with store.transaction() as connection:
        connection.execute(
            "UPDATE sourcing_travel SET fuel_cost_minor = 7125, fuel_cost_scale = 3, "
            "additional_expense_minor = 5, additional_expense_scale = 3"
        )
    return store


def _stored(store):
    with store.reading() as connection:
        return tuple(
            connection.execute(
                "SELECT fuel_cost_minor, fuel_cost_scale, additional_expense_minor, "
                "additional_expense_scale FROM sourcing_travel"
            ).fetchone()
        )


def test_every_sum_uses_the_same_whole_cents_of_an_older_trip(old_trip):
    trip = old_trip.get_sourcing_travel("Q0001")
    assert (trip.fuel_cost, trip.additional_expense) == (Decimal("7.13"), Decimal("0.01"))
    assert trip.total_expense == trip.recorded_expense == Decimal("7.14")
    assert old_trip.list_sourcing_travel() == [trip]
    basis = old_trip.get("Q0001").cost_basis
    assert (basis.travel, basis.recorded) == (Decimal("7.14"), Decimal("57.14"))
    assert old_trip.list()[0].cost_basis == basis
    # Looking at it rewrites nothing.
    assert _stored(old_trip) == (7125, 3, 5, 3)


def test_an_older_trip_can_be_saved_as_it_is_shown(old_trip):
    """A field that was not touched must not stop the note from being saved."""
    trip = old_trip.get_sourcing_travel("Q0001")
    before = old_trip.get("Q0001").cost_basis
    old_trip.set_sourcing_travel(
        "Q0001",
        fuel_cost=str(trip.fuel_cost),
        additional_expense=str(trip.additional_expense),
        note="Pickup",
    )
    assert _stored(old_trip) == (713, 2, 1, 2)
    assert old_trip.get("Q0001").cost_basis == before
    # The history still knows what was entered at first.
    assert ItemHistory(old_trip).list("Q0001")[0].changes == {
        "fuel": ("7.125", "7.13"),
        "other expenses": ("0.005", "0.01"),
    }


def test_the_note_about_a_trip_is_checked_like_every_other_note(tmp_path):
    store = InventoryStore(tmp_path / "inventory.db")
    item = _item(store)
    for note, message in (
        ("bell\x07", "travel note contains characters that cannot be stored"),
        ("x" * 2001, "travel note must be at most 2000 characters"),
    ):
        with pytest.raises(InventoryValidationError, match=message):
            store.set_sourcing_travel(item.inventory_id, fuel_cost="4", note=note)
    assert store.get_sourcing_travel(item.inventory_id) is None
    record = store.set_sourcing_travel(item.inventory_id, fuel_cost="4", note=" one\r\ntwo ")
    assert record.note == "one\ntwo"


def test_actual_travel_requires_explicit_q_link_and_schema_migrates(tmp_path):
    store = InventoryStore(tmp_path / "inventory.db")
    store.initialize()
    with pytest.raises(InventoryNotFoundError):
        store.set_sourcing_travel("Q9999", fuel_cost="1")
    with store._connect() as connection:
        assert (
            connection.execute("SELECT max(version) FROM schema_migrations").fetchone()[0]
            == CURRENT_SCHEMA_VERSION
        )
        assert connection.execute("SELECT count(*) FROM sourcing_travel").fetchone()[0] == 0


def test_actual_travel_is_counted_once_in_realized_profit_and_edit_recalculates(tmp_path):
    store = InventoryStore(tmp_path / "inventory.db")
    item = _item(store)
    store.transition_status(item.inventory_id, "listed")
    sale, _ = store.import_sale(
        inventory_id=item.inventory_id,
        marketplace="ebay",
        external_order_id="o1",
        external_line_item_id="l1",
        marketplace_sku=item.inventory_id,
        quantity=1,
        gross_amount=Decimal("100"),
        currency="USD",
        sold_at=datetime(2026, 9, 2, tzinfo=timezone.utc),
    )
    store.add_sale_cost(sale.sale_id, category="shipping_cost", amount=Decimal("10"))
    store.set_sourcing_travel(item.inventory_id, fuel_cost="4", additional_expense="1")

    def profit():
        return load_sale_row(store, sale).economics.recorded_profit

    assert profit() == Decimal("35")
    store.set_sourcing_travel(item.inventory_id, fuel_cost="2", additional_expense="1")
    assert profit() == Decimal("37")


def test_decision_outcome_compares_expected_and_actual_travel_without_mutation(tmp_path):
    store = InventoryStore(tmp_path / "inventory.db")
    payload = {
        "schema_version": 1,
        "opportunity": {"title": "Camera"},
        "source_facts": {},
        "assumptions": {},
        "comparables": [],
        "derived": {},
        "trip": {
            "round_trip_miles": "20",
            "estimated_fuel_cost": {"amount": "5", "currency": "USD"},
            "additional_travel_cost": {"amount": "1", "currency": "USD"},
            "total_travel_cost": {"money": {"amount": "6", "currency": "USD"}},
            "round_trip_minutes": 30,
        },
    }
    snapshot = store.save_research_snapshot(
        opportunity_identity="manual:camera",
        source="estate",
        title="Camera",
        category="electronics",
        currency="USD",
        asking_price=Decimal("50"),
        expected_resale=None,
        expected_profit=None,
        payload=payload,
        save_token="a" * 32,
    )
    item = _item(store)
    snapshot = store.link_research_snapshot(snapshot.snapshot_id, item.inventory_id)
    store.set_sourcing_travel(
        item.inventory_id,
        round_trip_miles="22.5",
        fuel_cost="4",
        additional_expense="0",
        travel_minutes="35",
    )
    outcome = build_decision_outcome(store, snapshot, today=date(2026, 9, 17))
    assert outcome.travel_miles.difference == Decimal("2.5")
    assert outcome.travel_fuel.difference == Decimal("-1")
    assert outcome.travel_additional.actual == Decimal("0")
    assert outcome.travel_total.difference == Decimal("-2")
    assert outcome.travel_minutes.difference == Decimal("5")
    assert (
        store.get_research_snapshot(snapshot.snapshot_id).payload["trip"]["round_trip_miles"]
        == "20"
    )
