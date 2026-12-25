"""The pages of one item, used the way a browser uses them."""

import html
import re
from datetime import date
from decimal import Decimal

import pytest

from hardware.catalog import CATEGORIES
from inventory.costs import CostLedger
from inventory.details import ItemDetailsRepository, parse_details
from inventory.events import ItemHistory
from inventory.intake import add_item, parse_new_item
from inventory.store import InventoryStore
from marketplace.listings import MarketplaceListings
from research.evidence import Comparables, parse_comparable
from research.prospects import Prospects
from research.values import ItemValues
from sales.recording import ManualSales, parse_sale_facts
from tests.page_forms import folded_away, read_form, said
from tests.web_client import local_client
from web.app import app
from web.context import unbroken
from web.item_page import TABS

SERIAL = "SN-4080-FE-00137"
ITEM = "/inventory/Q0001"
DEAL = "/deals/opportunities/P0001"


@pytest.fixture
def browser(monkeypatch, tmp_path):
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "items.db"))
    return local_client(app, follow_redirects=False)


@pytest.fixture
def store(browser, tmp_path):
    return InventoryStore(tmp_path / "items.db")


def _text(response) -> str:
    """What a person reads: the page without its markup."""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", response.text)).split())


def _token(page) -> str:
    return re.search(r'name="form_token" value="([0-9a-f]+)"', page.text)[1]


def _press(browser, path, **fields):
    """Send a form the way a browser does, which names its encoding even when it has no fields."""
    encoded = {"Content-Type": "application/x-www-form-urlencoded"}
    return browser.post(path, data=fields, headers=encoded)


def _follow(browser, response):
    assert response.status_code == 303, response.text[:400]
    return browser.get(response.headers["location"].partition("#")[0])


def _buttons(page) -> list[str]:
    """What the buttons that send a form say, in their order. The Enter key presses the first."""
    main = page.text.partition("<main")[2]
    return re.findall(r'<button[^>]* type="submit"[^>]*>([^<]+)</button>', main)


def _add(store, title="RTX 4080", *, paid=None, **fields):
    """Add an item with what the test needs. ``paid`` is everything it cost."""
    cost = {} if paid is None else {"price": paid, "all_in": "yes"}
    item = parse_new_item({"title": title, **cost, **fields}, now=store.now())
    return add_item(store, item).inventory_id


def _watch(store) -> str:
    """Add something that was seen for sale and is not bought yet."""
    fields = {"title": "RX 7900 XT", "category": "gpu", "condition": "used_tested"}
    offered = {"base_price": "500", "currency": "USD", "source": "facebook-marketplace"}
    return Prospects(store).create(fields | offered).prospect_id


# Adding an item


def test_a_title_is_enough_to_add_an_item_and_nothing_else_is_made_up(browser, store):
    page = browser.get("/inventory/new")
    answer = browser.post("/inventory/new", data={"title": "360mm AIO cooler"})

    assert "Only a title is required." in page.text
    assert answer.headers["location"].startswith("/inventory/Q0001/details?notice=")
    assert (
        "Q0001 added. Still unknown: purchase price, purchase tax, shipping to you, purchase date."
        in _text(_follow(browser, answer))
    )
    record = store.get("Q0001")
    assert (record.title, record.source, record.acquired_at) == ("360mm AIO cooler", None, None)
    assert record.acquisition_cost_cents is None
    overview = _text(browser.get("/inventory/Q0001"))
    assert "You paid Unknown Add the price to see any profit" in overview
    assert "USD 0.00" not in overview


def test_blank_tax_and_shipping_stay_unknown_unless_the_price_is_everything_paid(browser, store):
    browser.post("/inventory/new", data={"title": "Ryzen 7 7700X", "price": "165"})
    browser.post("/inventory/new", data={"title": "RTX 4080", "price": "560", "all_in": "yes"})
    browser.post(
        "/inventory/new",
        data={"title": "T700 4TB", "price": "310", "tax": "24.80", "shipping": "0"},
    )

    assert store.get("Q0001").cost_basis.missing == ("purchase tax", "shipping to you")
    assert store.get("Q0002").cost_basis.complete
    assert store.get("Q0003").cost_basis.recorded == Decimal("334.80")
    listing = _text(browser.get("/inventory"))
    assert "USD 165.00 Purchase tax, shipping to you unknown" in listing
    assert "USD 334.80" in listing


def test_a_general_item_stands_once_among_the_categories(browser):
    page = browser.get("/inventory/new").text
    choices = page.partition('name="category"')[2].partition("</select>")[0]
    assert choices.count("General item") == 1
    assert '<option value="">Not recorded</option>' in choices


def test_a_double_click_adds_one_item(browser, store):
    fields = {"title": "Ryzen 7 7700X", "form_token": _token(browser.get("/inventory/new"))}
    first = browser.post("/inventory/new", data=fields)
    second = browser.post("/inventory/new", data=fields)

    assert first.headers["location"] == second.headers["location"]
    assert [record.inventory_id for record in store.list()] == ["Q0001"]

    # A form opened again is a new form, so the same title can be added on purpose.
    fields["form_token"] = _token(browser.get("/inventory/new"))
    assert "/inventory/Q0002/" in browser.post("/inventory/new", data=fields).headers["location"]


def test_what_is_entered_after_going_back_is_recorded_too(browser, store):
    """Browsers bring back a page with its form filled in, and with its token."""
    first = {"title": "Ryzen 7 7700X", "form_token": _token(browser.get("/inventory/new"))}
    browser.post("/inventory/new", data=first)
    second = browser.post("/inventory/new", data=first | {"title": "Ryzen 9 9950X"})
    assert "/inventory/Q0002/" in second.headers["location"]
    assert [item.title for item in store.list()] == ["Ryzen 7 7700X", "Ryzen 9 9950X"]

    costs = "/inventory/Q0001/costs"
    repair = {
        "category": "repair",
        "incurred_on": "2026-12-03",
        "form_token": _token(browser.get(costs)),
    }
    for amount, number in (("10", "E000001"), ("25", "E000002"), ("25", "E000002")):
        added = browser.post("/inventory/Q0001/expenses", data=repair | {"amount": amount})
        assert said(added).endswith(f" added as {number}.")
    assert sorted(cost.amount_cents for cost in CostLedger(store).list_expenses()) == [1000, 2500]


@pytest.mark.parametrize(
    ("fields", "problem"),
    [
        ({"title": " ", "price": "20"}, "Title is required."),
        ({"title": "CPU", "price": "twenty"}, "must be a dollar amount"),
        ({"title": "CPU", "price": "20", "tax": "1", "all_in": "yes"}, "everything you paid"),
        ({"title": "CPU", "acquired_on": "2099-01-01"}, "future"),
        ({"title": "CPU", "category": "spaceship"}, "category"),
    ],
)
def test_a_mistake_keeps_what_was_typed_and_stores_nothing(browser, store, fields, problem):
    page = browser.post("/inventory/new", data={**fields, "notes": "from the garage"})

    assert page.status_code == 400
    assert 'class="notice error" role="alert"' in page.text
    assert problem.casefold() in _text(page).casefold()
    assert "from the garage" in page.text
    assert store.list() == []


