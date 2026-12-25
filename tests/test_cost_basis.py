import sqlite3
from datetime import datetime, timezone
from decimal import Decimal

import pytest

import main
from web.app import app
from inventory.amounts import parse_day, parse_usd
from inventory.costs import CostLedger, ExpenseNotFoundError, PurchaseCosts, parse_purchase_costs
from inventory.errors import InventoryNotFoundError, InventoryValidationError
from inventory.events import ItemHistory
from inventory.store import InventoryStore
from reports.estimates import valuation_accuracy_report
from reports.service import (
    ProfitState,
    historical_insights,
    load_sale_row,
    load_sales_report,
    sales_totals,
)
from tests.schema_helpers import database_at_version
from tests.web_client import local_client

SOLD_AT = datetime(2026, 11, 20, 18, 0, tzinfo=timezone.utc)


@pytest.fixture
def store(tmp_path):
    return InventoryStore(tmp_path / "inventory.db")


def add(store, *, cost="200.00", title="Example RTX 4080"):
    return store.add(
        title=title, source="Example seller", acquired_at="2026-11-01", acquisition_cost=cost
    )


def sell(store, inventory_id="Q0001", *, gross="400.00", confirm=True):
    sale, _ = store.import_sale(
        inventory_id=inventory_id,
        marketplace="eBay",
        external_order_id=f"order-{inventory_id}",
        external_line_item_id="line-1",
        marketplace_sku=inventory_id,
        quantity=1,
        gross_amount=Decimal(gross),
        currency="USD",
        sold_at=SOLD_AT,
    )
    if confirm:
        for category in ("fees", "shipping", "refunds", "adjustments"):
            store.set_reconciliation_confirmation(sale.sale_id, category, confirmed=True)
    return sale


@pytest.mark.parametrize(
    ("text", "cents"),
    [
        ("249.99", 24999),
        ("$1,249.5", 124950),
        ("  0 ", 0),
        (".5", 50),
        (Decimal("12.30"), 1230),
        ("", None),
        ("   ", None),
        (None, None),
    ],
)
def test_amounts_parse_exactly_and_blank_stays_unknown(text, cents):
    assert parse_usd(text, "price") == cents


@pytest.mark.parametrize(
    "text", ["-5", "12.345", "1,25", "1.249,00", "1e3", "NaN", "12 USD", "€12", "99999999999"]
)
def test_ambiguous_amounts_are_rejected_instead_of_guessed(text):
    with pytest.raises(InventoryValidationError, match="^price "):
        parse_usd(text, "price")


@pytest.mark.parametrize("text", ["1.250", "$1.000", "12.500", "0.100", "1,250.000"])
def test_three_digits_after_a_point_are_not_taken_for_cents(text):
    """In much of the world, 1.250 is more than a thousand. Stored as 1.25 nobody would notice."""
    with pytest.raises(InventoryValidationError, match="^price must have at most two decimal"):
        parse_usd(text, "price")
    # A number that the program worked out has no such second reading.
    assert parse_usd(Decimal("1.2500"), "price") == 125


def test_dates_allow_a_local_calendar_ahead_of_utc_but_not_the_future():
    now = "2026-12-22T23:30:00Z"
    assert parse_day("2026-12-23", "sale date", now=now) == "2026-12-23"
    assert parse_day(" ", "sale date", required=False) is None
    for text in ("2026-12-24", "2026-13-01", "12/22/2026", "20261222", ""):
        with pytest.raises(InventoryValidationError, match="^sale date "):
            parse_day(text, "sale date", now=now)


@pytest.mark.parametrize("typed", ["0026-12-22", "0206-12-22", "1026-12-22"])
def test_a_year_with_a_missing_digit_is_a_mistake(typed):
    """A browser turns a year typed as 26 into 0026, and an item would seem 2,000 years old."""
    with pytest.raises(InventoryValidationError, match=r"^sale date is in the year \d+; enter a"):
        parse_day(typed, "sale date", now="2026-12-22T23:30:00Z")
    assert parse_day("1931-05-04", "sale date") == "1931-05-04"


def test_existing_items_keep_an_all_in_price_with_nothing_missing(store):
    add(store)
    basis = store.get("Q0001").cost_basis
    assert basis.recorded == Decimal("200")
    assert basis.missing == ()
    assert basis.complete


