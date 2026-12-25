"""The pages about the owner's own eBay account, which is never needed for anything else."""

import asyncio
import re
import threading
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal

import httpx
import pytest

import web.app as web_app
from ebay.active_listings import ActiveListingsAccessError, ActiveListingsApiError
from ebay.fulfillment import FulfillmentAccessError, FulfillmentApiError
from ebay.listings import EbayActiveListing
from ebay.orders import Money
from ebay.seller_oauth import (
    SellerNotConnectedError,
    SellerOAuthError,
    SellerReconnectError,
    SellerUnreachableError,
)
from inventory.store import InventoryStore
from sales.corrections import ReturnFacts, SaleCorrections
from sales.recording import ManualSales, parse_sale_facts
from tests.page_forms import said
from tests.test_item_pages import _add, _follow, _press, _text
from tests.test_web import _ebay_order, _mock_live_listings, _mock_live_orders, _order_line
from tests.web_client import local_client

PAGES = ("/ebay/listings", "/ebay/orders")
CONNECT = "python main.py ebay connect"
KEYS = {
    "EBAY_SELLER_ENV": "sandbox",
    "EBAY_SELLER_CLIENT_ID": "client",
    "EBAY_SELLER_CLIENT_SECRET": "not-a-real-one",
    "EBAY_SELLER_RUNAME": "runame",
}


@pytest.fixture
def browser(monkeypatch, tmp_path):
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "ebay.db"))
    for name in KEYS:
        monkeypatch.setenv(name, "")
    return local_client(web_app.app, follow_redirects=False)


@pytest.fixture
def store(browser, tmp_path):
    return InventoryStore(tmp_path / "ebay.db")


@pytest.fixture
def keys(monkeypatch):
    for name, value in KEYS.items():
        monkeypatch.setenv(name, value)


def _fail(monkeypatch, error):
    def ask(store):
        raise error

    monkeypatch.setattr(web_app, "_live_listing_results", ask)
    monkeypatch.setattr(web_app, "_live_order_review", ask)


def _listing(sku, item_id="1", title="RTX 4080", price="640.00"):
    return EbayActiveListing(
        item_id, sku, title, "Active", Money(Decimal(price), "USD") if price else None, 1
    )


def _linked(store, title="RTX 4080", listing="110"):
    """The number of an item that Flipper already knows to be listed on eBay."""
    item = _add(store, title=title)
    store.sync_ebay_listing(item, marketplace_item_id=listing, marketplace_sku=item)
    return item


def _content(page) -> str:
    """The part of a page that differs from every other one."""
    return re.search(r"<main.*</main>", page.text, re.S)[0]


# eBay writes its states in capitals. None of them belongs on a page.
CODES = re.compile(r"MATCHED|MISSING|INVALID|[A-Z]+_[A-Z]+|PAID|FULFILLED|·|—")


# What cannot be shown


@pytest.mark.parametrize("path", PAGES)
def test_an_account_that_was_never_connected_is_no_fault(browser, path):
    page = browser.get(path)

    text = _text(page)
    assert page.status_code == 200
    assert "eBay is not connected" in text
    assert "everything else works without it" in text
    assert "docs/guides/ebay.md" in text and CONNECT in text
    for word in ("unavailable", "Reconnect", "try again"):
        assert word not in text


@pytest.mark.parametrize("path", PAGES)
def test_keys_that_are_set_are_not_asked_for_again(browser, keys, monkeypatch, path):
    monkeypatch.setattr("ebay.seller_oauth.keyring.get_password", lambda *_: None)

    page = browser.get(path)

    assert page.status_code == 200
    text = _text(page)
    assert "eBay is not connected" in text and CONNECT in text
    assert ".env" not in text


@pytest.mark.parametrize(
    ("path", "error"),
    [
        ("/ebay/listings", SellerReconnectError("eBay token refresh was rejected")),
        ("/ebay/orders", SellerReconnectError("eBay token refresh was rejected")),
        ("/ebay/listings", ActiveListingsAccessError("eBay refused the listings")),
        ("/ebay/orders", FulfillmentAccessError("eBay refused the orders")),
    ],
    ids=["listings-token", "orders-token", "listings", "orders"],
)
def test_a_permission_that_ebay_no_longer_accepts_has_to_be_given_again(
    browser, monkeypatch, path, error
):
    _fail(monkeypatch, error)

    page = browser.get(path)

    text = _text(page)
    assert page.status_code == 503
    assert "Connect eBay again" in text and CONNECT in text
    assert "not connected" not in text


