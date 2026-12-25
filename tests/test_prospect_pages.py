"""The pages of possible purchases, used the way a browser uses them."""

import html
import re
from datetime import date

import pytest

import web.app as web_app
from deals.scoring import deal_score_to_payload
from inventory.archive import archive_item
from inventory.details import ItemDetailsRepository
from inventory.store import InventoryStore
from marketplace.fee_profiles import FeeProfiles
from marketplace.pricing import ItemPricing
from research.buying_plan import BuyingPlans
from research.evidence import Comparables
from research.prospects import Prospects
from tests.page_forms import read_form
from tests.test_item_pages import _add, _follow, _press, _text, _token
from tests.web_client import local_client
from web.app import app

SSD = {
    "source": "ebay",
    "title": "Samsung 9100 PRO 4TB",
    "category": "electronics",
    "base_price": "620",
    "currency": "USD",
    "condition": "used_tested",
    "inbound_shipping": "0",
}
# Sold for 790.00 with 18.00 of shipping and 116.44 of fees, and a trip of 6.00 to fetch it.
PLAN = {
    "expected_resale": "790",
    "selling_fees": "116.44",
    "outbound_shipping": "18",
    "other_selling_cost": "0",
    "tax": "0",
    "travel_cost": "6",
    "other_acquisition_cost": "0",
    "target_profit": "80",
}
DISCOVERY_KEYS = ("EBAY_DISCOVERY_CLIENT_ID", "EBAY_DISCOVERY_CLIENT_SECRET")


@pytest.fixture
def browser(monkeypatch, tmp_path):
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "prospects.db"))
    for name in DISCOVERY_KEYS:  # web.app may have read a developer's own .env
        monkeypatch.delenv(name, raising=False)

    def contact(*_args, **_kwargs):
        raise AssertionError("these pages must not contact any other service")

    monkeypatch.setattr("requests.sessions.Session.request", contact)
    return local_client(app, follow_redirects=False)


@pytest.fixture
def store(browser, tmp_path):
    return InventoryStore(tmp_path / "prospects.db")


def _watch(browser, **fields) -> str:
    """Add a possible purchase through the form and return the address of its page."""
    answer = _press(browser, "/deals/opportunities", **(SSD | fields))
    assert answer.status_code == 303, _text(answer)
    return answer.headers["location"].partition("?")[0]


def _price(browser, page, price="790", **fields):
    """Add a price that was found for something similar."""
    today = date.today().isoformat()
    form = {
        "evidence_type": "sold",
        "price": price,
        "shipping": "0",
        "currency": "USD",
        "condition": "used_tested",
        "event_date": today,
        "observed_date": today,
        "source": "eBay",
        **fields,
    }
    answer = _press(browser, f"{page}/comparables", **form)
    assert answer.status_code == 303, _text(answer)


def _section(page, start: str, end: str) -> str:
    """The part of a page between two pieces of its markup."""
    return page.text[page.text.index(start) :].partition(end)[0]


# Adding one, and correcting it


def test_one_is_added_with_a_form_and_kept(browser, store):
    form = browser.get("/deals/opportunities/new")
    assert "Blank means you do not know." in _text(form)
    answer = _press(browser, "/deals/opportunities", **SSD, form_token=_token(form))
    page = _follow(browser, answer)

    assert "P0001 added. Now find out what it sells for." in _text(page)
    assert "Asking price USD 620.00 Shipping to you None" in _text(page)
    assert "Used, tested working" in _text(page)
    # It is stored, so it survives a restart and is there in every browser.
    assert local_client(app).get("/deals/opportunities/P0001").status_code == 200
    assert "Samsung 9100 PRO 4TB" in _text(local_client(app).get("/deals"))


def test_a_double_click_adds_one(browser, store):
    fields = SSD | {"form_token": _token(browser.get("/deals/opportunities/new"))}
    first = _press(browser, "/deals/opportunities", **fields)
    second = _press(browser, "/deals/opportunities", **fields)
    assert first.headers["location"] == second.headers["location"]
    assert len(Prospects(store).list()) == 1


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"title": ""}, "Title is required."),
        ({"base_price": "nope"}, "Asking price must be a dollar amount such as 249.99."),
        ({"source": ""}, "Say where you found it."),
        ({"currency": "dollars"}, "Currency must be a three-letter code such as USD."),
        ({"source_url": "http://localhost/private"}, "The link must start with https://"),
        ({"inbound_shipping": "-1"}, "Shipping to you must be a dollar amount"),
    ],
)
def test_a_mistake_keeps_what_was_typed_and_stores_nothing(browser, store, change, problem):
    page = _press(browser, "/deals/opportunities", **(SSD | {"notes": "Ask for photos"} | change))
    assert page.status_code == 400
    assert 'class="notice error" role="alert"' in page.text
    assert problem in _text(page)
    assert "Ask for photos" in page.text
    assert Prospects(store).list() == []


