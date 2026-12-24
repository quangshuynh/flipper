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