@pytest.mark.parametrize("path", PAGES)
@pytest.mark.parametrize("error", [SellerUnreachableError("no network"), None])
def test_an_ebay_that_does_not_answer_can_be_asked_again(browser, monkeypatch, path, error):
    refused = ActiveListingsApiError if path == "/ebay/listings" else FulfillmentApiError
    _fail(monkeypatch, error or refused("raw-token-secret raw XML"))

    page = browser.get(path)

    assert page.status_code == 503
    assert "eBay did not answer" in _text(page)
    assert f'href="{path}">Try again</a>' in page.text
    assert CONNECT not in page.text and "raw-token-secret" not in page.text


def test_a_setting_that_cannot_be_used_is_named(browser, monkeypatch):
    monkeypatch.setenv("EBAY_SELLER_ENV", "live")

    page = browser.get("/ebay/listings")

    assert page.status_code == 503
    assert "EBAY_SELLER_ENV must be 'production' or 'sandbox'." in _text(page)


@pytest.mark.parametrize("path", ["/ebay/listings/sync", "/ebay/listings/import"])
def test_an_action_that_needs_ebay_says_that_nothing_changed(browser, store, monkeypatch, path):
    _fail(monkeypatch, SellerUnreachableError("no network"))

    answer = _press(browser, path, item_id="7", sku="Q0007")

    assert answer.status_code == 303
    assert answer.headers["location"].startswith("/ebay/listings?")
    assert said(answer) == "eBay did not answer. Nothing was changed."
    assert store.list() == []


# The listings


def test_each_listing_says_how_it_fits_the_inventory(browser, store, monkeypatch):
    known, new = _linked(store), _add(store, title="Ryzen 7 7700X")
    sold = _linked(store, title="Crucial T700 4TB", listing="130")
    store.transition_status(sold, "sold")
    _mock_live_listings(
        monkeypatch,
        [
            _listing(known, "110"),
            _listing(new, "120", "Ryzen 7 7700X"),
            _listing(sold, "130", "Crucial T700 4TB"),
            _listing("Q0099", "140", "Samsung 9100 PRO 2TB", "210.00"),
            _listing(None, "150", "Arctic Liquid Freezer III"),
            _listing("shelf 4", "160", "Corsair RM850x", None),
        ],
    )

    page = browser.get("/ebay/listings")

    text = _text(page)
    assert page.status_code == 200
    assert "Linked to Q0001" in text
    assert "Can be linked to Q0002" in text
    assert "Q0003 is sold in Flipper, but this listing is still active." in text
    assert "Q0099 is not in your inventory" in text
    assert "It has no custom label" in text
    assert "“shelf 4” is not a Q-number" in text
    assert "USD 640.00" in text and "USD 210.00" in text
    assert not CODES.search(_content(page))


def test_linking_says_what_it_will_do_and_what_it_did(browser, store, monkeypatch):
    known, new = _linked(store), _add(store, title="Ryzen 7 7700X")
    _mock_live_listings(
        monkeypatch,
        [_listing(known, "110"), _listing(new, "120", "Ryzen 7 7700X")],
    )
    assert ">Link 1 item</button>" in browser.get("/ebay/listings").text

    done = _follow(browser, _press(browser, "/ebay/listings/sync"))

    assert "Linked 1 item to its listing. Nothing was changed on eBay." in _text(done)
    assert "</button>" not in _content(done)
    linked = store.get(new)
    assert (linked.status, linked.ebay_listing_id) == ("listed", "120")

    again = _follow(browser, _press(browser, "/ebay/listings/sync"))
    assert "Every item with a matching label was already linked." in _text(again)