def test_another_one_copies_the_product_but_not_the_unit(browser, store):
    first = _add(store, "RTX 4080 Founders Edition", source="Facebook", acquired_on="2026-11-02")
    ItemDetailsRepository(store).save(
        first,
        parse_details(
            {
                "category": "gpu",
                "brand": "NVIDIA",
                "model": "GeForce RTX 4080",
                "attr:memory_gb": "16 GB",
                "attr:stress_tested": "yes",
                "condition": "used_tested",
                "condition_notes": "Scratch on the backplate",
                "included:Original box": "on",
                "warranty_status": "active",
            }
        ),
    )

    form = browser.get(f"/inventory/new?like={first}")
    assert "Another one of Q0001." in form.text
    assert '<option value="gpu" selected>' in form.text
    assert '<option value="used_tested" selected>' not in form.text
    assert "Scratch on the backplate" not in form.text

    browser.post("/inventory/new", data={"title": "RTX 4080 FE", "category": "gpu", "like": first})
    copy = ItemDetailsRepository(store).get("Q0002")
    assert (copy.brand, copy.model) == ("NVIDIA", "GeForce RTX 4080")
    assert set(copy.attributes) == {"memory_gb"}
    assert (copy.condition, copy.condition_notes, copy.included) == (None, "", ())
    assert copy.warranty_status is None
    # Another category means another product, so nothing is copied.
    browser.post("/inventory/new", data={"title": "Case", "category": "case", "like": first})
    assert ItemDetailsRepository(store).get("Q0003").brand == ""


def test_a_purchase_date_is_never_made_up(browser, store):
    """Most of what somebody enters on the first evening was bought long ago."""
    form = read_form(browser.get("/inventory/new"), "/inventory/new")
    assert form["acquired_on"] == ""
    added = _follow(browser, _press(browser, "/inventory/new", **form | {"title": "Old fan"}))
    assert "shipping to you, purchase date." in _text(added)
    assert store.get("Q0001").acquired_at is None

    known = form | {"title": "Fan", "acquired_on": "2026-03-04", "price": "5", "all_in": "yes"}
    added = _follow(browser, _press(browser, "/inventory/new", **known))
    assert "Q0002 added." in _text(added) and "Still unknown" not in _text(added)


def test_things_from_one_place_are_added_one_after_the_other(browser, store):
    page = browser.get("/inventory/new")
    fields = read_form(page, "/inventory/new") | {
        "title": "Ryzen 7 7700X",
        "category": "cpu",
        "condition": "used_tested",
        "source": "Local shop",
        "acquired_on": "2026-03-04",
        "price": "165",
        "all_in": "yes",
        "notes": "From the first box",
    }
    assert _buttons(page) == ["Add item", "Add and enter the next one"]
    page = _follow(browser, _press(browser, "/inventory/new", **fields, next="yes"))
    text = _text(page)
    assert "Q0001 added. Open Q0001" in text
    assert "Where and when you bought it are filled in as before." in text

    # What they share is there already, and what differs is not.
    form = read_form(page, "/inventory/new")
    shared = {name: form.get(name) for name in ("source", "acquired_on", "all_in")}
    assert shared == {name: fields[name] for name in shared}
    differs = ("title", "category", "condition", "price", "tax", "shipping", "notes")
    assert {form[name] for name in differs} == {""}
    # Whoever types a title and a price can go on with the Enter key.
    assert _buttons(page) == ["Add and enter the next one", "Add item"]
    assert re.search(r'<input id="new-title"[^>]* autofocus', page.text)

    refused = _press(browser, "/inventory/new", **form | {"price": "much"}, next="yes")
    assert refused.status_code == 400
    assert _buttons(refused) == ["Add and enter the next one", "Add item"]
    last = _press(browser, "/inventory/new", **form | {"title": "Fan", "price": "8"})
    assert last.headers["location"].startswith("/inventory/Q0002/details?")
    assert [(row.source, row.acquired_at) for row in store.list()] == [
        ("Local shop", "2026-03-04")
    ] * 2


def test_what_is_unknown_stays_unknown_for_the_next_one(browser, store):
    fields = {"title": "Fan", "next": "yes"}
    page = _follow(browser, _press(browser, "/inventory/new", **fields))
    form = read_form(page, "/inventory/new")
    assert (form["source"], form["acquired_on"], form.get("all_in")) == ("", "", None)
    assert "Still unknown: purchase price" in _text(page)
    assert "filled in as before" not in _text(page)


def test_the_next_one_of_the_same_product_is_the_same_product(browser, store):
    model = _add(store, "Kingston Fury 32 GB", category="ram", brand="Kingston", paid="60")
    page = browser.get(f"/inventory/new?like={model}")
    fields = read_form(page, "/inventory/new") | {"price": "55", "all_in": "yes"}
    page = _follow(browser, _press(browser, "/inventory/new", **fields, next="yes"))
    assert "Q0002 added." in _text(page) and "Another one of Q0002." in _text(page)
    form = read_form(page, "/inventory/new")
    assert (form["title"], form["category"], form["all_in"]) == (
        "Kingston Fury 32 GB",
        "ram",
        "yes",
    )
    _press(browser, "/inventory/new", **form | {"price": "50"})
    assert ItemDetailsRepository(store).get("Q0003").brand == "Kingston"
    # Opened from the page of an item, it says nothing about how the new one was paid.
    page = browser.get(f"/inventory/new?like={model}")
    assert read_form(page, "/inventory/new").get("all_in") is None


def test_the_other_button_does_not_add_the_same_thing_again(browser, store):
    """After going back, the form is as it was sent. Each button still leads to its own page."""
    fields = read_form(browser.get("/inventory/new"), "/inventory/new") | {"title": "Fan"}
    for _ in range(2):
        added = _press(browser, "/inventory/new", **fields)
        assert added.headers["location"].startswith("/inventory/Q0001/details?")
        again = _press(browser, "/inventory/new", **fields, next="yes")
        assert again.headers["location"].startswith("/inventory/new?notice=")
        assert again.headers["location"].endswith("&after=Q0001")
    assert len(store.list()) == 1


def test_the_next_one_after_an_item_that_does_not_exist_is_not_shown(browser, store):
    assert browser.get("/inventory/new?after=Q0009").status_code == 404


@pytest.mark.parametrize("number", ["P9999", "\x00", "x" * 3000], ids=["free", "nul", "long"])
def test_a_purchase_needs_a_possible_purchase_that_exists(browser, store, number):
    answer = browser.post("/inventory/new", data={"title": "Fan", "prospect": number})
    assert answer.status_code == 400
    assert 'class="notice error"' in answer.text
    assert store.list() == []