def test_what_the_seller_says_can_be_corrected(browser, store):
    page = _watch(browser, inbound_shipping="")
    assert "Shipping to you Unknown" in _text(browser.get(page))

    form = browser.get(f"{page}/edit")
    assert 'name="base_price" value="620.00"' in form.text
    refused = _press(browser, f"{page}/edit", **(SSD | {"base_price": "free"}))
    assert refused.status_code == 400 and 'value="free"' in refused.text
    saved = _press(
        browser, f"{page}/edit", **(SSD | {"base_price": "580", "inbound_shipping": "12"})
    )
    shown = _follow(browser, saved)
    assert "Changes saved. Asking price USD 580.00 Shipping to you USD 12.00" in _text(shown)


def test_a_number_that_does_not_exist_has_no_page(browser, store):
    for path in ("", "/edit", "/comparables/M000001"):
        page = browser.get(f"/deals/opportunities/P0042{path}")
        assert page.status_code == 404
        assert "The requested local record does not exist." in _text(page)
    assert _press(browser, "/deals/opportunities/P0042/plan", tax="0").status_code == 404


# What is known, and what is not


def test_nothing_is_made_up_before_anything_is_known(browser, store):
    page = browser.get(_watch(browser, inbound_shipping=""))
    text = _text(page)
    assert "No limit yet" in text
    assert (
        "It still needs the expected selling price, the selling fees, the shipping you pay, "
        "the tax on the purchase, and the shipping to you." in text
    )
    assert "It would cost you Unknown" in text
    assert "Profit Unknown" in text
    # No result that looks like one, and nothing to try as long as every answer would be unknown.
    assert "USD 0.00" not in text and "A return of" not in text
    assert "Try another price" not in text
    # What helps now comes first: finding out what similar ones sold for.
    assert page.text.index('id="look"') < page.text.index('id="plan"')
    assert "It still needs a sold price in US dollars and all of your assumptions." in text


def test_saved_assumptions_say_what_to_pay_at_most(browser, store):
    page = _watch(browser)
    saved = _press(browser, f"{page}/plan", **PLAN)
    assert saved.headers["location"].endswith("#content")
    text = _text(_follow(browser, saved))

    assert "Assumptions saved. Pay at most USD 569.56." in text
    assert "That leaves you at least USD 80.00. The seller asks USD 50.44 more." in text
    # 620.00 + 6.00 goes out, 790.00 - 116.44 - 18.00 comes in.
    assert "It would cost you USD 626.00" in text
    assert "Selling fees USD -116.44" in text
    assert "You would receive USD 655.56 Profit USD 29.56" in text
    assert "A return of 4.7% on what it would cost you." in text
    assert "An estimate, not a result." in text


def test_a_new_condition_takes_the_limit_back_until_the_price_is_confirmed(browser, store):
    page = _watch(browser)
    _press(browser, f"{page}/plan", **PLAN)
    _press(browser, f"{page}/edit", **(SSD | {"condition": "for_parts"}))

    changed = browser.get(page)
    text = _text(changed)
    assert (
        "No limit yet It still needs the expected selling price. USD 790.00 was for a tested one."
    ) in text
    assert "Pay at most" not in text
    assert "USD 790.00 was for a tested one. Save it again if you still expect it." in text
    typed = read_form(changed, f"{page}/plan")
    assert typed["expected_resale"] == "790.00"
    listed = "Unknown It still needs the expected selling price. USD 790.00 was for a tested one."
    assert listed in _text(browser.get("/deals"))

    saved = _follow(browser, _press(browser, f"{page}/plan", **typed))
    assert "Assumptions saved. Pay at most USD 569.56." in _text(saved)
    assert "for a tested one" not in _text(saved)


def test_another_price_can_be_tried_without_saving_anything(browser, store):
    page = _watch(browser)
    _press(browser, f"{page}/plan", **PLAN)
    tried = browser.get(page, params={"try": "569.56"})
    text = _text(tried)
    assert "If you pay USD 569.56" in text and "Price you try USD 569.56" in text
    assert "Profit USD 80.00" in text
    assert "Back to the asking price" in text
    assert "Asking price USD 620.00" in _text(browser.get(page))

    refused = browser.get(page, params={"try": "a lot"})
    assert refused.status_code == 400
    assert "Price to try must be a dollar amount" in _text(refused)
    assert 'value="a lot"' in refused.text


def test_a_loss_is_called_a_loss(browser, store):
    page = _watch(browser, base_price="700")
    _press(browser, f"{page}/plan", **(PLAN | {"target_profit": ""}))
    text = _text(browser.get(page))
    assert "You lose money above USD 649.56 The seller asks USD 50.44 more." in text
    assert "Loss USD 50.44" in text
    assert "Say what you want to earn , and Flipper tells you what to pay at most." in text


@pytest.mark.parametrize(
    ("shipping", "plan", "said"),
    [
        ("0", {"tax": ""}, "the tax on the purchase. You can enter that under Your assumptions ."),
        ("", {}, "the shipping to you. You can enter that with the asking price ."),
        (
            "",
            {"tax": ""},
            "the tax on the purchase and the shipping to you. You can enter the shipping to you "
            "with the asking price , and the rest under Your assumptions .",
        ),
    ],
    ids=["assumption", "shipping", "both"],
)
def test_the_page_says_where_each_missing_amount_belongs(browser, shipping, plan, said):
    page = _watch(browser, inbound_shipping=shipping)
    answer = _follow(browser, _press(browser, f"{page}/plan", **PLAN | plan))
    assert f"It still needs {said}" in _text(answer)
    assert ('/edit">with the asking price</a>' in answer.text) is (shipping == "")
    assert ('<a href="#plan">Your assumptions</a>' in answer.text) is bool(plan)


