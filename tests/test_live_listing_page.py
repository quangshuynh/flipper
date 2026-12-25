"""The page about one active eBay listing. eBay is asked again each time, and nothing is stored."""

import re
from urllib.parse import parse_qs, urlsplit

import pytest

import web.app as web_app
from ebay.discovery import EbayDiscoveryError
from research.prospects import Prospects
from tests.test_item_pages import _follow, _press, _text, _token
from tests.test_web import _client, _Discovery, _discovery_item

PAGE = "/deals/ebay/v1%7C123%7C0"
ASSUMED = {
    "tax": "2",
    "travel_cost": "0",
    "other_acquisition_cost": "0",
    "expected_resale": "100",
    "selling_fees": "10",
    "outbound_shipping": "8",
    "other_selling_cost": "0",
    "minimum_sale_days": "4",
    "maximum_sale_days": "7",
}
PRICE = {
    "evidence_type": "sold",
    "source": "eBay",
    "source_identity": "ebay",
    "price": "145.50",
    "currency": "USD",
    "condition": "used_tested",
    "event_date": "2026-09-10",
    "observed_date": "2026-09-17",
    "title": "Comparable camera",
    "source_url": "https://example.com/never-fetched",
}


@pytest.fixture
def browser(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path)
    monkeypatch.setattr(web_app, "_discovery", _Discovery)
    monkeypatch.setattr(web_app, "_taxonomy", lambda client: ({}, "EBAY_US"))
    web_app.research_store.clear()
    client.follow_redirects = False
    return client


@pytest.fixture
def store(browser):
    return web_app._store()


def _main(page):
    return re.search(r"<main.*?</main>", page.text, re.S).group(0)


def _rows(browser):
    """The prices that are noted right now, whichever browser session holds them."""
    sessions = web_app.research_store._sessions.values()
    return [row for found in sessions for rows in found.values() for row in rows]


def test_what_ebay_shows_stands_apart_from_what_nobody_knows_yet(browser):
    page = browser.get(PAGE)

    text = _text(page)
    assert page.status_code == 200
    assert "Asking price USD 55.00" in text
    assert "Shipping to you USD 5.00" in text
    assert "Condition Used" in text
    assert "If you pay what the seller asks" in text
    assert "It would cost you Unknown" in text and "Profit Unknown" in text
    assert "It still needs the expected selling price, the selling fees" in text
    assert "and the other buying costs. You can enter these under Your assumptions" in text
    for word in ("comps", "Derived economics", "User assumptions", "Source fact", " · "):
        assert word not in _main(page)


def test_the_assumptions_add_up_like_those_of_a_possible_purchase(browser):
    text = _text(browser.get(PAGE, params=ASSUMED))

    # 55.00 + 5.00 + 2.00 = 62.00, and 100.00 - 10.00 - 8.00 = 82.00
    assert "It would cost you USD 62.00" in text
    assert "You would receive USD 82.00" in text
    assert "Profit USD 20.00" in text
    assert "A return of 32.3% on what it would cost you." in text
    assert "That is USD 2.86 to USD 5.00 a day if it sells within 4 to 7 days." in text


def test_a_single_missing_assumption_is_asked_for_alone(browser):
    text = _text(browser.get(PAGE, params=ASSUMED | {"tax": ""}))
    needs = "It still needs the tax on the purchase. You can enter that under Your assumptions"
    assert needs in text


def test_a_loss_is_called_one(browser):
    text = _text(browser.get(PAGE, params=ASSUMED | {"expected_resale": "70"}))

    assert "Loss USD 10.00" in text
    assert "a day" not in text


@pytest.mark.parametrize(
    ("name", "value", "problem"),
    [
        ("expected_resale", "about 90", "Expected selling price must be"),
        ("tax", "-1", "Tax on the purchase must be"),
        ("minimum_sale_days", "9", "sale days"),
    ],
)
def test_an_assumption_that_makes_no_sense_is_explained_beside_the_form(
    browser, name, value, problem
):
    page = browser.get(PAGE, params=ASSUMED | {name: value})

    assert page.status_code == 400
    assert problem in page.text
    assert "Asking price USD 55.00" in _text(page)  # the rest of the page is still there
    for typed in (value, "100", "10", "8"):
        assert f'value="{typed}"' in page.text or typed == "100" and name == "expected_resale"
    assert "Save snapshot" not in page.text  # it would keep a result without them


def test_a_double_click_notes_a_price_once(browser):
    price = PRICE | {"form_token": _token(browser.get(PAGE))}
    first = _press(browser, f"{PAGE}/comparables", **price)
    again = _press(browser, f"{PAGE}/comparables", **price)
    assert first.headers["location"] == again.headers["location"]
    assert len(_rows(browser)) == 1

    # The browser gave up on the first answer, so it does not know that list of prices.
    browser.cookies.clear()
    _press(browser, f"{PAGE}/comparables", **price)
    assert _text(browser.get(PAGE)).count("USD 145.50 sold 2026-09-10 on eBay") == 1

    _press(browser, f"{PAGE}/comparables", **price | {"price": "150"})
    text = _text(browser.get(PAGE))
    assert "USD 145.50 sold" in text and "USD 150.00 sold" in text


