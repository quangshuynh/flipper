import shutil
import sqlite3
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from fractions import Fraction

import pytest

from inventory.archive import ARCHIVE_REASONS, archive_item
from inventory.costs import CostLedger, PurchaseCosts
from inventory.details import ItemDetailsRepository, parse_details
from inventory.intake import NewItem, add_item
from inventory.store import InventoryStore
from marketplace.listings import MarketplaceListings
from marketplace.offers import Offers
from reports import records_check, service
from reports.records_check import RecordsBusyError, Severity, check_records
from research.prospects import Prospects
from research.values import ItemValues
from sales.corrections import ReturnFacts, SaleCorrections
from sales.recording import ManualSales, SaleFacts, SellingCosts

KNOWN = SellingCosts(1500, 895, True)


@pytest.fixture
def store(books, tmp_path):
    return InventoryStore(shutil.copy(books, tmp_path / "inventory.db"))


@pytest.fixture(scope="module")
def books(tmp_path_factory):
    """Books with one record of every kind that changes a profit."""
    store = InventoryStore(tmp_path_factory.mktemp("books") / "inventory.db")
    ledger, manual = CostLedger(store), ManualSales(store)
    corrections = SaleCorrections(store)
    for number in range(1, 9):
        store.add(
            title=f"Example part {number}",
            source="Example seller",
            acquired_at="2026-10-01",
            acquisition_cost=f"{number * 10}.01",
        )
    # Q0001: final, with tax, shipping, a repair, a partial refund from the seller, and travel.
    ledger.set_purchase_costs("Q0001", PurchaseCosts(1001, True, 83, 499))
    ledger.add_expense("Q0001", category="repair", amount="3.33", incurred_on="2026-10-02")
    ledger.add_expense("Q0001", category="rebate", amount="1.11", incurred_on="2026-10-03")
    store.set_sourcing_travel("Q0001", fuel_cost="6.25", additional_expense="0.5")
    manual.record("Q0001", SaleFacts("eBay", "2026-10-31", 9999, 1200), KNOWN)
    # Q0002: provisional, because tax is unknown and fees are not reviewed.
    ledger.set_purchase_costs("Q0002", PurchaseCosts(2002, True, None, 0))
    manual.record("Q0002", SaleFacts("Mercari", "2026-11-01", 5000, 0), SellingCosts(None, 500))
    # Q0003: no purchase price, so its profit is unavailable.
    ledger.set_purchase_costs("Q0003", PurchaseCosts(None))
    manual.record("Q0003", SaleFacts("Local sale", "2026-11-02", 5000, 0), KNOWN)
    # Q0004: returned, and sold again.
    first = manual.record("Q0004", SaleFacts("eBay", "2026-11-03", 7000, 0), KNOWN)
    corrections.record_return(first.sale_id, ReturnFacts("2026-11-10", 7000, 1400, 995))
    manual.record("Q0004", SaleFacts("Local sale", "2026-12-01", 6000, 0), SellingCosts(0, 0, True))
    # Q0005: a voided sale. Q0006: another currency. Q0007: lost. Q0008: still in stock.
    voided = manual.record("Q0005", SaleFacts("Local sale", "2026-11-05", 7000, 0), KNOWN)
    corrections.void(voided.sale_id)
    store.import_sale(
        inventory_id="Q0006",
        marketplace="eBay",
        external_order_id="1",
        external_line_item_id="1",
        marketplace_sku="Q0006",
        quantity=1,
        gross_amount=Decimal("90.125"),
        currency="EUR",
        sold_at=datetime(2026, 11, 6, tzinfo=timezone.utc),
    )
    archive_item(store, "Q0007", reason="lost")
    # Q0008: listed twice, with a price change and an offer. Its value was noted before anybody
    # said what condition it is in. Q0009: valued twice as a tested one, with the value for the
    # earlier day entered last, and once in between while it was broken. Q0010: broken since its
    # value was noted. Q0011: broken, and nobody had said what condition it was in before.
    listings = MarketplaceListings(store)
    first = listings.start("Q0008", platform="ebay", asking_price="99", listed_on="2026-11-01")
    listings.reprice(first.listing_id, "95", effective_on="2026-11-08")
    listings.start("Q0008", platform="facebook", asking_price="90", listed_on="2026-11-02")
    Offers(store).receive("Q0008", amount="80", received_on="2026-11-09", platform="facebook")
    add_item(store, NewItem("Example part 9"))
    values, details = ItemValues(store), ItemDetailsRepository(store)

    def describe(number, condition):
        details.save(number, parse_details({"category": "gpu", "condition": condition}))

    values.set_own("Q0008", value="88", valued_on="2026-12-01")
    describe("Q0008", "open_box")
    describe("Q0009", "used_tested")
    values.set_own("Q0009", value="70.05", valued_on="2026-12-01")
    values.set_own("Q0009", value="75.10", valued_on="2026-11-01")
    describe("Q0009", "for_parts")
    values.set_own("Q0009", value="7.50", valued_on="2026-12-02")
    describe("Q0009", "used_tested")
    for number, before in (("Q0010", "new"), ("Q0011", "")):
        add_item(store, NewItem("Example part", costs=PurchaseCosts(500)))
        describe(number, before)
        values.set_own(number, value="1000", valued_on="2026-12-01")
        describe(number, "for_parts")
    Prospects(store).create(
        {
            "source": "other",
            "title": "Example part 10",
            "category": "electronics",
            "base_price": "10",
            "condition": "unknown",
        }
    )
    return store.path


