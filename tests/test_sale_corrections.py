import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from inventory.archive import archive_item, bring_back
from inventory.costs import CostLedger, PurchaseCosts
from inventory.errors import InventoryValidationError
from inventory.events import ItemHistory
from inventory.store import InventoryStore, SaleCostValidationError, SaleImportError
from marketplace.listings import MarketplaceListings
from reports.csv_export import export_sales_csv
from reports.records_check import check_records
from reports.service import (
    ProfitState,
    historical_insights,
    inventory_report,
    load_sale_row,
    load_sales_report,
    sales_totals,
)
from sales.bounds import Bound
from sales.corrections import (
    ReturnFacts,
    ReturnNotFoundError,
    SaleCorrections,
    parse_return_facts,
)
from sales.recording import (
    ManualSales,
    SaleFacts,
    SellingCosts,
    add_selling_costs,
    facts_of,
    parse_sale_facts,
    parse_selling_costs,
)

ALL_REVIEWED = frozenset({"fees", "shipping", "refunds", "adjustments"})
LOCAL = SaleFacts("Local sale", "2026-11-20", 42000, 0)
SHIPPED = SaleFacts("Facebook Marketplace", "2026-11-20", 42000, 1500)


@pytest.fixture
def store(tmp_path):
    store = InventoryStore(tmp_path / "inventory.db")
    store.add(
        title="Example RTX 4080",
        source="Example seller",
        acquired_at="2026-11-01",
        acquisition_cost="300.00",
    )
    return store


def confirmed(store, sale):
    return store.list_reconciliation_confirmations().get(sale.internal_id, frozenset())


def import_ebay(store, *, inventory_id="Q0001", order="12-34567-89012", currency="USD", day=20):
    return store.import_sale(
        inventory_id=inventory_id,
        marketplace="eBay",
        external_order_id=order,
        external_line_item_id="1001",
        marketplace_sku=inventory_id,
        quantity=1,
        gross_amount=Decimal("400"),
        currency=currency,
        sold_at=datetime(2026, 11, day, 18, tzinfo=timezone.utc),
    )


def sell_and_take_back(store, sold_on, returned_on):
    sale = ManualSales(store).record("Q0001", replace(LOCAL, sold_on=sold_on))
    return SaleCorrections(store).record_return(sale.sale_id, ReturnFacts(returned_on, 0, 0, 0))


# Recording by hand


def test_a_local_cash_sale_is_final_when_every_cost_is_answered(store):
    costs = parse_selling_costs({"fees": "0", "shipping_cost": "0", "nothing_else": "yes"})
    facts = parse_sale_facts(
        {"marketplace": "local", "sold_on": "2026-11-20", "price": "$420", "buyer_shipping": "0"}
    )
    sale = ManualSales(store).record("q0001", facts, costs)

    row = load_sale_row(store, sale)
    item = store.get("Q0001")
    assert (sale.sale_id, sale.marketplace, sale.is_manual) == ("S000001", "Local sale", True)
    assert (item.status, item.sold_at, item.listed_at) == ("sold", "2026-11-20T12:00:00Z", None)
    assert store.list_sale_costs("S000001") == []
    assert row.profit_state is ProfitState.REALIZED
    assert row.realized_profit == Decimal("120")
    assert row.days_held == 19


def test_blank_costs_stay_unknown_and_are_named(store):
    costs = parse_selling_costs({"fees": "", "shipping_cost": "14.85"})
    sale = ManualSales(store).record("Q0001", SHIPPED, costs)

    row = load_sale_row(store, sale)
    assert sale.gross_amount == Decimal("435")
    assert (sale.item_revenue, sale.buyer_shipping) == (Decimal("420"), Decimal("15"))
    assert row.profit_state is ProfitState.PROVISIONAL
    assert row.unknown_costs == ("marketplace fees", "refunds", "other costs and credits")
    assert row.economics.recorded_profit == Decimal("120.15")


def test_buyer_shipping_has_to_be_answered(store):
    fields = {"marketplace": "ebay", "sold_on": "2026-11-20", "price": "10", "buyer_shipping": " "}
    with pytest.raises(InventoryValidationError, match="enter 0 if there was none"):
        parse_sale_facts(fields)


@pytest.mark.parametrize(
    ("facts", "message"),
    [
        (SaleFacts("Local sale", "2026-10-31", 42000, 0), "before Q0001 was bought on 2026-11-01"),
        (None, "is archived; bring it back"),
    ],
)
def test_a_sale_that_cannot_be_right_changes_nothing(store, facts, message):
    if facts is None:
        archive_item(store, "Q0001", reason="kept")
        facts = LOCAL
    before = store.get("Q0001")
    with pytest.raises(InventoryValidationError, match=message):
        ManualSales(store).record("Q0001", facts)
    assert store.get("Q0001") == before
    assert store.list_sales(include_voided=True) == []


def test_an_item_can_be_sold_on_the_day_it_was_bought(store):
    ManualSales(store).record("Q0001", replace(LOCAL, sold_on="2026-11-01"))
    assert store.get("Q0001").sold_at == "2026-11-01T12:00:00Z"


@pytest.mark.parametrize(
    ("wrong", "message"),
    [
        ({"marketplace": " "}, "marketplace is required"),
        ({"marketplace": "x" * 61}, "marketplace must be at most 60 characters"),
        ({"note": "x" * 501}, "note must be at most 500 characters"),
    ],
)
def test_the_words_of_a_sale_have_a_limit(wrong, message):
    right = {
        "marketplace": "x" * 60,
        "sold_on": "2026-11-20",
        "price": "420",
        "buyer_shipping": "0",
        "note": "x" * 500,
    }
    facts = parse_sale_facts(right)
    assert (len(facts.marketplace), len(facts.note)) == (60, 500)
    with pytest.raises(InventoryValidationError, match=message):
        parse_sale_facts(right | wrong)


def test_an_item_cannot_have_been_bought_after_it_was_sold(store):
    sale = ManualSales(store).record("Q0001", LOCAL)
    message = "Q0001 was sold on 2026-11-20 as S000001, so it cannot have been bought on 2026-11-21"
    with pytest.raises(InventoryValidationError, match=message):
        store.update("Q0001", acquired_at="2026-11-21")
    assert store.get("Q0001").acquired_at == "2026-11-01"
    assert store.update("Q0001", acquired_at="2026-11-20").acquired_at == "2026-11-20"

    SaleCorrections(store).void(sale.sale_id)
    assert store.update("Q0001", acquired_at="2026-11-21").acquired_at == "2026-11-21"
    with pytest.raises(InventoryValidationError, match="before Q0001 was bought on 2026-11-21"):
        SaleCorrections(store).restore(sale.sale_id)
    assert store.get_sale(sale.sale_id).voided


