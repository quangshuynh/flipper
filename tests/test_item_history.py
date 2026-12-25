import sqlite3
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from inventory import migrations
from inventory.events import ItemEventNotFoundError, ItemHistory, record_event
from inventory.store import CURRENT_SCHEMA_VERSION, InventoryStore, InventoryValidationError
from tests.schema_helpers import all_versions, database_at_version

START = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


def ticking_clock():
    moment = START - timedelta(minutes=1)

    def clock():
        nonlocal moment
        moment += timedelta(minutes=1)
        return moment

    return clock


@pytest.fixture
def store(tmp_path):
    return InventoryStore(tmp_path / "inventory.db", clock=ticking_clock())


def add(store, **overrides):
    values = {
        "title": "Example Ryzen 7 7700X",
        "source": "Example seller",
        "acquired_at": "2026-11-20",
        "acquisition_cost": "180.00",
    }
    values.update(overrides)
    return store.add(**values)


def sell(store, inventory_id="Q0001"):
    return store.import_sale(
        inventory_id=inventory_id,
        marketplace="eBay",
        external_order_id="order-1",
        external_line_item_id="line-1",
        marketplace_sku=inventory_id,
        quantity=1,
        gross_amount=Decimal("250.00"),
        currency="USD",
        sold_at=START,
    )[0]


def kinds(store, inventory_id="Q0001"):
    return [event.kind for event in reversed(ItemHistory(store).list(inventory_id))]


def test_migrations_are_contiguous_and_end_at_the_supported_version():
    assert [version for version, _ in migrations.MIGRATIONS] == list(
        range(16, CURRENT_SCHEMA_VERSION + 1)
    )


def test_v15_database_upgrades_without_inventing_history(tmp_path, monkeypatch):
    path = database_at_version(tmp_path / "inventory.db", 15, monkeypatch)
    with sqlite3.connect(path) as connection:
        connection.execute(
            """INSERT INTO inventory_items (
                inventory_id, title, source, acquired_at, acquisition_cost_cents, quantity,
                notes, status, listed_at
            ) VALUES ('Q0001', 'Older item', 'Estate sale', '2026-08-01', 1234, 1, 'kept',
                      'listed', '2026-08-02T10:00:00Z')"""
        )
        connection.execute("UPDATE inventory_id_sequence SET last_value = 1")
        before = connection.execute("SELECT * FROM inventory_items").fetchall()

    store = InventoryStore(path)

    assert ItemHistory(store).list("Q0001") == []
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT * FROM inventory_items").fetchall() == before
        assert (
            connection.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()
            == all_versions()
        )


def test_lifecycle_is_recorded_oldest_to_newest_with_exact_amounts(store):
    add(store)
    store.transition_status("Q0001", "listed")
    sale = sell(store)
    cost = store.add_sale_cost(sale.sale_id, category="marketplace_fee", amount=Decimal("33.15"))
    store.set_reconciliation_confirmation(sale.sale_id, "fees", confirmed=True)
    store.remove_sale_cost(cost.cost_id)
    store.set_reconciliation_confirmation(sale.sale_id, "fees", confirmed=False)

    events = list(reversed(ItemHistory(store).list("Q0001")))

    assert [event.kind for event in events] == [
        "added",
        "status",
        "sale_imported",
        "sale_cost_added",
        "reconciliation",
        "sale_cost_removed",
        "reconciliation",
    ]
    assert events[1].changes == {"status": ("acquired", "listed")}
    assert events[2].subject_id == "S000001"
    assert events[2].changes == {"status": ("listed", "sold")}
    # A removed amount stays visible, so a mistaken removal can be re-entered exactly.
    assert events[5].summary == "S000001: marketplace fee cost USD 33.15 removed"
    assert events[5].subject_id == cost.cost_id
    assert [event.occurred_at for event in events] == sorted(event.occurred_at for event in events)


def test_edit_records_only_fields_that_changed(store):
    add(store)
    store.update("Q0001", title="Example Ryzen 7 7700X, tested", acquisition_cost="175.50")
    store.update("Q0001", title="Example Ryzen 7 7700X, tested")

    events = ItemHistory(store).list("Q0001")

    assert [event.kind for event in events] == ["edited", "added"]
    assert events[0].summary == "Edited title, purchase price"
    assert events[0].changes == {
        "title": ("Example Ryzen 7 7700X", "Example Ryzen 7 7700X, tested"),
        "acquisition_cost_cents": (18000, 17550),
    }