def test_prices_count_for_everything_in_the_listing(browser):
    text = _text(browser.get(PAGE))
    for field in ("Price (USD)", "Expected selling price (USD)"):
        assert f" {field} For a lot, the price of the whole lot. " in text


def test_a_price_is_noted_without_losing_the_assumptions(browser):
    page = browser.get(PAGE, params=ASSUMED)
    add = re.search(r'action="([^"]+/comparables[^"/]*)"', page.text).group(1).replace("&amp;", "&")

    noted = _press(browser, add, **PRICE)

    assert noted.status_code == 303
    page = _follow(browser, noted)
    text = _text(page)
    assert "Price added. It is kept until Flipper restarts." in text
    assert "USD 145.50 sold 2026-09-10 on eBay" in text
    assert "Used, tested working. Comparable camera." in text
    assert "Profit USD 20.00" in text  # still worked out with the same assumptions
    assert "/ 10" in text


def test_a_refused_price_keeps_what_was_typed(browser):
    refused = _press(
        browser, f"{PAGE}/comparables?tax=2", **PRICE | {"source_url": "http://unsafe.example"}
    )

    assert refused.status_code == 400
    assert "The link must start with https://" in refused.text
    for typed in ("145.50", "Comparable camera", "http://unsafe.example", "2026-09-10"):
        assert f'value="{typed}"' in refused.text
    assert 'name="tax" value="2"' in refused.text
    assert _rows(browser) == []


@pytest.mark.parametrize(
    ("name", "value"),
    [("price", "many"), ("observed_date", "soon"), ("evidence_type", ""), ("condition", "shiny")],
)
def test_no_wrong_entry_ends_in_a_message_for_programmers(browser, name, value):
    refused = _press(browser, f"{PAGE}/comparables", **PRICE | {name: value})

    assert refused.status_code == 400
    alert = re.search(r'role="alert">([^<]+)<', refused.text).group(1)
    for word in ("isoformat", "ComparableType", "ComparableCondition", "Invalid", "&#39;"):
        assert word not in alert
    assert _rows(browser) == []


def test_a_price_is_corrected_in_its_own_form_and_removed(browser):
    _press(browser, f"{PAGE}/comparables", **PRICE)
    number = _rows(browser)[0].comparable_id

    refused = _press(
        browser, f"{PAGE}/comparables/{number}/edit", **PRICE | {"price": "1x", "title": "Better"}
    )
    assert refused.status_code == 400
    assert 'value="1x"' in refused.text and 'value="Better"' in refused.text
    assert str(_rows(browser)[0].comparable.price.amount) == "145.50"

    changed = _press(browser, f"{PAGE}/comparables/{number}/edit", **PRICE | {"price": "150"})
    assert "USD 150.00 sold 2026-09-10 on eBay" in _text(_follow(browser, changed))
    gone = _press(browser, f"{PAGE}/comparables/{number}/remove", confirm="1")
    assert "Price removed." in _text(_follow(browser, gone))
    assert _rows(browser) == []


def test_several_prices_are_summed_up_by_kind(browser):
    for price in ("120", "90", "110"):
        _press(browser, f"{PAGE}/comparables", **PRICE | {"price": price})
    _press(
        browser,
        f"{PAGE}/comparables",
        **PRICE | {"price": "160", "evidence_type": "active_asking", "event_date": ""},
    )

    text = _text(browser.get(PAGE))

    assert "3 sold, from USD 90.00 to USD 120.00, with USD 110.00 in the middle." in text
    assert "USD 160.00 asking price, seen 2026-09-17 on eBay" in text


def test_a_refused_purchase_keeps_what_was_typed(browser, store):
    bought = {"acquisition_cost": "47.2x", "acquired_at": "2026-09-17"}
    refused = _press(browser, f"{PAGE}/acquire", **bought, acquisition_source="eBay")

    assert refused.status_code == 400
    amount = "What you paid in total must be a dollar amount such as 249.99."
    assert amount in _text(refused)
    for typed in (*bought.values(), "eBay"):
        assert f'value="{typed}"' in refused.text
    assert re.search(r'<details[^>]*id="bought"[^>]* open', refused.text)
    assert store.list() == []

    for name, typed, reason in (
        ("acquisition_cost", "1.250", "What you paid in total must have at most two decimal"),
        ("acquired_at", "09/17/2026", "Purchase date must be a date such as 2026-09-01."),
        ("acquisition_source", "a" * 201, "Where you bought it must be at most 200 characters."),
    ):
        bought = {"acquisition_cost": "47", "acquired_at": "2026-09-17", "acquisition_source": "x"}
        refused = _press(browser, f"{PAGE}/acquire", **bought | {name: typed})
        assert refused.status_code == 400 and reason in _text(refused)
        assert store.list() == []

    in_the_future = {"acquisition_cost": "47.20", "acquired_at": "2999-09-17"}
    refused = _press(browser, f"{PAGE}/acquire", **in_the_future, acquisition_source="eBay")
    assert refused.status_code == 400
    assert "Purchase date cannot be in the future." in _text(refused)
    assert store.list() == []

    missing = _press(browser, f"{PAGE}/acquire", acquisition_source="eBay")
    assert missing.status_code == 400
    assert "Enter what you paid and when you bought it." in _text(missing)
    assert store.list() == []