def test_a_sale_that_was_returned_still_happened_after_the_purchase(store):
    sale = ManualSales(store).record("Q0001", LOCAL)
    SaleCorrections(store).record_return(sale.sale_id, ReturnFacts("2026-11-28", 42000))
    with pytest.raises(InventoryValidationError, match="sold on 2026-11-20 as S000001"):
        store.update("Q0001", acquired_at="2026-11-25")


def test_an_item_whose_dates_already_disagree_can_still_be_edited(store):
    ManualSales(store).record("Q0001", LOCAL)
    with store.transaction() as connection:  # as older versions allowed
        connection.execute("UPDATE inventory_items SET acquired_at = '2026-12-01'")
    assert store.update("Q0001", title="RTX 4080").title == "RTX 4080"
    assert store.update("Q0001", acquired_at="2026-11-02").acquired_at == "2026-11-02"


def test_one_item_has_one_open_sale(store):
    ManualSales(store).record("Q0001", LOCAL)
    with pytest.raises(InventoryValidationError, match="already has sale S000001"):
        ManualSales(store).record("Q0001", LOCAL)
    with pytest.raises(SaleImportError, match="already sold as S000001"):
        import_ebay(store)
    with pytest.raises(InventoryValidationError, match="void that sale"):
        store.transition_status("Q0001", "listed")


def test_a_lot_has_to_be_split_before_it_is_sold(store):
    store.update("Q0001", quantity=2)
    with pytest.raises(InventoryValidationError, match="stands for 2 units"):
        ManualSales(store).record("Q0001", LOCAL)


def test_an_item_marked_sold_without_proceeds_can_get_its_sale(store):
    store.transition_status("Q0001", "listed")
    store.transition_status("Q0001", "sold")
    ManualSales(store).record("Q0001", LOCAL)
    assert store.get("Q0001").sold_at == "2026-11-20T12:00:00Z"


def test_editing_a_manual_sale_moves_the_dates_and_keeps_both_values(store):
    manual = ManualSales(store)
    sale = manual.record("Q0001", SHIPPED, SellingCosts(5000, 1485, True))
    changed = SaleFacts("eBay", "2026-11-22", 41000, 0, "Buyer collected it after all")

    edited = manual.edit(sale.sale_id, changed)

    assert facts_of(edited) == changed
    assert store.get("Q0001").sold_at == "2026-11-22T12:00:00Z"
    assert load_sale_row(store, edited).realized_profit == Decimal("45.15")
    event = ItemHistory(store).list("Q0001")[0]
    assert event.kind == "sale_edited"
    assert event.changes["price_cents"] == (42000, 41000)
    assert event.changes["sold_on"] == ("2026-11-20", "2026-11-22")
    # Saving the same facts again is not a change.
    manual.edit(sale.sale_id, changed)
    assert ItemHistory(store).list("Q0001")[0].event_id == event.event_id


def test_an_edited_sale_stays_between_the_purchase_and_the_return(store):
    manual = ManualSales(store)
    sale = manual.record("Q0001", LOCAL)
    SaleCorrections(store).record_return(sale.sale_id, ReturnFacts("2026-11-28"))
    for day, message in (
        ("2026-10-31", "sale date 2026-10-31 is before Q0001 was bought on 2026-11-01"),
        ("2026-11-29", "sale date 2026-11-29 is after the return on 2026-11-28"),
    ):
        with pytest.raises(InventoryValidationError, match=message):
            manual.edit(sale.sale_id, replace(LOCAL, sold_on=day))
    assert store.get_sale(sale.sale_id).sold_on == "2026-11-20"
    assert manual.edit(sale.sale_id, replace(LOCAL, sold_on="2026-11-28")).sold_on == "2026-11-28"


def test_an_item_is_not_sold_again_before_it_came_back(store):
    sell_and_take_back(store, "2026-11-20", "2026-11-28")
    manual = ManualSales(store)
    for day in ("2026-11-10", "2026-11-20", "2026-11-27"):
        with pytest.raises(InventoryValidationError) as refused:
            manual.record("Q0001", replace(LOCAL, sold_on=day))
        assert str(refused.value) == (
            f"Q0001 came back from S000001 on 2026-11-28, so it cannot have been sold on {day}; "
            "correct one of the two dates"
        )
    again = manual.record("Q0001", replace(LOCAL, sold_on="2026-11-28"))
    with pytest.raises(InventoryValidationError, match="^Q0001 came back from S000001 on"):
        manual.edit(again.sale_id, replace(LOCAL, sold_on="2026-11-27"))
    # The first sale is not in the way of the second one, and neither is a voided one.
    assert manual.edit("S000001", replace(LOCAL, sold_on="2026-11-21")).sold_on == "2026-11-21"
    SaleCorrections(store).record_return(again.sale_id, ReturnFacts("2026-11-30", 0, 0, 0))
    with pytest.raises(InventoryValidationError, match="^Q0001 came back from S000001 on"):
        manual.edit(again.sale_id, replace(LOCAL, sold_on="2026-11-27"))


def test_an_order_from_before_the_item_came_back_is_no_new_sale(store):
    """The owner entered the sale and its return by hand, and eBay still knows the order."""
    sell_and_take_back(store, "2026-11-20", "2026-11-28")
    with pytest.raises(SaleImportError) as refused:
        import_ebay(store)
    assert str(refused.value) == (
        "Q0001 was already sold as S000001 and came back on 2026-11-28, so this order from "
        "2026-11-20 is no new sale"
    )
    assert (store.get("Q0001").status, len(store.list_sales())) == ("acquired", 1)
    sale, created = import_ebay(store, day=28)
    assert (sale.sale_id, created, store.get("Q0001").status) == ("S000002", True, "sold")


