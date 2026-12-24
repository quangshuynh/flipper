import sqlite3
from datetime import datetime, timezone
from decimal import Decimal

import pytest

import main
from ebay.finance_import import FinanceImportStatus, import_finance_transactions
from ebay.finance_transactions import normalize_transaction
from inventory.errors import InventoryValidationError
from inventory.events import ItemHistory
from inventory.store import InventoryStore, SaleCostValidationError
from reports.service import ProfitState, load_sale_row
from sales.corrections import ReturnFacts, SaleCorrections
from sales.economics import EconomicComponent, calculate_sale_economics
from sales.recording import SellingCosts, add_selling_costs
from tests.schema_helpers import all_versions


def raw_transaction(
    transaction_id="tx-1",
    transaction_type="SALE",
    *,
    amount="50.00",
    currency="USD",
    booking_entry="CREDIT",
    order_id="order-1",
    line_id="line-1",
    fees=None,
):
    value = {
        "transactionId": transaction_id,
        "transactionType": transaction_type,
        "transactionDate": "2026-09-15T12:00:00.000Z",
        "amount": {"value": amount, "currency": currency},
        "bookingEntry": booking_entry,
        "orderId": order_id,
        "orderLineItems": [
            {
                "orderLineItemId": line_id,
                "fees": fees
                if fees is not None
                else [
                    {
                        "feeType": "FINAL_VALUE_FEE",
                        "amount": {"value": "-5.125", "currency": currency},
                    }
                ],
                "buyer": {"email": "never-store@example.test"},
            }
        ],
        "buyer": {"username": "never-store"},
    }
    return value


def sold_store(tmp_path, *, second_line=False):
    store = InventoryStore(tmp_path / "inventory.db")
    for index, line_id in enumerate(["line-1", "line-2"] if second_line else ["line-1"], 1):
        item = store.add(
            title=f"Item {index}",
            source="test",
            acquired_at="2026-09-01",
            acquisition_cost="10.00",
            marketplace="eBay",
            marketplace_sku=f"Q{index}",
        )
        store.transition_status(item.inventory_id, "listed")
        store.import_sale(
            inventory_id=item.inventory_id,
            marketplace="eBay",
            external_order_id="order-1",
            external_line_item_id=line_id,
            marketplace_sku=f"Q{index}",
            quantity=1,
            gross_amount=Decimal("50.00"),
            currency="USD",
            sold_at=datetime(2026, 9, 15, tzinfo=timezone.utc),
        )
    return store


def test_supported_fee_exact_money_provenance_idempotency_and_profit(tmp_path):
    store = sold_store(tmp_path)
    transaction = normalize_transaction(raw_transaction())

    first = import_finance_transactions([transaction], store)
    second = import_finance_transactions([transaction], store)

    assert first[0].status is FinanceImportStatus.IMPORTED
    assert second[0].status is FinanceImportStatus.ALREADY_IMPORTED
    costs = store.list_sale_costs("S000001")
    assert len(costs) == 1
    assert (costs[0].category, costs[0].amount) == ("marketplace_fee", Decimal("5.125"))
    assert costs[0].source == "ebay_finances"
    assert costs[0].external_transaction_id == "tx-1"
    assert costs[0].external_component_key == "fee:line-1:FINAL_VALUE_FEE"
    assert "buyer" not in costs[0].note.casefold()
    economics = calculate_sale_economics(
        gross=Decimal("50"),
        acquisition_cost=Decimal("10"),
        currency="USD",
        acquisition_currency="USD",
        components=[EconomicComponent(costs[0].category, costs[0].amount, costs[0].currency)],
    )
    assert economics.recorded_profit == Decimal("34.875")


def test_supported_debit_refund_normalizes_sign(tmp_path):
    store = sold_store(tmp_path)
    transaction = normalize_transaction(
        raw_transaction("refund-1", "REFUND", amount="-7.50", booking_entry="DEBIT", fees=[])
    )
    result = import_finance_transactions([transaction], store)[0]
    assert result.status is FinanceImportStatus.IMPORTED
    assert (result.cost.category, result.cost.amount) == ("refund", Decimal("7.50"))