def test_buying_a_prospect_moves_its_research_and_can_happen_once(browser, store):
    prospect = Prospects(store).create(
        {
            "source": "facebook-marketplace",
            "title": "RTX 4080, box included",
            "category": "electronics",
            "condition": "unknown",
            "base_price": "600",
            "currency": "USD",
        }
    )
    Comparables(store).add(
        prospect.prospect_id,
        parse_comparable(
            {
                "evidence_type": "sold",
                "price": "775",
                "event_date": "2026-12-01",
                "observed_date": "2026-12-02",
                "source": "eBay",
            },
            today=date(2026, 12, 22),
        ),
    )

    fields = {"title": "RTX 4080", "price": "560", "prospect": prospect.prospect_id}
    assert browser.post("/inventory/new", data=fields).status_code == 303
    again = browser.post("/inventory/new", data=fields)

    moved = Comparables(store).list("Q0001")
    assert [row.comparable().price.amount for row in moved] == [Decimal("775.00")]
    assert Prospects(store).get(prospect.prospect_id).status == "bought"
    assert again.status_code == 400
    assert [record.inventory_id for record in store.list()] == ["Q0001"]


# The list


def test_the_list_filters_and_sorts_by_what_is_recorded(browser, store):
    _add(store, "Card", paid="560", acquired_on="2026-11-02")
    _add(store, "Chip", paid="165", acquired_on="2026-12-12")
    _add(store, "Cooler")
    details = ItemDetailsRepository(store)
    details.save(
        "Q0001",
        parse_details({"category": "gpu", "model": "GeForce RTX 4080", "part_number": "900-1G136"}),
    )
    details.save("Q0002", parse_details({"category": "cpu", "condition": "used_tested"}))

    def shown(query=""):
        page = browser.get(f"/inventory{query}")
        assert page.status_code == 200
        return re.findall(r'class="q-chip">(Q\d+)<', page.text)

    assert shown() == ["Q0002", "Q0001", "Q0003"]
    assert shown("?kind=gpu") == ["Q0001"]
    assert shown("?search=rtx%204080") == ["Q0001"]
    assert shown("?search=900-1g136") == ["Q0001"]
    assert shown("?search=q0003") == ["Q0003"]
    # Unknown amounts and dates come last in both directions.
    assert shown("?sort=cost_asc") == ["Q0002", "Q0001", "Q0003"]
    assert shown("?sort=cost_desc") == ["Q0001", "Q0002", "Q0003"]
    assert shown("?sort=age_desc") == ["Q0001", "Q0002", "Q0003"]
    assert shown("?sort=nonsense") == ["Q0002", "Q0001", "Q0003"]
    nothing = browser.get("/inventory?status=sold")
    assert "No item matches these filters" in nothing.text
    assert "Your inventory is empty" not in nothing.text


def test_an_empty_inventory_points_at_the_first_step(browser):
    page = browser.get("/inventory")

    assert "Your inventory is empty" in page.text
    assert 'href="/inventory/new">Add an item</a>' in page.text
    assert 'class="filters"' not in page.text


# One item


@pytest.mark.parametrize(
    "tab", [tab for tab in TABS if tab.key in {"overview", "details", "costs", "history"}]
)
def test_each_tab_opens_marks_itself_and_answers_404_for_a_missing_item(browser, store, tab):
    _add(store)
    page = browser.get(f"/inventory/Q0001{tab.path}")

    assert page.status_code == 200
    assert f'href="/inventory/Q0001{tab.path}" aria-current="page">{tab.label}</a>' in page.text
    assert page.text.count("<h1") == 1
    assert browser.get(f"/inventory/Q0099{tab.path}").status_code == 404


def test_the_overview_answers_the_four_questions_and_names_the_next_step(browser, store):
    _add(store, "RTX 4080", source="Facebook", paid="560", acquired_on="2026-11-02")

    fresh = _text(browser.get("/inventory/Q0001"))
    assert "You paid USD 560.00 Everything recorded so far" in fresh
    assert "It is worth Not researched" in fresh
    assert "You ask No price yet" in fresh
    assert "You would earn Not known yet Needs an asking price" in fresh
    assert "Say what it is and what condition it is in." in fresh
    assert "Bought from Facebook" in fresh

    MarketplaceListings(store).start(
        "Q0001", platform="facebook", asking_price="700", listed_on="2026-12-01"
    )
    listed = _text(browser.get("/inventory/Q0001"))
    assert "You ask USD 700.00 On Facebook Marketplace" in listed
    assert "Listed on Facebook Marketplace for USD 700.00" in listed
    assert "Not known yet Needs selling fees" in listed


def test_what_was_sold_is_not_listed_any_more(browser, store):
    item = _add(store)
    listing = MarketplaceListings(store).start(
        item, platform="ebay", asking_price="700", listed_on="2026-12-01"
    )
    day = store.get(item).listed_at[:10]
    assert f"Listed since {day}" in _text(browser.get(f"/inventory/{item}"))

    sold = {"marketplace": "eBay", "price": "700", "buyer_shipping": "0", "sold_on": "2026-12-10"}
    ManualSales(store).record(item, parse_sale_facts(sold), listing_id=listing.listing_id)
    overview = _text(browser.get(f"/inventory/{item}"))
    assert f"Listed on {day}" in overview
    assert "Listed since" not in overview


def test_the_listing_it_was_bought_from_is_not_shown_as_its_own(browser, store):
    """Older versions stored the listing found by eBay's search where the owner's own one goes."""
    _add(store, "RTX 4080", paid="560")
    store.update("Q0001", marketplace="ebay", marketplace_item_id="v1|999|0")
    assert "Bought through ebay Listing v1|999|0" in _text(browser.get("/inventory/Q0001"))
    assert "Q0001" not in browser.get("/inventory", params={"linkage": "linked"}).text

    store.update("Q0001", marketplace_item_id="123456789012")
    assert "Linked marketplace ebay Listing 123456789012" in _text(browser.get("/inventory/Q0001"))
    assert "Q0001" in browser.get("/inventory", params={"linkage": "linked"}).text


