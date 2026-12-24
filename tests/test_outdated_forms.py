"""A form that stayed open while the same record was changed somewhere else.

The owner opens a page on the phone, changes the record on the computer, and then sends the page
that is still open on the phone. It must not put the old values back without a word.
"""

from __future__ import annotations

import html
import re
from datetime import date
from html.parser import HTMLParser

import pytest

from inventory.details import ItemDetailsRepository, parse_details
from inventory.store import InventoryStore
from marketplace.fee_profiles import FeeProfiles
from marketplace.listings import MarketplaceListings
from marketplace.offers import Offers
from research.evidence import Comparables, parse_comparable
from research.prospects import Prospects
from sales.recording import ManualSales, parse_sale_facts
from tests.page_forms import read_form
from tests.test_item_pages import _add
from tests.web_client import local_client
from web.app import app

CHANGED = "This was changed after you opened the page, so nothing was saved yet."
PRICE = {
    "evidence_type": "sold",
    "price": "640.00",
    "event_date": "2026-06-02",
    "observed_date": "2026-06-03",
    "currency": "USD",
    "condition": "used_tested",
}


@pytest.fixture
def browser(monkeypatch, tmp_path):
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "forms.db"))
    return local_client(app, follow_redirects=False)


@pytest.fixture
def store(browser, tmp_path):
    """Q0001 with one of everything, Q0002 that was sold, and P0001 that may be bought."""
    store = InventoryStore(tmp_path / "forms.db")
    item = _add(store, "RTX 4080", price="600", tax="0", acquired_on="2026-05-01")
    details = {"category": "gpu", "brand": "NVIDIA", "model": "RTX 4080", "condition": "open_box"}
    ItemDetailsRepository(store).save(item, parse_details(details))
    MarketplaceListings(store).start(
        item, platform="ebay", asking_price="800", listed_on="2026-06-01"
    )
    Offers(store).receive(item, amount="700", received_on="2026-06-10", listing_id="L000001")
    Comparables(store).add(item, parse_comparable(PRICE, today=date(2026, 6, 30)))
    sold = _add(store, "Ryzen 7 7700X", paid="150", acquired_on="2026-05-01")
    ManualSales(store).record(
        sold,
        parse_sale_facts(
            {"marketplace": "eBay", "price": "200", "buyer_shipping": "0", "sold_on": "2026-06-20"}
        ),
    )
    Prospects(store).create(
        {
            "title": "Samsung 9100 PRO 2TB",
            "category": "electronics",
            "condition": "open_box",
            "base_price": "180.00",
            "currency": "USD",
            "source": "facebook-marketplace",
        }
    )
    Comparables(store).add("P0001", parse_comparable(PRICE, today=date(2026, 6, 30)))
    FeeProfiles(store).from_preset("ebay_no_store")
    return store