def test_a_listing_without_an_item_can_be_added(browser, store, monkeypatch):
    _mock_live_listings(monkeypatch, [_listing("Q0007", "140", "Samsung 9100 PRO 2TB", "210.00")])

    page = browser.get("/ebay/listings")
    assert ">Add Q0007</button>" in page.text
    assert 'value="210' not in page.text
    added = _press(
        browser,
        "/ebay/listings/import",
        item_id="140",
        sku="Q0007",
        source="Micro Center",
        acquired_at="2026-09-01",
        acquisition_cost="150",
    )

    shown = _follow(browser, added)
    assert "Q0007 is in your inventory now, and it is marked as listed." in _text(shown)
    record = store.get("Q0007")
    assert (record.title, record.acquisition_cost) == ("Samsung 9100 PRO 2TB", Decimal("150.00"))


def test_a_refused_fact_is_explained_beside_its_form_and_keeps_what_was_typed(
    browser, store, monkeypatch
):
    listed = [
        _listing("Q0005", "139", "Ryzen 7 7700X", "180.00"),
        _listing("Q0007", "140", "Samsung 9100 PRO 2TB", "210.00"),
    ]
    _mock_live_listings(monkeypatch, listed)
    typed = {"acquisition_cost": "12x", "acquired_at": "2026-09-01", "source": "Micro Center"}

    refused = _press(browser, "/ebay/listings/import", item_id="140", sku="Q0007", **typed)

    assert refused.status_code == 400
    # The page opens at the form that was sent, and not at the one of the other listing.
    assert 'action="/ebay/listings/import#add-Q0007"' in refused.text
    before, _, form = refused.text.partition('<details id="add-Q0007" open>')
    reason, _, fields = form.partition("<label")
    assert "What you paid in total must be a dollar amount such as 249.99." in reason
    assert 'role="alert"' not in before and "<details open" not in before
    for value in typed.values():
        assert f'value="{value}"' in fields
    assert store.list() == []


@pytest.mark.parametrize(
    ("field", "typed", "reason"),
    [
        # Where a point separates thousands, 1.250 is not one dollar and 25 cents.
        ("acquisition_cost", "1.250", "What you paid in total must have at most two decimal"),
        ("acquisition_cost", "1e2", "What you paid in total must be a dollar amount such as"),
        ("acquired_at", "09/01/2026", "Purchase date must be a date such as 2026-09-01."),
        ("source", "a" * 201, "Where you bought it must be at most 200 characters."),
        ("source", "Micro\x07Center", "Where you bought it contains characters that"),
    ],
)
def test_the_purchase_of_a_listed_item_is_read_like_any_other(
    browser, store, monkeypatch, field, typed, reason
):
    _mock_live_listings(monkeypatch, [_listing("Q0007", "140", "Samsung 9100 PRO 2TB", "210.00")])
    page, item = "/ebay/listings/import", {"item_id": "140", "sku": "Q0007"}
    refused = _press(browser, page, **item, **{field: typed})
    assert refused.status_code == 400 and reason in _text(refused)
    assert store.list() == []

    _press(browser, page, **item, acquisition_cost="$1,250")
    assert store.get("Q0007").acquisition_cost == Decimal("1250.00")


def test_a_listing_that_is_gone_is_explained_at_the_top(browser, store, monkeypatch):
    """The page has no form for it any more, so nothing beside a form could say it."""
    _mock_live_listings(monkeypatch, [_listing("Q0005", "139", "Ryzen 7 7700X", "180.00")])

    refused = _press(browser, "/ebay/listings/import", item_id="140", sku="Q0007")

    assert refused.status_code == 400
    top = refused.text.partition("<table")[0]
    assert 'role="alert"' in top and "Nothing was saved." in top
    assert store.list() == []


def test_no_active_listing_is_told_from_no_connection(browser, monkeypatch):
    _mock_live_listings(monkeypatch, [])

    page = browser.get("/ebay/listings")

    text = _text(page)
    assert page.status_code == 200
    assert "You have no active listings on eBay" in text
    assert "not connected" not in text and "<table" not in page.text


# The orders


def test_an_order_is_shown_in_words(browser, store, monkeypatch):
    item = _linked(store)
    _mock_live_orders(monkeypatch, [_ebay_order(_order_line(sku=item))])

    page = browser.get("/ebay/orders")

    text = _text(page)
    assert "2026-09-19, paid, shipped" in text
    assert "USD 83.07" in text  # 75.00 for the item and 8.07 for its shipping
    assert "USD 87.05" in text and "USD 3.98" in text
    assert ">Import this sale</button>" in page.text
    assert not CODES.search(_content(page))
    assert store.list_sales() == []