def test_shipping_label_debit_imports_but_sale_revenue_does_not_become_shipping(tmp_path):
    store = sold_store(tmp_path)
    sale_transaction = normalize_transaction(raw_transaction(fees=[]))
    shipping = normalize_transaction(
        raw_transaction("label-1", "SHIPPING_LABEL", amount="7.255", booking_entry="DEBIT", fees=[])
    )
    assert (
        import_finance_transactions([sale_transaction], store)[0].status
        is FinanceImportStatus.UNSUPPORTED
    )
    result = import_finance_transactions([shipping], store)[0]
    assert result.status is FinanceImportStatus.IMPORTED
    assert (result.cost.category, result.cost.amount, result.cost.effect) == (
        "shipping_cost",
        Decimal("7.255"),
        "reduce",
    )


def test_fee_credit_links_to_original_and_increases_profit_once(tmp_path):
    store = sold_store(tmp_path)
    debit = normalize_transaction(raw_transaction())
    credit = normalize_transaction(
        raw_transaction(
            "credit-1",
            "CREDIT",
            amount="1.25",
            booking_entry="CREDIT",
            fees=[{"feeType": "FINAL_VALUE_FEE", "amount": {"value": "1.25", "currency": "USD"}}],
        )
    )
    original = import_finance_transactions([debit], store)[0].cost
    first = import_finance_transactions([credit], store)[0]
    repeated = import_finance_transactions([credit], store)[0]
    assert first.status is FinanceImportStatus.IMPORTED
    assert repeated.status is FinanceImportStatus.ALREADY_IMPORTED
    assert first.cost.effect == "increase"
    assert first.cost.related_cost_id == original.cost_id
    costs = store.list_sale_costs("S000001")
    economics = calculate_sale_economics(
        gross=Decimal("50"),
        acquisition_cost=Decimal("10"),
        currency="USD",
        acquisition_currency="USD",
        components=[EconomicComponent(c.category, c.amount, c.currency, c.effect) for c in costs],
    )
    assert economics.recorded_profit == Decimal("36.125")


def test_credit_without_unique_prior_component_is_unsupported(tmp_path):
    store = sold_store(tmp_path)
    credit = normalize_transaction(raw_transaction("credit-1", "CREDIT", booking_entry="CREDIT"))
    assert import_finance_transactions([credit], store)[0].status is FinanceImportStatus.UNSUPPORTED
    assert store.list_sale_costs("S000001") == []


@pytest.mark.parametrize("transaction_type", ["TRANSFER", "CREDIT", "PAYOUT", "ADJUSTMENT"])
def test_unsupported_types_including_payouts_are_not_accounted(tmp_path, transaction_type):
    store = sold_store(tmp_path)
    transaction = normalize_transaction(raw_transaction(transaction_type=transaction_type))
    result = import_finance_transactions([transaction], store)[0]
    assert result.status is FinanceImportStatus.UNSUPPORTED
    assert store.list_sale_costs("S000001") == []


def test_sale_gross_is_not_imported_without_supported_fees(tmp_path):
    store = sold_store(tmp_path)
    transaction = normalize_transaction(raw_transaction(fees=[]))
    assert (
        import_finance_transactions([transaction], store)[0].status
        is FinanceImportStatus.UNSUPPORTED
    )
    assert store.list_sale_costs("S000001") == []


@pytest.mark.parametrize(
    ("mutation", "status"),
    [
        (lambda raw: raw.update(orderId="missing"), FinanceImportStatus.UNMATCHED),
        (
            lambda raw: (raw.pop("orderId"), raw.pop("orderLineItems")),
            FinanceImportStatus.INSUFFICIENT_IDENTIFIERS,
        ),
    ],
)
def test_non_exact_matches_do_not_import(tmp_path, mutation, status):
    store = sold_store(tmp_path)
    raw = (
        raw_transaction(transaction_type="REFUND", booking_entry="DEBIT", fees=[])
        if status is FinanceImportStatus.INSUFFICIENT_IDENTIFIERS
        else raw_transaction()
    )
    mutation(raw)
    assert import_finance_transactions([normalize_transaction(raw)], store)[0].status is status
    assert store.list_sale_costs("S000001") == []