def tamper(store, *statements):
    connection = sqlite3.connect(store.path)
    try:
        for statement in statements:
            connection.execute(statement)
        connection.commit()
    finally:
        connection.close()


def found(store):
    return {(item.severity, item.subject): item.text for item in check_records(store).findings}


def test_books_with_every_kind_of_record_agree_with_the_second_calculation(store):
    result = check_records(store)
    assert result.findings == ()
    assert result.ok
    assert (result.items, result.sales) == (11, 7)


def test_a_fraction_of_a_cent_from_an_earlier_version_is_no_contradiction(store):
    tamper(
        store,
        "UPDATE sourcing_travel SET fuel_cost_minor = 6245, fuel_cost_scale = 3, "
        "additional_expense_minor = 499999999, additional_expense_scale = 9",
    )
    assert store.get("Q0001").cost_basis.travel == Decimal("6.75")
    assert check_records(store).findings == ()


@pytest.mark.parametrize("trip", [{"fuel_cost": "1.25"}, {"round_trip_miles": "9"}, None])
def test_both_calculations_treat_an_unknown_cost_of_the_trip_alike(store, trip):
    if trip is None:
        store.clear_sourcing_travel("Q0001")
    else:
        store.set_sourcing_travel("Q0001", **trip)

    states = {row.sale.sale_id: row.profit_state for row in service.load_sales_report(store).rows}
    expected = service.ProfitState.REALIZED if trip is None else service.ProfitState.PROVISIONAL
    assert states["S000001"] is expected
    assert check_records(store).findings == ()


def test_an_empty_database_is_fine(tmp_path):
    result = check_records(InventoryStore(tmp_path / "empty.db"))
    assert (result.ok, result.items, result.sales, result.costs) == (True, 0, 0, 0)


def test_a_mistake_in_the_shared_calculation_is_caught(store, monkeypatch):
    real = service.calculate_sale_economics

    def one_cent_off(**inputs):
        return real(**{**inputs, "additional_cost": inputs["additional_cost"] + Decimal("0.01")})

    monkeypatch.setattr(service, "calculate_sale_economics", one_cent_off)
    problems = check_records(store).problems

    assert {"S000001", "S000002", "Totals"} <= {item.subject for item in problems}
    assert any("realized profit of 2026-10" in item.text for item in problems)


@pytest.mark.parametrize(
    ("figure", "name"),
    [
        ("gross", "The amount that buyers paid"),
        ("item_costs_usd", "The cost of the items"),
        ("selling_costs", "The cost of selling"),
        ("profit", "The profit"),
    ],
)
def test_a_mistake_in_the_totals_of_the_insights_page_is_caught(store, monkeypatch, figure, name):
    real = service._totals

    def one_cent_off(currency, state, rows):
        totals = real(currency, state, rows)
        if state is not service.ProfitState.REALIZED:
            return totals
        return replace(totals, **{figure: getattr(totals, figure) + Decimal("0.01")})

    monkeypatch.setattr(service, "_totals", one_cent_off)
    [problem] = check_records(store).problems
    assert problem.subject == "Totals"
    assert problem.text.startswith(f"{name} in all realized sales is reported as USD ")