def test_shipping_for_several_items_is_not_guessed(browser, store, monkeypatch):
    first, second = _linked(store), _linked(store, title="Ryzen 7 7700X", listing="120")
    lines = [_order_line("line-1", first), _order_line("line-2", second)]
    _mock_live_orders(monkeypatch, [_ebay_order(*lines)])

    page = browser.get("/ebay/orders")

    assert _text(page).count("The buyer paid USD 8.07 to ship both items together") == 2
    assert "Import this sale" not in page.text
    for item in (first, second):
        way_out = f'href="/inventory/{item}/selling#record-sale">Enter the sale yourself</a>'
        assert way_out in page.text
        assert 'id="record-sale"' in browser.get(f"/inventory/{item}/selling").text


def test_an_order_that_was_imported_leads_to_its_sale(browser, store, monkeypatch):
    item = _linked(store)
    _mock_live_orders(monkeypatch, [_ebay_order(_order_line(sku=item))])
    order = {"order_id": "order-1", "line_item_id": "line-1"}
    _follow(browser, _press(browser, "/ebay/orders/import", **order))

    page = browser.get("/ebay/orders")
    assert 'Imported as <a href="/sales/S000001">S000001</a>' in page.text
    assert "</button>" not in _content(page)

    corrections = SaleCorrections(store)
    back = corrections.record_return("S000001", ReturnFacts("2026-09-25", 7500))
    page = browser.get("/ebay/orders")
    assert "Imported as S000001 . It came back on 2026-09-25." in _text(page)
    assert "</button>" not in _content(page)

    corrections.cancel_return(back.return_id)
    corrections.void("S000001", reason="The buyer never paid")
    page = browser.get("/ebay/orders")
    assert 'You voided <a href="/sales/S000001">S000001</a>' in page.text
    assert "Import this sale" not in page.text


def test_a_canceled_order_is_not_offered_as_a_sale(browser, store, monkeypatch):
    first, second = _linked(store), _linked(store, title="Ryzen 7 7700X", listing="120")
    paid = _ebay_order(_order_line(sku=first))
    canceled = replace(paid, cancellation_status="CANCELED", payment_status="FULLY_REFUNDED")
    other = replace(
        canceled, order_id="order-2", line_items=(_order_line("line-2", second), _order_line())
    )
    _mock_live_orders(monkeypatch, [paid])
    order = {"order_id": "order-1", "line_item_id": "line-1"}
    _follow(browser, _press(browser, "/ebay/orders/import", **order))
    _mock_live_orders(monkeypatch, [canceled, other])

    page = browser.get("/ebay/orders")

    text = _text(page)
    assert "Imported as S000001 . The order was canceled, so void that sale." in text
    again = _follow(browser, _press(browser, "/ebay/orders/import", **order))
    assert "order was canceled. S000001 is recorded for it, so void that sale." in _text(again)
    assert text.count("The order was canceled, so there is nothing to import.") == 2
    assert "refunded, shipped Canceled" in text
    assert "Import this sale" not in page.text

    # A sale that came back has no result any more, so there is nothing left to void.
    back = ReturnFacts("2026-09-25", 7500)
    SaleCorrections(store).record_return("S000001", back)
    text = _text(browser.get("/ebay/orders"))
    assert "Imported as S000001 . It came back on 2026-09-25." in text
    assert "void that sale" not in text


def test_no_amount_of_an_order_is_split_between_two_lines(browser, store, monkeypatch):
    first, second = _linked(store), _linked(store, title="Ryzen 7 7700X", listing="120")
    alone = _ebay_order(_order_line(sku=first))
    both = [_order_line("line-1", first), _order_line("line-2", second)]
    _mock_live_orders(monkeypatch, [alone, replace(_ebay_order(*both), order_id="order-2")])

    page = _content(browser.get("/ebay/orders"))

    amounts = re.findall(r"USD [\d,.]*\d", page)
    assert len(amounts) > 10
    assert re.findall(r'<span class="nowrap">(USD [\d,.]*\d)</span>', page) == amounts