def test_dates_that_disagree_already_do_not_stop_another_correction(store):
    manual, corrections = ManualSales(store), SaleCorrections(store)
    first = sell_and_take_back(store, "2026-11-10", "2026-11-12")
    sell_and_take_back(store, "2026-11-20", "2026-11-28")
    corrections.cancel_return(first.return_id)  # in order to enter it anew
    lower = replace(LOCAL, sold_on="2026-11-11", price_cents=40000)
    assert manual.edit("S000001", lower).sold_on == "2026-11-11"
    with pytest.raises(InventoryValidationError) as refused:
        corrections.record_return("S000001", ReturnFacts("2026-11-21", 0, 0, 0))
    assert str(refused.value) == (
        "Q0001 was sold again as S000002 on 2026-11-20, so it cannot have come back on "
        "2026-11-21; correct one of the two dates"
    )
    corrections.record_return("S000001", ReturnFacts("2026-11-20", 0, 0, 0))
    assert check_records(store).ok


def test_what_was_taken_out_of_a_note_is_gone(store):
    """A note can be corrected and the history cannot, so the history never repeats one."""
    manual = ManualSales(store)
    typed = replace(LOCAL, note="Pat Example, 5 Elm Street")
    sale = manual.record("Q0001", typed)
    manual.edit(sale.sale_id, replace(typed, price_cents=41000, note="Paid by Pat Example"))
    manual.edit(sale.sale_id, replace(typed, price_cents=41000, note=""))

    cleared, corrected = ItemHistory(store).list("Q0001")[:2]
    assert corrected.summary == "S000001: edited price, note"
    assert corrected.changes == {"price_cents": (42000, 41000)}
    assert (cleared.summary, cleared.changes) == ("S000001: edited note", {})
    with closing(sqlite3.connect(store.path)) as connection:
        assert "Pat Example" not in "\n".join(connection.iterdump())


def test_imported_facts_cannot_be_edited(store):
    sale, _ = import_ebay(store)
    with pytest.raises(InventoryValidationError, match="was imported"):
        ManualSales(store).edit(sale.sale_id, LOCAL)


# Voiding


def test_voiding_and_restoring_brings_everything_back(store):
    sale = ManualSales(store).record("Q0001", SHIPPED, SellingCosts(5000, 1485, True))
    before = load_sale_row(store, sale)
    corrections = SaleCorrections(store)

    voided = corrections.void(sale.sale_id, reason="Buyer never showed up")
    assert (voided.voided, voided.void_reason) == (True, "Buyer never showed up")
    assert (store.get("Q0001").status, store.get("Q0001").sold_at) == ("acquired", None)
    assert store.list_sales() == []
    assert [row.sale_id for row in store.list_sales(include_voided=True)] == ["S000001"]
    assert load_sales_report(store).rows == ()
    assert b"S000001" not in export_sales_csv(store)
    with pytest.raises(InventoryValidationError, match="already voided"):
        corrections.void(sale.sale_id)
    with pytest.raises(SaleCostValidationError, match="is voided"):
        store.add_sale_cost(sale.sale_id, category="refund", amount=Decimal("1"))

    restored = corrections.restore(sale.sale_id)
    assert load_sale_row(store, restored) == before
    assert store.get("Q0001").status == "sold"


def test_the_history_tells_when_a_sale_was_recorded_voided_and_restored(store):
    sale = ManualSales(store).record("Q0001", SHIPPED)
    corrections = SaleCorrections(store)
    # The reason can name the buyer. It stands with the sale and goes when the sale is restored.
    assert corrections.void(sale.sale_id, reason="J. Doe never paid").void_reason
    assert corrections.restore(sale.sale_id).void_reason == ""
    corrections.void(sale.sale_id)

    told = ItemHistory(store).list("Q0001")
    assert [(event.kind, event.summary, event.changes) for event in told[:4]] == [
        ("sale_voided", "Sale S000001 voided", {"status": ("sold", "acquired")}),
        ("sale_restored", "Sale S000001 restored", {"status": ("acquired", "sold")}),
        ("sale_voided", "Sale S000001 voided", {"status": ("sold", "acquired")}),
        (
            "sale_recorded",
            "Sale S000001 recorded: USD 435.00 on Facebook Marketplace, sold 2026-11-20",
            {"status": ("acquired", "sold")},
        ),
    ]
    assert {event.subject_id for event in told[:4]} == {"S000001"}


def test_the_listing_that_a_sale_ended_follows_the_sale(store):
    listings = MarketplaceListings(store)
    listing = listings.start(
        "Q0001", platform="facebook", asking_price="430", listed_on="2026-11-05"
    )

    def ended():
        [found] = listings.list("Q0001")
        return found.ended_on

    sale = ManualSales(store).record("Q0001", SHIPPED, listing_id=listing.listing_id)
    corrections = SaleCorrections(store)
    assert ended() == "2026-11-20"
    corrections.void(sale.sale_id)
    assert ended() is None
    corrections.restore(sale.sale_id)
    assert ended() == "2026-11-20"


def test_a_voided_sale_cannot_come_back_over_a_newer_one(store):
    first = ManualSales(store).record("Q0001", LOCAL)
    corrections = SaleCorrections(store)
    corrections.void(first.sale_id)
    second = ManualSales(store).record("Q0001", LOCAL)
    assert second.sale_id == "S000002"
    with pytest.raises(InventoryValidationError, match="since been sold as S000002"):
        corrections.restore(first.sale_id)


def test_a_voided_sale_cannot_come_back_from_before_a_return(store):
    first = ManualSales(store).record("Q0001", LOCAL)
    SaleCorrections(store).void(first.sale_id)
    sell_and_take_back(store, "2026-11-18", "2026-11-28")
    with pytest.raises(
        InventoryValidationError, match="^Q0001 came back from S000002 on 2026-11-28"
    ):
        SaleCorrections(store).restore(first.sale_id)
    assert store.get_sale(first.sale_id).voided


def test_a_voided_sale_cannot_come_back_for_an_archived_item(store):
    sale = ManualSales(store).record("Q0001", LOCAL)
    corrections = SaleCorrections(store)
    corrections.void(sale.sale_id)
    archive_item(store, "Q0001", reason="kept")
    with pytest.raises(InventoryValidationError, match="Q0001 is archived; bring it back"):
        corrections.restore(sale.sale_id)
    assert (store.get_sale(sale.sale_id).voided, store.get("Q0001").status) == (True, "archived")


def test_a_voided_sale_is_not_edited(store):
    sale = ManualSales(store).record("Q0001", LOCAL)
    SaleCorrections(store).void(sale.sale_id)
    with pytest.raises(InventoryValidationError, match="S000001 is voided; restore it before"):
        ManualSales(store).edit(sale.sale_id, replace(LOCAL, price_cents=41000))
    assert facts_of(store.get_sale(sale.sale_id)) == LOCAL