@pytest.mark.parametrize("refund", ["0", "4.20", "15"])
@pytest.mark.parametrize("reason", ARCHIVE_REASONS)
@pytest.mark.parametrize(
    "costs", [PurchaseCosts(1001, True, None, 0), PurchaseCosts(1001, True, 0, 0), None]
)
def test_an_item_that_left_without_a_sale_agrees_with_the_second_calculation(
    store, costs, reason, refund
):
    """Its cost can be complete, partly unknown, or unknown, and can be refunded, even twice."""
    bought = NewItem("Broken card", acquired_on="2026-12-01", costs=costs or PurchaseCosts(None))
    archive_item(store, add_item(store, bought).inventory_id, reason=reason, refund=refund)
    assert check_records(store).findings == ()


def test_leaving_before_coming_back_is_caught(store):
    tamper(
        store,
        "UPDATE sales SET inventory_internal_id = 7 WHERE sale_id = 'S000004'",
        "UPDATE item_archives SET archived_at = '2026-11-09T12:00:00Z'",
    )
    assert found(store)[Severity.PROBLEM, "Q0007"] == (
        "left your stock on 2026-11-09, before it came back from S000004 on 2026-11-10."
    )


def test_a_wrong_write_off_is_caught(store, monkeypatch):
    real = records_check.month_results

    def one_cent_off(*args):
        months = real(*args)
        month, entry = next((k, v) for k, v in months.items() if v.written_off_count)
        amount = entry.written_off_usd + Decimal("0.01")
        return {**months, month: replace(entry, written_off_usd=amount)}

    monkeypatch.setattr(records_check, "month_results", one_cent_off)
    [problem] = check_records(store).problems
    assert problem.subject == "Totals"
    assert problem.text.startswith("What was written off in 20")
    assert problem.text.endswith(" is reported as USD 70.02, but the records add up to USD 70.01.")


def test_a_wrong_value_of_the_stock_is_caught(store, monkeypatch):
    monkeypatch.setattr(ItemValues, "current_by_item", lambda self: {})
    [problem] = check_records(store).problems
    assert problem.subject == "Totals"
    assert problem.text == (
        "The estimated value of current stock is reported as USD 0.00, but the records add up to "
        "USD 158.05."
    )


def test_a_sale_missing_from_the_report_is_caught(store, monkeypatch):
    real = InventoryStore.list_sales
    monkeypatch.setattr(InventoryStore, "list_sales", lambda self, **kw: real(self, **kw)[1:])
    problems = check_records(store).problems
    assert ("S000001", "is missing from the sales report.") in {
        (item.subject, item.text) for item in problems
    }


@pytest.mark.parametrize(
    ("sale", "wrong", "text"),
    [
        (
            "S000001",
            {"economics": None},
            "is reported with no result, but its records add up to a realized profit of USD 63.24.",
        ),
        (
            "S000002",
            {"missing_categories": (), "cost_basis": service.CostBasis(Decimal("20.02"))},
            "is reported with a realized profit of USD 24.98, but its records add up to a "
            "provisional profit of USD 24.98.",
        ),
    ],
)
def test_a_wrong_result_is_named_beside_the_right_one(store, monkeypatch, sale, wrong, text):
    _change_the_report(monkeypatch, sale, wrong)
    assert text in [item.text for item in check_records(store).problems if item.subject == sale]


def test_a_sale_that_nobody_recorded_is_caught(store, monkeypatch):
    invented = replace(store.get_sale("S000001"), sale_id="S000099")
    _change_the_report(monkeypatch, "S000001", {"sale": invented})
    problems = {item.subject: item.text for item in check_records(store).problems}
    assert problems["S000099"].endswith("but its records add up to a different sale.")
    assert problems["S000001"] == "is missing from the sales report."


def _change_the_report(monkeypatch, sale, wrong):
    """Let every page show something else for one sale than what its records say."""
    real = records_check.load_sales_report

    def changed(store):
        report = real(store)
        rows = (replace(row, **wrong) if row.sale.sale_id == sale else row for row in report.rows)
        return replace(report, rows=tuple(rows))

    monkeypatch.setattr(records_check, "load_sales_report", changed)


