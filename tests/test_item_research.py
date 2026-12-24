"""Finding out what an item is worth on its research page, the way a browser does it."""

import re
from datetime import date, timedelta

import pytest

from inventory.details import ItemDetailsRepository, parse_details
from inventory.events import ItemHistory
from inventory.store import InventoryStore
from marketplace.listings import MarketplaceListings
from marketplace.pricing import ItemPricing, parse_pricing
from research.evidence import Comparables, parse_comparable
from research.links import search_name
from research.values import ItemValues
from sales.recording import ManualSales, parse_sale_facts, parse_selling_costs
from tests.test_item_pages import _add, _follow, _press, _text, _token
from tests.web_client import local_client
from web.app import app

TODAY = date.today()
RESEARCH = "/inventory/Q0001/research"


@pytest.fixture
def browser(monkeypatch, tmp_path):
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "research.db"))
    return local_client(app, follow_redirects=False)


@pytest.fixture
def store(browser, tmp_path):
    return InventoryStore(tmp_path / "research.db")


def _describe(store, number="Q0001", **fields):
    fields = {"category": "gpu", "condition": "used_tested", **fields}
    ItemDetailsRepository(store).save(number, parse_details(fields))


def _fields(price="700.00", *, days=5, kind="sold", **changes):
    """What the form sends for one price found on a marketplace."""
    return {
        "evidence_type": kind,
        "price": price,
        "shipping": "0",
        "event_date": (TODAY - timedelta(days=days)).isoformat(),
        "observed_date": TODAY.isoformat(),
        "condition": "used_tested",
        "source": "eBay",
        **changes,
    }


def _found(store, *prices, number="Q0001"):
    return [
        Comparables(store).add(number, parse_comparable(_fields(price, days=day), today=TODAY))
        for day, price in enumerate(prices, 1)
    ]


def _receipt(page) -> str:
    """The box with the value the owner decided on."""
    return _text(page).partition("Its value")[2].partition("Enter your own value")[0]


# Collecting prices


def test_a_found_price_leads_to_an_estimate_that_says_how_far_to_trust_it(browser, store):
    _add(store, paid="560")
    _describe(store)
    empty = browser.get(RESEARCH)

    page = _follow(browser, browser.post(f"{RESEARCH}/comparables", data=_fields("700.00")))

    assert "Not known yet" in _receipt(empty)
    assert "What similar ones sold for" not in empty.text
    text = _text(page)
    assert "What similar ones sold for USD 700.00 Low confidence" in text
    # The confirmation stands beside the form, ready for the next price.
    assert (
        "Add another price Sold price USD 700.00 added. The estimate is now USD 700.00, "
        "with low confidence."
    ) in text
    assert "Based on only 1 sold price, so the range is just that price." in text
    # An estimate is only a suggestion until the owner uses it as the value.
    assert "Not known yet" in _receipt(page)
    assert ItemValues(store).current("Q0001") is None


def test_a_price_of_a_lot_counts_for_the_whole_lot(browser, store):
    _add(store, "970 EVO Plus 1TB, lot of 3")
    text = _text(browser.get("/inventory/Q0001/research"))
    assert " Price (USD) For a lot, the price of the whole lot. " in text


def test_a_double_click_adds_one_price(browser, store):
    _add(store)
    form = {**_fields(), "form_token": _token(browser.get(RESEARCH))}

    first = browser.post(f"{RESEARCH}/comparables", data=form)
    second = browser.post(f"{RESEARCH}/comparables", data=form)

    assert second.headers["location"] == first.headers["location"]
    assert len(Comparables(store).list("Q0001")) == 1


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"price": ""}, "Price is required"),
        ({"price": "about 700"}, "Price must be a dollar amount"),
        ({"shipping": "free"}, "must be a dollar amount"),
        ({"source_url": "http://example.com/1"}, "must start with https://"),
        ({"event_date": (TODAY + timedelta(days=9)).isoformat()}, "cannot be in the future"),
        ({"observed_date": ""}, "is required"),
    ],
)
def test_a_mistake_keeps_what_was_typed_and_stores_nothing(browser, store, changes, problem):
    _add(store)

    page = browser.post(f"{RESEARCH}/comparables", data=_fields(title="Founders", **changes))

    assert page.status_code == 400
    assert problem.casefold() in _text(page).casefold()
    assert 'value="Founders"' in page.text
    assert Comparables(store).list("Q0001") == []