def test_editing_keeps_unknown_facts_unknown_and_writes_history(browser, store):
    _add(store, "RTX 4080", notes="first")
    page = browser.get("/inventory/Q0001/edit")
    assert 'value="RTX 4080"' in page.text

    answer = browser.post(
        "/inventory/Q0001/edit",
        data={"title": "RTX 4080 FE", "source": "", "acquired_at": "", "notes": "first"},
    )
    assert "Changes saved." in _follow(browser, answer).text
    record = store.get("Q0001")
    assert (record.title, record.source, record.acquired_at) == ("RTX 4080 FE", None, None)
    assert record.quantity == 1

    browser.post("/inventory/Q0001/edit", data={"title": "RTX 4080 FE", "source": "Facebook"})
    assert store.get("Q0001").source == "Facebook"
    assert store.get("Q0001").notes == "first", "a field that was not sent is left alone"

    refused = browser.post("/inventory/Q0001/edit", data={"title": "", "source": "New shop"})
    assert refused.status_code == 400
    assert 'value="New shop"' in refused.text
    assert store.get("Q0001").source == "Facebook"
    history = _text(browser.get("/inventory/Q0001/history"))
    assert "Title : RTX 4080 RTX 4080 FE" in history or "Title RTX 4080 RTX 4080 FE" in history


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("title", "", "Title is required."),
        ("title", "\x00", "Title contains characters that cannot be stored."),
        ("title", "x" * 301, "Title must be at most 300 characters."),
        ("source", "x" * 201, "Where you bought it must be at most 200 characters."),
        ("acquired_at", "2099-01-01", "Purchase date cannot be in the future."),
        ("acquired_at", "2026-02-30", "Purchase date must be a date such as 2026-09-01."),
        ("notes", "x" * 5001, "Notes must be at most 5000 characters."),
        ("marketplace", "a\x07b", "Marketplace contains characters that cannot be stored."),
        ("marketplace_item_id", "x" * 201, "Listing ID must be at most 200 characters."),
        ("marketplace_sku", "x" * 201, "SKU must be at most 200 characters."),
        ("quantity", "1.5", "Quantity must be a whole number from 1 to 9,999."),
    ],
    ids=lambda text: text[:20],
)
def test_a_correction_follows_the_same_rules_as_a_new_item(browser, store, name, value, message):
    _add(store, "RTX 4080", source="Shop", acquired_on="2026-12-01")
    before = store.get("Q0001")
    refused = browser.post("/inventory/Q0001/edit", data={"title": "RTX 4080", name: value})
    assert refused.status_code == 400
    assert message in _text(refused)
    assert store.get("Q0001") == before


def test_a_number_of_another_item_is_named_and_the_form_keeps_what_was_typed(browser, store):
    _add(store, "RTX 4080")
    _add(store, "RTX 4070")
    link = {"marketplace": "eBay", "marketplace_item_id": "123456789012"}
    store.update("Q0001", **link, marketplace_sku="SKU-1")
    typed = {"title": "RTX 4070 Super", "notes": "boxed", "marketplace": "ebay"}

    same_sku = _press(browser, "/inventory/Q0002/edit", **typed, marketplace_sku="SKU-1")
    same_listing = _press(
        browser, "/inventory/Q0002/edit", **typed, marketplace_item_id="123456789012"
    )

    assert (same_sku.status_code, same_listing.status_code) == (400, 400)
    assert "The SKU SKU-1 already belongs to Q0001." in _text(same_sku)
    assert "The listing ID 123456789012 already belongs to Q0001." in _text(same_listing)
    for page, number in ((same_sku, "SKU-1"), (same_listing, "123456789012")):
        assert 'value="RTX 4070 Super"' in page.text
        assert f'value="{number}"' in page.text
    assert (store.get("Q0002").title, store.get("Q0002").marketplace) == ("RTX 4070", None)

    # An undo can meet one, too.
    store.update("Q0001", marketplace_sku=None)
    event = ItemHistory(store).list("Q0001")[0]
    store.update("Q0002", marketplace="eBay", marketplace_sku="SKU-1")
    page = _follow(browser, _press(browser, f"/inventory/Q0001/history/{event.event_id}/undo"))
    assert "The SKU SKU-1 already belongs to Q0002." in _text(page)


def test_a_long_text_from_an_older_record_does_not_block_a_correction(browser, store):
    _add(store, "RTX 4080")
    long = "first line\n" + "x" * 6000
    store.update("Q0001", title="y" * 400, notes=long)
    fields = {"title": "y" * 400, "source": "Shop", "notes": long.replace("\n", "\r\n")}
    page = _follow(browser, _press(browser, "/inventory/Q0001/edit", **fields))
    assert "Changes saved." in _text(page)
    record = store.get("Q0001")
    assert (record.source, record.notes) == ("Shop", long)
    assert ItemHistory(store).list("Q0001")[0].summary == "Edited source"


def test_a_wrong_source_or_date_can_be_made_unknown_again(browser, store):
    _add(store, "RTX 4080", paid="560", source="Wrong shop", acquired_on="2026-12-01")
    fields = {"title": "RTX 4080", "source": "", "acquired_at": "", "notes": ""}
    page = _follow(browser, _press(browser, "/inventory/Q0001/edit", **fields))
    assert "Changes saved." in _text(page)
    record = store.get("Q0001")
    assert (record.source, record.acquired_at) == (None, None)
    # An undo brings both back, as for every other edit.
    event = ItemHistory(store).list("Q0001")[0]
    assert event.summary == "Edited source, purchase date"
    _press(browser, f"/inventory/Q0001/history/{event.event_id}/undo")
    record = store.get("Q0001")
    assert (record.source, record.acquired_at) == ("Wrong shop", "2026-12-01")


def test_an_edit_can_be_undone_once_from_the_history(browser, store):
    _add(store, "RTX 4080")
    store.update("Q0001", title="RTX 4070")
    event = ItemHistory(store).list("Q0001")[0]
    page = browser.get("/inventory/Q0001/history")
    action = f'action="/inventory/Q0001/history/{event.event_id}/undo"'
    assert page.text.count(action) == 1

    undone = _follow(browser, _press(browser, f"/inventory/Q0001/history/{event.event_id}/undo"))
    assert store.get("Q0001").title == "RTX 4080"
    assert action not in undone.text
    assert ">Undone</span>" in undone.text

    again = _follow(browser, _press(browser, f"/inventory/Q0001/history/{event.event_id}/undo"))
    assert 'class="notice error"' in again.text
    assert store.get("Q0001").title == "RTX 4080"
    unknown = _follow(browser, _press(browser, "/inventory/Q0001/history/999/undo"))
    assert 'class="notice error"' in unknown.text


def test_a_refused_archive_form_keeps_the_note(browser, store):
    _add(store, "Dead drive")
    address = "/inventory/Q0001/archive"
    refused = browser.post(address, data={"reason": "", "note": "No longer detected"})
    assert refused.status_code == 400
    assert "Choose what happened to it." in _text(refused)
    assert folded_away(refused, "notice error") == []
    assert read_form(refused, address)["note"] == "No longer detected"
    assert store.get("Q0001").status == "acquired"