def test_ambiguous_match_does_not_import(tmp_path):
    store = sold_store(tmp_path, second_line=True)
    raw = raw_transaction(transaction_type="REFUND", booking_entry="DEBIT", fees=[])
    raw.pop("orderLineItems")
    result = import_finance_transactions([normalize_transaction(raw)], store)[0]
    assert result.status is FinanceImportStatus.AMBIGUOUS
    assert all(store.list_sale_costs(sale.sale_id) == [] for sale in store.list_sales())


def test_only_fees_for_the_exact_matched_line_are_imported(tmp_path):
    store = sold_store(tmp_path)
    raw = raw_transaction()
    raw["orderLineItems"].append(
        {
            "orderLineItemId": "line-not-local",
            "fees": [
                {
                    "feeType": "FINAL_VALUE_FEE",
                    "amount": {"value": "99", "currency": "USD"},
                }
            ],
        }
    )
    result = import_finance_transactions([normalize_transaction(raw)], store)[0]
    assert result.status is FinanceImportStatus.IMPORTED
    assert store.list_sale_costs("S000001")[0].amount == Decimal("5.125")


def test_multiline_refund_is_not_attributed_to_one_sale(tmp_path):
    store = sold_store(tmp_path)
    raw = raw_transaction(transaction_type="REFUND", booking_entry="DEBIT", fees=[])
    raw["orderLineItems"].append({"orderLineItemId": "another-line", "fees": []})
    result = import_finance_transactions([normalize_transaction(raw)], store)[0]
    assert result.status is FinanceImportStatus.UNSUPPORTED
    assert store.list_sale_costs("S000001") == []


def test_currency_mismatch_is_rejected_without_partial_state(tmp_path):
    store = sold_store(tmp_path)
    result = import_finance_transactions(
        [normalize_transaction(raw_transaction(currency="CAD"))], store
    )[0]
    assert result.status is FinanceImportStatus.REJECTED
    assert "currency" in result.detail
    assert store.list_sale_costs("S000001") == []


def test_conflicting_external_identity_is_reported(tmp_path):
    store = sold_store(tmp_path)
    first = normalize_transaction(raw_transaction())
    changed = normalize_transaction(
        raw_transaction(
            fees=[{"feeType": "FINAL_VALUE_FEE", "amount": {"value": "6", "currency": "USD"}}]
        )
    )
    assert import_finance_transactions([first], store)[0].status is FinanceImportStatus.IMPORTED
    assert import_finance_transactions([changed], store)[0].status is FinanceImportStatus.CONFLICT
    assert store.list_sale_costs("S000001")[0].amount == Decimal("5.125")


def test_database_unique_identity_and_manual_independence(tmp_path):
    store = sold_store(tmp_path)
    imported = import_finance_transactions([normalize_transaction(raw_transaction())], store)[
        0
    ].cost
    manual = store.add_sale_cost("S000001", category="marketplace_fee", amount=Decimal("5.125"))
    assert imported.cost_id != manual.cost_id
    with sqlite3.connect(store.path) as connection, pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            """INSERT INTO sale_costs (
                cost_id, sale_internal_id, category, amount_minor, amount_scale, currency,
                source, note, created_at, external_transaction_id, external_component_key
            ) VALUES ('C999999', 1, 'marketplace_fee', 5125, 3, 'USD',
                      'ebay_finances', '', '2026-09-16T00:00:00Z', 'tx-1',
                      'fee:line-1:FINAL_VALUE_FEE')"""
        )


def test_external_cost_cannot_be_removed_by_manual_command(tmp_path):
    store = sold_store(tmp_path)
    cost = import_finance_transactions([normalize_transaction(raw_transaction())], store)[0].cost
    with pytest.raises(SaleCostValidationError, match="C000001 comes from eBay"):
        store.remove_sale_cost(cost.cost_id)
    with pytest.raises(SaleCostValidationError, match="C000001 comes from eBay"):
        store.change_sale_cost(cost.cost_id, amount=Decimal("1"))
    assert store.get_sale_cost(cost.cost_id) == cost