def test_unknown_shipping_is_not_shown_as_free(browser, store):
    _add(store)
    for shipping in ("", "0", "12.50"):
        browser.post(f"{RESEARCH}/comparables", data=_fields(shipping=shipping))

    text = _text(browser.get(RESEARCH))

    assert "USD 700.00, shipping not recorded." in text
    assert "USD 700.00 with free shipping." in text
    assert "USD 712.50 sold" in text and "USD 700.00 plus USD 12.50 shipping." in text


def test_an_asking_price_never_becomes_an_estimate(browser, store):
    _add(store)

    page = _follow(
        browser,
        browser.post(f"{RESEARCH}/comparables", data=_fields("999.00", kind="active_asking")),
    )

    text = _text(page)
    assert "Asking price USD 999.00 added. There is no estimate yet" in text
    assert "No estimate yet." in text
    assert "Nobody has paid these yet, so they never change the estimate." in text
    assert "as its value" not in text


def test_a_price_in_another_currency_is_shown_but_never_converted(browser, store):
    _add(store)
    entered = parse_comparable(_fields("900.00", currency="CAD", days=3), today=TODAY)
    [foreign] = [Comparables(store).add("Q0001", entered)]

    page = browser.get(RESEARCH)
    edited = _press(
        browser,
        f"{RESEARCH}/comparables/{foreign.comparable_id}/edit",
        **_fields("910.00", days=3),
    )

    assert "CAD 900.00" in _text(page)
    assert "Not used, because Flipper never converts currencies." in _text(page)
    assert "Sold price CAD 910.00 saved." in _text(_follow(browser, edited))


def test_an_adjustment_shows_the_price_as_found_and_the_reason(browser, store):
    _add(store)
    _describe(store)

    browser.post(
        f"{RESEARCH}/comparables",
        data=_fields("700.00", adjustment_percent="-10", adjustment_note="Boxed, mine has no box"),
    )

    text = _text(browser.get(RESEARCH))
    assert "USD 630.00 sold" in text
    assert "USD 700.00 with free shipping, adjusted by -10%: Boxed, mine has no box." in text


def test_one_price_can_be_corrected_left_out_counted_again_and_removed(browser, store):
    _add(store)
    _describe(store)
    wrong, _ = _found(store, "7000.00", "710.00")
    one = f"{RESEARCH}/comparables/{wrong.comparable_id}"

    form = browser.get(one)
    assert 'name="price" value="7000.00"' in form.text
    corrected = _follow(browser, _press(browser, f"{one}/edit", **_fields("700.00", days=1)))
    assert "Sold price USD 700.00 saved." in _text(corrected)
    assert "What similar ones sold for USD 705.00" in _text(corrected)

    left_out = _text(_follow(browser, _press(browser, f"{one}/leave-out")))
    assert "Sold price USD 700.00 left out. The estimate no longer uses it." in left_out
    assert "What similar ones sold for USD 710.00" in left_out
    assert "What similar ones sold for USD 705.00" in _text(
        _follow(browser, _press(browser, f"{one}/count-again"))
    )

    _follow(browser, _press(browser, f"{one}/remove"))
    assert [row.price_cents for row in Comparables(store).list("Q0001")] == [71_000]
    assert "removed" in ItemHistory(store).list("Q0001")[0].summary


def test_a_wrong_correction_is_explained_and_changes_nothing(browser, store):
    _add(store)
    [found] = _found(store, "700.00")

    page = _press(
        browser, f"{RESEARCH}/comparables/{found.comparable_id}/edit", **_fields("seven hundred")
    )

    assert page.status_code == 400
    assert 'value="seven hundred"' in page.text
    assert Comparables(store).get(found.comparable_id) == found


@pytest.mark.parametrize("action", ["edit", "leave-out", "count-again", "remove"])
def test_a_price_is_only_reached_through_its_own_item(browser, store, action):
    _add(store)
    _add(store, "Ryzen 7 7700X")
    [found] = _found(store, "700.00")
    foreign = f"/inventory/Q0002/research/comparables/{found.comparable_id}"

    assert browser.get(foreign).status_code == 404
    assert _press(browser, f"{foreign}/{action}", **_fields("1.00")).status_code == 404
    assert _press(browser, f"{RESEARCH}/comparables/M999999/{action}").status_code == 404
    assert Comparables(store).get(found.comparable_id) == found


# Pasting a spreadsheet


