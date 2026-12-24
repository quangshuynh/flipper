"""An inventory from the previous release opens with every record and every figure unchanged.

``fixtures/inventory_v15.sql`` was written by the code of that release, so it is what its users
have. All of its data is synthetic.
"""

import sqlite3
from contextlib import closing
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from inventory import migrations
from inventory.archive import bring_back
from inventory.corrections import ItemCorrections
from inventory.costs import CostLedger, PurchaseCosts
from inventory.details import ItemDetailsRepository, parse_details
from inventory.events import ItemHistory
from inventory.migrations import CURRENT_SCHEMA_VERSION
from inventory.store import InventoryStore
from marketplace.listings import MarketplaceListings
from marketplace.pricing import ItemPricing
from reports.portfolio import load_portfolio
from reports.records_check import check_records
from reports.service import ProfitState, load_sale_row, load_sales_report, sales_totals
from research.values import ItemValues
from sales.corrections import ReturnFacts, SaleCorrections
from tests.schema_helpers import database_at_version

FIXTURE = Path(__file__).parent / "fixtures" / "inventory_v15.sql"


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "inventory.db"
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript(FIXTURE.read_text(encoding="utf-8"))
    return path


def contents(path):
    """Every table with its rows, columns included."""
    with closing(sqlite3.connect(path)) as connection:
        connection.row_factory = sqlite3.Row
        names = [
            row["name"]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        ]
        return {
            name: [dict(row) for row in connection.execute(f"SELECT * FROM {name} ORDER BY rowid")]
            for name in names
        }


def test_every_old_record_is_kept_exactly_as_it_was(database):
    before = contents(database)
    assert len(before.pop("schema_migrations")) == 15
    assert all(before.values()), "the fixture has to have a row in every table"

    InventoryStore(database).initialize()

    after = contents(database)
    assert len(after["schema_migrations"]) == CURRENT_SCHEMA_VERSION
    assert {name: after[name] for name in before} == before
    assert after["app_profile"] == [{"singleton": 1, "mode": "live"}]


# One row of every kind that belongs to an item, with the first version that could store it.
_RECORDS = (
    (
        1,
        """INSERT INTO inventory_items (inventory_id, title, source, acquired_at,
            acquisition_cost_cents, quantity, status, marketplace, marketplace_sku)
        VALUES ('Q0001', 'Card', 'Local', '2026-01-05', 10000, 1, 'sold', 'ebay', 'Q0001')""",
    ),
    (1, "UPDATE inventory_id_sequence SET last_value = 1"),
    (2, "UPDATE inventory_items SET sold_at = '2026-02-03T10:00:00Z'"),
    (
        4,
        """INSERT INTO sales (sale_id, inventory_internal_id, marketplace, external_order_id,
            external_line_item_id, marketplace_sku, quantity, gross_amount_minor,
            gross_amount_scale, currency, sold_at, imported_at)
        VALUES ('S000001', 1, 'ebay', '11-1', 'L1', 'Q0001', 1, 15055, 2, 'USD',
            '2026-02-03T10:00:00Z', '2026-02-04T10:00:00Z')""",
    ),
    (4, "UPDATE sale_id_sequence SET last_value = 1"),
    (
        5,
        """INSERT INTO sale_costs (cost_id, sale_internal_id, category, amount_minor, amount_scale,
            currency, source, created_at)
        VALUES ('C000001', 1, 'marketplace_fee', 1234, 2, 'USD', 'manual',
            '2026-02-04T10:00:00Z')""",
    ),
    (5, "UPDATE sale_cost_id_sequence SET last_value = 1"),
    (7, "INSERT INTO sale_reconciliation_confirmations VALUES (1, 'fees', '2026-02-04T10:00:00Z')"),
    (
        8,
        """INSERT INTO valuation_snapshots VALUES (1, 1, '2026-01-05T10:00:00Z', 'USD', 15000, 2,
            14000, 2, 10000, 2, 9000, 2, 4000, 2, '40', 70, NULL, 1)""",
    ),
    (
        9,
        """INSERT INTO inventory_attachments
        VALUES ('a1', 1, 'photo.png', 'a1.png', 'image/png', 58, 'product_photo',
            '2026-01-05T10:00:00Z')""",
    ),
    (
        11,
        """INSERT INTO research_snapshots (snapshot_id, saved_at, opportunity_identity, source,
            title, category, currency, asking_price, inventory_internal_id, save_token,
            payload_json)
        VALUES ('00000000000000000000000000000001', '2026-01-04T10:00:00Z', 'ebay:1', 'ebay',
            'Card', 'gpu', 'USD', '100.00', 1, '00000000000000000000000000000002', '{}')""",
    ),
    (
        12,
        """INSERT INTO sourcing_travel (inventory_internal_id, fuel_cost_minor, fuel_cost_scale,
            updated_at)
        VALUES (1, 750, 2, '2026-01-05T10:00:00Z')""",
    ),
)


