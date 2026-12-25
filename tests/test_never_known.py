"""Costs that nobody will ever know: they stay unknown, but Flipper stops asking for them."""

import re
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from inventory.corrections import ItemCorrections
from inventory.costs import CostLedger, PurchaseCosts
from inventory.errors import InventoryValidationError
from inventory.events import ItemHistory
from inventory.never_known import (
    ask_again,
    ask_again_about_sale,
    stop_asking,
    stop_asking_about_sale,
)
from inventory.store import InventoryStore
from reports.service import ProfitState, load_sale_row
from sales.corrections import ReturnFacts, SaleCorrections
from sales.recording import ManualSales, SaleFacts, SellingCosts
from tests.command_line import CommandLine
from tests.schema_helpers import database_at_version
from tests.test_item_pages import _buttons, _follow, _press
from tests.web_client import local_client
from web.app import app

KNOWN = SellingCosts(1500, 900, nothing_else=True)
SOLD = SaleFacts("Local sale", "2026-11-20", 15000, 0)


@pytest.fixture
def store(tmp_path):
    """Q0001 was bought so long ago that nobody can say for how much."""
    store = InventoryStore(tmp_path / "inventory.db")
    store.add(
        title="Example RTX 4080",
        source="Example seller",
        acquired_at="2026-11-01",
        acquisition_cost="100",
    )
    CostLedger(store).set_purchase_costs("Q0001", PurchaseCosts(None))
    return store


def _sell(store, costs=KNOWN):
    return ManualSales(store).record("Q0001", SOLD, costs).sale_id


def _row(store, sale_id="S000001"):
    return load_sale_row(store, store.get_sale(sale_id))


def _told(store):
    told = [event for event in ItemHistory(store).list("Q0001") if "asked" in event.kind]
    for event in told:
        again = event.summary.lower().removeprefix("s000001: ").startswith("asked for again")
        assert event.kind == ("costs_asked_again" if again else "costs_not_asked")
    return [event.summary for event in told]


# An item


def test_a_price_that_nobody_will_ever_know_stays_unknown(store):
    _sell(store)
    before = _row(store)
    assert before.unknown_costs == before.to_enter == ("purchase price",)

    assert stop_asking(store, "q0001") == ("purchase price",)

    basis, after = store.get("Q0001").cost_basis, _row(store)
    assert (basis.missing, basis.to_enter, basis.complete) == (("purchase price",), (), False)
    assert (after.unknown_costs, after.to_enter) == (("purchase price",), ())
    assert (after.profit_state, after.economics) == (ProfitState.UNAVAILABLE, None)


def test_only_what_is_unknown_now_is_given_up(store):
    CostLedger(store).set_purchase_costs("Q0001", PurchaseCosts(None, itemized=True, tax_cents=0))
    assert stop_asking(store, "Q0001") == ("purchase price", "shipping to you")

    # Something that turns up later can still be found out.
    store.set_sourcing_travel("Q0001", additional_expense="4")
    assert store.get("Q0001").cost_basis.to_enter == ("fuel for the trip",)
    assert stop_asking(store, "Q0001") == ("fuel for the trip",)
    assert store.get("Q0001").cost_basis.to_enter == ()


def test_asking_can_start_again(store):
    stop_asking(store, "Q0001")
    assert ask_again(store, "Q0001") == ("purchase price",)
    assert store.get("Q0001").cost_basis.to_enter == ("purchase price",)

    assert _told(store) == [
        "Asked for again: purchase price",
        "Not asked for any more: purchase price",
    ]


def test_a_statement_without_an_object_leaves_no_trace(store):
    stop_asking(store, "Q0001")
    assert stop_asking(store, "Q0001") == ()
    CostLedger(store).set_purchase_costs("Q0001", PurchaseCosts(10000))
    assert (stop_asking(store, "Q0001"), ask_again(store, "Q0001")) == ((), ())
    assert len(_told(store)) == 1