def test_pasted_rows_are_added_once(browser, store):
    _add(store)
    rows = (
        "type\tprice\tshipping\tdate\tmarketplace\ttitle\r\n"
        f"sold\t700.00\t0\t{TODAY - timedelta(days=3)}\teBay\tRTX 4080\r\n"
        f"asking\t780.00\t\t{TODAY - timedelta(days=1)}\tMercari\tRTX 4080 FE\r\n"
    )
    form = {"rows": rows, "observed_date": TODAY.isoformat()}

    first = _follow(browser, browser.post(f"{RESEARCH}/comparables/import", data=form))
    again = _follow(browser, browser.post(f"{RESEARCH}/comparables/import", data=form))

    assert "2 prices added." in _text(first)
    assert "0 prices added. 2 were already there." in _text(again)
    assert len(Comparables(store).list("Q0001")) == 2


def test_every_problem_in_a_pasted_sheet_is_listed_and_nothing_is_added(browser, store):
    _add(store)
    rows = "type,price,condition\nsold,700.00,used_tested\nrented,700.00,\nsold,free,\n"

    page = browser.post(
        f"{RESEARCH}/comparables/import", data={"rows": rows, "observed_date": TODAY.isoformat()}
    )

    assert page.status_code == 400
    text = _text(page)
    assert "Nothing was added yet." in text
    assert "Row 3" in text and "Row 4" in text
    assert "rented,700.00" in page.text
    assert Comparables(store).list("Q0001") == []


def test_the_empty_spreadsheet_has_the_columns_that_the_import_reads(browser, store):
    _add(store)
    sheet = browser.get("/research/prices-template.csv")

    assert sheet.headers["content-type"].startswith("text/csv")
    assert 'filename="flipper-prices.csv"' in sheet.headers["content-disposition"]
    header = sheet.text.lstrip("\ufeff").splitlines()[0]
    assert header.startswith("type,price,shipping,date")


# Deciding on a value


def test_the_estimate_becomes_the_value_with_its_date_and_confidence(browser, store):
    _add(store, paid="560")
    _describe(store)
    _found(store, "690", "700", "710", "700", "705")
    page = browser.get(RESEARCH)
    shown = re.search(r'name="shown" value="(\d+)"', page.text)[1]

    after = _follow(browser, _press(browser, f"{RESEARCH}/value", shown=shown))

    assert "Use USD 700.00 as its value" in _text(page)
    assert "USD 700.00 is now its value." in _text(after)
    receipt = _receipt(after)
    assert f"As of {TODAY} USD 700.00" in receipt
    assert "More than it cost USD 140.00" in receipt
    assert "Estimated from sold prices, high confidence." in receipt
    assert "Before selling costs, and not earned until it is sold." in receipt
    # The same estimate need not be used twice on one day.
    assert "This is the value you use." in _text(after)
    assert 'name="shown"' not in after.text


def test_a_double_click_uses_the_estimate_once(browser, store):
    _add(store)
    _found(store, "690", "700", "710")
    page = browser.get(RESEARCH)
    fields = {"shown": "70000", "form_token": _token(page)}

    first, again = (_press(browser, f"{RESEARCH}/value", **fields) for _ in range(2))

    assert first.headers["location"] == again.headers["location"]
    assert len(ItemValues(store).history("Q0001")) == 1


def test_an_estimate_that_changed_since_the_page_was_opened_is_not_adopted(browser, store):
    _add(store)
    _describe(store)
    _found(store, "690", "700", "710")
    shown = re.search(r'name="shown" value="(\d+)"', browser.get(RESEARCH).text)[1]
    _found(store, "900", "910", "920", "930")

    answer = _follow(browser, _press(browser, f"{RESEARCH}/value", shown=shown))

    assert "The sold prices have changed since you opened the page" in _text(answer)
    assert ItemValues(store).current("Q0001") is None


def test_without_sold_prices_there_is_nothing_to_adopt(browser, store):
    _add(store)

    answer = _follow(browser, _press(browser, f"{RESEARCH}/value", shown="None"))

    assert answer.status_code == 200
    assert ItemValues(store).current("Q0001") is None


def test_the_owner_may_know_better(browser, store):
    _add(store)
    own = {"value": "650", "low": "600", "high": "700", "valued_on": TODAY.isoformat()}

    page = _follow(browser, _press(browser, f"{RESEARCH}/own-value", note="Coil whine", **own))

    receipt = _receipt(page)
    assert "USD 650.00 Lowest USD 600.00 Highest USD 700.00" in receipt
    assert "Your own judgement. Coil whine" in receipt
    # Without a purchase price the difference is unknown, not the whole value.
    assert "More than it cost Unknown" in receipt
    assert "The difference is unknown until you enter what you paid" in receipt


def test_unknown_purchase_costs_are_named_beside_the_difference(browser, store):
    _add(store, price="165")
    _found(store, "180", "190")
    ItemValues(store).set_own("Q0001", value="185", valued_on=TODAY.isoformat())

    page = browser.get(RESEARCH)

    assert "More than it cost USD 20.00" in _receipt(page)
    assert "more than counted here if there was any purchase tax or shipping to you." in _receipt(
        page
    )
    assert "It cost you at least USD 165.00" in page.text