@pytest.mark.parametrize("version", range(1, 15))
def test_whatever_belongs_to_an_item_survives_from_every_older_version(
    tmp_path, monkeypatch, version
):
    """Version 13 builds the table of the items anew, while other tables refer to its rows."""
    path = database_at_version(tmp_path / "inventory.db", version, monkeypatch)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("PRAGMA foreign_keys = ON")
        for first_version, statement in _RECORDS:
            if first_version <= version:
                connection.execute(statement)
    before = contents(path)
    assert len(before.pop("schema_migrations")) == version
    assert all(before.values()), "there has to be a row in every table"

    store = InventoryStore(path)
    store.initialize()

    after = contents(path)
    assert len(after["schema_migrations"]) == CURRENT_SCHEMA_VERSION
    for table, rows in before.items():
        # A later version may add columns, and never changes what an older one stored.
        assert [{**new, **old} for old, new in zip(rows, after[table], strict=True)] == after[table]
    [item] = store.list()
    assert (item.inventory_id, item.status) == ("Q0001", "sold")
    assert len(store.list_sales()) == (version >= 4)


def test_saved_research_keeps_its_item_when_nothing_else_belongs_to_it(tmp_path, monkeypatch):
    """Nothing refused this upgrade, so the item was taken away without a word."""
    path = database_at_version(tmp_path / "inventory.db", 11, monkeypatch)
    with closing(sqlite3.connect(path)) as connection, connection:
        for first_version, statement in _RECORDS:
            if first_version in (1, 2, 11):
                connection.execute(statement)
    before = contents(path)["research_snapshots"]
    assert before[0]["inventory_internal_id"] == 1

    InventoryStore(path).initialize()

    assert contents(path)["research_snapshots"] == before


@pytest.mark.parametrize("version", [4, 12, 20])
def test_a_sale_without_its_item_stops_the_upgrade(tmp_path, monkeypatch, version):
    """Version 13 is applied without a check of every step, so the result is checked instead."""
    path = database_at_version(tmp_path / "inventory.db", version, monkeypatch)
    with closing(sqlite3.connect(path)) as connection, connection:
        for first_version, statement in _RECORDS:
            if first_version <= 4:
                connection.execute(statement)
        connection.execute("DELETE FROM inventory_items")
    before = contents(path)
    with pytest.raises(RuntimeError, match="foreign-key integrity"):
        InventoryStore(path).initialize()
    assert contents(path) == before


def test_old_profits_are_what_they_were(database):
    store = InventoryStore(database)
    report = load_sales_report(store)
    assert {
        row.sale.sale_id: (
            row.profit_state,
            None if row.economics is None else row.economics.recorded_profit,
        )
        for row in report.rows
    } == {
        # 110.00 - 14.96 - 8.95 + 2.50 - 50.00 - 3.10 - 1.00
        "S000001": (ProfitState.REALIZED, Decimal("34.49")),
        # 45.555 - 6.1234 - 20.05, with shipping, refunds and adjustments never reviewed
        "S000002": (ProfitState.PROVISIONAL, Decimal("19.3816")),
        # Adopted from eBay without a purchase price.
        "S000003": (ProfitState.UNAVAILABLE, None),
    }
    assert [(totals.state, totals.profit) for totals in sales_totals(report.rows)] == [
        (ProfitState.REALIZED, Decimal("34.49")),
        (ProfitState.PROVISIONAL, Decimal("19.3816")),
        (ProfitState.UNAVAILABLE, None),
    ]


def test_an_old_price_still_counts_as_everything_that_was_paid(database):
    basis = InventoryStore(database).get("Q0003").cost_basis
    assert (basis.recorded, basis.complete) == (Decimal("75.00"), True)


def test_an_upgraded_inventory_agrees_with_the_independent_calculation(database):
    store = InventoryStore(database)
    result = check_records(store)
    assert result.ok
    # One old item stands for two units, which is worth a look and not a contradiction.
    assert [notice.subject for notice in result.notices] == ["Q0005"]
    stock = load_portfolio(store, {}, today=date(2026, 12, 22)).stock
    assert (stock.item_count, stock.value_usd) == (4, None)