def test_a_listing_id_or_a_sku_without_a_marketplace_is_one_on_ebay(browser, store):
    for title in ("RTX 4070", "RTX 4080"):
        _add(store, title)
    page = "/inventory/Q0001/edit"
    empty = {"marketplace": "", "marketplace_item_id": "", "marketplace_sku": ""}
    _press(browser, page, title="RTX 4070", **{**empty, "marketplace_sku": "Q0001"})
    record = store.get("Q0001")
    assert (record.marketplace, record.marketplace_sku) == ("eBay", "Q0001")

    # So it is found to belong to somebody else, too.
    taken = {**empty, "marketplace_sku": "Q0001"}
    refused = _press(browser, "/inventory/Q0002/edit", title="RTX 4080", **taken)
    assert refused.status_code == 400
    assert "The SKU Q0001 already belongs to Q0001." in _text(refused)

    # Whoever wants the link gone has to clear all of it.
    cleared = _press(browser, page, title="RTX 4070", **taken)
    assert cleared.status_code == 400
    assert "Clear the listing ID and the SKU too, or name their marketplace." in _text(cleared)
    assert store.get("Q0001") == record
    _press(browser, page, title="RTX 4070", **empty)
    record = store.get("Q0001")
    assert (record.marketplace, record.marketplace_sku) == (None, None)


def test_an_old_link_without_a_marketplace_does_not_stop_another_correction(browser, store):
    _add(store, "RTX 4070")
    store.update("Q0001", marketplace_sku="OLD-1")
    form = read_form(browser.get("/inventory/Q0001/edit"), "/inventory/Q0001/edit")
    _press(browser, "/inventory/Q0001/edit", **{**form, "title": "RTX 4070 Super"})
    record = store.get("Q0001")
    assert (record.title, record.marketplace) == ("RTX 4070 Super", None)
    assert record.marketplace_sku == "OLD-1"


def test_an_item_that_was_sold_meanwhile_is_not_archived(browser, store):
    _add(store, "Dead drive")
    sold = {"marketplace": "eBay", "price": "20", "buyer_shipping": "0", "sold_on": "2026-06-20"}
    ManualSales(store).record("Q0001", parse_sale_facts(sold))
    late = browser.post("/inventory/Q0001/archive", data={"reason": "kept", "note": "For parts"})
    assert late.status_code == 400
    assert "Nothing was saved." in _text(late)
    assert late.text.index('class="notice error"') < late.text.index('class="next-step"')
    assert store.get("Q0001").status == "sold"


def test_putting_an_item_away_and_bringing_it_back(browser, store, monkeypatch):
    monkeypatch.setattr("web.routes.items.local_today", lambda: date(2026, 12, 20))
    _add(store, "Dead drive", paid="40", acquired_on="2026-11-02")

    opened = read_form(browser.get("/inventory/Q0001"), "/inventory/Q0001/archive")
    assert opened["left_on"] == "2026-12-20"
    fields = opened | {"reason": "disposed", "note": "No longer detected"}
    away, again = (browser.post("/inventory/Q0001/archive", data=fields) for _ in range(2))
    assert away.headers["location"] == again.headers["location"]
    away = _follow(browser, away)
    assert "Q0001 archived. You lost USD 40.00." in _text(away)
    assert _text(browser.get("/inventory/Q0001/history")).count("Archived on 2026-12-20") == 1
    assert "It left your stock 2026-12-20 Thrown away or recycled" in _text(away)
    assert "You lost USD 40.00 What it had cost" in _text(away)
    assert "Take it out of stock without selling it" not in away.text

    back = _follow(browser, _press(browser, "/inventory/Q0001/bring-back"))
    assert "Q0001 is back in stock." in _text(back)
    assert store.get("Q0001").status == "acquired"


@pytest.mark.parametrize(
    ("costs", "reason", "said"),
    [
        ({"paid": "300"}, "kept", "What it cost you, USD 300.00, no longer counts in any total."),
        (
            {"paid": "300"},
            "split",
            "What it cost you, USD 300.00, no longer counts in any total. Give its parts that "
            "cost when you add them.",
        ),
        (
            {"price": "300", "shipping": "0"},
            "other",
            "What it cost you, at least USD 300.00, no longer counts in any total.",
        ),
        ({"paid": "0"}, "other", ""),
        ({}, "other", "What it cost you was never recorded."),
        ({}, "lost", "How much you lost is unknown until you enter what you paid."),
        ({"price": "300", "shipping": "0"}, "lost", "You lost at least USD 300.00."),
        ({"paid": "300"}, "entered_in_error", ""),
    ],
)
def test_archiving_says_what_it_means_for_the_books(browser, store, costs, reason, said):
    _add(store, "Dell workstation", **costs)
    fields = {"reason": reason, "left_on": "2026-12-20"}
    answer = _follow(browser, _press(browser, "/inventory/Q0001/archive", **fields))
    assert f"Q0001 archived.{' ' + said if said else ''} Out of stock." in _text(answer)


def test_the_form_says_beforehand_which_amount_leaves_the_totals(browser, store):
    _add(store, "Dell workstation", price="300", shipping="0")
    text = _text(browser.get("/inventory/Q0001"))
    assert (
        "Thrown away, lost, and sent back count as a loss of what it cost you, less what was "
        "refunded. The other reasons do not: at least USD 300.00 then no longer counts in any "
        "total."
    ) in text
    _add(store, "From a drawer")
    text = _text(browser.get("/inventory/Q0002"))
    assert "less what was refunded. The other reasons do not." in text


def test_an_item_that_is_sent_back_asks_for_the_refund(browser, store):
    _add(store, "RTX 4080", paid="316.40", acquired_on="2026-12-01")
    address = "/inventory/Q0001/archive"
    fields = {"reason": "sent_back", "left_on": "2026-12-19", "note": "Coil whine"}
    refused = browser.post(address, data=fields | {"refund": ""})
    assert refused.status_code == 400
    assert "Enter what the seller paid back, or 0 if nothing came back." in _text(refused)
    kept = read_form(refused, address)
    assert {name: kept[name] for name in fields} == fields

    sent = _press(browser, address, **fields, refund="300", return_shipping="9.60")
    sent = _follow(browser, sent)
    assert "Q0001 archived. You lost USD 26.00." in _text(sent)
    assert "You lost USD 26.00 What was not refunded" in _text(sent)
    assert "refund" not in read_form(sent, address)  # from here on it is one of its costs
    costs = _text(browser.get("/inventory/Q0001/costs"))
    assert "Refund from the seller" in costs and "Sending it back to the seller" in costs
    back = _follow(browser, _press(browser, "/inventory/Q0001/bring-back"))
    text = _text(back)
    both = "The refund of USD 300.00 and USD 9.60 for sending it back are"
    assert f"Q0001 is back in stock. {both} still among its costs." in text

    # They count already, so the form does not ask for them a second time.
    assert f"{both} already among its costs. You can void them under Added since" in text
    form = read_form(back, address)
    assert "refund" not in form and "return_shipping" not in form
    CostLedger(store).void_expense("E000001")
    page = browser.get("/inventory/Q0001")
    assert "USD 9.60 for sending it back is already among its costs. You can void it" in _text(page)
    form = read_form(page, address)
    assert "refund" in form and "return_shipping" not in form


