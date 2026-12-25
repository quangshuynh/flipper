"""Leaving the stock without a sale: when, why, and what it means for the books."""

import sqlite3
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from inventory.archive import archive_item, bring_back, entered_when_it_left
from inventory.costs import CostLedger, PurchaseCosts
from inventory.errors import InventoryValidationError
from inventory.events import ItemHistory
from inventory.intake import NewItem, add_item
from inventory.store import InventoryStore
from reports.portfolio import load_portfolio
from sales.corrections import ReturnFacts, SaleCorrections
from sales.recording import ManualSales, SaleFacts, SellingCosts
from tests.schema_helpers import all_versions, database_at_version

# Still New Year's Eve for an owner in New York.
NOW = datetime(2027, 1, 1, 0, 30, tzinfo=timezone.utc)


@pytest.fixture
def store(tmp_path):
    return InventoryStore(tmp_path / "archive.db", clock=lambda: NOW)


def _buy(store, title="Card", *, price=30000, tax=0, shipping=0, day="2026-12-01"):
    bought = NewItem(title, acquired_on=day, costs=PurchaseCosts(price, True, tax, shipping))
    return add_item(store, bought).inventory_id


def _months(store):
    return load_portfolio(store, {}, today=date(2027, 1, 1)).months


# When


def test_the_day_is_the_one_the_owner_enters(store):
    record = archive_item(store, _buy(store), reason="disposed", left_on="2026-12-31")
    assert record.left_on == "2026-12-31"
    assert [(month.month, month.written_off_usd) for month in _months(store)] == [
        ("2026-12", Decimal("300.00")),
        ("2027-01", Decimal("0")),
    ]
    [event, *_] = ItemHistory(store).list(record.inventory_id)
    assert event.occurred_at == "2027-01-01T00:30:00Z"  # when it was entered stays known
    assert event.summary == "Archived on 2026-12-31: Thrown away or recycled"


def test_without_a_day_it_left_today(store):
    assert archive_item(store, _buy(store), reason="lost").left_on == "2027-01-01"


def test_it_can_leave_on_the_day_it_was_bought(store):
    """The purchase can carry a day that has not begun in UTC, where today comes from."""
    item = _buy(store)
    assert archive_item(store, item, reason="other", left_on="2026-12-01").left_on == "2026-12-01"
    ahead = _buy(store, "Bought this evening", day="2027-01-02")
    assert archive_item(store, ahead, reason="split").left_on == "2027-01-02"


def test_the_note_has_a_longest_length(store):
    item = _buy(store)
    assert archive_item(store, item, reason="other", note="x" * 500).archive_note == "x" * 500
    with pytest.raises(InventoryValidationError, match="note must be at most 500 characters"):
        archive_item(store, item, reason="other", note="x" * 501)


def test_a_correction_keeps_what_it_does_not_name(store):
    item = _buy(store)
    archive_item(store, item, reason="lost", note="In the post", left_on="2026-12-20")
    record = archive_item(store, item, reason="disposed")
    assert (record.archive_reason, record.archive_note, record.left_on) == (
        "disposed",
        "In the post",
        "2026-12-20",
    )
    record = archive_item(store, item, reason="disposed", left_on="2026-12-21", note="")
    assert (record.archive_note, record.left_on) == ("", "2026-12-21")
    [event, *_] = ItemHistory(store).list(item)
    assert event.changes["archived_on"] == ("2026-12-20", "2026-12-21")


@pytest.mark.parametrize(
    ("day", "message"),
    [
        ("2027-01-03", "the day it left your stock cannot be in the future"),
        ("26-12-31", "the day it left your stock must be a date such as 2026-09-01"),
        (
            "2026-11-30",
            "Q0001 cannot have left your stock on 2026-11-30, because you bought it on "
            "2026-12-01; correct one of the two dates",
        ),
    ],
)
def test_an_impossible_day_is_refused(store, day, message):
    item = _buy(store)
    with pytest.raises(InventoryValidationError) as refused:
        archive_item(store, item, reason="lost", left_on=day)
    assert str(refused.value) == message
    assert store.get(item).status == "acquired"


def test_an_item_that_came_back_cannot_have_left_before(store):
    item = _buy(store)
    sale = ManualSales(store).record(item, SaleFacts("eBay", "2026-12-10", 40000, 0))
    SaleCorrections(store).record_return(sale.sale_id, ReturnFacts("2026-12-20", 40000, 0, 0))
    with pytest.raises(InventoryValidationError) as refused:
        archive_item(store, item, reason="disposed", left_on="2026-12-19")
    assert str(refused.value) == (
        "Q0001 cannot have left your stock on 2026-12-19, because it came back from S000001 on "
        "2026-12-20; correct one of the two dates"
    )
    assert archive_item(store, item, reason="disposed", left_on="2026-12-20").status == "archived"