def test_a_voided_import_is_not_imported_again_silently(store):
    sale, _ = import_ebay(store)
    SaleCorrections(store).void(sale.sale_id)
    with pytest.raises(SaleImportError, match="restore that sale instead"):
        import_ebay(store)
    assert store.list_sales() == []


def test_a_listed_item_is_listed_again_after_a_void(store):
    store.transition_status("Q0001", "listed")
    sale = ManualSales(store).record("Q0001", LOCAL)
    SaleCorrections(store).void(sale.sale_id)
    assert store.get("Q0001").status == "listed"


def test_a_void_lists_an_item_that_is_online_since_its_return(store):
    """The return that brought the item back was canceled, but its new listing is still there."""
    sale = ManualSales(store).record("Q0001", LOCAL)
    corrections = SaleCorrections(store)
    returned = corrections.record_return(sale.sale_id, ReturnFacts("2026-11-28"))
    MarketplaceListings(store).start(
        "Q0001", platform="ebay", asking_price="400", listed_on="2026-11-29"
    )
    corrections.cancel_return(returned.return_id)
    corrections.void(sale.sale_id)
    item = store.get("Q0001")
    assert (item.status, item.listed_at) == ("listed", "2026-11-29T12:00:00Z")
    assert check_records(store).ok


def test_a_void_does_not_list_an_item_that_was_taken_offline(store):
    """It was listed on one marketplace and sold elsewhere, and the listing ended after that."""
    listings = MarketplaceListings(store)
    listing = listings.start("Q0001", platform="ebay", asking_price="430", listed_on="2026-11-10")
    sale = ManualSales(store).record("Q0001", LOCAL)
    listings.end(listing.listing_id, reason="removed", ended_on="2026-11-21")
    SaleCorrections(store).void(sale.sale_id)
    assert (store.get("Q0001").status, store.get("Q0001").listed_at) == ("acquired", None)


# Returns


def test_a_full_return_costs_only_what_was_really_lost(store):
    sale = ManualSales(store).record("Q0001", SHIPPED, SellingCosts(5976, 1485, True))
    facts = ReturnFacts("2026-11-28", 43500, 5936, 1610, "Buyer changed their mind")

    record = SaleCorrections(store).record_return(sale.sale_id, facts)

    item = store.get("Q0001")
    returned = store.get_sale(sale.sale_id)
    row = load_sale_row(store, returned)
    assert (record.return_id, record.active, returned.return_id) == ("R000001", True, "R000001")
    assert (item.status, item.sold_at, item.listed_at) == ("acquired", None, None)
    # 435.00 in, 435.00 back out; 0.40 of fees, both labels, and none of the 300.00 it cost.
    assert row.realized_profit == Decimal("-31.35")
    assert row.acquisition_cost_usd == Decimal(0)
    assert (row.roi, row.days_held) == (None, None)

    report = load_sales_report(store)
    insights = historical_insights(store).overall
    stock = inventory_report(store.list(), store.list_sales(), today=item_day("2026-12-01"))
    [totals] = sales_totals(report.rows)
    assert (totals.state, totals.profit) == (ProfitState.REALIZED, Decimal("-31.35"))
    assert report.average_days_held is None
    assert (insights.completed_count, insights.returned_count) == (0, 1)
    assert insights.total_realized_profit_usd == insights.returned_result_usd == Decimal("-31.35")
    assert insights.median_realized_profit_usd is None
    assert stock.active_capital_usd == Decimal("300")
    assert stock.rows[0].linked_sale_id is None


def test_a_return_has_no_result_until_its_refund_is_known(store):
    known = SellingCosts(5976, 1485, True, refund_cents=1500)  # it kept a scratch at first
    sale = ManualSales(store).record("Q0001", SHIPPED, known)
    SaleCorrections(store).record_return(
        sale.sale_id, ReturnFacts("2026-11-28", None, 5936, 1610, "Then it stopped working")
    )

    row = load_sale_row(store, store.get_sale(sale.sale_id))
    assert (row.awaits_refund, row.unknown_costs) == (True, ("refunds",))
    assert (row.profit_state, row.economics, row.margin) == (ProfitState.UNAVAILABLE, None, None)
    # The check of the books works this out on its own, and the export gives the reason.
    assert check_records(store).problems == ()
    assert ",unavailable: refund unknown," in export_sales_csv(store).decode()

    add_selling_costs(store, sale.sale_id, SellingCosts(refund_cents=42000), on_top=True)
    row = load_sale_row(store, store.get_sale(sale.sale_id))
    assert (row.awaits_refund, row.realized_profit) == (False, Decimal("-31.35"))
    assert check_records(store).problems == ()


@pytest.mark.parametrize("last_part, state", [("419.99", "unavailable"), ("420", "provisional")])
def test_a_refund_of_the_whole_payment_settles_a_return_without_a_review(store, last_part, state):
    """An imported refund is not reviewed, but there is nothing left that could be paid back."""
    sale = ManualSales(store).record("Q0001", SHIPPED, SellingCosts(5976, 1485, False, 1500))
    SaleCorrections(store).record_return(sale.sale_id, ReturnFacts("2026-11-28", None, 5936, 1610))
    store.add_sale_cost(sale.sale_id, category="refund", amount=Decimal(last_part))

    row = load_sale_row(store, store.get_sale(sale.sale_id))
    assert (row.profit_state, row.awaits_refund) == (ProfitState(state), state == "unavailable")
    assert check_records(store).problems == ()


def test_a_refund_that_was_taken_back_is_no_refund(store):
    """Nobody has reviewed these entries, so what they come to decides."""
    sale = ManualSales(store).record("Q0001", SHIPPED, SellingCosts(0, 1485))
    SaleCorrections(store).record_return(sale.sale_id, ReturnFacts("2026-11-28", None, 0, 0))

    def add(amount, effect):
        store.add_sale_cost(
            sale.sale_id, category="refund", amount=Decimal(amount), effect=effect, confirm=False
        )
        assert check_records(store).findings == ()
        return load_sale_row(store, store.get_sale(sale.sale_id)).awaits_refund

    assert add("435", "reduce") is False
    assert add("20", "increase") is True
    assert add("20", "reduce") is False


def test_a_fee_of_a_few_cents_can_come_back_too(store):
    sale = ManualSales(store).record("Q0001", SHIPPED, SellingCosts(40, 1485, True))
    SaleCorrections(store).record_return(sale.sale_id, ReturnFacts("2026-11-28", 43500, None, 0))
    row = load_sale_row(store, store.get_sale(sale.sale_id))
    assert (row.missing_categories, row.awaits_fees, row.bound) == (("fees",), True, Bound.OPEN)