ITEM, SALE, DEAL = "/inventory/Q0001", "/sales/S000001", "/deals/opportunities/P0001"
# The page, its form, what the computer changed, and what the phone changed later.
FORMS = {
    "item": (f"{ITEM}/edit", f"{ITEM}/edit", ("title", "RTX 4080 FE"), ("source", "eBay")),
    "notes": (f"{ITEM}/edit", f"{ITEM}/edit", ("notes", "One\nTwo"), ("title", "RTX 4080 FE")),
    "details": (f"{ITEM}/details", f"{ITEM}/details", ("brand", "ASUS"), ("model", "TUF 4080")),
    "answer": (
        f"{ITEM}/details",
        f"{ITEM}/details",
        ("condition", "used_tested"),
        ("attr:memory_gb", "16 GB"),
    ),
    "purchase": (f"{ITEM}/costs", f"{ITEM}/costs", ("price", "610.00"), ("shipping", "12.00")),
    "trip": (
        f"{ITEM}/costs",
        f"{ITEM}/sourcing-travel",
        ("fuel_cost", "8.50"),
        ("round_trip_miles", "24"),
    ),
    "price plan": (
        f"{ITEM}/pricing",
        f"{ITEM}/pricing",
        ("asking_price", "790.00"),
        ("target_profit", "50.00"),
    ),
    "listing text": (
        f"{ITEM}/listing?for=ebay",
        f"{ITEM}/listing",
        ("title", "RTX 4080 Founders Edition, tested"),
        ("description", "Written by hand."),
    ),
    "listing": (
        f"{ITEM}/listings/L000001",
        f"{ITEM}/listings/L000001",
        ("buyer_shipping", "15.00"),
        ("note", "Photos are on the phone"),
    ),
    "offer": (
        f"{ITEM}/offers/O000001",
        f"{ITEM}/offers/O000001",
        ("amount", "710.00"),
        ("note", "Wants it by Friday"),
    ),
    "found price": (
        f"{ITEM}/research/comparables/M000001",
        f"{ITEM}/research/comparables/M000001/edit",
        ("price", "630.00"),
        ("notes", "With the box"),
    ),
    "sale": (f"{SALE}/edit", f"{SALE}/edit", ("price", "190.00"), ("note", "Paid in cash")),
    "possible purchase": (
        f"{DEAL}/edit",
        f"{DEAL}/edit",
        ("base_price", "170.00"),
        ("location_text", "Raleigh"),
    ),
    "buying plan": (
        DEAL,
        f"{DEAL}/plan",
        ("expected_resale", "240.00"),
        ("target_profit", "30.00"),
    ),
    "its found price": (
        f"{DEAL}/comparables/M000002",
        f"{DEAL}/comparables/M000002/edit",
        ("price", "630.00"),
        ("notes", "With the box"),
    ),
    "fees": (
        "/settings/fees/1",
        "/settings/fees/1",
        ("promoted", "4"),
        ("name", "eBay, promoted at 4%"),
    ),
}
EVERY_FORM = pytest.mark.parametrize(
    ("address", "action", "theirs", "mine"), FORMS.values(), ids=FORMS.keys()
)


def _alerts(page) -> list[str]:
    return [
        html.unescape(text)
        for text in re.findall(r'<p class="notice error" role="alert">(.*?)</p>', page.text)
    ]


def _lines(text: str) -> str:
    return text.replace("\r\n", "\n")


@EVERY_FORM
def test_an_outdated_form_does_not_replace_newer_values(
    browser, store, address, action, theirs, mine
):
    phone = read_form(browser.get(address), action)
    computer = phone | dict([theirs])
    assert browser.post(action, data=computer).status_code == 303

    page = browser.post(action, data=phone | dict([mine]))

    assert page.status_code == 400
    [alert] = _alerts(page)
    assert alert.startswith(CHANGED)
    again = read_form(page, action)
    assert _lines(again[theirs[0]]) == theirs[1], "the newer value is filled in"
    assert again[mine[0]] == mine[1], "what was typed is kept"
    stored = read_form(browser.get(address), action)
    assert _lines(stored[theirs[0]]) == theirs[1]
    assert stored[mine[0]] != mine[1]

    assert browser.post(action, data=again).status_code == 303
    stored = read_form(browser.get(address), action)
    assert (_lines(stored[theirs[0]]), stored[mine[0]]) == (theirs[1], mine[1])


@EVERY_FORM
def test_a_form_that_nothing_overtook_is_simply_saved(
    browser, store, address, action, theirs, mine
):
    form = read_form(browser.get(address), action)
    assert browser.post(action, data=form | dict([mine])).status_code == 303
    assert read_form(browser.get(address), action)[mine[0]] == mine[1]


@EVERY_FORM
def test_going_back_and_saving_once_more_needs_no_second_try(
    browser, store, address, action, theirs, mine
):
    first = read_form(browser.get(address), action) | dict([theirs])
    assert browser.post(action, data=first).status_code == 303
    # The browser brings back the old page with everything that was typed into it.
    assert browser.post(action, data=first | dict([mine])).status_code == 303
    stored = read_form(browser.get(address), action)
    assert (_lines(stored[theirs[0]]), stored[mine[0]]) == (theirs[1], mine[1])


def _newer(page) -> dict[str, str]:
    """What the page says beside a field about the value that is stored now."""
    found = re.findall(
        r'<(p|details) class="field-newer" id="([^"]+)-newer">(.*?)</\1>', page.text, re.S
    )
    return {field: " ".join(re.sub(r"<[^>]+>", " ", text).split()) for _, field, text in found}


def _overtake(browser, address, action, theirs, mine):
    """Save ``theirs`` while the page is open, then send that page with ``mine``."""
    phone = read_form(browser.get(address), action)
    assert browser.post(action, data=phone | theirs).status_code == 303
    page = browser.post(action, data=phone | mine)
    assert page.status_code == 400
    return page


