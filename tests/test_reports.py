from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

import main
from inventory.costs import CostLedger, PurchaseCosts
from inventory.store import InventoryStore
from reports.service import (
    ProfitState,
    build_summary_report,
    inventory_report,
    load_sales_report,
    sales_report,
    sales_totals,
)
from sales.bounds import Bound


def _add_item(
    store,
    number,
    *,
    acquired_at="2026-08-01",
    cost="10.00",
    status="acquired",
):
    item = store.add(
        title=f"Computer {number}",
        source="synthetic test",
        acquired_at=acquired_at,
        acquisition_cost=cost,
        marketplace="eBay",
        marketplace_sku=f"SKU-{number}",
    )
    if status in {"listed", "sold"}:
        item = store.transition_status(item.inventory_id, "listed")
    if status == "archived":
        item = store.transition_status(item.inventory_id, "archived")
    return item


def _sell(
    store, number, *, gross="50.00", currency="USD", sold_at="2026-09-01T12:00:00Z", cost="10.00"
):
    item = _add_item(store, number, status="listed", cost=cost)
    sale, _ = store.import_sale(
        inventory_id=item.inventory_id,
        marketplace="eBay",
        external_order_id=f"order-{number}",
        external_line_item_id=f"line-{number}",
        marketplace_sku=f"SKU-{number}",
        quantity=1,
        gross_amount=Decimal(gross),
        currency=currency,
        sold_at=datetime.fromisoformat(sold_at.replace("Z", "+00:00")),
    )
    return sale


def test_empty_reports_are_exact_and_safe(tmp_path):
    report = build_summary_report(
        InventoryStore(tmp_path / "inventory.db"), today=date(2026, 9, 16)
    )
    assert report.inventory.active_count == 0
    assert report.inventory.active_capital_usd == Decimal(0)
    assert report.inventory.average_active_acquisition_cost_usd is None
    assert report.sales.rows == ()
    assert sales_totals(report.sales.rows) == ()
    assert report.sales.average_days_held is None


def test_inventory_snapshot_counts_statuses_and_excludes_sold_and_archived_capital(tmp_path):
    store = InventoryStore(
        tmp_path / "inventory.db",
        clock=lambda: datetime(2026, 9, 10, tzinfo=timezone.utc),
    )
    _add_item(store, 1, cost="10.01")
    _add_item(store, 2, cost="20.02", status="listed")
    _add_item(store, 3, cost="30.03", status="archived")
    _sell(store, 4, gross="60.00")

    report = inventory_report(store.list(), store.list_sales(), today=date(2026, 9, 16))

    assert report.status_counts == {"acquired": 1, "listed": 1, "archived": 1, "sold": 1}
    assert report.active_count == 2
    assert report.active_capital_usd == Decimal("30.03")
    assert report.average_active_acquisition_cost_usd == Decimal("15.015")
    listed = next(row for row in report.rows if row.record.status == "listed")
    assert listed.listed_age_days == 6
    sold = next(row for row in report.rows if row.record.status == "sold")
    assert sold.linked_sale_id == "S000001"
    assert sold.days_held == 31
    assert sold.listed_age_days is None
    archived = next(row for row in report.rows if row.record.status == "archived")
    assert archived.days_held is None


def test_sales_aggregate_exact_economics_reconciliation_margin_and_days(tmp_path):
    store = InventoryStore(tmp_path / "inventory.db")
    first = _sell(store, 1, gross="100.00", sold_at="2026-09-01T00:00:00Z")
    second = _sell(store, 2, gross="50.00", sold_at="2026-09-03T23:59:59Z")
    store.add_sale_cost(first.sale_id, category="marketplace_fee", amount=Decimal("10.11"))
    store.add_sale_cost(first.sale_id, category="shipping_cost", amount=Decimal("4.44"))
    store.add_sale_cost(
        first.sale_id,
        category="other_adjustment",
        amount=Decimal("1.25"),
        effect="increase",
    )
    for category in ("fees", "shipping", "refunds", "adjustments"):
        store.set_reconciliation_confirmation(first.sale_id, category, confirmed=True)
    store.set_reconciliation_confirmation(second.sale_id, "fees", confirmed=True)

    report = sales_report(
        store.list(),
        store.list_sales(),
        store.list_all_sale_costs(),
        store.list_reconciliation_confirmations(),
    )

    realized, provisional = sales_totals(report.rows)
    assert (realized.state, realized.gross) == (ProfitState.REALIZED, Decimal("100"))
    assert (realized.item_costs_usd, realized.selling_costs) == (Decimal("10"), Decimal("14.55"))
    assert (realized.credits, realized.profit) == (Decimal("1.25"), Decimal("76.70"))
    assert realized.margin == Decimal("0.767")
    assert (provisional.state, provisional.gross) == (ProfitState.PROVISIONAL, Decimal("50"))
    assert (provisional.item_costs_usd, provisional.profit) == (Decimal("10"), Decimal("40"))
    assert report.reconciliation_counts == {
        "incomplete": 0,
        "partially_reconciled": 1,
        "fully_reconciled": 1,
    }
    assert report.average_days_held == Decimal("32")
    assert report.median_days_held == Decimal("32.0")