def test_v16_items_upgrade_as_all_in_without_changing_profit(tmp_path, monkeypatch):
    path = database_at_version(tmp_path / "inventory.db", 16, monkeypatch)
    with sqlite3.connect(path) as connection:
        connection.execute(
            """INSERT INTO inventory_items (
                inventory_id, title, source, acquired_at, acquisition_cost_cents, quantity,
                notes, status
            ) VALUES ('Q0001', 'Older item', 'Estate sale', '2026-08-01', 20000, 1, '',
                      'acquired')"""
        )
        connection.execute("UPDATE inventory_id_sequence SET last_value = 1")
    store = InventoryStore(path)

    row = load_sale_row(store, sell(store))

    assert row.cost_basis.complete
    assert row.realized_profit == Decimal("200")


def test_itemized_costs_add_up_exactly_and_unknown_parts_stay_visible(store):
    add(store)
    ledger = CostLedger(store)
    ledger.set_purchase_costs("Q0001", PurchaseCosts(18000, True, 1485, None))
    basis = store.get("Q0001").cost_basis
    assert basis.recorded == Decimal("194.85")
    assert basis.missing == ("shipping to you",)

    # A typed zero is a fact, a blank is not.
    ledger.set_purchase_costs(
        "Q0001", parse_purchase_costs(price="180", all_in=False, tax="14.85", shipping="0")
    )
    basis = store.get("Q0001").cost_basis
    assert basis.recorded == Decimal("194.85")
    assert basis.complete


@pytest.mark.parametrize("part", [{"tax": "14.85"}, {"shipping": "9.50"}, {"tax": "0"}])
def test_tax_and_shipping_cannot_be_added_on_top_of_an_all_in_price(part):
    with pytest.raises(InventoryValidationError, match="everything you paid"):
        parse_purchase_costs(price="180", all_in=True, **part)


@pytest.mark.parametrize(
    ("trip", "recorded", "missing"),
    [
        ({"fuel_cost": "3.50"}, "203.50", ("other expenses of the trip",)),
        ({"additional_expense": "4"}, "204", ("fuel for the trip",)),
        ({"round_trip_miles": "22"}, "200", ("fuel for the trip", "other expenses of the trip")),
        ({"fuel_cost": "0", "additional_expense": "0"}, "200", ()),
    ],
)
def test_a_trip_leaves_the_result_open_until_both_expenses_are_known(
    store, trip, recorded, missing
):
    add(store)
    sale = sell(store)
    assert load_sale_row(store, sale).profit_state is ProfitState.REALIZED

    store.set_sourcing_travel("Q0001", **trip)
    row = load_sale_row(store, sale)

    assert (row.cost_basis.recorded, row.cost_basis.missing) == (Decimal(recorded), missing)
    assert row.economics.recorded_profit == Decimal(400) - Decimal(recorded)
    assert row.profit_state is (ProfitState.PROVISIONAL if missing else ProfitState.REALIZED)

    store.clear_sourcing_travel("Q0001")
    assert load_sale_row(store, sale).profit_state is ProfitState.REALIZED


def test_an_unknown_purchase_price_makes_the_basis_unavailable_not_zero(store):
    add(store)
    CostLedger(store).set_purchase_costs("Q0001", PurchaseCosts(None))
    CostLedger(store).add_expense("Q0001", category="repair", amount="20", incurred_on="2026-11-05")
    basis = store.get("Q0001").cost_basis
    assert basis.recorded is None
    assert basis.missing == ("purchase price",)
    row = load_sale_row(store, sell(store))
    assert row.profit_state is ProfitState.UNAVAILABLE
    assert row.unknown_costs == ("purchase price",)