class _Folded(HTMLParser):
    """Find the notes about newer values that are folded away."""

    def __init__(self) -> None:
        super().__init__()
        self.open: list[bool] = []
        self.hidden: list[str] = []

    def handle_starttag(self, tag, attrs):
        given = dict(attrs)
        if given.get("class") == "field-newer" and not all(self.open):
            self.hidden.append(given["id"])
        if tag == "details":
            self.open.append("open" in given)

    def handle_endtag(self, tag):
        if tag == "details":
            self.open.pop()


@pytest.mark.parametrize(
    ("address", "action", "before", "theirs", "mine", "noted"),
    [
        (
            f"{ITEM}/edit",
            f"{ITEM}/edit",
            {"marketplace": "eBay", "marketplace_item_id": "110001", "marketplace_sku": "GPU-1"},
            {"marketplace": "", "marketplace_item_id": "", "marketplace_sku": ""},
            {"title": "RTX 4080 FE"},
            "edit-marketplace_sku",
        ),
        (
            f"{ITEM}/pricing",
            f"{ITEM}/pricing",
            {"fee_rate_percent": "13", "fixed_fee": "0.40"},
            {"fee_profile": "1"},
            {"fee_rate_percent": "12"},
            "plan-fee_rate_percent",
        ),
        (
            DEAL,
            f"{DEAL}/plan",
            {"selling_fees": "20.00"},
            {"fee_profile": "1"},
            {"selling_fees": "25.00"},
            "plan-selling_fees",
        ),
        (
            DEAL,
            f"{DEAL}/plan",
            {"one_way_miles": "10", "vehicle_mpg": "30", "gas_price": "3"},
            {"one_way_miles": "", "vehicle_mpg": "", "gas_price": ""},
            {"target_profit": "30.00"},
            "plan-one_way_miles",
        ),
        (
            f"{ITEM}/research/comparables/M000001",
            f"{ITEM}/research/comparables/M000001/edit",
            {"adjustment_percent": "-5", "adjustment_note": "No box"},
            {"adjustment_percent": "", "adjustment_note": ""},
            {"price": "630.00"},
            "price-adjustment_note",
        ),
    ],
    ids=["eBay link", "own fee rate", "own selling fees", "trip parts", "adjustment"],
)
def test_no_newer_value_is_folded_away(
    browser, store, address, action, before, theirs, mine, noted
):
    first = read_form(browser.get(address), action) | before
    assert browser.post(action, data=first).status_code == 303
    page = _overtake(browser, address, action, theirs, mine)
    reader = _Folded()
    reader.feed(page.text)
    assert noted in _newer(page)
    assert reader.hidden == []


def test_two_changes_of_the_same_field_show_both(browser, store):
    address = f"{SALE}/edit"
    page = _overtake(browser, address, address, {"price": "190.00"}, {"price": "195.00"})

    assert _newer(page) == {"sale-price": "Stored now: 190.00. Saving replaces it."}
    assert 'aria-describedby="sale-price-newer"' in page.text
    again = read_form(page, address)
    assert again["price"] == "195.00"
    assert browser.post(address, data=again).status_code == 303
    assert read_form(browser.get(address), address)["price"] == "195.00"


@pytest.mark.parametrize(
    ("address", "action", "name", "before"),
    [
        (f"{ITEM}?edit_notes=true", f"{ITEM}/notes", "notes", "Bought from a neighbor"),
        (f"{ITEM}/listing?for=ebay", f"{ITEM}/listing/flaws", "flaws", "A scratch on the shroud"),
    ],
    ids=["notes", "flaws"],
)
def test_a_form_with_a_single_text_shows_both_versions(
    browser, store, address, action, name, before
):
    first = read_form(browser.get(address), action) | {name: before}
    assert browser.post(action, data=first).status_code == 303

    page = _overtake(browser, address, action, {name: "From the computer"}, {name: "By phone"})

    [alert] = _alerts(page)
    assert alert.startswith(CHANGED)
    [note] = _newer(page).values()
    assert note == "Show what is stored now. Saving replaces it. From the computer"
    again = read_form(page, action)
    assert again[name] == "By phone"
    assert read_form(browser.get(address), action)[name] == "From the computer"
    assert browser.post(action, data=again).status_code == 303
    assert read_form(browser.get(address), action)[name] == "By phone"