def test_a_return_does_not_ask_for_a_refund_that_was_paid_in_full_before(store):
    known = SellingCosts(5976, 1485, True, refund_cents=43500)
    sale = ManualSales(store).record("Q0001", SHIPPED, known)
    SaleCorrections(store).record_return(sale.sale_id, ReturnFacts("2026-11-28", None, 5936, 1610))
    row = load_sale_row(store, store.get_sale(sale.sale_id))
    assert (row.unknown_costs, row.realized_profit) == ((), Decimal("-31.35"))


def test_where_no_fee_was_charged_none_can_come_back(store):
    """One zero answers both sides then. Where a fee is recorded, each side needs its answer."""
    answer = parse_selling_costs({"fees": "0"})
    sale = ManualSales(store).record("Q0001", LOCAL, SellingCosts(None, 0, True))
    SaleCorrections(store).record_return(sale.sale_id, ReturnFacts("2026-11-28", 42000, None, 0))
    assert "fees" not in confirmed(store, sale)
    add_selling_costs(store, sale.sale_id, answer)
    assert "fees" in confirmed(store, sale)

    store.add(title="Fan", source="Shop", acquired_at="2026-11-01", acquisition_cost="10")
    sale = ManualSales(store).record("Q0002", LOCAL, SellingCosts(500, 0, True))
    SaleCorrections(store).record_return(sale.sale_id, ReturnFacts("2026-11-28", 42000, None, 0))
    add_selling_costs(store, sale.sale_id, answer)
    assert "fees" not in confirmed(store, sale)


def test_the_refund_of_a_single_dollar_is_asked_for_too(store):
    sale = ManualSales(store).record(
        "Q0001", replace(LOCAL, price_cents=100), SellingCosts(0, 0, True)
    )
    SaleCorrections(store).record_return(sale.sale_id, ReturnFacts("2026-11-28", None, 0, 0))
    assert load_sale_row(store, store.get_sale(sale.sale_id)).unknown_costs == ("refunds",)


def item_day(text):
    return datetime.fromisoformat(text).date()


def test_the_item_can_be_sold_again_at_its_full_cost(store):
    manual = ManualSales(store)
    first = manual.record("Q0001", LOCAL, SellingCosts(0, 0, True))
    SaleCorrections(store).record_return(first.sale_id, ReturnFacts("2026-11-25", 42000, 0, 0))
    second = manual.record(
        "Q0001", SaleFacts("Local sale", "2026-12-01", 39000, 0), SellingCosts(0, 0, True)
    )

    rows = {row.sale.sale_id: row for row in load_sales_report(store).rows}
    assert rows[first.sale_id].realized_profit == Decimal(0)
    assert rows[second.sale_id].realized_profit == Decimal("90")
    assert historical_insights(store).overall.completed_count == 1
    with pytest.raises(InventoryValidationError, match="since been sold as S000002"):
        SaleCorrections(store).cancel_return("R000001")


def test_unknown_return_amounts_reopen_only_their_own_category(store):
    sale = ManualSales(store).record("Q0001", SHIPPED, SellingCosts(5976, 1485, True))
    SaleCorrections(store).record_return(sale.sale_id, ReturnFacts("2026-11-28", 43500))

    row = load_sale_row(store, store.get_sale(sale.sale_id))
    assert confirmed(store, sale) == {"refunds", "adjustments"}
    assert row.unknown_costs == ("marketplace fees", "shipping you paid")
    assert row.profit_state is ProfitState.PROVISIONAL


def test_a_fee_credit_does_not_make_unknown_fees_known(store):
    sale = ManualSales(store).record("Q0001", SHIPPED)
    with pytest.raises(InventoryValidationError, match="record the fees first"):
        SaleCorrections(store).record_return(
            sale.sale_id, ReturnFacts("2026-11-28", 43500, 5936, 0)
        )
    SaleCorrections(store).record_return(sale.sale_id, ReturnFacts("2026-11-28", 43500, 0, 0))
    assert confirmed(store, sale) == {"refunds"}


def test_a_refund_cannot_exceed_what_is_left_of_the_sale(store):
    sale = ManualSales(store).record("Q0001", LOCAL)
    store.add_sale_cost(sale.sale_id, category="refund", amount=Decimal("20"))
    with pytest.raises(InventoryValidationError, match=r"more than the USD 400.00"):
        SaleCorrections(store).record_return(sale.sale_id, ReturnFacts("2026-11-28", 40001))
    assert store.get("Q0001").status == "sold"
    assert SaleCorrections(store).list_returns() == []

    # The buyer gave five dollars of the refund back, so that much can be refunded once more.
    store.add_sale_cost(sale.sale_id, category="refund", amount=Decimal("5"), effect="increase")
    with pytest.raises(InventoryValidationError, match=r"more than the USD 405.00"):
        SaleCorrections(store).record_return(sale.sale_id, ReturnFacts("2026-11-28", 40501))
    SaleCorrections(store).record_return(sale.sale_id, ReturnFacts("2026-11-28", 40500))


def test_no_more_fees_come_back_than_were_recorded(store):
    sale = ManualSales(store).record("Q0001", LOCAL)
    corrections = SaleCorrections(store)
    with pytest.raises(InventoryValidationError, match=r"more than the USD 0.00 of fees recorded"):
        corrections.record_return(sale.sale_id, ReturnFacts("2026-11-28", 42000, 1))
    store.add_sale_cost(sale.sale_id, category="marketplace_fee", amount=Decimal("59.76"))
    with pytest.raises(InventoryValidationError, match=r"more than the USD 59.76 of fees recorded"):
        corrections.record_return(sale.sale_id, ReturnFacts("2026-11-28", 42000, 5977))
    assert corrections.list_returns() == []
    corrections.record_return(sale.sale_id, ReturnFacts("2026-11-28", 42000, 5976))