def test_a_price_that_turns_up_after_all_counts_like_any_other(store):
    _sell(store)
    stop_asking(store, "Q0001")
    CostLedger(store).set_purchase_costs("Q0001", PurchaseCosts(10000))
    row = _row(store)
    assert (row.profit_state, row.realized_profit) == (ProfitState.REALIZED, Decimal("26"))
    assert (row.unknown_costs, row.to_enter) == ((), ())


def test_a_found_price_that_is_taken_out_again_is_given_up_as_before(store):
    """So undoing an entry brings back what the owner had said, too."""
    stop_asking(store, "Q0001")
    before = store.get("Q0001").cost_basis
    CostLedger(store).set_purchase_costs("Q0001", PurchaseCosts(10000))
    entry = ItemHistory(store).list("Q0001")[0]
    ItemCorrections(store).undo("Q0001", entry.event_id)
    assert store.get("Q0001").cost_basis == before
    assert before.given_up and not before.to_enter


def test_another_trip_is_another_question(store):
    CostLedger(store).set_purchase_costs("Q0001", PurchaseCosts(10000))
    store.set_sourcing_travel("Q0001", additional_expense="4")
    assert stop_asking(store, "Q0001") == ("fuel for the trip",)
    store.set_sourcing_travel("Q0001", additional_expense="5")
    assert store.get("Q0001").cost_basis.to_enter == ()

    store.clear_sourcing_travel("Q0001")
    store.set_sourcing_travel("Q0001", additional_expense="6")
    assert store.get("Q0001").cost_basis.to_enter == ("fuel for the trip",)


# A sale


def test_a_sale_gives_up_everything_that_it_names(store):
    _sell(store, SellingCosts(1500))
    names = ("purchase price", "shipping you paid", "refunds", "other costs and credits")
    assert _row(store).to_enter == names

    assert stop_asking_about_sale(store, "s000001") == names
    row = _row(store)
    assert (row.unknown_costs, row.to_enter) == (names, ())
    assert row.missing_categories == ("shipping", "refunds", "adjustments")
    assert stop_asking_about_sale(store, "S000001") == ()

    assert _told(store) == [
        "S000001: not asked for any more: shipping you paid, refunds, other costs and credits",
        "Not asked for any more: purchase price",
    ]
    assert ask_again_about_sale(store, "S000001") == names
    assert _row(store).to_enter == names


def test_a_cost_that_was_entered_is_asked_for_when_it_opens_again(store):
    """eBay can report another cost of a kind that was given up, and then entered after all."""
    CostLedger(store).set_purchase_costs("Q0001", PurchaseCosts(10000))
    _sell(store, SellingCosts(1500, nothing_else=True))
    assert stop_asking_about_sale(store, "S000001") == ("shipping you paid",)

    store.set_reconciliation_confirmation("S000001", "shipping", confirmed=True)
    assert _row(store).unknown_costs == ()
    store.set_reconciliation_confirmation("S000001", "shipping", confirmed=False)
    assert _row(store).to_enter == ("shipping you paid",)


def test_a_canceled_return_leaves_given_up_what_had_been_given_up(store):
    CostLedger(store).set_purchase_costs("Q0001", PurchaseCosts(10000))
    _sell(store, SellingCosts())
    given_up = stop_asking_about_sale(store, "S000001")
    corrections = SaleCorrections(store)
    corrections.record_return("S000001", ReturnFacts("2026-11-25"))
    assert _row(store).given_up == ()
    corrections.cancel_return("R000001")
    assert _row(store).given_up == given_up

    # An amount that turned up in the meantime was found after all, so it is asked for.
    corrections.record_return("S000001", ReturnFacts("2026-11-25"))
    store.add_sale_cost("S000001", category="shipping_cost", amount=Decimal("9"))
    corrections.cancel_return("R000002")
    assert _row(store).to_enter == ("shipping you paid",)


def test_a_return_brings_new_costs_and_so_new_questions(store):
    _sell(store, SellingCosts(1500, nothing_else=True))
    stop_asking_about_sale(store, "S000001")
    SaleCorrections(store).record_return("S000001", ReturnFacts("2026-11-25"))

    row = _row(store)
    assert row.to_enter == row.unknown_costs
    assert "shipping you paid" in row.to_enter
    # What the item cost is no part of a sale that it came back from.
    assert "purchase price" not in stop_asking_about_sale(store, "S000001")
    assert store.get("Q0001").cost_basis.to_enter == ()