def test_repeating_a_confirmation_or_travel_entry_adds_no_event(store):
    add(store)
    sale = sell(store)
    for _ in range(2):
        store.set_reconciliation_confirmation(sale.sale_id, "refunds", confirmed=True)
        store.set_sourcing_travel("Q0001", fuel_cost="4.20", note="Meetup")
    store.clear_sourcing_travel("Q0001")

    events = list(reversed(ItemHistory(store).list("Q0001")))

    assert [event.kind for event in events] == [
        "added",
        "sale_imported",
        "reconciliation",
        "travel_recorded",
        "travel_cleared",
    ]
    assert events[3].summary == "Sourcing travel recorded: fuel, note"
    # The note can name a seller or an address, and the history can never be edited.
    assert events[3].changes == {"fuel": (None, "4.2")}
    assert events[4].changes == {"fuel": ("4.2", None)}


def test_a_rejected_change_leaves_no_event(store):
    add(store)
    with pytest.raises(InventoryValidationError):
        store.transition_status("Q0001", "sold")
    with pytest.raises(InventoryValidationError):
        store.update("Q0001", title=" ")
    assert kinds(store) == ["added"]


def test_an_event_rolls_back_with_the_change_it_describes(store):
    add(store)
    with pytest.raises(RuntimeError, match="after the event"):
        with store.transaction() as connection:
            row = store.item_row(connection, "q0001")
            record_event(
                connection, row["internal_id"], at=store.now(), kind="edited", summary="Unfinished"
            )
            raise RuntimeError("after the event")
    assert kinds(store) == ["added"]


# SQLite deletes the old row for this one without asking the trigger that refuses a deletion.
_REPLACE_EVENT = """INSERT OR REPLACE INTO item_events
    (event_id, inventory_internal_id, occurred_at, kind, summary)
    VALUES (1, 1, '2026-01-01T00:00:00Z', 'added', 'Something else')"""


def test_history_is_append_only_and_scoped_to_its_item(store):
    add(store)
    add(store, title="Example RTX 4080")
    history = ItemHistory(store)
    second = history.list("Q0002")[0]

    with sqlite3.connect(store.path) as connection:
        for statement in (
            "UPDATE item_events SET summary = 'x'",
            "DELETE FROM item_events",
            _REPLACE_EVENT,
        ):
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                connection.execute(statement)
    with pytest.raises(ItemEventNotFoundError):
        history.get("Q0001", second.event_id)
    assert history.get("Q0002", second.event_id) == second
    assert [event.inventory_id for event in history.recent(limit=1)] == ["Q0002"]


@pytest.mark.parametrize("version", [16, 26])
def test_an_older_history_is_kept_protected_and_continued(tmp_path, monkeypatch, version):
    path = database_at_version(tmp_path / "inventory.db", version, monkeypatch)
    with sqlite3.connect(path) as connection:
        connection.execute(
            """INSERT INTO inventory_items (
                inventory_id, title, source, acquired_at, acquisition_cost_cents, quantity, status
            ) VALUES ('Q0001', 'Older item', 'Estate sale', '2026-08-01', 1234, 1, 'acquired')"""
        )
        connection.execute("UPDATE inventory_id_sequence SET last_value = 1")
        connection.execute(_REPLACE_EVENT.replace("Something else", "Added in August"))

    store = InventoryStore(path)
    store.transition_status("Q0001", "listed")

    with sqlite3.connect(path) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(_REPLACE_EVENT)
    assert [(event.event_id, event.summary) for event in ItemHistory(store).list("Q0001")][-1] == (
        1,
        "Added in August",
    )
    assert kinds(store) == ["added", "status"]


def test_long_summaries_are_shortened_instead_of_failing_the_change(store):
    add(store)
    store.add_attachment_metadata(
        "Q0001",
        attachment_id="a" * 32,
        original_filename="n" * 600 + ".jpg",
        stored_filename="stored.jpg",
        media_type="image/jpeg",
        byte_size=10,
        category="product_photo",
    )
    event = ItemHistory(store).list("Q0001")[0]
    assert event.kind == "attachment_added"
    assert len(event.summary) == 500
    assert event.summary.endswith("…")