def test_an_earlier_refund_is_named_so_that_it_is_not_entered_twice(browser, store):
    _add(store, "RTX 4080", paid="300")
    CostLedger(store).add_expense(
        "Q0001", category="seller_refund", amount="20", incurred_on="2026-12-04"
    )
    text = _text(browser.get("/inventory/Q0001"))
    assert "USD 20.00 is already among its costs. Enter only what came on top of that." in text


def test_when_and_why_an_item_left_can_be_corrected(browser, store):
    _add(store, "Fan", paid="40", acquired_on="2026-12-01")
    address = "/inventory/Q0001/archive"
    _press(browser, address, reason="lost", left_on="2026-12-19", note="In the post")
    opened = read_form(browser.get("/inventory/Q0001"), address)
    assert {name: opened[name] for name in ("reason", "left_on", "note")} == {
        "reason": "lost",
        "left_on": "2026-12-19",
        "note": "In the post",
    }

    elsewhere = _press(browser, address, **opened | {"note": "In the post, claim refused"})
    assert "Changes saved." in _text(_follow(browser, elsewhere))
    late = browser.post(address, data=opened | {"left_on": "2026-12-20"})
    assert late.status_code == 400
    assert "This was changed after you opened the page" in _text(late)
    assert folded_away(late, "notice error") == []
    assert store.get("Q0001").left_on == "2026-12-19"

    _press(browser, address, **read_form(late, address))
    record = store.get("Q0001")
    assert (record.left_on, record.archive_note) == ("2026-12-20", "In the post, claim refused")


def test_an_item_without_a_reason_can_get_one(browser, store):
    _add(store, "Fan", paid="40")
    store.transition_status("Q0001", "archived")
    page = browser.get("/inventory/Q0001")
    assert folded_away(page, "form") == []
    assert "Save" in _text(page)
    answer = _press(browser, "/inventory/Q0001/archive", reason="lost", left_on="2026-12-19")
    assert "You lost USD 40.00 What it had cost" in _text(_follow(browser, answer))


# Details and serial numbers


@pytest.mark.parametrize("spec", CATEGORIES, ids=lambda spec: spec.key)
def test_every_category_asks_its_own_questions(browser, store, spec):
    _add(store)
    page = browser.get(f"/inventory/Q0001/details?category={spec.key}")

    assert page.status_code == 200
    assert f'<input type="hidden" name="category" value="{spec.key}">' in page.text
    for attribute in spec.attributes:
        assert f'name="attr:{attribute.key}"' in page.text
    for accessory in spec.accessories:
        assert html.escape(accessory, quote=False).replace("'", "&#39;") in page.text
    ids = re.findall(r'\sid="([^"]+)"', page.text)
    assert len(ids) == len(set(ids)), "every id has to be unique"
    assert set(re.findall(r'<label for="([^"]+)"', page.text)) <= set(ids)
    # Looking at another category's questions saves nothing.
    assert ItemDetailsRepository(store).get("Q0001") is None


def test_details_are_saved_shown_and_corrected(browser, store):
    _add(store, "RTX 4080")
    fields = {
        "category": "gpu",
        "brand": "NVIDIA",
        "model": "GeForce RTX 4080",
        "attr:memory_gb": "16",
        "condition": "used_tested",
        "cosmetic_grade": "good",
        "condition_notes": "Light scratch on the backplate <b>",
        "included:Original box": "on",
        "missing": "Support bracket",
        "warranty_status": "active",
        "warranty_expires_on": "2099-01-01",
    }
    saved = _follow(browser, browser.post("/inventory/Q0001/details", data=fields))

    text = _text(saved)
    for shown in ("Details saved.", "Graphics card (GPU)", "16 GB", "Used, tested working"):
        assert shown in text
    assert "Light scratch on the backplate &lt;b&gt;" in saved.text
    assert "Support bracket" in text
    unchanged = browser.post("/inventory/Q0001/details", data=fields)
    assert "Nothing was changed." in _follow(browser, unchanged).text

    refused = browser.post(
        "/inventory/Q0001/details", data={**fields, "attr:memory_gb": "sixteen", "brand": "ASUS"}
    )
    assert refused.status_code == 400
    assert 'value="sixteen"' in refused.text and 'value="ASUS"' in refused.text
    assert ItemDetailsRepository(store).get("Q0001").brand == "NVIDIA"


def test_a_serial_number_is_shown_only_when_asked_and_never_put_in_an_address(browser, store):
    _add(store)
    saved = browser.post(
        "/inventory/Q0001/serials", data={"serial_number": SERIAL, "label": "Card"}
    )
    assert SERIAL not in saved.headers["location"]
    assert "00137" not in saved.headers["location"]
    key = ItemDetailsRepository(store).serials("Q0001")[0].key

    for path in ("", "/details", "/history", "/costs", "/listing"):
        assert SERIAL not in browser.get(f"/inventory/Q0001{path}").text, path
    for path in ("/inventory", "/exports/inventory.csv", f"/inventory?search={SERIAL[:6]}"):
        assert SERIAL not in browser.get(path).text, path

    shown = _press(browser, f"/inventory/Q0001/serials/{key}/show")
    assert shown.status_code == 200
    assert SERIAL in shown.text
    assert shown.headers["cache-control"] == "no-store"
    assert browser.get(f"/inventory/Q0001/serials/{key}/show").status_code == 405
    # The key of one item's serial number does not open it through another item.
    _add(store, "Other")
    assert _press(browser, f"/inventory/Q0002/serials/{key}/show").status_code == 404

    double = browser.post("/inventory/Q0001/serials", data={"serial_number": SERIAL})
    assert double.status_code == 400 and "already recorded" in double.text
    # Only the field shows it, because the owner has just typed it there.
    assert double.text.count(SERIAL) == 1
    assert read_form(double, "/inventory/Q0001/serials")["serial_number"] == SERIAL
    assert _press(browser, f"/inventory/Q0001/serials/{key}/remove").status_code == 303
    assert ItemDetailsRepository(store).serials("Q0001") == []


def test_a_refused_serial_number_keeps_what_was_typed(browser, store):
    _add(store)
    address = "/inventory/Q0001/serials"
    refused = browser.post(address, data={"serial_number": SERIAL, "label": "Drive 1" * 20})
    assert refused.status_code == 400
    assert "Serial number label must be at most 60 characters." in _text(refused)
    typed = read_form(refused, address)
    assert (typed["serial_number"], typed["label"]) == (SERIAL, "Drive 1" * 20)
    assert ItemDetailsRepository(store).serials("Q0001") == []


def test_a_serial_number_that_no_item_has_stays_in_the_field(browser, store):
    _add(store)
    page = browser.post("/inventory/find-serial", data={"serial_number": SERIAL})
    assert page.status_code == 200
    assert folded_away(page, "notice error") == []
    assert read_form(page, "/inventory/find-serial")["serial_number"] == SERIAL
    assert "No item has that serial number." in _text(page)