def test_a_refused_plan_comes_back_as_it_was_typed(browser, store):
    page = _watch(browser)
    form = PLAN | {"tax": "eight percent", "fee_profile": "published:ebay_no_store"}
    refused = _press(browser, f"{page}/plan", **form)
    assert refused.status_code == 400
    plan = _section(refused, 'id="plan"', "</form>")
    assert 'role="alert"' in plan
    assert 'value="eight percent"' in plan and 'value="790"' in plan
    # Published fees become a profile only together with a plan that was accepted.
    assert FeeProfiles(store).list() == []
    assert not BuyingPlans(store).get("P0001").is_saved


def test_published_fees_become_a_profile_of_the_owner_once(browser, store):
    page = _watch(browser)
    form = PLAN | {"selling_fees": "", "fee_profile": "published:ebay_no_store"}
    first = _follow(browser, _press(browser, f"{page}/plan", **form))
    assert "eBay, no Store is now one of your fee profiles." in _text(first)
    assert "Selling fees eBay, no Store USD -116.44" in _text(first)
    (profile,) = FeeProfiles(store).list()
    assert f'<option value="{profile.internal_id}" selected>' in first.text

    # The next one starts with the same fees and the same goal, and says where they come from.
    second = browser.get(_watch(browser, title="Another SSD"))
    assert "are taken over from P0001" in _text(second)
    assert f'<option value="{profile.internal_id}" selected>' in second.text
    assert 'name="target_profit" value="80.00"' in second.text


def test_the_estimate_becomes_the_expected_price_on_request(browser, store):
    page = _watch(browser)
    for price in ("780", "790", "800"):
        _price(browser, page, price)
    shown = browser.get(page)
    assert "Expect USD 790.00 as its selling price" in _text(shown)

    # A price that came in meanwhile changes the estimate, so the old button no longer counts.
    _price(browser, page, "1000")
    stale = _follow(browser, _press(browser, f"{page}/expected-price", shown="79000"))
    assert "The sold prices have changed since you opened the page" in _text(stale)
    assert BuyingPlans(store).get("P0001").expected_cents is None

    accepted = _press(browser, f"{page}/expected-price", shown="79500")
    text = _text(_follow(browser, accepted))
    assert "You now expect it to sell for USD 795.00." in text
    assert "This is the selling price you expect." in text


def test_a_trip_is_worked_out_from_distance_and_fuel(browser, store):
    page = _watch(browser, source="facebook-marketplace", base_price="20.25", title="Camera")
    trip = {
        "one_way_miles": "10",
        "vehicle_mpg": "20",
        "gas_price": "4",
        "additional_travel_cost": "1",
        "round_trip_minutes": "45",
    }
    form = PLAN | trip | {"travel_cost": "", "target_profit": "", "outbound_shipping": "0"}
    form |= {"expected_resale": "80", "selling_fees": "8"}
    text = _text(_follow(browser, _press(browser, f"{page}/plan", **form)))
    # 20 miles at 20 miles per gallon and 4.00 a gallon, and 1.00 for parking.
    assert "20 miles there and back, about 1.0 gallons for USD 4.00." in text
    assert "The trip costs USD 5.00. It takes 45 minutes." in text
    assert "Cost of the trip USD 5.00 It would cost you USD 25.25" in text
    assert "Profit USD 46.75" in text

    # Blank tolls are not free ones, so there is no result until somebody says what they are.
    blank = form | {"additional_travel_cost": "", "target_profit": "10"}
    text = _text(_follow(browser, _press(browser, f"{page}/plan", **blank)))
    needs = "It still needs the cost of the trip. You can enter that under Your assumptions"
    assert f"No limit yet {needs}" in text
    assert "about 1.0 gallons for USD 4.00. Flipper still needs the tolls and parking." in text

    zero = _press(browser, f"{page}/plan", **(form | {"vehicle_mpg": "0"}))
    assert zero.status_code == 400
    assert "vehicle MPG must be greater than 0" in zero.text.replace("Vehicle", "vehicle")
    twice = _press(browser, f"{page}/plan", **(form | {"travel_cost": "5"}))
    assert twice.status_code == 400
    assert "cannot be combined" in twice.text


def test_another_currency_is_never_mixed_with_dollars(browser, store):
    page = _watch(browser, currency="EUR", title="RTX 4080 in Berlin")
    _price(browser, page, "700", currency="EUR")
    _price(browser, page, "720", currency="EUR")
    _price(browser, page, "300")  # in dollars, so it does not count here
    shown = browser.get(page)
    text = _text(shown)
    assert "Asking price EUR 620.00" in text
    assert "Expect EUR 710.00 as its selling price" in text
    assert "Expected selling price (EUR)" in text
    # Fee profiles and pasted spreadsheets hold dollars only.
    assert 'name="fee_profile"' not in shown.text
    assert "/comparables/import" not in shown.text
    saved = _press(browser, f"{page}/plan", **(PLAN | {"expected_resale": "710"}))
    assert "Pay at most EUR 489.56." in _text(_follow(browser, saved))