def test_what_was_sold_on_the_day_it_was_bought_was_held_for_no_days(tmp_path):
    store = InventoryStore(tmp_path / "inventory.db")
    _sell(store, 1, sold_at="2026-08-01T12:00:00Z")
    report = load_sales_report(store)
    assert (report.rows[0].days_held, report.average_days_held) == (0, 0)


def test_the_smallest_amounts_have_a_return_and_a_margin_too(tmp_path):
    store = InventoryStore(tmp_path / "inventory.db")
    _sell(store, 1, cost="0.50", gross="0.75")
    _sell(store, 2, cost="0", gross="0.75")
    small, free = load_sales_report(store).rows
    assert (small.economics.recorded_profit, small.roi) == (Decimal("0.25"), Decimal("0.5"))
    assert small.margin == small.economics.recorded_profit / Decimal("0.75")
    # What cost nothing has no return on its cost, but it does have a margin.
    assert (free.roi, free.margin) == (None, 1)
    [totals] = sales_totals([small])
    assert totals.margin == small.margin


@pytest.mark.parametrize(
    ("price", "shipping_cost", "bound"),
    [
        # Paying more for the item can only lower a return while the sale itself brought money in.
        ("20", "5", Bound.HIGHEST),
        ("20", "25", Bound.OPEN),
    ],
)
def test_an_unknown_part_of_the_cost_limits_the_return_only_after_a_sale_that_paid(
    tmp_path, price, shipping_cost, bound
):
    store = InventoryStore(tmp_path / "inventory.db")
    sale = _sell(store, 1, gross=price)
    CostLedger(store).set_purchase_costs("Q0001", PurchaseCosts(3000, True, None, 0))
    store.add_sale_cost(sale.sale_id, category="shipping_cost", amount=Decimal(shipping_cost))
    [row] = load_sales_report(store).rows
    assert row.roi == (Decimal(price) - Decimal(shipping_cost) - 30) / 30
    assert row.roi_bound is bound


def test_unknown_acquisition_makes_accounting_and_holding_time_unavailable(tmp_path):
    store = InventoryStore(tmp_path / "inventory.db")
    item, _ = store.adopt_ebay_listing(
        "Q0001",
        title="Unknown history",
        source=None,
        acquired_at=None,
        acquisition_cost=None,
        marketplace_item_id="item-1",
        marketplace_sku="Q0001",
    )
    sale, _ = store.import_sale(
        inventory_id=item.inventory_id,
        marketplace="eBay",
        external_order_id="order-1",
        external_line_item_id="line-1",
        marketplace_sku="Q0001",
        quantity=1,
        gross_amount=Decimal("75"),
        currency="USD",
        sold_at=datetime(2026, 9, 18, tzinfo=timezone.utc),
    )
    report = sales_report(store.list(), [sale], [], {})
    assert report.rows[0].acquisition_cost_usd is None
    assert report.rows[0].economics is None
    assert report.rows[0].days_held is None
    [totals] = sales_totals(report.rows)
    assert (totals.item_costs_usd, totals.profit) == (None, None)


def test_zero_gross_and_mixed_currency_do_not_invent_profit_or_margin(tmp_path):
    store = InventoryStore(tmp_path / "inventory.db")
    _sell(store, 1, gross="0", currency="USD")
    _sell(store, 2, gross="80.00", currency="EUR")

    report = sales_report(
        store.list(),
        store.list_sales(),
        store.list_all_sale_costs(),
        store.list_reconciliation_confirmations(),
    )

    usd, eur = sales_totals(report.rows)
    assert (usd.currency, usd.gross, usd.profit) == ("USD", Decimal(0), Decimal("-10"))
    assert (eur.currency, eur.gross, eur.profit) == ("EUR", Decimal("80"), None)
    assert (usd.margin, eur.margin) == (None, None)
    eur = next(row for row in report.rows if row.sale.currency == "EUR")
    assert eur.economics is None
    assert eur.margin is None
    # The item was bought for US dollars, and nothing is ever converted.
    assert (eur.roi, eur.roi_bound, eur.realized_profit) == (None, Bound.OPEN, None)