def test_a_returned_unit_is_found_by_its_serial_number(browser, store):
    _add(store, "Card")
    _add(store, "Chip")
    ItemDetailsRepository(store).add_serial("Q0002", SERIAL)

    found = browser.post("/inventory/find-serial", data={"serial_number": SERIAL.lower()})
    assert found.headers["location"].startswith("/inventory/Q0002/details?notice=")
    assert SERIAL.lower() not in found.headers["location"].lower()
    ItemDetailsRepository(store).add_serial("Q0001", SERIAL)
    both = _follow(browser, browser.post("/inventory/find-serial", data={"serial_number": SERIAL}))
    assert "That serial number is recorded for Q0001 and Q0002." in both.text
    for nothing in ("other", ""):
        answer = browser.post("/inventory/find-serial", data={"serial_number": nothing})
        assert "No item has that serial number." in answer.text


# Costs


def test_costs_add_up_on_the_receipt_and_say_what_is_missing(browser, store):
    _add(store, "Ryzen 9 9950X", acquired_on="2026-12-01")
    fields = {"price": "420.00", "tax": "33.60"}
    page = _follow(browser, browser.post("/inventory/Q0001/costs", data=fields))
    assert "Known so far USD 453.60" in _text(page)
    assert "Still unknown: shipping to you. No sale has a final result until you enter it" in (
        _text(page)
    )

    browser.post("/inventory/Q0001/costs", data={**fields, "shipping": "0"})
    token = _token(browser.get("/inventory/Q0001/costs"))
    repair = {
        "category": "repair",
        "amount": "18.25",
        "incurred_on": "2026-12-03",
        "note": "Straightened pins",
        "form_token": token,
    }
    for _ in range(2):
        added = browser.post("/inventory/Q0001/expenses", data=repair)
        assert said(added).endswith(" added as E000001.")
    browser.post(
        "/inventory/Q0001/expenses",
        data={"category": "seller_refund", "amount": "20", "incurred_on": "2026-12-04"},
    )
    text = _text(browser.get("/inventory/Q0001/costs"))
    assert "Total USD 451.85" in text
    assert "USD 18.25" in text and "USD -20.00" in text and "Straightened pins" in text

    void = browser.post("/inventory/Q0001/expenses/E000001/void", data={"reason": "wrong item"})
    assert "Total USD 433.60" in _text(_follow(browser, void))
    assert "voided: wrong item" in _text(browser.get("/inventory/Q0001/costs"))
    restored = _follow(browser, _press(browser, "/inventory/Q0001/expenses/E000001/restore"))
    assert "Total USD 451.85" in _text(restored)


def test_a_trip_counts_as_unknown_until_both_of_its_expenses_are_entered(browser, store):
    _add(store, "120 mm fan", paid="10")
    page = "/inventory/Q0001/sourcing-travel"
    text = _text(_follow(browser, _press(browser, page, round_trip_miles="12")))
    assert "Fuel for the trip Unknown Other expenses of the trip Unknown Known so far" in text
    assert "Still unknown: fuel for the trip, other expenses of the trip." in text
    assert "A sale stays provisional while one of the two amounts is unknown" in text

    trip = {"round_trip_miles": "12", "fuel_cost": "1.80", "additional_expense": "0"}
    text = _text(_follow(browser, _press(browser, page, **trip)))
    assert "Trip to fetch it USD 1.80 Total USD 11.80" in text
    assert "Still unknown" not in text


def test_no_page_shows_another_sum_because_of_a_fraction_of_a_cent(browser, store):
    """Earlier versions took USD 7.125 for the fuel of a trip."""
    _add(store, "Card", paid="100")
    ItemValues(store).set_own("Q0001", value="150", valued_on=store.now()[:10])
    trip = "/inventory/Q0001/sourcing-travel"
    refused = _press(browser, trip, fuel_cost="7.125", additional_expense="0")
    assert refused.status_code == 400
    assert "Fuel expense must have at most two decimal places" in _text(refused)
    _follow(browser, _press(browser, trip, fuel_cost="7.12", additional_expense="0"))
    with store.transaction() as connection:
        connection.execute("UPDATE sourcing_travel SET fuel_cost_minor = 7125, fuel_cost_scale = 3")

    costs = browser.get("/inventory/Q0001/costs")
    assert "Trip to fetch it USD 7.13 Total USD 107.13" in _text(costs)
    assert 'name="fuel_cost" inputmode="decimal" value="7.13"' in costs.text
    assert "USD 107.13" in _text(browser.get("/inventory/Q0001"))
    assert "More than it cost USD 42.87" in _text(browser.get("/inventory/Q0001/research"))
    dashboard = _text(browser.get("/"))
    assert "It cost you USD 107.13" in dashboard
    assert "Unrealized profit USD 42.87" in dashboard


@pytest.mark.parametrize(
    ("stored", "shown"), [("3.5", "3.50"), ("0", "0.00"), ("100", "100.00"), ("1.23", "1.23")]
)
def test_the_form_shows_what_the_trip_cost_like_every_other_amount(browser, store, stored, shown):
    _add(store, "Case", paid="30")
    store.set_sourcing_travel("Q0001", round_trip_miles="14.5", fuel_cost=stored)
    page = browser.get("/inventory/Q0001/costs").text
    assert f'name="fuel_cost" inputmode="decimal" value="{shown}"' in page
    assert 'name="round_trip_miles" inputmode="decimal" value="14.5"' in page
    assert 'name="additional_expense" inputmode="decimal" value=""' in page


def test_a_wrong_cost_is_explained_and_changes_nothing(browser, store):
    _add(store, "Ryzen 9 9950X", paid="420")
    bad_price = browser.post("/inventory/Q0001/costs", data={"price": "4,20", "all_in": "yes"})
    assert bad_price.status_code == 400
    assert 'value="4,20"' in bad_price.text
    assert store.get("Q0001").acquisition_cost_cents == 42_000

    bad_expense = browser.post(
        "/inventory/Q0001/expenses",
        data={"category": "repair", "amount": "-5", "incurred_on": "2026-12-03"},
    )
    assert bad_expense.status_code == 400
    assert 'value="-5"' in bad_expense.text
    assert CostLedger(store).list_expenses("Q0001") == []


def test_a_mistake_about_the_trip_keeps_what_was_typed(browser, store):
    _add(store, "Case", paid="30")
    trip = {"round_trip_miles": "14.5", "additional_expense": "2", "travel_minutes": "25"}
    page = _press(
        browser,
        "/inventory/Q0001/sourcing-travel",
        **trip,
        fuel_cost="9" * 20,
        note="Toll receipt is in the box",
    )
    assert page.status_code == 400
    assert "Fuel expense must be at most 99,999,999.99." in _text(page)
    for value in (*trip.values(), "9" * 20):
        assert f'value="{value}"' in page.text
    assert ">Toll receipt is in the box</textarea>" in page.text
    assert store.get_sourcing_travel("Q0001") is None