def test_pasted_prices_are_not_lost_when_the_currency_has_changed(browser, store):
    """The form is only offered for dollars, but a page from before the change still has it."""
    page = _watch(browser, currency="EUR", title="RTX 4080 in Berlin")
    rows = "type,price\r\nsold,abc"
    action = f"{page}/comparables/import"
    refused = _press(browser, action, rows=rows, observed_date="2026-12-20")
    assert refused.status_code == 400
    assert "Correct these rows and send them again." in _text(refused)
    assert read_form(refused, action)["rows"] == rows


# The prices that were found


def test_a_found_price_can_be_corrected_left_out_and_removed(browser, store):
    page = _watch(browser)
    for price in ("790", "500"):
        _price(browser, page, price)
    first, second = (record.comparable_id for record in Comparables(store).list("P0001"))
    outlier = next(
        number for number in (first, second) if Comparables(store).get(number).price_cents == 500_00
    )
    edit = browser.get(f"{page}/comparables/{outlier}")
    assert 'value="500.00"' in edit.text
    fields = {
        "evidence_type": "sold",
        "price": "510",
        "currency": "USD",
        "observed_date": date.today().isoformat(),
    }
    saved = _press(browser, f"{page}/comparables/{outlier}/edit", **fields)
    assert "USD 510.00" in _text(_follow(browser, saved))

    left_out = _follow(browser, _press(browser, f"{page}/comparables/{outlier}/leave-out"))
    assert "Expect USD 790.00" in _text(left_out)
    again = _follow(browser, _press(browser, f"{page}/comparables/{outlier}/count-again"))
    assert "Expect USD 650.00" in _text(again)
    _press(browser, f"{page}/comparables/{outlier}/remove")
    assert len(Comparables(store).list("P0001")) == 1


def test_a_lot_is_worth_what_the_whole_lot_brings(browser):
    """What one of three brings is no price for three, and only the owner can tell them apart."""
    page = _watch(browser, title="970 EVO Plus 1TB, lot of 3", base_price="120")
    empty = _text(browser.get(page))
    for field in ("Price (USD)", "Expected selling price (USD)"):
        assert f" {field} For a lot, the price of the whole lot. " in empty

    _price(browser, page, "73")
    lot = "It counts for everything you buy together, so for a lot it is what the whole lot brings."
    assert f"Expect USD 73.00 as its selling price {lot}" in _text(browser.get(page))
    _press(browser, f"{page}/expected-price", shown="7300")
    assert f"This is the selling price you expect. {lot}" in _text(browser.get(page))


def test_a_price_is_reached_only_through_its_own_page(browser, store):
    first, second = _watch(browser), _watch(browser, title="Another SSD")
    _price(browser, first)
    (record,) = Comparables(store).list("P0001")
    assert browser.get(f"{second}/comparables/{record.comparable_id}").status_code == 404
    foreign = _press(browser, f"{second}/comparables/{record.comparable_id}/remove")
    assert foreign.status_code == 404
    assert len(Comparables(store).list("P0001")) == 1


def test_a_deal_score_explains_itself(browser, store):
    page = _watch(browser)
    for price in ("780", "790", "800"):
        _price(browser, page, price)
    assert "It still needs all of your assumptions." in _text(browser.get(page))
    _press(browser, f"{page}/plan", **PLAN)
    score = _text(browser.get(page)).partition("Deal Score")[2]
    assert re.match(r" \d+\.\d / 10 ", score)
    assert "It is no advice to buy." in score


def test_the_limit_is_the_only_verdict_on_a_possible_purchase(browser, store):
    """A return of 21.7% scores low, because full marks need 300%. That is no second answer."""
    page = _watch(browser, title="Ryzen 7 5800X3D", base_price="230")
    for price in ("290", "300", "310"):
        _price(browser, page, price)
    plan = {"expected_resale": "300", "selling_fees": "20", "outbound_shipping": "0"}
    _press(browser, f"{page}/plan", **(PLAN | plan | {"travel_cost": "0", "target_profit": "40"}))
    shown, listed = _text(browser.get(page)), _text(browser.get("/deals"))
    assert "Pay at most USD 240.00 That leaves you at least USD 40.00." in shown
    assert "USD 240.00 The seller asks USD 10.00 less." in listed
    assert "Profit USD 50.00 A return of 21.7% on what it would cost you." in shown

    score = shown.partition("Deal Score")[2]
    assert score.startswith(" 4.2 / 10 Medium confidence ")
    assert "What you would earn Lowers the score " in score
    assert "Full marks need a return of 300%." in score
    assert "4.2 / 10 Medium confidence" in listed
    assert "comparing finds with each other, and full marks need a return of 300%." in listed
    for verdict in ("weak", "marginal", "unfavorable", "negative", "positive"):
        assert verdict not in shown.lower() and verdict not in listed.lower()