def test_date_ranges_are_inclusive_and_inventory_snapshot_is_not_sale_filtered(tmp_path):
    store = InventoryStore(tmp_path / "inventory.db")
    _add_item(store, 1, acquired_at="2026-08-31")
    _sell(store, 2, sold_at="2026-09-01T00:00:00Z")
    _sell(store, 3, sold_at="2026-09-30T23:59:59Z")
    _sell(store, 4, sold_at="2026-10-01T00:00:00Z")

    summary = build_summary_report(
        store,
        today=date(2026, 10, 2),
        start=date(2026, 9, 1),
        end=date(2026, 9, 30),
    )
    acquired = inventory_report(
        store.list(),
        store.list_sales(),
        today=date(2026, 10, 2),
        start=date(2026, 8, 31),
        end=date(2026, 8, 31),
    )

    assert [row.sale.sale_id for row in summary.sales.rows] == ["S000001", "S000002"]
    assert summary.inventory.active_count == 1
    assert [row.record.inventory_id for row in acquired.rows] == ["Q0001"]


def test_one_day_is_enough_to_choose_what_was_bought_since_or_until_then(tmp_path):
    store = InventoryStore(tmp_path / "inventory.db")
    for number, day in enumerate(("2026-08-30", "2026-08-31", "2026-09-01"), 1):
        _add_item(store, number, acquired_at=day)

    def bought(**days):
        report = inventory_report(store.list(), [], today=date(2026, 10, 2), **days)
        return [row.record.inventory_id for row in report.rows]

    assert bought(end=date(2026, 8, 31)) == ["Q0001", "Q0002"]
    assert bought(start=date(2026, 8, 31)) == ["Q0002", "Q0003"]
    assert bought() == ["Q0001", "Q0002", "Q0003"]


def test_missing_or_invalid_lifecycle_timestamps_do_not_fabricate_ages(tmp_path):
    store = InventoryStore(tmp_path / "inventory.db")
    item = _add_item(store, 1, acquired_at="2026-09-10", status="listed")
    report = inventory_report(store.list(), [], today=date(2026, 9, 1))
    row = report.rows[0]
    assert row.days_held is None
    assert row.listed_age_days is None
    assert item.listed_at is not None


def test_cli_reports_output_economics_attention_and_no_customer_pii(tmp_path, capsys):
    database = tmp_path / "inventory.db"
    store = InventoryStore(database)
    sale = _sell(store, 1, gross="72.00")
    store.add_sale_cost(sale.sale_id, category="marketplace_fee", amount=Decimal("10.44"))

    base = ["reports", "--database", str(database)]
    assert main.main([*base, "summary", "--from", "2026-09-01", "--to", "2026-09-01"]) == 0
    summary = capsys.readouterr().out
    assert "Provisional: 1 sale, some cost is still unknown" in summary
    assert "Profit: at most USD 51.56, a margin of at most 71.6%" in summary
    assert "Realized" not in summary
    assert main.main([*base, "sales"]) == 0
    sales_output = capsys.readouterr().out
    assert "provisional profit: at most USD 51.56" in sales_output
    # A fee was noted, but nobody said that it is the only one.
    assert (
        "still unknown: marketplace fees, shipping you paid, refunds, other costs and credits"
    ) in " ".join(sales_output.split())
    assert "buyer" not in sales_output.lower()
    assert "address" not in sales_output.lower()
    assert main.main([*base, "inventory"]) == 0
    assert "Q0001 | sold" in capsys.readouterr().out


def test_cli_rejects_reversed_report_range(tmp_path, capsys):
    result = main.main(
        [
            "reports",
            "--database",
            str(tmp_path / "inventory.db"),
            "sales",
            "--from",
            "2026-09-02",
            "--to",
            "2026-09-01",
        ]
    )
    assert result == 1
    assert "start date must be on or before end date" in capsys.readouterr().err


def test_cli_money_output_preserves_subcent_precision(tmp_path, capsys):
    database = tmp_path / "inventory.db"
    store = InventoryStore(database)
    _sell(store, 1, gross="12.345")
    assert main.main(["reports", "--database", str(database), "sales"]) == 0
    assert "revenue: USD 12.345" in capsys.readouterr().out