def test_what_was_charged_stays_while_money_back_from_it_is_recorded(store):
    """Without the fee, what came back of it would count as income."""
    sale = ManualSales(store).record("Q0001", LOCAL, parse_selling_costs({"fees": "20"}))
    store.add_sale_cost(sale.sale_id, category="marketplace_fee", amount=Decimal("5"))
    for amount in ("6", "2"):
        store.add_sale_cost(
            sale.sale_id, category="marketplace_fee", amount=Decimal(amount), effect="increase"
        )
    before = store.list_sale_costs(sale.sale_id)
    refusal = (
        r"^without C000001, the USD 8.00 you got back \(C000003, C000004\) would be more than the "
        r"USD 5.00 of marketplace fees left; remove that first, or change C000001$"
    )
    with pytest.raises(SaleCostValidationError, match=refusal):
        store.remove_sale_cost("C000001")
    assert store.list_sale_costs(sale.sale_id) == before
    assert confirmed(store, sale) == {"fees"}

    # What is still covered can go, and so can everything in the other order.
    for cost_id in ("C000002", "C000003", "C000004", "C000001"):
        store.remove_sale_cost(cost_id)
    assert store.list_sale_costs(sale.sale_id) == []


def test_the_quantity_of_something_sold_stays_one(store):
    """Only a single item can be sold, so four of them would contradict the sale."""
    corrections = SaleCorrections(store)
    sale = ManualSales(store).record("Q0001", LOCAL)
    refusal = "Q0001 was sold as S000001, a sale of a single item, so its quantity can only be 1"
    with pytest.raises(InventoryValidationError, match=f"^{refusal}$"):
        store.update("Q0001", quantity=4)
    assert store.get("Q0001").quantity == 1

    returned = corrections.record_return(sale.sale_id, ReturnFacts("2026-11-28"))
    store.update("Q0001", quantity=4)
    with pytest.raises(InventoryValidationError, match="4 units now; correct its quantity before"):
        corrections.cancel_return(returned.return_id)
    store.update("Q0001", quantity=1)
    corrections.cancel_return(returned.return_id)

    corrections.void(sale.sale_id)
    store.update("Q0001", quantity=4)
    with pytest.raises(InventoryValidationError, match="4 units now; correct its quantity before"):
        corrections.restore(sale.sale_id)
    store.update("Q0001", quantity=1)
    assert corrections.restore(sale.sale_id).is_open


def test_only_a_sale_that_counts_can_come_back(store):
    sale = ManualSales(store).record("Q0001", LOCAL)
    corrections = SaleCorrections(store)
    corrections.void(sale.sale_id)
    with pytest.raises(InventoryValidationError, match="S000001 is voided, so nothing was return"):
        corrections.record_return(sale.sale_id, ReturnFacts("2026-11-28"))
    assert corrections.list_returns() == []


def test_the_amounts_of_a_return_are_dollars_and_the_sale_may_not_be(store):
    sale, _ = import_ebay(store, currency="EUR")
    corrections = SaleCorrections(store)
    for amounts in ((1,), (None, 1), (None, None, 1)):
        with pytest.raises(InventoryValidationError, match="was paid in EUR; record the return"):
            corrections.record_return(sale.sale_id, ReturnFacts("2026-11-28", *amounts))
    corrections.record_return(sale.sale_id, ReturnFacts("2026-11-28"))
    assert store.get("Q0001").status == "acquired"


def test_canceling_a_return_puts_the_sale_back_exactly(store):
    store.transition_status("Q0001", "listed")
    listed_at = store.get("Q0001").listed_at
    sale = ManualSales(store).record("Q0001", SHIPPED, SellingCosts(5976, 1485))
    item = store.get("Q0001")
    before = load_sale_row(store, sale)
    corrections = SaleCorrections(store)
    record = corrections.record_return(sale.sale_id, ReturnFacts("2026-11-28", 43500, 5936, 1610))
    store.transition_status("Q0001", "listed")

    canceled = corrections.cancel_return(record.return_id.lower())

    assert load_sale_row(store, canceled.sale) == before
    assert (canceled.still_counted, canceled.to_confirm) == ((), ())
    told = ItemHistory(store).list("Q0001")[0]
    assert (told.kind, told.subject_id) == ("return_cancelled", "R000001")
    assert told.summary == "R000001 canceled; sale S000001 stands again"
    assert told.changes == {"status": ("listed", "sold")}
    assert store.get("Q0001") == item
    assert store.get("Q0001").listed_at == listed_at
    assert corrections.list_returns(sale.sale_id)[0].active is False
    with pytest.raises(InventoryValidationError, match="already canceled"):
        corrections.cancel_return(record.return_id)
    # Numbers are never reused, and the sale can be returned again.
    again = corrections.record_return(sale.sale_id, ReturnFacts("2026-11-29", 43500))
    assert again.return_id == "R000002"


def test_what_was_entered_after_a_return_is_not_taken_back_unnoticed(store):
    """A return takes back its own amounts. One that was entered later stays, and is asked about."""
    sale = ManualSales(store).record("Q0001", SHIPPED, SellingCosts(5976, 1485, True))
    corrections = SaleCorrections(store)
    corrections.record_return(sale.sale_id, ReturnFacts("2026-11-28", None, 0, 0))
    add_selling_costs(store, sale.sale_id, SellingCosts(refund_cents=43500))

    canceled = corrections.cancel_return("R000001")

    assert [cost.cost_id for cost in canceled.still_counted] == ["C000003"]
    assert (canceled.to_confirm, canceled.changed) == (("refunds",), ())
    row = load_sale_row(store, canceled.sale)
    assert (row.profit_state, row.unknown_costs) == (ProfitState.PROVISIONAL, ("refunds",))
    # Taking the refund out and saying that there was none gives the sale back as it was.
    store.remove_sale_cost("C000003")
    store.set_reconciliation_confirmation(sale.sale_id, "refunds", confirmed=True)
    assert load_sale_row(store, sale).realized_profit == Decimal("60.39")


def test_a_cost_that_was_removed_after_a_return_does_not_become_a_known_zero(store):
    sale = ManualSales(store).record("Q0001", SHIPPED, SellingCosts(5976, 1485, True))
    corrections = SaleCorrections(store)
    corrections.record_return(sale.sale_id, ReturnFacts("2026-11-28", 43500, 0, 0))
    store.remove_sale_cost("C000001")

    canceled = corrections.cancel_return("R000001")

    assert (canceled.still_counted, canceled.to_confirm) == ((), ("fees",))
    row = load_sale_row(store, canceled.sale)
    assert (row.profit_state, row.unknown_costs) == (ProfitState.PROVISIONAL, ("marketplace fees",))