def test_shipping_counts_wherever_the_price_is_compared_with_others(browser, store):
    """Similar ones are counted with their shipping, and so is what the seller asks."""
    page = _watch(browser, base_price="45", inbound_shipping="10")
    for price, shipping in (("30", "40"), ("40", "40"), ("50", "45")):
        _price(browser, page, price, shipping=shipping)
    # 80.00 less the label and 10.00 to earn leaves 60.00, of which 10.00 is the shipping to you.
    plan = {"expected_resale": "80", "selling_fees": "0", "outbound_shipping": "10"}
    _press(browser, f"{page}/plan", **(PLAN | plan | {"travel_cost": "0", "target_profit": "10"}))
    shown = browser.get(page)
    text = _text(shown)
    assert "Pay at most USD 50.00 That leaves you at least USD 10.00." in text
    assert (
        "The seller asks USD 55.00 with the shipping to you. "
        "The median of 3 sold prices is USD 80.00, with shipping and your adjustments."
    ) in text
    chart = shown.text.partition('<figure class="price-strip">')[2].partition("</figure>")[0]
    assert re.findall(r'class="strip-mark-text"[^>]*>([^<]*)', chart) == [
        "Asked USD 55.00 in all",
        "At most USD 60.00 in all",
    ]

    _press(browser, f"{page}/edit", **(SSD | {"base_price": "55"}))
    chart = browser.get(page).text.partition('<figure class="price-strip">')[2]
    assert "The seller asks USD 55.00<" in chart
    assert "Pay at most USD 60.00<" in chart


# Deciding


def test_passing_on_one_keeps_its_research_and_can_be_taken_back(browser, store):
    page = _watch(browser)
    _price(browser, page)
    gone = _press(browser, f"{page}/pass", note="Too expensive for its wear")
    text = _text(_follow(browser, gone))
    assert "You passed on P0001. Its research is kept." in text
    assert "Too expensive for its wear" in text
    listed = _text(browser.get("/deals"))
    assert "Nothing you are watching" in listed
    assert "Bought or passed on (1)" in listed
    assert "Too expensive for its wear" in listed

    text = _text(_follow(browser, _press(browser, f"{page}/watch")))
    assert "You are watching P0001 again." in text
    assert "What similar ones sold for" in text


def test_a_reason_that_is_too_long_is_refused_where_it_was_typed(browser, store):
    page = _watch(browser)
    refused = _press(browser, f"{page}/pass", note="x" * 2_001)
    assert refused.status_code == 400
    form = _section(refused, 'id="pass" open', "</details>")
    assert 'role="alert"' in form and "x" * 2_001 in form
    assert Prospects(store).get("P0001").status == "watching"


def test_buying_one_asks_what_was_paid_and_takes_the_research_along(browser, store):
    page = _watch(
        browser,
        source="facebook-marketplace",
        source_url="https://example.test/listing/1",
        notes="Ask how many hours it ran",
    )
    _price(browser, page)
    _press(browser, f"{page}/plan", **PLAN)
    assert 'href="/inventory/new?prospect=P0001">I bought it</a>' in browser.get(page).text

    form = browser.get("/inventory/new?prospect=P0001")
    assert 'name="title" value="Samsung 9100 PRO 4TB"' in form.text
    assert 'name="source" value="Facebook Marketplace"' in form.text
    assert '<option value="used_tested" selected>' in form.text
    assert "Ask how many hours it ran\nSource URL: https://example.test/listing/1" in form.text
    # Somebody who has just bought it did so today, more often than not.
    assert f'name="acquired_on" value="{date.today()}"' in form.text
    assert "Add and enter the next one" not in form.text
    # What the seller asks is not what was paid, so the owner has to enter that.
    assert re.search(r'name="price" value=""', form.text)
    assert "620" not in _text(form)
    assert "only what you paid counts" in _text(form)

    bought = _press(
        browser,
        "/inventory/new",
        prospect="P0001",
        title="Samsung 9100 PRO 4TB",
        price="560",
        all_in="yes",
        acquired_on="2026-12-01",
        form_token=_token(form),
    )
    assert bought.headers["location"].startswith("/inventory/Q0001/details?")
    record = store.get("Q0001")
    assert record.acquisition_cost_cents == 560_00
    assert record.marketplace is None  # it is not a listing of the owner's own

    text = _text(browser.get(page))
    assert "You bought it, and it is now Q0001." in text
    assert "Your limit was USD 569.56" in text
    assert "The seller asked USD 50.44 more." in text
    assert "Save assumptions" not in text and "Pass on it" not in text
    assert Comparables(store).list("P0001") == []
    assert len(Comparables(store).list("Q0001")) == 1

    overview = browser.get("/inventory/Q0001")
    assert "Researched as P0001 The seller asked USD 620.00" in _text(overview)
    assert 'href="/deals/opportunities/P0001"' in overview.text
    plan = ItemPricing(store).plan("Q0001")
    assert plan.inputs.asking_price_cents is None and plan.selling.fees is None
    assert plan.selling.seller_shipping_cents == 18_00