def test_a_voided_sale_has_nothing_to_give_up(store):
    _sell(store, SellingCosts(1500))
    SaleCorrections(store).void("S000001")
    for change in (stop_asking_about_sale, ask_again_about_sale):
        with pytest.raises(InventoryValidationError, match="S000001 is voided"):
            change(store, "S000001")
    assert _told(store) == []


# The database


@pytest.mark.parametrize(
    "owner, part",
    [
        ("inventory_internal_id", "shipping"),
        ("sale_internal_id", "purchase_price"),
        ("inventory_internal_id", "anything"),
    ],
)
def test_the_database_only_takes_costs_that_belong_to_their_owner(store, owner, part):
    _sell(store)
    with sqlite3.connect(store.path) as connection:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                f"INSERT INTO costs_never_known ({owner}, part, noted_at) "
                "VALUES (1, ?, '2026-12-01T10:00:00Z')",
                (part,),
            )


def test_an_older_database_asks_for_everything_until_told_otherwise(tmp_path, monkeypatch):
    path = database_at_version(tmp_path / "inventory.db", 27, monkeypatch)
    with sqlite3.connect(path) as connection:
        connection.execute(
            """INSERT INTO inventory_items (inventory_id, title, quantity, status)
            VALUES ('Q0001', 'Older item', 1, 'acquired')"""
        )
        connection.execute("UPDATE inventory_id_sequence SET last_value = 1")
    store = InventoryStore(path)
    assert store.get("Q0001").cost_basis.to_enter == ("purchase price",)
    assert stop_asking(store, "Q0001") == ("purchase price",)


# The pages


@pytest.fixture
def browser(monkeypatch, store):
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(store.path))
    return local_client(app, follow_redirects=False)


def _text(page):
    main = re.search(r"<main.*</main>", page.text, re.DOTALL)[0]
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", main))


def test_the_costs_tab_takes_the_statement_and_takes_it_back(browser, store):
    page = browser.get("/inventory/Q0001/costs")
    assert "Still unknown: purchase price." in _text(page)
    assert "I will never know it" in _buttons(page)

    page = _follow(browser, _press(browser, "/inventory/Q0001/costs/never-known"))
    assert "Flipper does not ask for the purchase price any more." in _text(page)
    assert "You will never know: purchase price." in _text(page)
    assert "Still unknown" not in _text(page)
    assert "I will never know it" not in _buttons(page)

    page = _follow(browser, _press(browser, "/inventory/Q0001/costs/ask-again"))
    assert "Flipper asks for the purchase price again." in _text(page)
    assert "Still unknown: purchase price." in _text(page)
    assert "Ask for it again" not in _buttons(page)


def test_the_costs_tab_tells_both_kinds_of_unknown_apart(browser, store):
    stop_asking(store, "Q0001")
    store.set_sourcing_travel("Q0001", round_trip_miles="20")
    page = browser.get("/inventory/Q0001/costs")
    assert "Still unknown: fuel for the trip, other expenses of the trip." in _text(page)
    assert "You will never know: purchase price." in _text(page)
    assert {"I will never know them", "Ask for it again"} <= set(_buttons(page))


def test_a_sale_can_be_done_although_a_cost_stays_unknown(browser, store):
    _sell(store, SellingCosts(1500, nothing_else=True))
    page = browser.get("/sales/S000001")
    assert "Still unknown: purchase price, shipping you paid." in _text(page)
    assert "I will never know them" in _buttons(page)

    page = _follow(browser, _press(browser, "/sales/S000001/costs/never-known"))
    text = _text(page)
    assert "Flipper does not ask for the purchase price and shipping you paid any more." in text
    assert "You will never know: purchase price, shipping you paid." in text
    assert "Still unknown: purchase price" not in text
    assert "I will never know them" not in _buttons(page)

    overview = _text(browser.get("/inventory/Q0001"))
    assert "nobody will ever know" in overview
    assert "these costs are still unknown" not in overview

    page = _follow(browser, _press(browser, "/sales/S000001/costs/ask-again"))
    assert "Still unknown: purchase price, shipping you paid." in _text(page)