def test_a_value_for_an_earlier_day_joins_the_earlier_ones(browser, store):
    _add(store, paid="560")
    ItemValues(store).set_own("Q0001", value="700", valued_on=TODAY.isoformat())
    before = (TODAY - timedelta(days=30)).isoformat()

    page = _follow(browser, _press(browser, f"{RESEARCH}/own-value", value="610", valued_on=before))

    assert (
        f"USD 610.00 is kept under the earlier values. Its value is still USD 700.00, of {TODAY}."
        in _text(page)
    )
    assert f"As of {TODAY} USD 700.00 More than it cost USD 140.00" in _receipt(page)
    assert f"Earlier values {before} Your own judgement USD 610.00" in _text(page)


def test_a_value_for_another_condition_is_named_and_does_not_count(browser, store):
    _add(store, paid="230")
    _describe(store)
    ItemValues(store).set_own("Q0001", value="340", valued_on=TODAY.isoformat())
    _describe(store, condition="for_parts")

    page = browser.get(RESEARCH)

    receipt = _receipt(page)
    assert (
        "Not known yet USD 340.00 was for a tested one. Collect sold prices for the condition it "
        "is in now and use the estimate, or enter your own value." in receipt
    )
    assert "it cost" not in receipt
    assert f"Earlier values {TODAY} Your own judgement, for a tested one USD 340.00" in _text(page)

    # A new one is for the condition that the item is in now.
    after = _follow(
        browser,
        _press(browser, f"{RESEARCH}/own-value", value="95", valued_on=TODAY.isoformat()),
    )
    assert "USD 95.00 is now its value." in _text(after)
    assert f"As of {TODAY} USD 95.00 Less than it cost USD 135.00" in _receipt(after)


def test_an_estimate_can_be_used_again_once_the_condition_is_another_one(browser, store):
    _add(store)
    _describe(store)
    _found(store, "690", "700", "710")
    shown = {"shown": "70000"}
    _press(browser, f"{RESEARCH}/value", **shown)
    assert "This is the value you use." in _text(browser.get(RESEARCH))
    _describe(store, condition="for_parts")

    page = _text(browser.get(RESEARCH))
    assert "USD 700.00 was for a tested one. Collect sold prices for the condition" in page
    assert "Use USD 700.00 as its value" in page
    assert "No sold price is for one that is broken or for parts" in page

    _press(browser, f"{RESEARCH}/value", **shown)
    assert [value.condition for value in ItemValues(store).history("Q0001")] == [
        "for_parts",
        "used_tested",
    ]
    assert "Estimated from sold prices, low confidence." in _receipt(browser.get(RESEARCH))


def test_sold_prices_without_a_value_are_counted_beside_the_button_that_uses_them(browser, store):
    _add(store)
    _describe(store)
    _found(store, "690", "700", "710")

    page = browser.get(RESEARCH)

    assert (
        "Not known yet 3 sold prices found, no value chosen yet. Use the estimate or enter your "
        "own value." in _receipt(page)
    )
    assert "Use USD 700.00 as its value" in _text(page)


def test_a_wrong_own_value_is_explained_and_kept_in_the_form(browser, store):
    _add(store)

    page = _press(
        browser, f"{RESEARCH}/own-value", value="650", low="700", valued_on=TODAY.isoformat()
    )

    assert page.status_code == 400
    assert "Lowest value cannot be more than the value itself" in _text(page)
    assert 'name="low" value="700"' in page.text
    assert ItemValues(store).current("Q0001") is None


def test_the_form_for_an_own_value_says_that_shipping_is_part_of_it(browser, store):
    _add(store)

    page = browser.get(RESEARCH)

    assert "What a buyer pays in all, with shipping." in _text(page).partition("Value (USD)")[2]


def test_an_old_value_asks_to_be_checked_and_earlier_ones_stay_readable(browser, store):
    _add(store, paid="700")
    values = ItemValues(store)
    values.set_own("Q0001", value="800", valued_on=(TODAY - timedelta(days=200)).isoformat())
    values.set_own("Q0001", value="600", valued_on=(TODAY - timedelta(days=100)).isoformat())

    page = browser.get(RESEARCH)

    assert "Prices of PC parts move quickly. Check this one again." in _text(page)
    assert "Less than it cost USD 100.00" in _receipt(page)
    assert "Earlier values" in _text(page) and "USD 800.00" in _text(page)