def test_the_list_says_when_something_was_bought(browser, store):
    """That is the day of the purchase, not the day on which it was entered."""
    _watch(browser)
    form = {"prospect": "P0001", "title": "Samsung 9100 PRO 4TB", "price": "560", "all_in": "yes"}
    _press(browser, "/inventory/new", **form, acquired_on="2026-12-01")
    assert "Bought on 2026-12-01 , now Q0001 ." in _text(browser.get("/deals"))

    store.update("Q0001", acquired_at=None)
    assert "Bought, now Q0001 ." in _text(browser.get("/deals"))
    archive_item(store, "Q0001", reason="entered_in_error")
    assert "Entered as Q0001 by mistake." in _text(browser.get("/deals"))


@pytest.mark.parametrize(
    ("source", "name"), [("hardwareswap", "r/hardwareswap"), ("swappa", "Swappa")]
)
def test_the_marketplaces_for_hardware_can_be_chosen(browser, source, name):
    offered = browser.get("/deals/opportunities/new").text
    assert f'<option value="{source}">{name}</option>' in offered
    page = _watch(browser, source=source)
    assert f"Found on {name}" in _text(browser.get(page))
    assert f'value="{name}"' in browser.get("/inventory/new?prospect=P0001").text


def _categories(page) -> list[str]:
    """The names in the category list of a form. The chosen one ends with an asterisk."""
    choices = re.search(r'name="category".*?</select>', page.text, re.DOTALL).group()
    return [
        html.unescape(name) + ("*" if selected else "")
        for selected, name in re.findall(r'<option value="[^"]*"( selected)?>([^<]+)', choices)
    ]


def test_the_kind_of_hardware_goes_along_to_the_item(browser, store):
    offered = _categories(browser.get("/deals/opportunities/new"))
    assert offered[:2] == ["Processor (CPU)", "Graphics card (GPU)"]
    assert offered.index("General item (not PC hardware)") < offered.index("Electronics*")

    page = _watch(browser, category="ssd")
    assert "Solid state drive (SSD)*" in _categories(browser.get(f"{page}/edit"))
    form = browser.get("/inventory/new?prospect=P0001")
    assert "Solid state drive (SSD)*" in _categories(form)
    fields = {"prospect": "P0001", "title": "SSD", "category": "ssd", "price": "560"}
    assert _press(browser, "/inventory/new", **fields).status_code == 303
    assert ItemDetailsRepository(store).get("Q0001").category == "ssd"

    # A wider category, such as one from an earlier version, stays and says nothing about the item.
    page = _watch(browser, category="vehicle-parts")
    assert "Vehicle Parts*" in _categories(browser.get(f"{page}/edit"))
    assert not any(
        name.endswith("*") for name in _categories(browser.get("/inventory/new?prospect=P0002"))
    )


def test_planned_buying_costs_are_named_and_never_copied(browser, store):
    page = _watch(browser)
    trip = {
        "travel_cost": "0.00",
        "one_way_miles": "60",
        "vehicle_mpg": "25",
        "gas_price": "3.50",
        "additional_travel_cost": "0",
    }
    _press(browser, f"{page}/plan", **(PLAN | trip | {"other_acquisition_cost": "25"}))
    planned = "You planned USD 16.80 for the trip and USD 25.00 for other buying costs."

    form = browser.get("/inventory/new?prospect=P0001")
    assert (
        f"{planned} This is not copied. Once the item is added, enter what you really spent "
        "under Costs." in _text(form)
    )
    fields = {"prospect": "P0001", "title": "SSD", "all_in": "yes", "acquired_on": "2026-12-01"}
    assert planned in _text(_press(browser, "/inventory/new", **fields, price="much"))

    bought = _follow(browser, _press(browser, "/inventory/new", **fields, price="560"))
    assert f"Q0001 added. {planned} Enter what you really spent under Costs." in _text(bought)
    assert store.get("Q0001").cost_basis.recorded == 560


def test_the_form_names_what_the_new_item_takes_over(browser):
    def said(answer):
        text = _text(answer).partition(" from your possible purchases. ")[2]
        return text.partition("The seller's asking price is not filled in")[0].strip()

    page, form = _watch(browser), "/inventory/new?prospect=P0001"
    assert said(browser.get(form)) == ""
    _price(browser, page)
    assert said(browser.get(form)) == "The new item takes over the prices you found."
    _press(browser, f"{page}/plan", **PLAN)
    everything = (
        "The new item takes over the prices you found, the shipping you pay, and what you want to "
        "earn."
    )
    assert said(browser.get(form)) == everything
    refused = _press(browser, "/inventory/new", prospect="P0001", title="SSD", price="much")
    assert said(refused) == everything

    # Its amounts are no dollars, and those are all that an item is priced in.
    page = _watch(browser, title="Another SSD", currency="CAD")
    _press(browser, f"{page}/plan", **PLAN)
    assert said(browser.get("/inventory/new?prospect=P0002")) == ""