def test_it_cannot_have_been_bought_after_it_left(store):
    item = _buy(store)
    archive_item(store, item, reason="lost", left_on="2026-12-20")
    with pytest.raises(InventoryValidationError) as refused:
        store.update(item, acquired_at="2026-12-21")
    assert str(refused.value) == (
        "Q0001 left your stock on 2026-12-20, so it cannot have been bought on 2026-12-21; "
        "correct one of the two dates"
    )
    assert store.update(item, acquired_at="2026-12-20").acquired_at == "2026-12-20"


# Sent back to the seller


def test_what_the_seller_does_not_refund_is_lost(store):
    item = _buy(store, tax=1640)
    record = archive_item(
        store, item, reason="sent_back", refund="300", left_on="2026-12-30", note="Coil whine"
    )
    assert record.cost_basis.recorded == Decimal("16.40")
    [refund] = CostLedger(store).list_expenses(item)
    assert (refund.category, refund.amount_cents, refund.incurred_on) == (
        "seller_refund",
        30000,
        "2026-12-30",
    )
    assert _months(store)[0].written_off_usd == Decimal("16.40")
    summaries = [event.summary for event in ItemHistory(store).list(item)]
    assert summaries[:2] == [
        "Archived on 2026-12-30: Sent back to the seller",
        "E000001: Refund from the seller USD 300.00 on 2026-12-30",
    ]


@pytest.mark.parametrize("refund", [None, ""])
def test_sending_back_needs_to_know_the_refund(store, refund):
    item = _buy(store)
    with pytest.raises(InventoryValidationError) as refused:
        archive_item(store, item, reason="sent_back", refund=refund)
    assert str(refused.value) == "enter what the seller paid back, or 0 if nothing came back"
    assert store.get(item).status == "acquired"


def test_a_refund_of_nothing_is_an_answer(store):
    item = _buy(store)
    assert archive_item(store, item, reason="sent_back", refund="0").status == "archived"
    assert CostLedger(store).list_expenses(item) == []


def test_a_refund_that_is_already_recorded_is_not_asked_for_again(store):
    item = _buy(store)
    ledger = CostLedger(store)
    ledger.add_expense(item, category="seller_refund", amount="300", incurred_on="2026-12-20")
    record = archive_item(store, item, reason="sent_back")
    assert record.cost_basis.recorded == 0
    assert len(ledger.list_expenses(item)) == 1

    other = _buy(store)
    ledger.add_expense(other, category="seller_refund", amount="300", incurred_on="2026-12-20")
    ledger.void_expense("E000002")
    with pytest.raises(InventoryValidationError, match="what the seller paid back"):
        archive_item(store, other, reason="sent_back")
    archive_item(store, other, reason="sent_back", refund="0")
    record = archive_item(store, other, reason="sent_back", left_on="2026-12-24")
    assert record.left_on == "2026-12-24"  # and "nothing" stays the answer


def test_a_seller_can_also_pay_back_what_was_lost_or_thrown_away(store):
    record = archive_item(store, _buy(store), reason="lost", refund="250")
    assert record.cost_basis.recorded == Decimal("50.00")


def test_what_sending_it_back_cost_is_lost_as_well(store):
    item = _buy(store)
    record = archive_item(
        store, item, reason="sent_back", refund="300", return_shipping="16.40", left_on="2026-12-30"
    )
    assert record.cost_basis.recorded == Decimal("16.40")
    _refund, label = CostLedger(store).list_expenses(item)
    assert (label.category, label.amount_cents, label.incurred_on, label.note) == (
        "other",
        1640,
        "2026-12-30",
        "Sending it back to the seller",
    )


def test_the_same_refund_is_not_recorded_twice(store):
    item = _buy(store)
    archive_item(store, item, reason="sent_back", refund="300")
    for again in ({"refund": "300"}, {"return_shipping": "5"}):
        with pytest.raises(InventoryValidationError) as refused:
            archive_item(store, item, reason="sent_back", **again)
        assert str(refused.value) == (
            "Q0001 was sent back already; correct what was refunded among its costs"
        )
    assert len(CostLedger(store).list_expenses(item)) == 1


def test_a_refused_refund_records_nothing(store):
    item = _buy(store)
    with pytest.raises(InventoryValidationError, match="refund from the seller must be a dollar"):
        archive_item(store, item, reason="sent_back", refund="all of it")
    assert (store.get(item).status, CostLedger(store).list_expenses(item)) == ("acquired", [])


def test_a_refund_stays_recorded_when_the_item_is_brought_back(store):
    item = _buy(store)
    archive_item(store, item, reason="sent_back", refund="300")
    assert bring_back(store, item).cost_basis.recorded == 0


REFUND = "USD 250.00 from the seller (E000001)"
LABEL = "USD 20.00 for sending it back (E000002)"