def test_a_cost_that_was_changed_after_a_return_has_to_be_confirmed_again(store):
    """The label for the way back may have been added to the one that was there."""
    sale = ManualSales(store).record("Q0001", SHIPPED, SellingCosts(5976, 1485, True))
    corrections = SaleCorrections(store)
    corrections.record_return(sale.sale_id, ReturnFacts("2026-11-28", 43500, 0, 0))
    store.change_sale_cost("C000002", amount=Decimal("30.95"))
    # Another note changes nothing about the money.
    store.change_sale_cost("C000001", amount=Decimal("59.760"), note="Final value fee")

    canceled = corrections.cancel_return("R000001")

    assert (canceled.still_counted, canceled.to_confirm) == ((), ("shipping",))
    assert canceled.changed == ("shipping",)
    row = load_sale_row(store, canceled.sale)
    assert (row.profit_state, row.unknown_costs) == (
        ProfitState.PROVISIONAL,
        ("shipping you paid",),
    )


def test_a_changed_cost_is_named_even_if_it_was_never_confirmed(store):
    sale = ManualSales(store).record("Q0001", SHIPPED)
    store.add_sale_cost(sale.sale_id, category="marketplace_fee", amount=Decimal("59.76"))
    corrections = SaleCorrections(store)
    corrections.record_return(sale.sale_id, ReturnFacts("2026-11-28", 43500, 0, 0))
    store.change_sale_cost("C000001", amount=Decimal("0.40"))

    canceled = corrections.cancel_return("R000001")

    assert (canceled.to_confirm, canceled.changed) == ((), ("fees",))


def test_a_confirmation_that_was_taken_back_after_a_return_stays_open(store):
    sale = ManualSales(store).record("Q0001", SHIPPED, SellingCosts(5976, 1485, True))
    corrections = SaleCorrections(store)
    # The return itself opens the shipping again, because the way back is not known.
    corrections.record_return(sale.sale_id, ReturnFacts("2026-11-28", 43500, 0, None))
    assert confirmed(store, sale) == {"fees", "refunds", "adjustments"}
    store.set_reconciliation_confirmation(sale.sale_id, "fees", confirmed=False)

    canceled = corrections.cancel_return("R000001")

    assert (canceled.to_confirm, canceled.changed) == (("fees",), ("fees",))
    assert confirmed(store, sale) == {"shipping", "refunds", "adjustments"}


def test_a_cost_replaced_after_a_return_has_to_be_confirmed_again(store):
    """The same amount under another number is something the owner entered later."""
    sale = ManualSales(store).record("Q0001", SHIPPED, SellingCosts(5976, 1485, True))
    corrections = SaleCorrections(store)
    corrections.record_return(sale.sale_id, ReturnFacts("2026-11-28", 43500, 0, 0))
    store.remove_sale_cost("C000002")
    store.add_sale_cost(sale.sale_id, category="shipping_cost", amount=Decimal("14.85"))
    store.set_reconciliation_confirmation(sale.sale_id, "shipping", confirmed=True)

    canceled = corrections.cancel_return("R000001")

    assert [cost.cost_id for cost in canceled.still_counted] == ["C000004"]
    assert (canceled.to_confirm, canceled.changed) == (("shipping",), ("shipping",))


def test_removing_an_amount_of_the_return_itself_changes_nothing_else(store):
    sale = ManualSales(store).record("Q0001", SHIPPED, SellingCosts(5976, 1485, True))
    before = load_sale_row(store, sale)
    corrections = SaleCorrections(store)
    corrections.record_return(sale.sale_id, ReturnFacts("2026-11-28", 43500, 0, 1610))
    store.remove_sale_cost("C000004")

    canceled = corrections.cancel_return("R000001")

    assert (canceled.still_counted, canceled.to_confirm) == ((), ())
    assert load_sale_row(store, canceled.sale) == before


def test_a_returned_sale_cannot_be_voided_or_returned_twice(store):
    sale = ManualSales(store).record("Q0001", LOCAL)
    corrections = SaleCorrections(store)
    with pytest.raises(InventoryValidationError, match="before the sale on 2026-11-20"):
        corrections.record_return(sale.sale_id, ReturnFacts("2026-11-19"))
    corrections.record_return(sale.sale_id, ReturnFacts("2026-11-21", 42000))
    with pytest.raises(InventoryValidationError, match="cancel that return"):
        corrections.void(sale.sale_id)
    with pytest.raises(InventoryValidationError, match="already returned as R000001"):
        corrections.record_return(sale.sale_id, ReturnFacts("2026-11-22"))
    with pytest.raises(ReturnNotFoundError):
        corrections.cancel_return("R000009")


def test_the_reason_of_a_return_stands_on_the_return_and_not_in_the_history(store):
    sale = ManualSales(store).record("Q0001", LOCAL)
    facts = ReturnFacts("2026-11-28", 42000, reason="Did not fit the case of Pat Example")

    record = SaleCorrections(store).record_return(sale.sale_id, facts)

    assert record.reason == store.get_sale(sale.sale_id).return_reason == facts.reason
    returned = ItemHistory(store).list("Q0001")[0]
    assert returned.summary == ("R000001: sale S000001 returned on 2026-11-28, refund USD 420.00")
    assert "Pat Example" not in repr(ItemHistory(store).list("Q0001"))


def test_return_amounts_are_parsed_like_every_other_amount():
    facts = parse_return_facts(
        {"returned_on": "2026-11-28", "refund": "$435.00", "return_shipping": "", "reason": " x "}
    )
    assert facts == ReturnFacts("2026-11-28", 43500, None, None, "x")


def test_an_item_relisted_by_an_older_version_can_be_put_right(store):
    """Before voids existed, a sold item could be listed again while its sale stayed attached."""
    sale = ManualSales(store).record("Q0001", LOCAL)
    with store.transaction() as connection:
        connection.execute("UPDATE inventory_items SET status = 'listed', sold_at = NULL")

    record = SaleCorrections(store).record_return(sale.sale_id, ReturnFacts("2026-11-28", 42000))

    assert store.get("Q0001").status == "listed"
    assert ItemHistory(store).list("Q0001")[0].changes == {}
    SaleCorrections(store).cancel_return(record.return_id)
    SaleCorrections(store).void(sale.sale_id)
    assert store.list_sales() == []


def sell_twice(store):
    """What versions without returns left behind: sold, came back, listed, and sold again."""
    first = ManualSales(store).record("Q0001", LOCAL, SellingCosts(0, 0, True))
    SaleCorrections(store).record_return(first.sale_id, ReturnFacts("2026-11-25", 0, 0, 0))
    again = SaleFacts("Facebook Marketplace", "2026-12-01", 39000, 0)
    second = ManualSales(store).record("Q0001", again, SellingCosts(0, 0, True))
    with store.transaction() as connection:
        connection.execute("DELETE FROM sale_returns")
    assert [found.text for found in check_records(store).problems] == [
        "has 2 sales that count, but it can only be sold once at a time. Record a return for the "
        "earlier one if the item came back, or void the one that never happened."
    ]
    return first, second