def test_a_choice_that_changed_is_named_the_way_the_list_names_it(browser, store):
    address = f"{ITEM}/details"
    page = _overtake(
        browser, address, address, {"condition": "for_parts"}, {"condition": "used_untested"}
    )
    assert _newer(page) == {
        "details-condition": "Stored now: For parts or not working. Saving replaces it."
    }


def test_a_long_text_that_changed_can_be_opened(browser, store):
    address = f"{ITEM}/edit"
    page = _overtake(browser, address, address, {"notes": "One\nTwo"}, {"notes": "Three"})
    assert _newer(page) == {
        "edit-notes": "Show what is stored now. Saving replaces it. One Two",
    }
    assert read_form(page, address)["notes"] == "Three"


def test_a_field_that_was_emptied_says_so(browser, store):
    address = f"{ITEM}/edit"
    page = _overtake(browser, address, address, {"acquired_at": ""}, {"acquired_at": "2026-05-02"})
    assert _newer(page) == {"edit-acquired_at": "Stored now: blank. Saving replaces it."}


def test_a_box_that_was_ticked_or_cleared_since_is_shown_that_way(browser, store):
    address, box = f"{ITEM}/details", "included:Original box"
    page = _overtake(browser, address, address, {box: "on"}, {"model": "TUF 4080"})
    again = read_form(page, address)
    assert again[box] == "on"
    assert _newer(page) == {"details-included-Original-box": "Changed after you opened this page."}
    assert browser.post(address, data=again).status_code == 303

    ticked = read_form(browser.get(address), address)
    cleared = {name: value for name, value in ticked.items() if name != box}
    assert browser.post(address, data=cleared).status_code == 303
    page = browser.post(address, data=ticked | {"model": "Suprim 4080"})
    assert page.status_code == 400
    assert box not in read_form(page, address)


def test_another_category_brings_its_own_questions(browser, store):
    address = f"{ITEM}/details"
    phone = read_form(browser.get(address), address)
    computer = read_form(browser.get(f"{address}?category=cpu"), address)
    assert browser.post(address, data=computer).status_code == 303
    page = browser.post(address, data=phone | {"model": "TUF 4080"})
    assert page.status_code == 400
    assert _newer(page) == {"details-category": "Changed after you opened this page."}
    again = read_form(page, address)
    assert (again["category"], again["model"]) == ("cpu", "TUF 4080")
    assert "attr:memory_gb" not in again


def test_correcting_a_mistake_does_not_hide_what_was_stored_meanwhile(browser, store):
    address = f"{SALE}/edit"
    phone = read_form(browser.get(address), address)
    refused = browser.post(address, data=phone | {"price": "a lot"})
    assert refused.status_code == 400
    assert not any(alert.startswith(CHANGED) for alert in _alerts(refused))
    assert browser.post(address, data=phone | {"note": "Paid in cash"}).status_code == 303

    page = browser.post(address, data=read_form(refused, address) | {"price": "190.00"})

    assert page.status_code == 400
    assert _alerts(page)[0].startswith(CHANGED)
    again = read_form(page, address)
    assert (again["price"], again["note"]) == ("190.00", "Paid in cash")


@pytest.mark.parametrize(
    "mark",
    ["", "not one", "[1]", "[" * 60_000, '{"price": ["x"]}'],
    ids=["blank", "words", "a list", "endless", "no text"],
)
def test_a_mark_that_cannot_be_read_protects_all_the_same(browser, store, mark):
    address = f"{SALE}/edit"
    phone = read_form(browser.get(address), address) | {"opened_with": mark, "price": "1.00"}
    page = browser.post(address, data=phone)
    assert page.status_code == 400
    assert _newer(page) == {"sale-price": "Stored now: 200.00. Saving replaces it."}


def test_a_form_that_does_not_say_what_it_was_opened_with_is_saved(browser, store):
    """Such as one that is sent by a script, or a page from before an update of Flipper."""
    address = f"{SALE}/edit"
    phone = read_form(browser.get(address), address)
    del phone["opened_with"]
    assert browser.post(address, data=phone | {"price": "190.00"}).status_code == 303