def test_an_order_that_was_canceled_since_the_page_was_opened_is_not_imported(
    browser, store, monkeypatch
):
    item = _linked(store)
    paid = _ebay_order(_order_line(sku=item))
    _mock_live_orders(monkeypatch, [paid])
    assert "Import this sale" in browser.get("/ebay/orders").text
    _mock_live_orders(monkeypatch, [replace(paid, cancellation_status="CANCELED")])

    order = {"order_id": "order-1", "line_item_id": "line-1"}
    page = _follow(browser, _press(browser, "/ebay/orders/import", **order))

    assert "Nothing was imported, because the order was canceled." in _text(page)
    assert store.list_sales(include_voided=True) == []
    assert store.get(item).status == "listed"


def test_an_older_import_without_its_parts_can_be_completed(browser, store, monkeypatch):
    item = _linked(store)
    store.import_sale(
        inventory_id=item,
        marketplace="eBay",
        external_order_id="order-1",
        external_line_item_id="line-1",
        marketplace_sku=item,
        quantity=1,
        gross_amount=Decimal("75.00"),
        currency="USD",
        sold_at=datetime(2026, 9, 19, 1, tzinfo=timezone.utc),
    )
    _mock_live_orders(monkeypatch, [_ebay_order(_order_line(sku=item))])

    page = browser.get("/ebay/orders")
    assert ">Complete S000001</button>" in page.text
    order = {"order_id": "order-1", "line_item_id": "line-1"}
    done = _follow(browser, _press(browser, "/ebay/orders/import", **order))

    assert done.status_code == 200
    assert store.get_sale("S000001").gross_amount == Decimal("83.07")
    assert "Complete S000001" not in browser.get("/ebay/orders").text


def test_a_sale_that_was_recorded_by_hand_is_not_recorded_twice(browser, store, monkeypatch):
    item = _linked(store)
    facts = {"sold_on": "2026-09-19", "price": "75", "buyer_shipping": "0", "marketplace": "eBay"}
    ManualSales(store).record(item, parse_sale_facts(facts))
    _mock_live_orders(monkeypatch, [_ebay_order(_order_line(sku=item))])

    page = browser.get("/ebay/orders")

    assert f"{item} was already sold as S000001" in _text(page)
    assert "Import this sale" not in page.text


def test_the_order_of_a_sale_that_came_back_is_not_offered_as_a_new_one(
    browser, store, monkeypatch
):
    item = _linked(store)
    facts = {"sold_on": "2026-09-19", "price": "75", "buyer_shipping": "0", "marketplace": "eBay"}
    sale = ManualSales(store).record(item, parse_sale_facts(facts))
    SaleCorrections(store).record_return(sale.sale_id, ReturnFacts("2026-09-25", 7500))
    refunded = replace(_ebay_order(_order_line(sku=item)), payment_status="FULLY_REFUNDED")
    sold_again = replace(
        refunded, order_id="order-2", creation_date=datetime(2026, 9, 26, tzinfo=timezone.utc)
    )
    _mock_live_orders(monkeypatch, [refunded, sold_again])

    page = browser.get("/ebay/orders")

    assert f"{item} was already sold as S000001 . It came back on 2026-09-25." in _text(page)
    assert page.text.count("Import this sale") == 1  # the order from after the return

    order = {"order_id": "order-1", "line_item_id": "line-1"}
    refused = _follow(browser, _press(browser, "/ebay/orders/import", **order))
    assert "so this order from 2026-09-19 is no new sale" in _text(refused)
    assert (store.get(item).status, len(store.list_sales())) == ("acquired", 1)


def test_an_order_without_a_matching_item_says_what_is_missing(browser, store, monkeypatch):
    unlinked = _add(store)
    lines = [
        _order_line("line-1", unlinked),
        _order_line("line-2", "Q0099"),
        _order_line("line-3", None),
    ]
    _mock_live_orders(
        monkeypatch, [_ebay_order(line, order_id=line.line_item_id) for line in lines]
    )

    page = browser.get("/ebay/orders")

    text = _text(page)
    assert f"{unlinked} is not linked to eBay yet" in text
    assert f'href="/inventory/{unlinked}/edit">Link {unlinked}</a>' in page.text
    assert "No item has the label Q0099" in text
    assert "It had no custom label" in text
    assert 'href="/inventory">Find the item and enter the sale there</a>' in page.text
    assert "Import this sale" not in page.text