def test_a_return_leaves_an_item_sold_while_another_sale_counts(store):
    first, second = sell_twice(store)
    SaleCorrections(store).record_return(first.sale_id, ReturnFacts("2026-11-25", 42000, 0, 0))

    item = store.get("Q0001")
    assert (item.status, item.sold_at) == ("sold", second.sold_at)
    assert SaleCorrections(store).stays_sold_as(second) is None  # the first one came back
    assert ItemHistory(store).list("Q0001")[0].changes == {}
    assert check_records(store).findings == ()
    # The second sale can come back like any other, and only then is the item in stock.
    SaleCorrections(store).record_return(second.sale_id, ReturnFacts("2026-12-05", 39000, 0, 0))
    assert store.get("Q0001").status == "acquired"


def test_a_void_leaves_an_item_sold_while_another_sale_counts(store):
    first, second = sell_twice(store)
    corrections = SaleCorrections(store)
    store.add(title="Fan", source="Shop", acquired_at="2026-11-01", acquisition_cost="10")
    other = ManualSales(store).record("Q0002", LOCAL)
    assert corrections.stays_sold_as(first) == second.sale_id
    assert corrections.stays_sold_as(second) == first.sale_id
    assert corrections.stays_sold_as(other) is None
    corrections.void(second.sale_id)
    item = store.get("Q0001")
    assert (item.status, item.sold_at) == ("sold", first.sold_at)
    assert check_records(store).findings == ()
    assert corrections.stays_sold_as(first) is None  # the voided one does not count any more
    corrections.void(first.sale_id)
    assert (store.get("Q0001").status, store.get("Q0001").sold_at) == ("acquired", None)


def test_an_item_that_is_marked_as_sold_again_keeps_the_day_of_its_sale(store):
    """Versions without returns let it go back on sale while its sale stayed attached."""
    sale = ManualSales(store).record("Q0001", LOCAL)
    with store.transaction() as connection:
        connection.execute("UPDATE inventory_items SET status = 'listed', sold_at = NULL")
    store.transition_status("Q0001", "sold")
    assert store.get("Q0001").sold_at == sale.sold_at


def test_a_return_belongs_to_the_right_one_of_two_sales(store):
    first, second = sell_twice(store)
    corrections = SaleCorrections(store)
    with pytest.raises(
        InventoryValidationError, match="^Q0001 was sold again as S000002 on 2026-12"
    ):
        corrections.record_return(first.sale_id, ReturnFacts("2026-12-05", 39000, 0, 0))
    back = corrections.record_return(first.sale_id, ReturnFacts("2026-11-30", 42000, 0, 0))
    with pytest.raises(InventoryValidationError, match="void it or record its return before"):
        corrections.cancel_return(back.return_id)
    corrections.record_return(second.sale_id, ReturnFacts("2026-12-05", 39000, 0, 0))
    assert check_records(store).findings == ()

    corrections.cancel_return(back.return_id)
    assert (store.get("Q0001").status, store.get("Q0001").sold_at) == ("sold", first.sold_at)
    [finding] = check_records(store).findings
    assert (finding.subject, finding.text) == (
        "S000002",
        "is dated 2026-12-01, but the item was sold as S000001 on 2026-11-20 and had not come "
        "back by then.",
    )


# Archiving


def test_archive_reasons_survive_and_disappear_with_the_archive(store):
    archived = archive_item(store, "Q0001", reason="lost", note="Lost in the post")
    assert (archived.status, archived.archive_reason) == ("archived", "lost")
    corrected = archive_item(store, "Q0001", reason="kept", note="")
    assert (corrected.archive_reason, corrected.archive_note) == ("kept", "")
    assert corrected.archived_at == archived.archived_at

    back = bring_back(store, "Q0001")
    assert (back.status, back.archive_reason, back.archived_at) == ("acquired", None, None)
    kinds = [event.kind for event in ItemHistory(store).list("Q0001")]
    assert kinds == ["status", "archived", "archived", "added"]
    with pytest.raises(InventoryValidationError, match="archive reason must be one of"):
        archive_item(store, "Q0001", reason="gone")


def test_correcting_only_the_reason_keeps_the_note(store):
    archive_item(store, "Q0001", reason="lost", note="Lost in the post", left_on="2026-12-04")
    corrected = archive_item(store, "Q0001", reason="disposed")
    assert (corrected.archive_reason, corrected.archive_note) == ("disposed", "Lost in the post")
    archive_item(store, "Q0001", reason="disposed", note="Given to J. Doe")
    told = [(event.summary, event.changes) for event in ItemHistory(store).list("Q0001")]
    assert told[:3] == [
        ("Archived on 2026-12-04: Thrown away or recycled, note changed", {}),
        (
            "Archived on 2026-12-04: Thrown away or recycled",
            {"archive_reason": ("lost", "disposed")},
        ),
        (
            "Archived on 2026-12-04: Lost, stolen, or destroyed",
            {
                "status": ("acquired", "archived"),
                "archive_reason": (None, "lost"),
                "archived_on": (None, "2026-12-04"),
            },
        ),
    ]


@pytest.mark.parametrize(
    ("status", "message"),
    [
        ("acquired", "Q0001 is acquired, not archived"),
        ("listed", "Q0001 is listed, not archived"),
        ("sold", "Q0001 was sold as S000001; void that sale"),
    ],
)
def test_only_an_archived_item_can_be_brought_back(store, status, message):
    if status == "listed":
        store.transition_status("Q0001", "listed")
    elif status == "sold":
        ManualSales(store).record("Q0001", LOCAL)
    with pytest.raises(InventoryValidationError, match=message):
        bring_back(store, "Q0001")
    assert store.get("Q0001").status == status


def test_capital_counts_everything_paid_for_what_is_in_stock(store):
    ledger = CostLedger(store)
    ledger.set_purchase_costs("Q0001", PurchaseCosts(30000, True, 2475, 1200))
    ledger.add_expense("Q0001", category="repair", amount="18.40", incurred_on="2026-11-05")
    report = inventory_report(store.list(), [], today=item_day("2026-12-01"))
    assert report.active_capital_usd == Decimal("355.15")