def test_a_sale_in_another_currency_is_not_promised_a_result(browser, store):
    store.import_sale(
        inventory_id="Q0001",
        marketplace="eBay",
        external_order_id="order-1",
        external_line_item_id="line-1",
        marketplace_sku="Q0001",
        quantity=1,
        gross_amount=Decimal("199.90"),
        currency="EUR",
        sold_at=datetime(2026, 11, 20, tzinfo=timezone.utc),
    )
    text = _text(browser.get("/sales/S000001"))
    assert "Some of its costs are missing. Still unknown: purchase price, marketplace fees" in text
    assert "no result yet" not in text


def test_a_second_click_says_that_nothing_is_asked_for(browser, store):
    _press(browser, "/inventory/Q0001/costs/never-known")
    page = _follow(browser, _press(browser, "/inventory/Q0001/costs/never-known"))
    assert "Nothing changed. Flipper was not asking for any cost of Q0001." in _text(page)


# The command line


@pytest.fixture
def run(store, capsys, monkeypatch):
    return CommandLine(store.path, capsys, monkeypatch)


def test_the_command_line_stops_asking_for_what_an_item_cost(run):
    assert "Still unknown: purchase price" in run("inventory costs Q0001")
    printed = run("inventory set-costs Q0001 --never-known")
    assert "Not asked for any more: purchase price" in printed
    assert "You will never know: purchase price (inventory set-costs Q0001 --ask-again)" in printed
    assert "Still unknown" not in printed
    assert run("inventory set-costs Q0001 --never-known").startswith("Nothing changed")

    printed = run("inventory set-costs Q0001 --ask-again")
    assert "Asked for again: purchase price" in printed
    assert "Still unknown: purchase price" in printed


def test_the_command_line_stops_asking_about_a_sale(run, store):
    _sell(store, SellingCosts(1500, nothing_else=True))
    printed = run("sales costs S000001 --never-known")
    assert "Not asked for any more: purchase price, shipping you paid" in printed
    assert "sales costs S000001 --ask-again" in printed
    assert "Still unknown" not in printed
    assert "Asked for again: purchase price, shipping you paid" in run(
        "sales costs S000001 --ask-again"
    )


def test_no_plan_is_named_for_a_cost_that_was_given_up(run, store):
    """The plan helps to enter an amount, and nobody is going to enter this one."""
    run("inventory price Q0001 --shipping-cost 12")
    _sell(store, SellingCosts(1500, nothing_else=True))
    planned = "You planned USD 12.00 for the label, box, and packing."
    assert planned in run("sales costs S000001")
    assert planned not in run("sales costs S000001 --never-known")
    assert planned not in run("sales costs S000001")


def test_an_item_that_is_gone_does_not_ask_for_its_price_either(run):
    run("inventory set-costs Q0001 --never-known")
    printed = run("inventory archive Q0001 --reason disposed")
    assert "Counted as a loss: unknown" in printed
    assert "You will never know: purchase price (inventory set-costs Q0001 --ask-again)" in printed
    assert "Still unknown" not in printed


@pytest.mark.parametrize(
    "command",
    [
        "inventory set-costs Q0001 --never-known --price 5",
        "sales costs S000001 --never-known --fees 5",
        "sales costs S000001 --ask-again --nothing-else",
    ],
)
def test_the_statement_stands_alone(run, store, command):
    _sell(store, SellingCosts(1500))
    assert "stands on its own; enter the rest with another command" in run.refused(command)


@pytest.mark.parametrize("command", ["inventory set-costs Q0001", "sales costs S000001"])
def test_the_two_statements_exclude_each_other(run, store, command):
    _sell(store, SellingCosts(1500))
    assert run.refused(f"{command} --never-known --ask-again") == (
        "choose --never-known or --ask-again, not both"
    )