@pytest.mark.parametrize(
    ("again", "message"),
    [
        (
            {"refund": "250", "return_shipping": "20"},
            f"{REFUND} and {LABEL} still count; leave both amounts out",
        ),
        ({"refund": "260"}, f"{REFUND} still counts; leave that amount out"),
        ({"refund": "0"}, f"{REFUND} still counts; leave that amount out"),
        ({"return_shipping": "20"}, f"{LABEL} still counts; leave that amount out"),
    ],
)
@pytest.mark.parametrize("in_between", ["brought back", "called lost"])
def test_what_was_entered_when_it_left_before_counts_once(store, in_between, again, message):
    item = _buy(store)
    archive_item(store, item, reason="sent_back", refund="250", return_shipping="20")
    if in_between == "brought back":
        bring_back(store, item)
    else:
        archive_item(store, item, reason="lost")
    with pytest.raises(InventoryValidationError) as refused:
        archive_item(store, item, reason="sent_back", **again)
    assert str(refused.value) == (
        f"Q0001 left your stock before, and {message}, or void what no longer applies among its "
        "costs first"
    )
    assert len(CostLedger(store).list_expenses(item)) == 2

    # What stands is not asked for either.
    record = archive_item(store, item, reason="sent_back", left_on="2026-12-30")
    assert (record.archive_reason, record.cost_basis.recorded) == ("sent_back", Decimal("70.00"))


def test_a_refund_that_was_never_paid_can_be_voided_and_entered_anew(store):
    item = _buy(store)
    archive_item(store, item, reason="sent_back", refund="250", return_shipping="20")
    bring_back(store, item)
    CostLedger(store).void_expense("E000001")
    assert [cost.expense_id for cost in entered_when_it_left(store, item)] == ["E000002"]
    with pytest.raises(InventoryValidationError, match="enter what the seller paid back"):
        archive_item(store, item, reason="sent_back")
    assert archive_item(store, item, reason="sent_back", refund="300").cost_basis.recorded == 20


def test_a_part_that_was_refunded_earlier_can_be_followed_by_the_rest(store):
    item = _buy(store)
    refund = {"category": "seller_refund", "amount": "40", "incurred_on": "2026-12-20"}
    CostLedger(store).add_expense(item, **refund)
    assert entered_when_it_left(store, item) == []
    record = archive_item(store, item, reason="sent_back", refund="260")
    assert record.cost_basis.recorded == 0
    assert len(entered_when_it_left(store, item)) == 2


# What leaves the totals without a result


def test_what_left_without_a_sale_or_a_loss_is_named(store):
    for reason, price in (
        ("split", 30000),
        ("kept", 2500),
        ("kept", None),
        ("entered_in_error", 9900),
        ("lost", 1000),
    ):
        archive_item(store, _buy(store, price=price, tax=None), reason=reason)
    store.transition_status(_buy(store, price=700), "archived")  # as in an older version
    ManualSales(store).record(
        _buy(store), SaleFacts("eBay", "2026-12-10", 40000, 0), SellingCosts(0, 0, True)
    )
    left = load_portfolio(store, {}, today=date(2027, 1, 1)).set_aside
    assert [
        (part.reason, part.item_count, part.cost_usd, part.with_unknown_costs, part.without_price)
        for part in left
    ] == [
        ("kept", 2, Decimal("25.00"), 1, 1),
        ("split", 1, Decimal("300.00"), 1, 0),
        (None, 1, Decimal("7.00"), 0, 0),
    ]


# Upgrading


def test_items_that_were_archived_before_keep_their_reason(tmp_path, monkeypatch):
    path = database_at_version(tmp_path / "older.db", 24, monkeypatch)
    connection = sqlite3.connect(path)
    connection.execute(
        """INSERT INTO inventory_items (inventory_id, title, status, quantity, created_at)
        VALUES ('Q0001', 'Old drive', 'archived', 1, '2026-10-01T10:00:00Z')"""
    )
    connection.execute("UPDATE inventory_id_sequence SET last_value = 1")
    connection.execute(
        "INSERT INTO item_archives VALUES (1, '2026-11-05T23:15:00Z', 'disposed', 'Clicking')"
    )
    connection.commit()
    connection.close()

    record = InventoryStore(path).get("Q0001")
    assert (record.archive_reason, record.archive_note, record.left_on) == (
        "disposed",
        "Clicking",
        "2026-11-05",
    )
    assert archive_item(InventoryStore(path), "Q0001", reason="sent_back", refund="0")
    connection = sqlite3.connect(path)
    versions = connection.execute("SELECT version FROM schema_migrations ORDER BY version")
    assert versions.fetchall() == all_versions()
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        connection.execute("UPDATE item_archives SET reason = 'given away'")
    connection.close()