def test_a_sold_item_keeps_its_research_but_offers_no_forms(browser, store):
    _add(store, paid="560")
    _found(store, "690", "700")
    ManualSales(store).record(
        "Q0001",
        parse_sale_facts(
            {
                "marketplace": "eBay",
                "sold_on": TODAY.isoformat(),
                "price": "720",
                "buyer_shipping": "0",
            }
        ),
        parse_selling_costs({}),
    )

    page = browser.get(RESEARCH)

    assert "USD 700.00 sold" in _text(page)
    assert "No value was recorded while you had it." in _text(page)
    assert f'action="{RESEARCH}' not in page.text
    assert f'href="{RESEARCH}/comparables/' not in page.text


def test_a_sold_item_says_which_condition_its_value_was_for(browser, store):
    _add(store)
    _describe(store)
    ItemValues(store).set_own("Q0001", value="340", valued_on=TODAY.isoformat())
    _describe(store, condition="for_parts")
    sold = {"marketplace": "eBay", "sold_on": TODAY.isoformat(), "price": "92"}
    facts = parse_sale_facts({**sold, "buyer_shipping": "0"})
    ManualSales(store).record("Q0001", facts, parse_selling_costs({}))

    page = _text(browser.get(RESEARCH))

    assert "Its value Not known yet USD 340.00 was for a tested one. Earlier values" in page


# What the drawing compares the prices with


def test_a_price_of_your_own_is_drawn_with_its_shipping_like_the_prices_you_found(browser, store):
    _add(store, paid="150")
    _found(store, "185", "200", "215")

    def drawn():
        return re.findall(r'class="strip-mark-text"[^>]*>([^<]+)<', browser.get(RESEARCH).text)

    paid = "It cost you USD 150.00"
    assert drawn() == [paid]

    planned = {"fee_rate_percent": "10", "fixed_fee": "0", "shipping_cost": "10"}
    pricing = ItemPricing(store)
    pricing.save("Q0001", parse_pricing({**planned, "asking_price": "185"}))
    assert drawn() == [paid, "You plan to ask at least USD 185.00"]
    pricing.save("Q0001", parse_pricing({**planned, "asking_price": "185", "buyer_shipping": "15"}))
    assert drawn() == [paid, "You plan to ask USD 200.00 in all"]

    listings = MarketplaceListings(store)
    listed = listings.start("Q0001", platform="ebay", asking_price="190", listed_on=str(TODAY))
    assert drawn() == [paid, "You ask at least USD 190.00"]
    for shipping, said in (("20", "210.00 in all"), ("0", "190.00")):
        listings.edit(
            listed.listing_id, buyer_shipping=shipping, listed_on=str(TODAY), url="", note=""
        )
        assert drawn() == [paid, f"You ask USD {said}"]


# Looking it up


def test_search_links_use_the_model_and_open_beside_the_page(browser, store):
    _add(store, "Selling my card, works great")
    _describe(store, brand="NVIDIA", model="GeForce RTX 4080", **{"attr:memory_gb": "16"})

    page = browser.get(RESEARCH)
    typed = browser.get(RESEARCH, params={"q": "RTX 4080 & box"})

    links = re.findall(r'<a href="(https://[^"]+)" target="_blank" rel="([^"]+)">', page.text)
    assert len(links) == 6
    assert {rel for _, rel in links} == {"noopener noreferrer nofollow"}
    assert all("GeForce" in link and "Selling" not in link for link, _ in links)
    assert "RTX+4080+%26+box" in typed.text or "RTX%204080%20%26%20box" in typed.text
    assert "Flipper never reads those pages" in _text(page)


@pytest.mark.parametrize(
    ("fields", "name"),
    [
        ({"brand": "AMD", "model": "Ryzen 9 9950X3D", "category": "cpu"}, "AMD Ryzen 9 9950X3D"),
        (
            {
                "brand": "Samsung",
                "model": "9100 PRO",
                "category": "ssd",
                "attr:capacity_gb": "2000",
            },
            "Samsung 9100 PRO 2TB",
        ),
        ({"brand": "NZXT", "model": "NZXT Kraken 360", "category": "cooling"}, "NZXT Kraken 360"),
        ({"brand": "Crucial", "category": "ssd"}, "The title"),
    ],
)
def test_the_search_starts_with_what_tells_products_apart(fields, name):
    assert search_name("The title", parse_details(fields)) == name


def test_a_title_is_searched_when_nothing_else_is_known():
    assert search_name("360mm AIO cooler", None) == "360mm AIO cooler"
    assert len(search_name("x" * 400, None)) == 200