def test_v5_migration_preserves_manual_cost_and_adds_empty_external_identity(tmp_path):
    store = sold_store(tmp_path)
    manual = store.add_sale_cost("S000001", category="shipping_cost", amount=Decimal("2.50"))
    with sqlite3.connect(store.path) as connection:
        connection.execute("DROP TRIGGER sale_cost_external_identity_insert")
        connection.execute("DROP TRIGGER sale_cost_external_identity_update")
        connection.execute("DROP INDEX sale_costs_external_identity")
        connection.execute("ALTER TABLE sale_costs DROP COLUMN external_component_key")
        connection.execute("ALTER TABLE sale_costs DROP COLUMN external_transaction_id")
        connection.execute("DELETE FROM schema_migrations WHERE version = 6")

    migrated = store.get_sale_cost(manual.cost_id)

    assert migrated.source == "manual"
    assert migrated.external_transaction_id is None
    assert migrated.external_component_key is None
    with sqlite3.connect(store.path) as connection:
        assert (
            connection.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()
            == all_versions()
        )


def test_v5_migration_rejects_unidentified_external_history(tmp_path):
    store = sold_store(tmp_path)
    manual = store.add_sale_cost("S000001", category="marketplace_fee", amount=Decimal("1"))
    with sqlite3.connect(store.path) as connection:
        connection.execute("DROP TRIGGER sale_cost_external_identity_insert")
        connection.execute("DROP TRIGGER sale_cost_external_identity_update")
        connection.execute("DROP INDEX sale_costs_external_identity")
        connection.execute(
            "UPDATE sale_costs SET source = 'ebay_finances' WHERE cost_id = ?", (manual.cost_id,)
        )
        connection.execute("ALTER TABLE sale_costs DROP COLUMN external_component_key")
        connection.execute("ALTER TABLE sale_costs DROP COLUMN external_transaction_id")
        connection.execute("DELETE FROM schema_migrations WHERE version = 6")

    with pytest.raises(RuntimeError, match="cannot assign external identities"):
        store.initialize()
    with sqlite3.connect(store.path) as connection:
        assert connection.execute("SELECT source FROM sale_costs").fetchone() == ("ebay_finances",)
        assert connection.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        ).fetchall() == all_versions(missing={6})


def test_import_cli_summary_and_finances_command_remains_read_only(monkeypatch, tmp_path, capsys):
    store = sold_store(tmp_path)
    transaction = normalize_transaction(raw_transaction())

    class Client:
        def __init__(self, oauth):
            pass

        def get_transactions(self, start, end):
            return [transaction]

    monkeypatch.setattr(main, "_seller_oauth", lambda: object())
    monkeypatch.setattr(main, "FinancesClient", Client)
    database = str(store.path)
    assert main.main(["ebay", "finances", "--database", database]) == 0
    assert store.list_sale_costs("S000001") == []
    capsys.readouterr()
    assert main.main(["ebay", "import-finances", "--database", database]) == 0
    output = capsys.readouterr().out
    assert "eBay Finances Accounting Import" in output
    assert "imported: 1" in output
    assert "S000001" in output
    assert "never-store" not in output
    shown = _show_sale(database, capsys)
    assert "Provisional profit: " in shown
    assert "| from eBay | transaction tx-1" in shown


def _show_sale(database, capsys):
    assert main.main(["sales", "--database", database, "show", "S000001"]) == 0
    return capsys.readouterr().out


# Costs that the owner had entered or confirmed before


def _fee(native_type, amount):
    return {"feeType": native_type, "amount": {"value": amount, "currency": "USD"}}


FEES = (_fee("FINAL_VALUE_FEE", "5.20"), _fee("FINAL_VALUE_FEE_FIXED_PER_ORDER", "0.40"))


def _transaction(name, kind, amount="50.00", entry="DEBIT", fees=()):
    raw = raw_transaction(name, kind, amount=amount, booking_entry=entry, fees=list(fees))
    return normalize_transaction(raw)


SOLD = _transaction("tx-1", "SALE", entry="CREDIT", fees=FEES)
LABEL = _transaction("tx-2", "SHIPPING_LABEL", "10.00")
REFUND = _transaction("tx-3", "REFUND", "50.00")
CREDIT = _transaction("tx-4", "CREDIT", "5.20", "CREDIT", fees=FEES[:1])


def _result(store):
    row = load_sale_row(store, store.get_sale("S000001"))
    return row.profit_state, row.economics.recorded_profit


def _reported(store, *transactions):
    return import_finance_transactions(list(transactions), store)