def test_a_purchase_is_never_filled_in_with_the_asking_price(browser, store):
    page = browser.get(PAGE)
    paid = re.search(r'<input id="bought-acquisition_cost"[^>]*>', page.text).group(0)
    assert 'value=""' in paid and " required" in paid and 'inputmode="decimal"' in paid

    done = _press(
        browser,
        f"{PAGE}/acquire",
        acquisition_cost="47.25",
        acquired_at="2026-09-17",
        acquisition_source="eBay",
    )

    assert done.status_code == 303
    assert "Q0001 added." in _text(_follow(browser, done))
    assert store.get("Q0001").acquisition_cost_cents == 4725


def test_it_becomes_a_possible_purchase_without_copying_the_price(browser, store):
    link = re.search(r'href="(/deals/opportunities/new\?[^"]+)"', browser.get(PAGE).text).group(1)
    sent = parse_qs(urlsplit(link.replace("&amp;", "&")).query)
    assert sent == {
        "title": ["Used mirrorless camera"],
        "category": ["electronics"],
        "source": ["ebay"],
        "source_url": ["https://www.ebay.com/itm/123"],
    }

    form = browser.get(link.replace("&amp;", "&"))

    assert form.status_code == 200
    assert 'value="Used mirrorless camera"' in form.text
    assert 'value="https://www.ebay.com/itm/123"' in form.text
    assert '<option value="ebay" selected>' in form.text
    assert "Look at the asking price there and enter it." in _text(form)
    assert "55.00" not in form.text
    added = _press(
        browser,
        "/deals/opportunities",
        form_token=_token(form),
        title="Used mirrorless camera",
        category="electronics",
        condition="used_tested",
        currency="USD",
        base_price="55",
        source="ebay",
        source_url="https://www.ebay.com/itm/123",
    )
    assert added.status_code == 303
    assert Prospects(store).get("P0001").fields["source_url"] == "https://www.ebay.com/itm/123"


@pytest.mark.parametrize(
    ("error", "status", "text"),
    [
        (EbayDiscoveryError("eBay discovery failed (HTTP 404)"), 404, "It may have ended"),
        (EbayDiscoveryError("eBay discovery failed (HTTP 500)"), 503, "Try again"),
        (EbayDiscoveryError("eBay discovery failed (HTTP 403)"), 503, "your developer keys"),
        (EbayDiscoveryError("eBay discovery is not configured"), 503, "not set up"),
        (ValueError("raw detail"), 503, "cannot be shown"),
    ],
)
def test_a_listing_that_ebay_does_not_return_says_why(browser, monkeypatch, error, status, text):
    class Silent(_Discovery):
        def get_item(self, item_id):
            raise error

    monkeypatch.setattr(web_app, "_discovery", Silent)
    opened = browser.get(PAGE)
    pressed = (
        _press(browser, f"{PAGE}/comparables", **PRICE),
        _press(browser, f"{PAGE}/acquire", acquisition_cost="1", acquired_at="2026-09-17"),
        _press(browser, f"{PAGE}/snapshot", save_token="2" * 32),
    )
    for page in (opened, *pressed):
        assert page.status_code == status
        assert text in _text(page)
        assert "discovery" not in page.text and "raw detail" not in page.text
        assert ("Nothing was saved" in _text(page)) == (page is not opened)
        assert ("There is nothing to show" in _text(page)) == (page is opened)
    assert _rows(browser) == []


def test_what_ebay_leaves_out_is_unknown(browser, monkeypatch):
    class Sparse(_Discovery):
        def get_item(self, item_id):
            return {
                name: value
                for name, value in _discovery_item().items()
                if name not in ("shippingOptions", "condition", "itemWebUrl")
            }

    monkeypatch.setattr(web_app, "_discovery", Sparse)
    page = browser.get(PAGE, params=ASSUMED)

    text = _text(page)
    assert "Shipping to you Unknown" in text and "Condition Not stated" in text
    assert "It would cost you Unknown" in text and "Profit Unknown" in text
    assert "Open the listing" not in text

    needs = "a sold price in US dollars, all of your assumptions, and what shipping to you costs"
    assert f"There is no score yet. It still needs {needs}." in _text(browser.get(PAGE))
