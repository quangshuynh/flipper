"""A database says itself whether its records are real or invented."""

from datetime import datetime, timezone
from decimal import Decimal

import pytest

import web.app as web_app
from ebay.finance_import import import_finance_transactions
from ebay.listing_workflow import import_listing, reconcile_listings, sync_listings
from ebay.listings import EbayActiveListing
from ebay.orders import EbayOrder, EbayOrderLineItem, Money, OrderPricingSummary
from ebay.sale_import import import_ebay_sales
from inventory import profile
from inventory.errors import InventoryValidationError
from inventory.profile import is_demo, mark_as_demo, profile_mode
from inventory.store import InventoryStore
from marketplace.fee_profiles import FeeProfiles, preset_facts
from marketplace.fees import preset
from research.prospects import Prospects

from tests.page_forms import said
from tests.web_client import local_client

MARK = "These records are examples."
REFUSED = "This is a demo with example records, so nothing from your eBay account is stored in it."


@pytest.fixture
def store(tmp_path):
    store = InventoryStore(tmp_path / "inventory.db")
    store.initialize()
    return store


def _mark(store):
    with store.transaction() as connection:
        mark_as_demo(connection)


def test_a_new_database_is_a_real_one(store):
    assert not is_demo(store)


def test_the_mark_goes_wherever_the_file_goes(store, tmp_path):
    _mark(store)
    assert is_demo(store)
    assert is_demo(InventoryStore(store.path.rename(tmp_path / "renamed.db")))


def test_the_mark_belongs_to_the_transaction_it_is_set_in(store):
    with pytest.raises(RuntimeError), store.transaction() as connection:
        mark_as_demo(connection)
        raise RuntimeError
    assert not is_demo(store)


def test_a_database_that_does_not_say_is_taken_for_a_real_one(store):
    _mark(store)
    with store.transaction() as connection:
        connection.execute("DELETE FROM app_profile")
        assert profile_mode(connection) == profile.LIVE


# What a page says


@pytest.fixture
def browser(store, monkeypatch):
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(store.path))
    return local_client(web_app.app)


@pytest.mark.parametrize(
    "page", ["/", "/deals", "/inventory", "/inventory/new", "/sales", "/insights", "/settings"]
)
def test_every_page_of_a_demo_says_that_its_records_are_examples(browser, store, page):
    real = browser.get(page).text
    assert MARK not in real and "Flipper demo</title>" not in real
    _mark(store)
    demo = browser.get(page).text
    assert MARK in demo and "Flipper demo</title>" in demo


def test_the_page_about_a_damaged_database_does_not_need_to_read_it(browser, store):
    _mark(store)
    assert browser.get("/sales").status_code == 200
    store.path.write_bytes(b"This is not a database any more. " * 40)
    answer = browser.get("/sales")
    assert answer.status_code == 503 and "Database unavailable" in answer.text
    assert MARK not in answer.text


# What must not get in


LISTING = EbayActiveListing("1", "Q0001", "Item", "Active", Money(Decimal("9"), "USD"), 1)
UNKNOWN = EbayActiveListing("7", "Q0007", "Other", "Active", None, 1)


def _an_order():
    line = EbayOrderLineItem(
        line_item_id="line-1",
        legacy_item_id="1",
        title="Item",
        sku="Q0001",
        quantity=1,
        line_item_cost=Money(Decimal("9.00"), "USD"),
    )
    return EbayOrder(
        order_id="order-1",
        creation_date=datetime(2026, 2, 3, 10, tzinfo=timezone.utc),
        last_modified_date=None,
        fulfillment_status="FULFILLED",
        payment_status="PAID",
        cancellation_status=None,
        line_items=(line,),
        pricing=OrderPricingSummary(subtotal=Money(Decimal("9.00"), "USD")),
    )


@pytest.fixture
def full_demo(store):
    """An item that would match the listing and the order if the database were a real one."""
    _mark(store)
    _an_item(store)
    return store


def test_records_of_an_ebay_account_are_not_mixed_with_examples(full_demo):
    listings = reconcile_listings(full_demo, [LISTING, UNKNOWN])
    unknown_facts = {"source": None, "acquired_at": None, "acquisition_cost": None}
    before = full_demo.list()
    for store_something in (
        lambda: sync_listings(full_demo, listings),
        lambda: import_listing(full_demo, listings, item_id="7", sku="Q0007", **unknown_facts),
        lambda: import_ebay_sales([_an_order()], full_demo),
        lambda: import_finance_transactions([], full_demo),
    ):
        with pytest.raises(InventoryValidationError) as refusal:
            store_something()
        assert str(refusal.value) == REFUSED
    assert full_demo.list() == before and full_demo.list_sales() == []


def test_the_ebay_pages_say_why_nothing_was_stored(browser, full_demo, monkeypatch):
    listings = reconcile_listings(full_demo, [LISTING, UNKNOWN])
    order = _an_order()
    monkeypatch.setattr(web_app, "_live_listing_results", lambda store: listings)
    monkeypatch.setattr(
        web_app,
        "_live_order_review",
        lambda store: [
            {"order": order, "match": type("Match", (), {"line_item": order.line_items[0]})()}
        ],
    )
    before = full_demo.list()
    for path, fields in (
        ("/ebay/listings/sync", {"confirm": "1"}),
        ("/ebay/orders/import", {"order_id": "order-1", "line_item_id": "line-1"}),
    ):
        answer = browser.post(path, data=fields, follow_redirects=False)
        assert answer.status_code == 303, path
        assert said(answer).startswith("This is a demo with example records")
    refused = browser.post("/ebay/listings/import", data={"item_id": "7", "sku": "Q0007"})
    assert refused.status_code == 400  # the form comes back with what was typed
    assert "This is a demo with example records" in refused.text
    assert full_demo.list() == before and full_demo.list_sales() == []


# Who may become a demo


def _an_item(store):
    store.add(title="Item", source="Shop", acquired_at="2026-01-02", acquisition_cost="1.00")


def _a_prospect(store):
    Prospects(store).create(
        {
            "source": "local",
            "title": "Offer",
            "category": "electronics",
            "base_price": "1.00",
            "condition": "unknown",
        }
    )


def _a_fee_profile(store):
    FeeProfiles(store).create(preset_facts(preset("mercari")))


@pytest.mark.parametrize("enter", [_an_item, _a_prospect, _a_fee_profile])
def test_a_database_with_records_never_becomes_a_demo(store, enter):
    enter(store)
    with pytest.raises(InventoryValidationError, match="this one holds records"):
        _mark(store)
    assert not is_demo(store)


def test_no_kind_of_record_escapes_the_question_whether_a_database_is_empty(store):
    """Every table is one of those that are looked at, or its rows belong to a row of them."""
    with store.reading() as connection:
        tables = {
            name
            for (name,) in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        belongs_to = {
            table: {row["table"] for row in connection.execute(f"PRAGMA foreign_key_list({table})")}
            for table in tables
        }
    looked_at = set(profile._RECORDS)
    assert looked_at <= tables
    while more := {table for table in tables - looked_at if belongs_to[table] & looked_at}:
        looked_at |= more
    without_records = {name for name in tables if name.endswith("_sequence")}
    assert tables - looked_at - without_records == {"app_profile", "schema_migrations"}