def test_an_item_can_be_linked_by_hand_after_it_sold(browser, store, monkeypatch):
    item = _add(store)
    _mock_live_orders(monkeypatch, [_ebay_order(_order_line(sku=item))])
    order = {"order_id": "order-1", "line_item_id": "line-1"}
    refused = _follow(browser, _press(browser, "/ebay/orders/import", **order))
    assert "no item in your inventory matches this order" in _text(refused)

    link = {"title": "RTX 4080", "marketplace": "eBay", "marketplace_sku": item}
    _follow(browser, _press(browser, f"/inventory/{item}/edit", **link))
    done = _follow(browser, _press(browser, "/ebay/orders/import", **order))

    assert "Sale S000001 imported. Now enter what selling cost you." in _text(done)
    assert store.get(item).status == "sold"


def test_the_reason_of_a_failed_sign_in_keeps_the_name_of_ebay(browser, monkeypatch):
    _fail(monkeypatch, SellerOAuthError("eBay token refresh failed (HTTP 401); check the keys"))
    text = _text(browser.get("/ebay/listings"))
    assert "Flipper cannot sign in to eBay eBay token refresh failed (HTTP 401); check" in text


def test_no_order_is_told_from_no_connection(browser, monkeypatch):
    _mock_live_orders(monkeypatch, [])

    page = browser.get("/ebay/orders")

    text = _text(page)
    assert page.status_code == 200
    assert "Nothing sold on eBay in the last 30 days" in text
    assert "not connected" not in text and "<table" not in page.text


def test_a_refused_import_names_its_reason(browser, store, monkeypatch):
    item = _linked(store)
    _mock_live_orders(monkeypatch, [_ebay_order(_order_line(sku=item, amount=None))])

    answer = _press(browser, "/ebay/orders/import", order_id="order-1", line_item_id="line-1")

    page = _follow(browser, answer)
    assert "Nothing was imported, because eBay does not name the price of this item." in _text(page)
    assert store.list_sales() == []


# The settings


def test_the_settings_say_how_to_connect(browser):
    text = _text(browser.get("/settings"))

    assert "eBay is not connected" in text
    assert "docs/guides/ebay.md" in text and CONNECT in text


def test_the_settings_say_that_it_is_connected(browser, keys, monkeypatch):
    monkeypatch.setattr("ebay.seller_oauth.keyring.get_password", lambda *_: "a-token")

    page = browser.get("/settings")

    text = _text(page)
    assert "Connected to eBay" in text and "sandbox" in text
    assert "python main.py ebay disconnect" in text
    assert "a-token" not in page.text and "not-a-real-one" not in page.text


@pytest.mark.parametrize("error", [SellerNotConnectedError("x"), SellerOAuthError("x")])
def test_the_settings_never_ask_ebay(browser, monkeypatch, error):
    _fail(monkeypatch, error)

    assert browser.get("/settings").status_code == 200


@pytest.mark.parametrize(
    ("address", "fields"),
    [
        ("/ebay/orders/import", {"order_id": "1", "line_item_id": "1"}),
        ("/ebay/listings/sync", {}),
        ("/ebay/listings/import", {"item_id": "1", "sku": "Q0009"}),
    ],
)
def test_other_pages_answer_while_ebay_takes_its_time(browser, monkeypatch, address, fields):
    answer = threading.Event()
    asked = threading.Event()

    def slow(store):
        asked.set()
        answer.wait(20)
        return []

    monkeypatch.setattr(web_app, "_live_listing_results", slow)
    monkeypatch.setattr(web_app, "_live_order_review", slow)

    async def look_at_a_page_meanwhile():
        origin = "http://localhost:8000"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=web_app.app), base_url=origin
        ) as owner:
            waiting = asyncio.create_task(
                owner.post(address, data={"x": "1"} | fields, headers={"Origin": origin})
            )
            try:
                while not asked.is_set():
                    await asyncio.sleep(0.01)
                page = await owner.get("/inventory")
                return page.status_code, answer.is_set()
            finally:
                answer.set()
                await waiting

    release = threading.Timer(3, answer.set)  # so that a page that has to wait ends the test
    release.start()
    status, had_to_wait = asyncio.run(look_at_a_page_meanwhile())
    release.cancel()
    assert status == 200
    assert not had_to_wait