@pytest.mark.parametrize(
    ("shown", "text"),
    [
        (None, "in all realized sales is reported as unknown, but the records add up to USD 64.81"),
        # Nobody knows what Q0003 cost.
        (
            Decimal(0),
            "in all sales without a result is reported as USD 0.00, but the records add up to "
            "unknown",
        ),
    ],
)
def test_a_total_is_unknown_exactly_when_a_part_of_it_is(store, monkeypatch, shown, text):
    real = service._totals
    monkeypatch.setattr(
        service, "_totals", lambda *line: replace(real(*line), item_costs_usd=shown)
    )
    texts = [item.text for item in check_records(store).problems if item.subject == "Totals"]
    assert f"The cost of the items {text}." in texts


@pytest.mark.parametrize(
    ("amount", "text"), [("90.1", "USD 90.10"), ("90.125", "USD 90.125"), ("1234", "USD 1,234.00")]
)
def test_a_difference_below_a_cent_can_be_seen(amount, text):
    assert records_check._money(Fraction(amount)) == text


@pytest.mark.parametrize(
    ("statement", "severity", "subject", "words"),
    [
        (
            "UPDATE inventory_items SET status = 'listed' WHERE inventory_id = 'Q0001'",
            Severity.PROBLEM,
            "Q0001",
            "is listed, but sale S000001 still counts",
        ),
        (
            "DELETE FROM sale_voids",
            Severity.PROBLEM,
            "Q0005",
            "is acquired, but sale S000006 still counts",
        ),
        (
            "UPDATE sale_returns SET cancelled_at = '2026-12-02T00:00:00Z'",
            Severity.PROBLEM,
            "Q0004",
            "has 2 sales that count",
        ),
        (
            "UPDATE inventory_items SET acquired_at = '2026-11-30' WHERE inventory_id = 'Q0001'",
            Severity.PROBLEM,
            "S000001",
            "was sold on 2026-10-31, before the item was bought on 2026-11-30",
        ),
        (
            "UPDATE item_archives SET archived_at = '2026-09-30T12:00:00Z'",
            Severity.PROBLEM,
            "Q0007",
            "left your stock on 2026-09-30, before you bought it on 2026-10-01",
        ),
        (
            "UPDATE sale_returns SET returned_on = '2026-11-01'",
            Severity.PROBLEM,
            "R000001",
            "is dated 2026-11-01, before sale S000004 on 2026-11-03",
        ),
        (
            "UPDATE sale_returns SET returned_on = '2026-12-02'",
            Severity.PROBLEM,
            "S000005",
            "is dated 2026-12-01, but the item was sold as S000004 on 2026-11-03 and had not come "
            "back by then",
        ),
        (
            "UPDATE sale_returns SET sale_internal_id = 5, returned_on = '2026-12-02'",
            Severity.PROBLEM,
            "S000005",
            "is dated 2026-12-01, but the item was sold as S000004 on 2026-11-03 and had not come "
            "back by then",
        ),
        (
            "UPDATE marketplace_listings SET listed_on = '2026-09-30' WHERE listing_id = 'L000001'",
            Severity.NOTICE,
            "L000001",
            "is dated 2026-09-30, before Q0008 was bought on 2026-10-01",
        ),
        (
            "UPDATE listing_offers SET received_on = '2026-09-30'",
            Severity.NOTICE,
            "O000001",
            "is dated 2026-09-30, before Q0008 was bought on 2026-10-01",
        ),
        (
            "UPDATE sales SET buyer_shipping_minor = 11 WHERE sale_id = 'S000001'",
            Severity.PROBLEM,
            "S000001",
            "does not add up",
        ),
        (
            "UPDATE sale_costs SET currency = 'EUR' WHERE cost_id = 'C000001'",
            Severity.PROBLEM,
            "C000001",
            "is in EUR, but sale S000001 is in USD",
        ),
        (
            "UPDATE inventory_items SET status = 'acquired' WHERE inventory_id = 'Q0007'",
            Severity.PROBLEM,
            "Q0007",
            "still has a reason for being archived",
        ),
        (
            "UPDATE inventory_items SET status = 'acquired' WHERE inventory_id = 'Q0008'",
            Severity.PROBLEM,
            "Q0008",
            "is not marked as listed, although listing L000002 on Facebook Marketplace is still",
        ),
        (
            "UPDATE marketplace_listings SET asking_price_cents = 1 WHERE listing_id = 'L000001'",
            Severity.PROBLEM,
            "L000001",
            "another asking price than its last recorded price change",
        ),
        (
            "UPDATE marketplace_listings SET inventory_internal_id = 1 "
            "WHERE listing_id = 'L000001'",
            Severity.NOTICE,
            "Q0001",
            "is sold, but listing L000001 on eBay is still active",
        ),
        (
            "UPDATE offer_id_sequence SET last_value = 0",
            Severity.PROBLEM,
            "Database",
            "The counter for offer ids is at 0, below the highest number in use, 1",
        ),
        (
            "UPDATE prospect_id_sequence SET last_value = 0",
            Severity.PROBLEM,
            "Database",
            "The counter for prospect ids is at 0, below the highest number in use, 1",
        ),
        (
            "UPDATE sale_id_sequence SET last_value = 3",
            Severity.PROBLEM,
            "Database",
            "The counter for sale ids is at 3, below the highest number in use, 7",
        ),
        (
            "UPDATE inventory_items SET status = 'sold' WHERE inventory_id = 'Q0008'",
            Severity.NOTICE,
            "Q0008",
            "marked as sold, but no sale is recorded",
        ),
        (
            "UPDATE inventory_items SET quantity = 3 WHERE inventory_id = 'Q0008'",
            Severity.NOTICE,
            "Q0008",
            "stands for 3 units",
        ),
        (
            "UPDATE inventory_items SET quantity = 3 WHERE inventory_id = 'Q0004'",
            Severity.NOTICE,
            "Q0004",
            "stands for 3 units, but S000005 is the sale of a single item",
        ),
        (
            "UPDATE sale_costs SET amount_minor = amount_minor + 100, "
            "category = category WHERE category = 'refund'",
            Severity.NOTICE,
            "S000004",
            "more refunded than the buyer paid",
        ),
    ],
)
def test_contradicting_records_are_named(store, statement, severity, subject, words):
    tamper(store, statement)
    assert words in found(store)[severity, subject]