def test_costs_that_were_entered_by_hand_are_not_added_again(tmp_path):
    store = sold_store(tmp_path)
    typed = SellingCosts(fees_cents=560, shipping_cents=1050, nothing_else=True)
    add_selling_costs(store, "S000001", typed)
    assert _result(store) == (ProfitState.REALIZED, Decimal("23.90"))

    results = _reported(store, SOLD, LABEL)
    assert [result.status for result in results] == [FinanceImportStatus.ENTERED_BY_HAND] * 3
    assert "you entered USD 5.60 yourself, and eBay reports USD 0.40" in results[1].detail
    assert "you entered USD 10.50 yourself, and eBay reports USD 10.00" in results[2].detail
    assert _result(store) == (ProfitState.REALIZED, Decimal("23.90"))


def test_a_refund_that_was_entered_by_hand_is_not_added_again(tmp_path):
    store = sold_store(tmp_path)
    add_selling_costs(store, "S000001", SellingCosts(refund_cents=5000))
    (result,) = _reported(store, REFUND)
    assert result.status is FinanceImportStatus.ENTERED_BY_HAND
    assert [cost.amount for cost in store.list_sale_costs("S000001")] == [Decimal("50")]


def test_only_the_same_kind_of_cost_keeps_an_amount_out(tmp_path):
    store = sold_store(tmp_path)
    add_selling_costs(store, "S000001", SellingCosts(fees_cents=560))
    label = _reported(store, SOLD, LABEL)[-1]
    assert label.status is FinanceImportStatus.IMPORTED
    kinds = [(cost.category, cost.source) for cost in store.list_sale_costs("S000001")]
    assert kinds == [("marketplace_fee", "manual"), ("shipping_cost", "ebay_finances")]


def test_an_amount_that_was_removed_by_hand_makes_room_for_the_one_from_ebay(tmp_path):
    store = sold_store(tmp_path)
    add_selling_costs(store, "S000001", SellingCosts(shipping_cents=1050))
    store.remove_sale_cost("C000001")
    assert _reported(store, LABEL)[0].status is FinanceImportStatus.IMPORTED
    assert [cost.amount for cost in store.list_sale_costs("S000001")] == [Decimal("10")]


def test_fees_that_ebay_gives_back_are_named_when_the_fees_were_entered_by_hand(tmp_path):
    store = sold_store(tmp_path)
    add_selling_costs(store, "S000001", SellingCosts(fees_cents=560))
    (result,) = _reported(store, CREDIT)
    assert result.status is FinanceImportStatus.ENTERED_BY_HAND
    assert result.detail == (
        "not added: eBay gave back USD 5.20. You entered this kind of cost yourself, so enter "
        "what came back as well"
    )
    store.add_sale_cost(
        "S000001", category="marketplace_fee", amount=Decimal("5.20"), effect="increase"
    )
    (again,) = _reported(store, CREDIT)
    assert "you entered USD 5.20 yourself, and eBay reports USD 5.20" in again.detail
    assert len(store.list_sale_costs("S000001")) == 2


def test_a_credit_entered_by_hand_is_not_added_again_from_ebay(tmp_path):
    store = sold_store(tmp_path)
    _reported(store, SOLD)
    store.add_sale_cost(
        "S000001", category="marketplace_fee", amount=Decimal("5.20"), effect="increase"
    )
    (result,) = _reported(store, CREDIT)
    assert result.status is FinanceImportStatus.ENTERED_BY_HAND
    assert [cost.effect for cost in store.list_sale_costs("S000001")] == [
        "reduce",
        "reduce",
        "increase",
    ]


def test_a_cost_that_ebay_reports_after_you_confirmed_opens_the_costs_again(tmp_path):
    """Nothing was typed, so nothing is counted twice. But the confirmation no longer holds."""
    store = sold_store(tmp_path)
    nothing = SellingCosts(fees_cents=0, shipping_cents=0, nothing_else=True)
    add_selling_costs(store, "S000001", nothing)
    assert _result(store) == (ProfitState.REALIZED, Decimal("40"))

    (result,) = _reported(store, LABEL)
    assert result.status is FinanceImportStatus.IMPORTED
    assert result.detail == "you had confirmed these costs before; look at them and confirm again"
    assert _result(store) == (ProfitState.PROVISIONAL, Decimal("30"))
    assert store.reconciliation_status("S000001")[1] == ("shipping",)

    store.set_reconciliation_confirmation("S000001", "shipping", confirmed=True)
    (again,) = _reported(store, LABEL)
    assert (again.status, again.detail) == (FinanceImportStatus.ALREADY_IMPORTED, None)
    assert _result(store) == (ProfitState.REALIZED, Decimal("30"))