def test_expenses_are_voided_and_restored_instead_of_deleted(store):
    add(store)
    ledger = CostLedger(store)
    paste = ledger.add_expense(
        "q0001", category="supplies", amount="$9.99", incurred_on="2026-11-02", note="Thermal paste"
    )
    refund = ledger.add_expense(
        "Q0001", category="seller_refund", amount="25", incurred_on="2026-11-03"
    )
    assert (paste.expense_id, refund.expense_id) == ("E000001", "E000002")
    assert refund.signed_cents == -2500
    assert ledger.seller_refunds("Q0001") == [refund]
    assert store.get("Q0001").cost_basis.recorded == Decimal("184.99")
    assert store.get("Q0001").cost_basis.refunds == Decimal("25")

    voided = ledger.void_expense("e000001", reason="Entered twice")
    assert voided.voided_at is not None
    assert voided.void_reason == "Entered twice"  # it stands with the cost, not in the history
    assert store.get("Q0001").cost_basis.recorded == Decimal("175")
    with pytest.raises(InventoryValidationError, match="already voided"):
        ledger.void_expense("E000001")
    ledger.restore_expense("E000001")
    assert store.get("Q0001").cost_basis.recorded == Decimal("184.99")
    with pytest.raises(InventoryValidationError, match="not voided"):
        ledger.restore_expense("E000001")

    told = [(event.kind, event.summary) for event in reversed(ItemHistory(store).list("Q0001"))]
    assert told[1:] == [
        ("expense_added", "E000001: Cleaning and packing supplies USD 9.99 on 2026-11-02"),
        ("expense_added", "E000002: Refund from the seller USD 25.00 on 2026-11-03"),
        ("expense_voided", "E000001: Cleaning and packing supplies USD 9.99 voided"),
        ("expense_restored", "E000001: Cleaning and packing supplies USD 9.99 restored"),
    ]
    ledger.void_expense("E000002")
    assert ledger.seller_refunds("Q0001") == []
    assert len(ledger.list_expenses("Q0001")) == 2


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"category": "bribe"}, "expense category must be one of"),
        ({"amount": "0"}, "more than zero"),
        ({"amount": ""}, "expense amount is required"),
        ({"incurred_on": "2999-01-01"}, "cannot be in the future"),
        ({"note": "x" * 501}, "at most 500 characters"),
    ],
)
def test_invalid_expenses_change_nothing(store, overrides, message):
    add(store)
    values = {"category": "repair", "amount": "5", "incurred_on": "2026-11-02", **overrides}
    with pytest.raises(InventoryValidationError, match=message):
        CostLedger(store).add_expense("Q0001", **values)
    assert CostLedger(store).list_expenses() == []
    # A rejected expense does not consume a number either.
    created = CostLedger(store).add_expense(
        "Q0001", category="repair", amount="5", incurred_on="2026-11-02"
    )
    assert created.expense_id == "E000001"


def test_expenses_need_an_existing_item_and_expense(store):
    with pytest.raises(InventoryNotFoundError):
        CostLedger(store).add_expense(
            "Q0009", category="repair", amount="5", incurred_on="2026-11-02"
        )
    for ask in (CostLedger(store).void_expense, CostLedger(store).get_expense):
        with pytest.raises(ExpenseNotFoundError, match="expense E000009 was not found"):
            ask("E000009")


def test_an_unknown_part_keeps_a_fully_reviewed_sale_provisional(store):
    add(store)
    ledger = CostLedger(store)
    ledger.set_purchase_costs("Q0001", PurchaseCosts(20000, True, None, 1000))
    sale = sell(store)

    row = load_sale_row(store, sale)
    [totals] = sales_totals(load_sales_report(store).rows)

    assert row.reconciliation_state == "fully_reconciled"
    assert row.profit_state is ProfitState.PROVISIONAL
    assert row.unknown_costs == ("purchase tax",)
    assert row.realized_profit is None
    assert (totals.state, totals.profit) == (ProfitState.PROVISIONAL, Decimal("190"))
    assert historical_insights(store).overall.incomplete_accounting_count == 1

    ledger.set_purchase_costs("Q0001", PurchaseCosts(20000, True, 1650, 1000))
    row = load_sale_row(store, sale)
    assert row.profit_state is ProfitState.REALIZED
    assert row.realized_profit == Decimal("173.50")
    assert row.roi == Decimal("173.50") / Decimal("226.50")


def test_every_profit_view_agrees_when_all_kinds_of_cost_exist(store, monkeypatch, capsys):
    """Regression: the sale CLI and the item page used to leave sourcing travel out."""
    add(store)
    ledger = CostLedger(store)
    ledger.set_purchase_costs("Q0001", PurchaseCosts(20000, True, 1000, 500))
    ledger.add_expense("Q0001", category="repair", amount="12.25", incurred_on="2026-11-02")
    store.set_sourcing_travel("Q0001", fuel_cost="6.25", additional_expense="1.50")
    sale = sell(store)
    store.add_sale_cost(sale.sale_id, category="marketplace_fee", amount=Decimal("50"))
    expected = Decimal("115.00")

    assert load_sale_row(store, sale).realized_profit == expected
    [totals] = sales_totals(load_sales_report(store).rows)
    assert (totals.state, totals.profit) == (ProfitState.REALIZED, expected)
    assert historical_insights(store).overall.total_realized_profit_usd == expected
    assert valuation_accuracy_report(store).rows == ()

    assert main.main(["sales", "--database", str(store.path), "show", sale.sale_id]) == 0
    shown = capsys.readouterr().out
    assert "Realized profit: USD 115.00" in shown
    assert "Purchase price: USD -200.00" in shown
    assert "Purchase tax: USD -10.00" in shown
    assert "Shipping to you: USD -5.00" in shown
    assert "Repairs and other costs: USD -12.25" in shown
    assert "Trip to fetch it: USD -7.75" in shown

    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(store.path))
    client = local_client(app)
    for path in ("/inventory/Q0001", f"/sales/{sale.sale_id}", "/sales"):
        assert "USD 115.00" in client.get(path).text, path