def test_without_planned_buying_costs_none_are_named(browser, store):
    page = _watch(browser)
    _press(browser, f"{page}/plan", **(PLAN | {"travel_cost": "0"}))
    assert "You planned" not in _text(browser.get("/inventory/new?prospect=P0001"))
    fields = {"prospect": "P0001", "title": "SSD", "price": "560", "all_in": "yes"}
    bought = _follow(browser, _press(browser, "/inventory/new", **fields))
    assert "Q0001 added." in _text(bought) and "You planned" not in _text(bought)


def test_one_that_was_bought_without_a_plan_shows_no_empty_result(browser, store):
    planned, unplanned = _watch(browser), _watch(browser, title="Another SSD")
    _press(browser, f"{planned}/plan", **PLAN)
    _press(browser, "/inventory/new", prospect="P0002", title="SSD", price="560")
    text = _text(browser.get(unplanned))
    assert "You bought it, and it is now Q0001. Open Q0001" in text
    assert "No limit was worked out" not in text and "Profit" not in text


def test_what_was_bought_says_where_the_prices_went_that_were_found(browser, store):
    page = _watch(browser)
    _price(browser, page)
    _press(browser, "/inventory/new", prospect="P0001", title="SSD", price="560")
    assert (
        "You bought it, and it is now Q0001. The prices you found are on its Research page. "
        "Open Q0001"
    ) in _text(browser.get(page))


def test_what_was_bought_cannot_be_changed_or_bought_again(browser, store):
    page = _watch(browser)
    _press(browser, "/inventory/new", prospect="P0001", title="SSD", price="560")

    again = browser.get("/inventory/new?prospect=P0001")
    assert again.headers["location"].startswith("/inventory/Q0001?notice=")
    assert "P0001 was already added as Q0001." in _text(_follow(browser, again))
    twice = _press(browser, "/inventory/new", prospect="P0001", title="SSD", price="560")
    assert twice.status_code == 400
    assert len(store.list()) == 1

    edit = _follow(browser, browser.get(f"{page}/edit"))
    assert "P0001 was already bought, so it stays as it was." in _text(edit)
    for path, fields in {
        "edit": SSD | {"title": "Changed"},
        "plan": PLAN | {"fee_profile": "published:ebay_no_store"},
        "pass": {"note": "changed my mind"},
    }.items():
        refused = _press(browser, f"{page}/{path}", **fields)
        assert refused.status_code == 400, path
        # Its form is gone, so the reason appears at the top of the page.
        assert "Prospect P0001 was already bought as Q0001" in _text(refused), path
    watching = _follow(browser, _press(browser, f"{page}/watch"))
    assert 'role="alert"' in watching.text
    prospect = Prospects(store).get("P0001")
    assert (prospect.title, prospect.status) == ("Samsung 9100 PRO 4TB", "bought")
    assert FeeProfiles(store).list() == []


def test_a_purchase_that_was_entered_by_mistake_is_taken_back(browser, store):
    page = _watch(browser)
    _price(browser, page)
    token = re.search(r'name="save_token" value="([0-9a-f]{32})"', browser.get(page).text)[1]
    _press(browser, f"{page}/snapshot", save_token=token)
    _press(browser, "/inventory/new", prospect="P0001", title="SSD", price="560", all_in="yes")
    assert "Watch it again" not in _text(browser.get(page))

    archived = _press(browser, "/inventory/Q0001/archive", reason="entered_in_error")
    item = _follow(browser, archived)
    assert (
        "Out of stock, because it was entered by mistake. If you still want to buy it, watch P0001 "
        "again. Open P0001" in _text(item)
    )
    assert f'href="{page}">Open P0001</a>' in item.text

    bought = browser.get(page)
    assert (
        "You entered it as Q0001 by mistake. If you watch it again, the prices you found move back "
        "here. Watch it again Open Q0001" in _text(bought)
    )
    assert f'action="{page}/watch"' in bought.text
    watched = _text(_follow(browser, _press(browser, f"{page}/watch")))
    assert "You are watching P0001 again." in watched
    assert "Prices you found" in watched

    (copy,) = store.list_research_snapshots()
    assert copy.inventory_id is None
    _press(browser, "/inventory/new", prospect="P0001", title="SSD", price="560", all_in="yes")
    (copy,) = store.list_research_snapshots()
    assert copy.inventory_id == "Q0002"
    assert "Out of stock. Its costs and history are kept." in _text(browser.get("/inventory/Q0001"))


def test_the_form_for_a_purchase_that_does_not_exist_is_not_shown(browser, store):
    assert browser.get("/inventory/new?prospect=P0009").status_code == 404


# Snapshots