def test_the_new_features_work_on_old_records(database):
    store = InventoryStore(database)
    corrections = SaleCorrections(store)

    corrections.void("S000002", reason="Entered twice")
    corrections.restore("S000002")
    corrections.record_return("S000001", ReturnFacts("2026-10-12", 11000, 1250, 900))
    assert store.get("Q0001").status == "acquired"

    ledger = CostLedger(store)
    ledger.set_purchase_costs("Q0006", PurchaseCosts(1200, itemized=True, tax_cents=99))
    [edit] = ItemHistory(store).list("Q0006")
    ItemCorrections(store).undo("Q0006", edit.event_id)
    assert store.get("Q0006").cost_basis.recorded == Decimal("12.00")

    # Marked as listed before Flipper kept listings of its own.
    listing = MarketplaceListings(store).start(
        "Q0003", platform="ebay", asking_price="119.99", listed_on="2026-09-03"
    )
    assert (listing.listing_id, store.get("Q0003").status) == ("L000001", "listed")
    plan = ItemPricing(store).plan("Q0003")
    assert plan.inputs.asking_price_cents == 11999
    assert plan.asking is not None

    bring_back(store, "Q0004")
    assert store.get("Q0004").status == "acquired"
    assert ItemDetailsRepository(store).get("Q0004") is None
    assert check_records(store).ok


def test_a_return_from_before_version_24_leaves_every_cost_open(database, monkeypatch):
    """It did not keep which costs the sale had, so nobody can tell whether they are the same."""
    database_at_version(database, 23, monkeypatch)
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(
            """INSERT INTO sale_returns (
                return_id, sale_internal_id, returned_on, sale_cost_ids_json,
                prior_confirmations_json, created_at
            ) SELECT 'R000001', internal_id, '2026-10-12', '[]',
                '["adjustments", "fees", "refunds", "shipping"]', '2026-10-12T10:00:00Z'
            FROM sales WHERE sale_id = 'S000001'"""
        )
        connection.execute("UPDATE return_id_sequence SET last_value = 1")
        connection.execute(
            "UPDATE inventory_items SET status = 'acquired', sold_at = NULL "
            "WHERE inventory_id = 'Q0001'"
        )
    store = InventoryStore(database)

    cancelled = SaleCorrections(store).cancel_return("R000001")

    assert cancelled.to_confirm == ("fees", "shipping", "refunds", "adjustments")
    row = load_sale_row(store, cancelled.sale)
    assert (row.profit_state, row.economics.recorded_profit) == (
        ProfitState.PROVISIONAL,
        Decimal("34.49"),
    )


def test_a_value_from_before_version_26_does_not_know_its_condition(database, monkeypatch):
    database_at_version(database, 25, monkeypatch)
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(
            """INSERT INTO market_values (
                inventory_internal_id, value_cents, basis, confidence, evidence_json, valued_on,
                created_at
            ) SELECT internal_id, 8000, 'own_judgement', 'none', '{}', '2026-10-12',
                '2026-10-12T10:00:00Z'
            FROM inventory_items WHERE inventory_id = 'Q0003'"""
        )
    store = InventoryStore(database)
    values, details = ItemValues(store), ItemDetailsRepository(store)

    [value] = values.history("Q0003")
    assert (value.value_cents, value.condition, value.is_outdated) == (8000, None, False)
    # It counts, whatever the owner says about the condition, except that the item is broken.
    for condition, counts in (("used_tested", True), ("for_parts", False)):
        details.save("Q0003", parse_details({"category": "gpu", "condition": condition}))
        assert (values.current("Q0003") is not None) is counts
        assert check_records(store).ok


def test_an_upgrade_that_fails_leaves_the_old_inventory_untouched(database, monkeypatch):
    before = contents(database)

    def interrupted(connection):
        connection.execute("CREATE TABLE half_done (id INTEGER)")
        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as patched:
        *earlier, (version, _) = migrations.MIGRATIONS
        patched.setattr(migrations, "MIGRATIONS", (*earlier, (version, interrupted)))
        with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
            InventoryStore(database).initialize()
    assert contents(database) == before

    InventoryStore(database).initialize()
    assert len(contents(database)["schema_migrations"]) == CURRENT_SCHEMA_VERSION