def test_books_that_cannot_be_calculated_are_reported_instead_of_failing(store):
    tamper(store, "UPDATE sale_costs SET currency = 'EUR' WHERE cost_id = 'C000001'")
    assert "No profit can be calculated" in found(store)[Severity.PROBLEM, "Reports"]


@pytest.mark.parametrize(
    ("statement", "subject", "words"),
    [
        (
            "UPDATE sales SET sold_at = '2026-11-31T00:00:00Z' WHERE sale_id = 'S000002'",
            "S000002",
            "has a sale date that does not exist: 2026-11-31T00:00:00Z.",
        ),
        (
            "UPDATE sales SET inventory_internal_id = 99 WHERE sale_id = 'S000002'",
            "Database",
            "In sales, 1 entry refers to a record that does not exist.",
        ),
    ],
)
def test_records_no_report_can_read_are_found_without_stopping_the_check(
    store, statement, subject, words
):
    tamper(store, statement)
    tamper(store, "UPDATE inventory_items SET quantity = 3 WHERE inventory_id = 'Q0008'")

    # As in the running web app: it opened the records before they were damaged.
    result = found(InventoryStore(store.path, reuse_schema_check=True, schema_verified=True))

    assert words in result[Severity.PROBLEM, subject]
    assert "No profit can be calculated" in result[Severity.PROBLEM, "Reports"]
    # Everything that does not depend on the broken record is still checked.
    assert "stands for 3 units" in result[Severity.NOTICE, "Q0008"]


def test_a_missing_counter_is_named(store):
    tamper(store, "DELETE FROM sale_id_sequence")
    assert "The counter for sale ids is missing" in found(store)[Severity.PROBLEM, "Database"]


def test_problems_come_before_notices(store):
    tamper(
        store,
        "UPDATE inventory_items SET quantity = 3, status = 'listed' WHERE inventory_id = 'Q0001'",
    )
    severities = [item.severity for item in check_records(store).findings]
    assert severities[0] is Severity.PROBLEM
    assert severities[-1] is Severity.NOTICE


def test_checking_changes_nothing(store):
    before = store.path.read_bytes()
    check_records(store)
    assert store.path.read_bytes() == before


def test_records_that_keep_changing_are_not_judged(store, monkeypatch):
    real = InventoryStore.list_sales

    def change_during_the_check(self, **options):
        tamper(self, "UPDATE inventory_items SET notes = notes || '.' WHERE inventory_id = 'Q0008'")
        return real(self, **options)

    monkeypatch.setattr(InventoryStore, "list_sales", change_during_the_check)
    with pytest.raises(RecordsBusyError):
        check_records(store)