def test_a_snapshot_keeps_the_saved_plan_and_follows_the_purchase(browser, store):
    page = _watch(browser, base_price="600", inbound_shipping="20")
    _price(browser, page, "770", shipping="20")
    _press(browser, f"{page}/plan", **PLAN)
    token = re.search(r'name="save_token" value="([0-9a-f]{32})"', browser.get(page).text)[1]
    first = _press(browser, f"{page}/snapshot", save_token=token, expected_resale="9999")
    second = _press(browser, f"{page}/snapshot", save_token=token)
    addresses = {answer.headers["location"].partition("?")[0] for answer in (first, second)}
    assert len(addresses) == 1
    (row,) = store.list_research_snapshots()
    assert row.opportunity_identity == "manual:P0001"
    payload = store.get_research_snapshot(row.snapshot_id).payload
    assert payload["assumptions"]["expected_resale"]["money"]["amount"] == "790.00"
    # The copy has the score of the page, which counts the shipping on both sides.
    kept = payload["derived"]["deal_score"]
    records = Comparables(store).list("P0001")
    score = BuyingPlans(store).get("P0001").deal_score(records, as_of=date.today())
    assert kept == deal_score_to_payload(score)
    compared = "USD 620.00 with the shipping to you. The one sold price is USD 790.00"
    assert compared in kept["components"][0]["explanation"]
    assert payload["opportunity"]["base_price"]["amount"] == "600.00"
    assert row.saved_at[:10] in _text(browser.get(page)).partition("Snapshots")[2]

    _press(browser, "/inventory/new", prospect="P0001", title="SSD", price="560", all_in="yes")
    linked = store.get_research_snapshot(row.snapshot_id)
    assert linked.inventory_id == "Q0001"
    assert linked.payload == payload
    assert "Open Decision vs. Outcome" in _text(browser.get("/inventory/Q0001"))


def test_a_snapshot_says_what_each_price_counted_as(browser, store):
    """Its score names a median of totals, so the totals have to be there beside the prices."""
    page = _watch(browser)
    _price(browser, page, "770", shipping="20")
    _price(browser, page, "800", adjustment_percent="-5", shipping="0")
    _price(browser, page, "790")
    _press(browser, f"{page}/plan", **PLAN)
    token = re.search(r'name="save_token" value="([0-9a-f]{32})"', browser.get(page).text)[1]
    saved = _press(browser, f"{page}/snapshot", save_token=token)
    (row,) = store.list_research_snapshots()
    prices = store.get_research_snapshot(row.snapshot_id).payload["comparables"]
    assert sorted((kept["price"]["amount"], kept["counted"]["amount"]) for kept in prices) == [
        ("770.00", "790.00"),
        ("790.00", "790.00"),
        ("800.00", "760.00"),
    ]
    assert saved.status_code == 303
    said = _text(browser.get(f"/deals/history/{row.snapshot_id}"))
    assert re.search(r"USD 770\.00 sold .{1,120}Counted as USD 790\.00, with shipping and", said)
    assert re.search(r"USD 800\.00 sold .{1,120}Counted as USD 760\.00, with shipping and", said)
    assert said.count("Counted as") == 2  # the third one counts as it is
    assert "The median of 3 sold prices is USD 790.00, with shipping and your adjustments" in said


def test_a_snapshot_needs_the_token_of_its_page(browser, store):
    page = _watch(browser)
    refused = _follow(browser, _press(browser, f"{page}/snapshot"))
    assert 'role="alert"' in refused.text
    assert store.list_research_snapshots() == []


# The list, and comparing


def test_the_list_says_what_to_pay_and_what_is_missing(browser, store):
    known, unknown = _watch(browser), _watch(browser, title="Three coolers", source="craigslist")
    _press(browser, f"{known}/plan", **PLAN)
    _price(browser, known)
    _price(browser, known, "850", evidence_type="active_asking")
    page = browser.get("/deals")
    text = _text(page)
    assert "USD 569.56 The seller asks USD 50.44 more." in text
    assert "1 sold 1 asked" in text
    assert "Unknown It still needs the expected selling price" in text
    assert "None yet" in text
    assert page.text.index(unknown) < page.text.index(known)  # the newest first
    assert page.text.count('type="checkbox" name="opportunity_key"') == 2


def test_one_alone_cannot_be_compared(browser, store):
    _watch(browser)
    page = browser.get("/deals")
    assert 'name="opportunity_key"' not in page.text
    assert "Compare selected" not in page.text


@pytest.mark.parametrize("sold", [False, True], ids=["active listings", "sold prices"])
def test_the_page_is_useful_without_any_record_or_key(browser, store, monkeypatch, sold):
    monkeypatch.setattr(web_app, "_discovery", None)  # any use of it would fail
    page = browser.get("/deals", params={"listing_status": "sold"} if sold else {})
    text = _text(page)
    assert page.status_code == 200
    assert "No possible purchases yet" in text
    assert page.text.count('href="/deals/opportunities/new"') == 2
    assert ("eBay search is not set up" in text) is not sold
    assert ("Look up sold prices" in text) is sold
    assert "Everything else works without it." in text or sold


def test_the_search_form_appears_once_the_keys_are_set(browser, store, monkeypatch):
    for name in DISCOVERY_KEYS:
        monkeypatch.setenv(name, "example")
    text = _text(browser.get("/deals"))
    assert "eBay search is not set up" not in text
    assert "Flipper contacts eBay only when you submit the search." in text


def test_an_item_that_was_not_researched_says_nothing_about_it(browser, store):
    _add(store, "Ryzen 7 7700X", paid="165")
    assert "Researched as" not in _text(browser.get("/inventory/Q0001"))