FOUND_PRICES = "type,price\nsold,{}"
FEES = {
    "name": "Local shop",
    "platform": "local",
    "percent": "10",
    **dict.fromkeys(("fixed", "minimum", "promoted", "payment_percent", "payment_fixed"), "0"),
}


@pytest.mark.parametrize(
    ("action", "fields"),
    [
        (f"{ITEM}/costs", {"price": "560", "all_in": "yes"}),
        (f"{ITEM}/expenses", {"category": "repair", "amount": "5", "incurred_on": "2026-12-01"}),
        (f"{ITEM}/expenses/E000001/void", {}),
        (f"{ITEM}/expenses/E000001/restore", {}),
        (f"{ITEM}/sourcing-travel", {"fuel_cost": "4"}),
        (f"{ITEM}/sourcing-travel/clear", {"confirm": "1"}),
        (f"{ITEM}/serials", {"serial_number": SERIAL}),
        (f"{ITEM}/serials/00000000/remove", {}),
        (f"{ITEM}/pricing", {"asking_price": "700"}),
        (f"{ITEM}/listing/flaws", {"platform": "ebay", "flaws": "One fan rattles"}),
        (f"{ITEM}/research/own-value", {"value": "650", "valued_on": "2026-06-20"}),
        (
            f"{ITEM}/research/comparables/import",
            {"rows": FOUND_PRICES.format("640"), "observed_date": "2026-06-20"},
        ),
        (
            f"{DEAL}/comparables/import",
            {"rows": FOUND_PRICES.format("640"), "observed_date": "2026-06-20"},
        ),
        ("/settings/fees", FEES),
    ],
)
def test_the_answer_to_a_form_is_where_the_page_opens(browser, store, action, fields):
    """The answer is above everything else. Opening at the form would scroll past it."""
    _add(store, "RTX 4080", paid="560")
    CostLedger(store).add_expense(
        "Q0001", category="repair", amount="18.40", incurred_on="2026-12-01"
    )
    _watch(store)
    answer = _press(browser, action, **fields)
    assert answer.status_code == 303
    assert said(answer)
    assert answer.headers["location"].endswith("#content")


@pytest.mark.parametrize(
    ("action", "fields"),
    [
        (f"{ITEM}/notes", {"notes": "a" * 5_001}),
        (f"{ITEM}/archive", {"reason": ""}),
        (f"{ITEM}/serials", {"serial_number": ""}),
        (f"{ITEM}/costs", {"price": "4,20"}),
        (f"{ITEM}/expenses", {"category": "repair", "amount": "-5"}),
        (f"{ITEM}/sourcing-travel", {"fuel_cost": "abc"}),
        (f"{ITEM}/pricing", {"asking_price": "abc"}),
        (f"{ITEM}/listing/flaws", {"platform": "ebay", "flaws": "a" * 2_001}),
        (f"{ITEM}/research/own-value", {"value": "abc"}),
        (f"{ITEM}/research/comparables", {"price": "abc"}),
        (f"{ITEM}/research/comparables/import", {"rows": FOUND_PRICES.format("abc")}),
        (f"{ITEM}/research/comparables/import", {"rows": FOUND_PRICES.format("640")}),
        (f"{ITEM}/listings", {"platform": ""}),
        (f"{ITEM}/offers", {"amount": "abc"}),
        (f"{ITEM}/sale", {"price": "abc"}),
        (f"{DEAL}/comparables", {"price": "abc"}),
        (f"{DEAL}/comparables/import", {"rows": FOUND_PRICES.format("abc")}),
        (f"{DEAL}/plan", {"tax": "abc"}),
        (f"{DEAL}/pass", {"note": "a" * 5_001}),
        ("/inventory/find-serial", {"serial_number": "unknown"}),
        ("/sales/S000001/costs", {"fees": "abc"}),
        ("/sales/S000001/void", {"reason": "a" * 501}),
        ("/settings/fees", {"name": ""}),
    ],
)
def test_a_refusal_is_beside_its_form_and_where_the_page_opens(browser, store, action, fields):
    _add(store, "RTX 4080", paid="560")
    sold = {"marketplace": "eBay", "price": "200", "buyer_shipping": "0", "sold_on": "2026-06-20"}
    ManualSales(store).record(_add(store, "Ryzen 7 7700X"), parse_sale_facts(sold))
    _watch(store)
    page = _press(browser, action, **fields)
    [anchor] = re.findall(rf'action="{re.escape(action)}#([\w-]+)"', page.text)
    before, _, section = page.text.partition(f'id="{anchor}"')
    # It is read before the first field, and no heading of another part is in between.
    reason, _, _fields = section.partition("<label")
    assert 'class="notice error"' in reason and reason.count("<h2") <= 1
    assert 'class="notice error"' not in before
    assert page.text.count('class="notice error"') == 1


def test_an_expense_is_only_reached_through_its_own_item(browser, store):
    _add(store, "Card")
    _add(store, "Chip")
    CostLedger(store).add_expense("Q0001", category="repair", amount="9", incurred_on="2026-12-03")

    refused = _follow(browser, _press(browser, "/inventory/Q0002/expenses/E000001/void"))
    assert 'class="notice error"' in refused.text
    assert CostLedger(store).get_expense("E000001").voided_at is None


# How sentences look


@pytest.mark.parametrize(
    ("sentence", "expected"),
    [
        (
            "Offer of USD 1,620.50 received on 2026-12-16.",
            'Offer of <span class="nowrap">USD 1,620.50</span> received on '
            '<span class="nowrap">2026-12-16.</span>',
        ),
        (
            "A credit (EUR -5), dated 2026-12-16",
            'A credit <span class="nowrap">(EUR -5),</span> dated '
            '<span class="nowrap">2026-12-16</span>',
        ),
        (
            "<b>2026-12-16</b> & more",
            '&lt;b&gt;<span class="nowrap">2026-12-16</span>&lt;/b&gt; &amp; more',
        ),
        ("USD and 2026 alone are only words", "USD and 2026 alone are only words"),
        ("", ""),
    ],
)
def test_amounts_and_dates_do_not_break_over_two_lines(sentence, expected):
    assert unbroken(sentence) == expected


def test_the_history_keeps_amounts_and_dates_in_one_piece(browser, store):
    item = _add(store, "RTX 4080", paid="560")
    MarketplaceListings(store).start(
        item, platform="ebay", asking_price="789.99", listed_on="2026-06-02"
    )
    for path in (f"/inventory/{item}", f"/inventory/{item}/history"):
        page = browser.get(path).text
        assert '<span class="nowrap">USD 789.99</span>' in page
        assert '<span class="nowrap">2026-06-02' in page