def test_the_amount_that_ebay_reported_already_is_not_taken_as_a_further_one(tmp_path):
    store = sold_store(tmp_path)
    _reported(store, SOLD, LABEL)
    with pytest.raises(InventoryValidationError) as refused:
        add_selling_costs(store, "S000001", SellingCosts(fees_cents=560, shipping_cents=0))
    assert str(refused.value) == (
        "marketplace fees: eBay already reported USD 5.60 for S000001; enter 0 if that was all, or "
        "leave it out here and add it as another amount"
    )
    assert len(store.list_sale_costs("S000001")) == 3
    assert "shipping" in store.reconciliation_status("S000001")[1]
    further = SellingCosts(fees_cents=100, shipping_cents=0)
    with pytest.raises(InventoryValidationError, match="eBay already reported USD 5.60 for S0000"):
        add_selling_costs(store, "S000001", further)
    add_selling_costs(store, "S000001", further, on_top=True)
    assert _result(store) == (ProfitState.PROVISIONAL, Decimal("23.40"))


def test_a_return_does_not_count_again_what_ebay_reported(tmp_path):
    store = sold_store(tmp_path)
    _reported(store, SOLD, LABEL, _transaction("tx-3", "REFUND", "25.00"), CREDIT)
    corrections = SaleCorrections(store)
    already = "eBay already reported {} for S000001; enter 0 if that was all"
    with pytest.raises(InventoryValidationError, match=f"^refund: {already.format('USD 25.00')}"):
        corrections.record_return("S000001", ReturnFacts("2026-09-20", 2500, 0, 0))
    back = f"^fees you got back: {already.format('USD 5.20')}"
    with pytest.raises(InventoryValidationError, match=back):
        corrections.record_return("S000001", ReturnFacts("2026-09-20", 0, 520, 0))
    assert corrections.list_returns() == []

    # The way back can cost exactly as much as the way to the buyer did.
    corrections.record_return("S000001", ReturnFacts("2026-09-20", 0, 0, 1000))
    assert [cost.amount for cost in store.list_sale_costs("S000001")][-1] == Decimal("10")
    assert _result(store) == (ProfitState.PROVISIONAL, Decimal("4.60"))


@pytest.mark.parametrize("typed", [None, 0])
def test_a_full_refund_from_ebay_counts_for_the_return(tmp_path, typed):
    store = sold_store(tmp_path)
    _reported(store, REFUND)
    corrections = SaleCorrections(store)
    with pytest.raises(InventoryValidationError, match="^refund: eBay already reported USD 50.00"):
        corrections.record_return("S000001", ReturnFacts("2026-09-20", 5000))
    corrections.record_return("S000001", ReturnFacts("2026-09-20", typed))
    assert ("refunds" in store.reconciliation_status("S000001")[1]) is (typed is None)
    assert load_sale_row(store, store.get_sale("S000001")).awaits_refund is False
    history = ItemHistory(store).list("Q0001")[0].summary
    assert history == (
        "R000001: sale S000001 returned on 2026-09-20, refund USD 50.00, recorded before"
    )


def test_the_command_says_what_it_left_out(monkeypatch, tmp_path, capsys):
    store = sold_store(tmp_path)
    add_selling_costs(store, "S000001", SellingCosts(fees_cents=560))

    class Client:
        def __init__(self, oauth):
            pass

        def get_transactions(self, start, end):
            return [SOLD, LABEL]

    monkeypatch.setattr(main, "_seller_oauth", lambda: object())
    monkeypatch.setattr(main, "FinancesClient", Client)
    command = ["ebay", "import-finances", "--database", str(store.path)]
    assert main.main(command) == 0
    output = capsys.readouterr().out
    assert "tx-1 | entered by hand -> S000001 | marketplace_fee" in output
    assert "entered by hand: 2" in output and "imported: 1" in output
    assert "conflicts: 0" in output
    assert "To count what eBay reports instead, remove\nyours with sales remove-cost" in output
