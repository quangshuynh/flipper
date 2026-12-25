"""Where an item is offered, what buyers offer, and recording its sale in the browser."""

import re
from datetime import date, datetime, timedelta, timezone

import pytest

from inventory.archive import archive_item
from inventory.costs import CostLedger, PurchaseCosts
from inventory.events import ItemHistory
from inventory.store import InventoryStore
from marketplace.fee_profiles import FeeProfiles
from marketplace.listings import MarketplaceListings
from marketplace.offers import Offers
from marketplace.pricing import ItemPricing, parse_pricing
from reports.service import load_sale_row
from sales.corrections import SaleCorrections, parse_return_facts
from sales.recording import ManualSales, parse_sale_facts
from tests.page_forms import read_form
from tests.test_item_pages import _add, _buttons, _follow, _press, _text, _token
from tests.web_client import local_client
from web.app import app

TODAY = date.today().isoformat()


def _ago(days):
    return (date.today() - timedelta(days=days)).isoformat()


@pytest.fixture
def browser(monkeypatch, tmp_path):
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "selling.db"))
    return local_client(app, follow_redirects=False)


@pytest.fixture
def store(browser, tmp_path):
    return InventoryStore(tmp_path / "selling.db")


@pytest.fixture
def item(store):
    return _add(store, "Ryzen 9 9950X", paid="400", acquired_on="2026-05-01")


def _plan(store, item, *, preset="ebay_no_store", **fields):
    """Plan a price with the fees of one marketplace, and nothing left unknown."""
    profile = FeeProfiles(store).from_preset(preset) if preset else None
    known = {"buyer_shipping": "0", "shipping_cost": "0", "other_costs": "0"}
    chosen = {"fee_profile": str(profile.internal_id)} if profile else {}
    ItemPricing(store).save(item, parse_pricing({**known, **chosen, **fields}))
    return profile


def _list(store, item, platform="ebay", price="520", listed_on="2026-06-01", **fields):
    return MarketplaceListings(store).start(
        item, platform=platform, asking_price=price, listed_on=listed_on, **fields
    )


def _offer(store, item, amount="480", received_on="2026-06-10", **fields):
    where = {} if fields.get("listing_id") else {"platform": "facebook"}
    return Offers(store).receive(item, amount=amount, received_on=received_on, **where, **fields)


def test_every_price_of_several_units_is_for_all_of_them(browser, store, item):
    listing = _list(store, item)
    offer = _offer(store, item, listing_id=listing.listing_id)
    pages = [
        f"/inventory/Q0001/{page}"
        for page in (
            "pricing",
            "research",
            "listing",
            "selling",
            f"listings/{listing.listing_id}",
            f"offers/{offer.offer_id}",
        )
    ]
    for page in pages:
        assert "stands for" not in _text(browser.get(page))

    store.update(item, quantity=3)
    for page in pages:
        shown = browser.get(page)
        assert (
            "Q0001 stands for 3 units, and its cost is for all of them. "
            "So is every amount on this page."
        ) in _text(shown)
        # What to do about it stands on every page once.
        assert shown.text.casefold().count("set the quantity to 1</a>") == 1

    archive_item(store, item, reason="kept")
    left = _text(browser.get("/inventory/Q0001/pricing"))
    assert "So is every amount on this page." in left
    assert "set the quantity" not in left


def _value(page, control):
    """What a field starts with, or the chosen option of a list."""
    select = re.search(rf'<select id="{control}".*?</select>', page.text, re.S)
    if select:
        chosen = re.search(r'<option value="([^"]*)" selected', select[0])
        return chosen[1] if chosen else None
    return re.search(rf'<input id="{control}"[^>]* value="([^"]*)"', page.text)[1]


def _sale(**fields):
    return {
        "marketplace": "eBay",
        "price": "500",
        "buyer_shipping": "0",
        "sold_on": "2026-06-20",
        **fields,
    }


# Listings


def test_noting_a_listing_marks_the_item_as_listed(browser, store, item):
    empty = browser.get(f"/inventory/{item}/selling")
    answer = browser.post(
        f"/inventory/{item}/listings",
        data={
            "marketplace": "eBay",
            "asking_price": "529.99",
            "buyer_shipping": "0",
            "listed_on": "2026-06-01",
            "url": "https://www.ebay.com/itm/123456789012",
            "note": "Box shown in the photos",
        },
    )
    page = _follow(browser, answer)

    assert "Not listed anywhere yet. Flipper does not publish anything" in _text(empty)
    assert _value(empty, "listing-listed_on") == TODAY
    assert "Listing on eBay added as L000001." in _text(page)
    assert "eBay USD 529.99 Free shipping or pickup. Listed 2026-06-01" in _text(page)
    assert 'href="https://www.ebay.com/itm/123456789012" target="_blank" rel="noopener' in page.text
    assert store.get(item).status == "listed"
    listing = MarketplaceListings(store).get("L000001")
    assert (listing.platform, listing.asking_price_cents) == ("ebay", 52999)
    assert (listing.buyer_shipping_cents, listing.note) == (0, "Box shown in the photos")


def test_a_listing_says_what_the_buyer_pays_for_shipping(browser, store, item):
    MarketplaceListings(store).start(
        item, platform="ebay", asking_price="529.99", listed_on="2026-06-01", buyer_shipping="12.5"
    )
    page = _text(browser.get(f"/inventory/{item}/selling"))
    assert "eBay USD 529.99 Plus USD 12.50 shipping. Listed 2026-06-01" in page


def test_shipping_that_was_not_noted_stays_unknown(browser, store, item):
    _press(
        browser,
        f"/inventory/{item}/listings",
        marketplace="Swappa",
        asking_price="500",
        listed_on="2026-06-01",
    )

    assert MarketplaceListings(store).get("L000001").buyer_shipping_cents is None
    assert "Swappa USD 500.00 Shipping not noted." in _text(
        browser.get(f"/inventory/{item}/selling")
    )
    facts = _text(browser.get(f"/inventory/{item}/listings/L000001"))
    assert "Shipping the buyer pays Unknown" in facts


def test_the_listing_form_starts_with_what_was_planned(browser, store, item):
    unplanned = browser.get(f"/inventory/{item}/selling")
    _plan(store, item, asking_price="539.50", buyer_shipping="9.99")
    planned = browser.get(f"/inventory/{item}/selling")

    # Without a plan nothing is known yet, and a zero would claim free shipping.
    assert _value(unplanned, "listing-asking_price") == ""
    assert _value(unplanned, "listing-buyer_shipping") == ""
    assert _value(planned, "listing-asking_price") == "539.50"
    assert _value(planned, "listing-buyer_shipping") == "9.99"
    assert _value(planned, "listing-marketplace") == ""


def test_an_item_linked_to_an_ebay_listing_offers_to_note_that_one(browser, store, item):
    store.update(item, marketplace="eBay", marketplace_item_id="123456789012")
    store.transition_status(item, "listed")
    page = browser.get(f"/inventory/{item}/selling")

    assert "The eBay import linked it to item 123456789012." in _text(page)
    assert _value(page, "listing-marketplace") == "eBay"
    assert _value(page, "listing-url") == "https://www.ebay.com/itm/123456789012"


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"marketplace": " "}, "marketplace is required"),
        ({"marketplace": "ebay"}, "eBay already has active listing L000001"),
        ({"asking_price": "about 500"}, "must be a dollar amount"),
        ({"asking_price": ""}, "is required"),
        ({"listed_on": "2099-01-01"}, "future"),
        ({"listed_on": "June"}, "must be a date"),
        ({"url": "http://example.com/1"}, "https"),
        ({"url": "javascript:alert(1)"}, "https"),
        ({"note": "x" * 501}, "at most 500"),
    ],
)
def test_a_refused_listing_keeps_what_was_typed(browser, store, item, change, problem):
    _list(store, item)
    fields = {
        "marketplace": "Swappa",
        "asking_price": "512.34",
        "listed_on": "2026-06-02",
        "note": "Typed once",
        **change,
    }
    page = browser.post(f"/inventory/{item}/listings", data=fields)

    assert page.status_code == 400
    alert = re.search(r'<p class="notice error" role="alert">(.*?)</p>', page.text)[1]
    assert problem.casefold() in alert.casefold()
    assert "<details open><summary>Add a listing" in page.text
    for name in ("asking_price", "note"):
        if name not in change:
            assert _value(page, f"listing-{name}") == fields[name]
    assert len(MarketplaceListings(store).list(item)) == 1


def test_a_marketplace_with_an_active_listing_is_not_suggested_again(browser, store, item):
    _list(store, item)
    page = browser.get(f"/inventory/{item}/selling").text
    suggested = re.search(r'<datalist id="listing-marketplace-list">(.*?)</datalist>', page)[1]

    assert "Mercari" in suggested and "eBay" not in suggested


def test_a_new_price_keeps_the_ones_before_it(browser, store, item):
    _list(store, item)
    path = f"/inventory/{item}/listings/L000001"
    assert "Earlier prices" not in browser.get(path).text
    changed = _press(browser, f"{path}/price", price="499", effective_on="2026-06-15")
    text = _text(_follow(browser, changed))

    assert "Change it on the marketplace too, because Flipper cannot do that." in text
    assert "Asking price USD 499.00 Since 2026-06-15" in text
    assert "Earlier prices USD 520.00 From 2026-06-01" in text

    early = _press(browser, f"{path}/price", price="480", effective_on="2026-06-10")
    assert early.status_code == 400
    assert _value(early, "price-price") == "480"
    assert MarketplaceListings(store).get("L000001").asking_price_cents == 49900


def test_a_price_that_stood_still_can_be_kept(browser, store, item):
    _list(store, item, listed_on=_ago(47))
    # How long something lasted is counted in UTC, where it can be tomorrow already.
    days = (datetime.now(timezone.utc).date() - date.fromisoformat(_ago(47))).days
    path = f"/inventory/{item}/listings/L000001"
    page = browser.get(path)
    assert (
        f"The price has been the same for {days} days. A lower one may bring a buyer. If you want "
        "to wait, keep it, and Flipper reminds you again after 30 days." in _text(page)
    )
    assert "Keep this price" in _buttons(page)

    text = _text(_follow(browser, _press(browser, f"{path}/price", keep="yes")))
    assert "The price stays at USD 520.00. Flipper reminds you again after 30 days." in text
    assert f"Asking price USD 520.00 Since {_ago(47)}, kept on {TODAY}" in text
    assert "The price has been the same" not in text and "Keep this price" not in text
    assert "Earlier prices" not in text

    # The same price, typed into the form, says the same.
    MarketplaceListings(store).reprice("L000001", "500", effective_on=TODAY)
    again = _press(browser, f"{path}/price", price="500", effective_on=TODAY)
    assert "The price stays at USD 500.00." in _text(_follow(browser, again))


def test_ending_the_last_listing_and_taking_that_back(browser, store, item):
    _list(store, item)
    path = f"/inventory/{item}/listings/L000001"
    page = browser.get(path)
    choices = re.search(r'<select id="end-reason".*?</select>', page.text, re.S)[0]
    # A sale ends a listing by itself. It is not a reason to choose here.
    assert "Taken down by me" in choices and 'value="sold"' not in choices

    ended = _press(browser, f"{path}/end", reason="removed", ended_on="2026-06-12")
    text = _text(_follow(browser, ended))
    assert "The eBay listing has ended." in text
    assert "Was listed on eBay Last asking price USD 520.00" in text
    assert "online for 11 days Ended on 2026-06-12 Removed by the marketplace" in text
    assert store.get(item).status == "acquired"
    overview = _text(browser.get(f"/inventory/{item}/selling"))
    assert "1 ended eBay USD 520.00 Removed by the marketplace on 2026-06-12" in overview

    again = _text(_follow(browser, _press(browser, f"{path}/reopen")))
    assert "The eBay listing is active again." in again
    assert store.get(item).status == "listed"


@pytest.mark.parametrize(
    ("fields", "problem"),
    [
        ({"reason": "sold", "ended_on": "2026-06-12"}, "record the sale instead"),
        ({"reason": "", "ended_on": "2026-06-12"}, "must be one of"),
        ({"reason": "ended", "ended_on": "2026-05-30"}, "before the listing date"),
        ({"reason": "ended", "ended_on": ""}, "required"),
    ],
)
def test_a_listing_is_not_ended_on_a_guess(browser, store, item, fields, problem):
    _list(store, item)
    page = browser.post(f"/inventory/{item}/listings/L000001/end", data=fields)

    assert page.status_code == 400
    assert problem in _text(page)
    assert MarketplaceListings(store).get("L000001").active


def test_correcting_what_was_noted_about_a_listing(browser, store, item):
    _list(store, item, buyer_shipping="5")
    path = f"/inventory/{item}/listings/L000001"
    page = browser.get(path)
    assert _value(page, "edit-buyer_shipping") == "5.00"
    corrected = {"url": "", "buyer_shipping": "", "listed_on": "2026-05-28", "note": "Relisted"}
    assert "Listing corrected." in _text(_follow(browser, browser.post(path, data=corrected)))

    listing = MarketplaceListings(store).get("L000001")
    assert (listing.buyer_shipping_cents, listing.listed_on) == (None, "2026-05-28")
    refused = browser.post(path, data={**corrected, "url": "ftp://example.com", "note": "New"})
    assert refused.status_code == 400
    assert _value(refused, "edit-note") == "New"
    assert '<details class="panel put-away" id="edit" open>' in refused.text


def test_a_listing_says_what_a_sale_at_its_price_would_leave(browser, store, item):
    _plan(store, item, asking_price="520")
    _list(store, item, buyer_shipping="0")
    _list(store, item, platform="hardwareswap", price="500", buyer_shipping="0")
    ebay = _text(browser.get(f"/inventory/{item}/listings/L000001"))
    reddit = _text(browser.get(f"/inventory/{item}/listings/L000002"))

    # 13.6% of what the buyer pays with an estimated 8% sales tax, 561.60, and 0.40.
    assert "At USD 520.00 If it sells for the full price. An estimate, not a result." in ebay
    assert "Marketplace fee USD -76.78" in ebay
    assert "Profit USD 43.22" in ebay
    # The owner has no fees for r/hardwareswap, so eBay's are not used for it.
    assert "No fees are set up for r/hardwareswap." in reddit
    assert "Marketplace fee Unknown" in reddit
    assert "Still needed for the profit: selling fees. Add fees" in reddit


def test_a_listing_and_its_offers_count_the_shipping_noted_for_that_listing(browser, store, item):
    _plan(store, item, asking_price="520", buyer_shipping="15", shipping_cost="15")
    free = _list(store, item, buyer_shipping="0")
    _offer(store, item, amount="480", listing_id=free.listing_id)
    _offer(store, item, amount="480", received_on="2026-06-11")
    listing = _text(browser.get(f"/inventory/{item}/listings/L000001"))
    offer = _text(browser.get(f"/inventory/{item}/offers/O000001"))
    offers = _text(browser.get(f"/inventory/{item}/selling"))

    # 520.00 less 76.78 in fees, 15.00 for the label, and the 400.00 it cost. Buyers pay no
    # shipping for this listing, whatever was planned before.
    assert "Price USD 520.00 Marketplace fee USD -76.78 Shipping you pay USD -15.00" in listing
    assert "Profit USD 28.22" in listing
    assert "Price USD 480.00 Marketplace fee USD -70.90 Shipping you pay USD -15.00" in offer
    assert "Loss USD 5.90" in offer
    assert "USD 480.00 on eBay It would lose you USD 5.90." in offers
    # An offer that came from no listing keeps the shipping that was planned.
    elsewhere = _text(browser.get(f"/inventory/{item}/offers/O000002"))
    assert "Price USD 480.00 Shipping the buyer pays USD 15.00" in elsewhere


def test_a_profit_needs_the_shipping_that_a_listing_does_not_say(browser, store, item):
    _plan(store, item, asking_price="520")
    _offer(store, item, listing_id=_list(store, item).listing_id)
    path = f"/inventory/{item}/listings/L000001"
    link = f'<a href="{path}#edit">Note the shipping with the listing</a>'

    listing = browser.get(path)
    offer = browser.get(f"/inventory/{item}/offers/O000001")
    for page in (listing, offer):
        assert "Shipping the buyer pays Unknown" in _text(page)
        needed = "Profit Unknown Still needed for the profit: shipping the buyer pays."
        assert needed in _text(page)
        assert link in page.text and "Open pricing" not in page.text
    # The field for it is not hidden behind a click.
    assert '<details class="panel put-away" id="edit" open>' in listing.text
    assert (
        "USD 480.00 on eBay What it would leave is not known yet. Still needed: shipping the buyer "
        "pays."
    ) in _text(browser.get(f"/inventory/{item}/selling"))

    noted = {"buyer_shipping": "0", "listed_on": "2026-06-01"}
    listing = _follow(browser, _press(browser, path, **noted))
    assert "Profit USD 43.22" in _text(listing)
    assert '<details class="panel put-away" id="edit">' in listing.text


def test_an_item_marked_as_listed_without_a_listing(browser, store, item):
    store.transition_status(item, "listed")
    page = browser.get(f"/inventory/{item}/selling")
    assert "Marked as listed, but it is not recorded where." in _text(page)

    answer = _press(browser, f"/inventory/{item}/not-listed")
    assert f"{item} is in stock and not listed." in _text(_follow(browser, answer))
    assert store.get(item).status == "acquired"

    _list(store, item)
    refused = _press(browser, f"/inventory/{item}/not-listed")
    assert "still has active listing L000001" in _text(_follow(browser, refused))
    assert store.get(item).status == "listed"


def test_the_button_for_an_item_that_is_not_listed_changes_nothing_else(browser, store, item):
    """The page can be older than what happened to the item since."""
    store.transition_status(item, "listed")
    for _ in range(2):  # a double click
        answer = _press(browser, f"/inventory/{item}/not-listed")
        assert f"{item} is in stock and not listed." in _text(_follow(browser, answer))
    assert [event.kind for event in ItemHistory(store).list(item)] == ["status", "status", "added"]

    archive_item(store, item, reason="lost", note="Lost in the post")
    before = store.get(item)
    refused = _press(browser, f"/inventory/{item}/not-listed")
    assert f"{item} is not marked as listed, so nothing was changed." in _text(
        _follow(browser, refused)
    )
    assert store.get(item) == before


def test_an_item_marked_as_sold_without_a_sale(browser, store, item):
    """Until sales could be recorded by hand, this was all that could be said about most of them."""
    store.transition_status(item, "listed")
    marked = datetime(2026, 6, 20, 12, tzinfo=timezone.utc)
    InventoryStore(store.path, clock=lambda: marked).transition_status(item, "sold")
    page = browser.get(f"/inventory/{item}/selling")
    assert "No sale is recorded" in _text(page)
    # The day somebody marked it is a better start than today, but it can still be changed.
    sale = read_form(page, f"/inventory/{item}/sale")
    assert sale["sold_on"] == marked.astimezone().date().isoformat()
    # There is no sale that this page could open.
    pricing = browser.get(f"/inventory/{item}/pricing")
    assert "Open the sale" not in _text(pricing)
    assert f'href="/inventory/{item}/selling#record-sale">Record the sale</a>' in pricing.text

    for _ in range(2):  # a double click
        answer = _press(browser, f"/inventory/{item}/not-sold")
        assert f"{item} is in stock again." in _text(_follow(browser, answer))
    # Nothing says where it was listed, so it gets back what somebody marked before.
    assert store.get(item).status == "listed"
    assert [event.kind for event in ItemHistory(store).list(item)] == ["status"] * 3 + ["added"]


@pytest.mark.parametrize("ended, status", [(False, "listed"), (True, "acquired")])
def test_an_item_that_was_not_sold_is_listed_only_while_a_listing_is(
    browser, store, item, ended, status
):
    listing = _list(store, item)
    store.transition_status(item, "sold")
    if ended:
        MarketplaceListings(store).end(listing.listing_id, reason="ended", ended_on=TODAY)
    _press(browser, f"/inventory/{item}/not-sold")

    record = store.get(item)
    assert (record.status, record.sold_at) == (status, None)
    [change, *_] = ItemHistory(store).list(item)
    assert change.changes == {"status": ("sold", status)}


def test_the_button_for_an_item_that_was_not_sold_changes_nothing_else(browser, store, item):
    """The page can be older than what happened to the item since."""
    page = f"/inventory/{item}/not-sold"
    _press(browser, f"/inventory/{item}/sale", **_sale())
    assert page not in browser.get(f"/inventory/{item}/selling").text
    sold = store.get(item)
    refused = _follow(browser, _press(browser, page))
    assert f"{item} was sold as S000001; void that sale" in _text(refused)
    assert store.get(item) == sold

    SaleCorrections(store).void("S000001")
    archive_item(store, item, reason="lost")
    gone = store.get(item)
    refused = _follow(browser, _press(browser, page))
    assert f"{item} is not marked as sold, so nothing was changed." in _text(refused)
    assert store.get(item) == gone


# Offers


def test_an_offer_shows_what_it_would_leave_before_it_is_answered(browser, store, item):
    _plan(store, item, asking_price="520", minimum_offer="485")
    _list(store, item, buyer_shipping="0")
    page = browser.get(f"/inventory/{item}/selling")
    assert _value(page, "offer-listing") == "L000001"
    answer = browser.post(
        f"/inventory/{item}/offers",
        data={"listing": "L000001", "amount": "480", "received_on": "2026-06-10"},
    )
    offer = _text(_follow(browser, answer))

    assert "Offer O000001 added." in offer
    assert "USD 480.00 on eBay USD 5.00 below the lowest you accept" in offer
    assert "92% of the USD 520.00 you ask there" in offer
    assert "The price the buyer offers. An estimate, not a result." in offer
    # 480.00 less fees of 13.6% on 518.40 and 0.40, less the 400.00 it cost.
    assert "Profit USD 9.10 2.3% of what it cost you." in offer
    listed = _text(browser.get(f"/inventory/{item}/selling"))
    assert "USD 480.00 on eBay It would earn you USD 9.10. USD 5.00 below the lowest" in listed
    assert store.get(item).status == "listed"
    assert store.list_sales() == []


@pytest.mark.parametrize(
    ("amount", "said"),
    [
        ("484.99", "USD 0.01 below the lowest you accept"),
        ("485", "Exactly the lowest you accept"),
        ("485.01", "USD 0.01 above the lowest you accept"),
    ],
)
def test_an_offer_is_compared_with_the_lowest_price_to_the_cent(browser, store, item, amount, said):
    _plan(store, item, asking_price="520", minimum_offer="485")
    Offers(store).receive(item, amount=amount, received_on="2026-06-10", platform="ebay")
    assert said in _text(browser.get(f"/inventory/{item}/offers/O000001"))


@pytest.mark.parametrize(
    ("amount", "said"),
    [
        ("497", "99% of the USD 500.00 you ask there"),
        ("498", "USD 2.00 below the USD 500.00 you ask there"),
        ("499.99", "USD 0.01 below the USD 500.00 you ask there"),
        ("500", "100% of the USD 500.00 you ask there"),
        ("501", "USD 1.00 above the USD 500.00 you ask there"),
        ("503", "101% of the USD 500.00 you ask there"),
    ],
)
def test_only_the_asking_price_itself_is_all_of_it(browser, store, item, amount, said):
    listing = _list(store, item, price="500")
    _offer(store, item, amount=amount, listing_id=listing.listing_id)
    assert said in _text(browser.get(f"/inventory/{item}/offers/O000001"))
    assert f"{said}. Received" in _text(browser.get(f"/inventory/{item}/selling"))


def test_an_offer_for_something_that_is_given_away_is_no_share_of_nothing(browser, store, item):
    listing = _list(store, item, price="0")
    _offer(store, item, amount="20", listing_id=listing.listing_id)
    page = browser.get(f"/inventory/{item}/offers/O000001")
    assert page.status_code == 200 and "% of the" not in _text(page)


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        ("accepted", "The price you agreed on."),
        ("declined", "The price the buyer offered."),
        ("expired", "The price the buyer offered."),
    ],
)
def test_an_answered_offer_speaks_about_the_past(browser, store, item, answer, said):
    _offer(store, item)
    Offers(store).decide("O000001", answer, decided_on="2026-06-11")
    text = _text(browser.get(f"/inventory/{item}/offers/O000001"))
    assert f"At USD 480.00 {said} An estimate, not a result." in text


def test_an_old_offer_asks_for_nothing_that_can_no_longer_be_planned(browser, store, item):
    _plan(store, item, shipping_cost="")
    listing = _list(store, item, buyer_shipping="0")
    _offer(store, item, listing_id=listing.listing_id)
    page = f"/inventory/{item}/offers/O000001"
    before = _text(browser.get(page))
    assert "Still needed for the profit: shipping you pay. Open pricing" in before

    _press(browser, f"/inventory/{item}/sale", **_sale(listing="L000001"))

    after = _text(browser.get(page))
    assert "The price the buyer offered. An estimate, not a result." in after
    assert "92% of the USD 520.00 you asked there" in after
    assert "Not entered before it left your stock: shipping you pay." in after
    assert "Still needed" not in after and "Open pricing" not in after


def test_what_something_cost_can_be_entered_after_it_was_sold(browser, store):
    item = _add(store, "Cooler")
    _offer(store, item, amount="50")
    _press(browser, f"/inventory/{item}/sale", **_sale(price="60"))
    page = browser.get(f"/inventory/{item}/offers/O000001")
    assert (
        "Not entered before it left your stock: selling fees, shipping you pay, what you paid. "
        "Enter what you paid"
    ) in _text(page)
    assert f'href="/inventory/{item}/costs">Enter what you paid</a>' in page.text


def test_an_offer_that_would_lose_money_says_so(browser, store, item):
    _plan(store, item)
    listing = _list(store, item, buyer_shipping="0")
    _offer(store, item, amount="450", listing_id=listing.listing_id)

    assert "It would lose you USD 16.50." in _text(browser.get(f"/inventory/{item}/selling"))
    offer = _text(browser.get(f"/inventory/{item}/offers/O000001"))
    assert "Loss USD 16.50" in offer
    assert "-4.1% of what it cost you." in offer


def test_unknown_costs_keep_an_offer_from_promising_too_much(browser, store):
    item = _add(store, "T700 4TB", price="310", shipping="0", acquired_on="2026-05-01")
    _plan(store, item, preset="local_cash")
    offers = Offers(store)
    offers.receive(item, amount="350", received_on="2026-06-10", platform="local")
    offers.receive(item, amount="300", received_on="2026-06-10", platform="local")
    offers.receive(item, amount="400", received_on="2026-06-10", platform="Corner shop")
    text = _text(browser.get(f"/inventory/{item}/selling"))

    assert "It would earn you at most USD 40.00." in text
    assert "It would lose you at least USD 10.00." in text
    assert "USD 400.00 on Corner shop What it would leave is not known yet." in text
    receipt = _text(browser.get(f"/inventory/{item}/offers/O000001"))
    assert "It cost you, so far known USD -310.00 Profit, at most USD 40.00" in receipt
    assert "At most 12.9% of what it cost you." in receipt
    assert "Not counted, because unknown: purchase tax. The profit is lower if there" in receipt


def test_what_is_missing_for_an_estimate_is_one_click_away(browser, store):
    item = _add(store, "Cooler")
    _offer(store, item, amount="50")
    page = browser.get(f"/inventory/{item}/offers/O000001")

    assert (
        "Still needed for the profit: selling fees, shipping you pay, what you paid. Add fees "
        "and enter what you paid"
    ) in _text(page)
    assert f'href="/inventory/{item}/costs">enter what you paid</a>' in page.text


def test_an_offer_needs_a_place(browser, store, item):
    _list(store, item)
    _list(store, item, platform="hardwareswap", price="500")
    page = browser.get(f"/inventory/{item}/selling")
    assert _value(page, "offer-listing") is None  # two listings, so the owner has to say

    fields = {"amount": "470", "received_on": "2026-06-10"}
    unsaid = browser.post(f"/inventory/{item}/offers", data=fields)
    unnamed = browser.post(f"/inventory/{item}/offers", data={**fields, "listing": "elsewhere"})
    ended = browser.post(f"/inventory/{item}/offers", data={**fields, "listing": "L000009"})

    assert "Choose where, or name another marketplace." in _text(unsaid)
    assert "Name the marketplace." in _text(unnamed)
    assert _value(unnamed, "offer-listing") == "elsewhere"
    assert _value(unnamed, "offer-amount") == "470"
    assert "Listing L000009 is not active any more." in _text(ended)
    assert {unsaid.status_code, unnamed.status_code, ended.status_code} == {400}
    assert Offers(store).list(item) == []


def test_a_form_from_before_the_sale_is_told_about_the_sale(browser, store, item):
    """Its listing ended with the sale, which is not the reason that helps."""
    chosen = {"listing": _list(store, item).listing_id}
    offer = {"amount": "470", "received_on": "2026-06-21", **chosen}
    assert _press(browser, f"/inventory/{item}/sale", **_sale(), **chosen).status_code == 303

    late = _press(browser, f"/inventory/{item}/offers", **offer)
    again = _press(browser, f"/inventory/{item}/sale", **_sale(price="490"), **chosen)
    assert (
        "Q0001 is sold; void its sale or record a return before recording an offer. "
        "Nothing was saved."
    ) in _text(late)
    assert "Q0001 already has sale S000001; void that sale if" in _text(again)
    assert (late.status_code, again.status_code) == (400, 400)


@pytest.mark.parametrize("name", ["eBay", "EBAY", " ebay "])
def test_an_offer_on_a_named_marketplace_belongs_to_the_listing_there(browser, store, item, name):
    _list(store, item)
    browser.post(
        f"/inventory/{item}/offers",
        data={
            "listing": "elsewhere",
            "marketplace": name,
            "amount": "470",
            "received_on": "2026-06-10",
        },
    )

    assert Offers(store).get("O000001").listing_id == "L000001"


def test_a_counter_offer_that_was_accepted_fills_in_the_sale(browser, store, item):
    _plan(store, item, asking_price="520", minimum_offer="485")
    listing = _list(store, item, buyer_shipping="0")
    path = f"/inventory/{item}/offers/{_offer(store, item, listing_id=listing.listing_id).offer_id}"
    countered = _press(browser, f"{path}/counter", amount="500", decided_on="2026-06-11")
    text = _text(_follow(browser, countered))

    assert "Counter-offer saved. Send it on the marketplace, if you have not yet." in text
    assert "At USD 500.00 The price you asked in return." in text
    # What is said about a price stands beside that price: the offer itself was below the lowest.
    assert "USD 480.00 on eBay Received on 2026-06-10 You asked in return USD 500.00" in text
    compared = "USD 15.00 above the lowest you accept 96% of the USD 520.00 you ask there"
    assert f"USD 500.00 On 2026-06-11 {compared} Answer Waiting for the buyer" in text
    assert "What did the buyer say?" in text
    # It is said which price would count, and who gives the answer.
    assert "The buyer said yes to USD 500.00 The buyer said no It expired" in text
    assert "I accepted it" not in text
    assert "Take back your counter-offer?" in text and "accept USD 480.00 after all" in text
    row = _text(browser.get(f"/inventory/{item}/selling"))
    assert "USD 480.00 on eBay, you asked USD 500.00 It would earn you USD 26.16 at your" in row
    assert "at your price. Received 2026-06-10. Note the answer" in row

    accepted = _press(browser, f"{path}/answer", status="accepted", decided_on="2026-06-12")
    assert accepted.headers["location"].startswith(f"/inventory/{item}/selling?")
    page = _follow(browser, accepted)
    text = _text(page)
    assert "You agreed on USD 500.00. Record the sale once you have been paid." in text
    # It waits in sight until the sale is recorded, and is no offer to answer any more.
    agreed = "USD 500.00 on eBay, agreed on 2026-06-12 It would earn you USD 26.16."
    assert f"{agreed} No sale is recorded yet. Record the sale" in text
    assert "No offer is waiting." not in text and "1 answered" not in text
    assert _value(page, "sale-listing") == "L000001"
    assert _value(page, "sale-price") == "500.00"
    assert _value(page, "sale-buyer_shipping") == "0.00"
    # The fees of the agreed price: 13.6% of 540.00 with the estimated sales tax, and 0.40.
    assert "“eBay, no Store” fees would come to about USD 73.84." in _text(page)
    # An agreement is not a sale.
    assert store.list_sales() == [] and store.get(item).status == "listed"


def test_an_offer_accepted_for_something_sold_asks_for_no_sale(browser, store, item):
    _offer(store, item)
    _press(browser, f"/inventory/{item}/sale", **_sale())
    answer = {"status": "accepted", "decided_on": "2026-06-12"}
    told = _press(browser, f"/inventory/{item}/offers/O000001/answer", **answer)
    text = _text(_follow(browser, told))
    assert f"You agreed on USD 480.00. {item} is sold already." in text
    assert "Record the sale once you have been paid" not in text


def test_the_asking_price_is_never_taken_for_the_sale_price(browser, store, item):
    _list(store, item, price="520", buyer_shipping="7.50")
    page = browser.get(f"/inventory/{item}/selling")

    assert _value(page, "sale-price") == ""
    assert _value(page, "sale-listing") == "L000001"
    assert _value(page, "sale-buyer_shipping") == "7.50"


@pytest.mark.parametrize(
    ("status", "shown"),
    [("declined", "Declined"), ("expired", "Expired"), ("withdrawn", "Withdrawn by the buyer")],
)
def test_an_offer_that_came_to_nothing_can_be_reopened(browser, store, item, status, shown):
    path = f"/inventory/{item}/offers/{_offer(store, item).offer_id}"
    closed = _follow(browser, _press(browser, f"{path}/answer", status=status, decided_on=TODAY))

    assert f"Offer O000001 is closed: {shown.lower()}." in _text(closed)
    assert f"Answer {shown} On {TODAY}" in _text(closed)
    assert "How did it end?" not in closed.text
    assert "No offer is waiting." in _text(browser.get(f"/inventory/{item}/selling"))
    opened = _follow(browser, _press(browser, f"{path}/reopen"))
    assert "Offer O000001 is open again." in _text(opened)
    assert Offers(store).get("O000001").undecided


def test_only_one_offer_can_be_accepted(browser, store, item):
    _offer(store, item)
    _offer(store, item, amount="490")
    Offers(store).decide("O000001", "accepted", decided_on="2026-06-11")
    refused = _press(
        browser, f"/inventory/{item}/offers/O000002/answer", status="accepted", decided_on=TODAY
    )

    assert refused.status_code == 400
    assert "O000001 is already accepted" in _text(refused)
    assert Offers(store).get("O000002").status == "open"


def test_correcting_an_offer_and_refusing_what_cannot_be_right(browser, store, item):
    path = f"/inventory/{item}/offers/{_offer(store, item, note='Cash').offer_id}"
    page = browser.get(path)
    assert (_value(page, "edit-amount"), _value(page, "edit-note")) == ("480.00", "Cash")
    assert "Do not store names or contact details of buyers." in _text(page)

    fixed = {"amount": "475", "received_on": "2026-06-09", "note": "Cash, today"}
    assert "Offer corrected." in _text(_follow(browser, browser.post(path, data=fixed)))
    assert Offers(store).get("O000001").amount_cents == 47500
    for form, fields, problem in (
        ("", {**fixed, "amount": "0"}, "more than zero"),
        ("/counter", {"amount": "", "decided_on": TODAY}, "required"),
        ("/counter", {"amount": "490", "decided_on": "2026-06-01"}, "before the offer"),
        ("/answer", {"status": "maybe", "decided_on": TODAY}, "must be one of"),
        ("/answer", {"status": "declined", "decided_on": ""}, "required"),
    ):
        answer = browser.post(path + form, data=fields)
        assert answer.status_code == 400
        assert problem in _text(answer)
    assert Offers(store).get("O000001").status == "open"


# The sale


def test_recording_a_sale_with_every_cost(browser, store, item):
    _list(store, item, buyer_shipping="0")
    answer = browser.post(
        f"/inventory/{item}/sale",
        data=_sale(
            listing="L000001",
            marketplace="",
            fees="68.40",
            shipping_cost="9.10",
            nothing_else="yes",
            note="Sent the same day",
        ),
    )
    text = _text(_follow(browser, answer))

    assert answer.headers["location"].startswith("/sales/S000001?notice=")
    assert "Sale S000001 recorded." in text and "still listed" not in text
    assert "Every cost is confirmed, so this result is final." in text
    assert "Realized profit USD 22.50" in text
    sale = store.get_sale("S000001")
    assert (sale.marketplace, sale.sold_on, sale.manual_note) == (
        "eBay",
        "2026-06-20",
        "Sent the same day",
    )
    assert store.get(item).status == "sold"
    listing = MarketplaceListings(store).get("L000001")
    assert (listing.end_reason, listing.ended_on) == ("sold", "2026-06-20")


def test_costs_that_were_left_blank_stay_unknown(browser, store, item):
    browser.post(f"/inventory/{item}/sale", data=_sale(marketplace="Craigslist", fees="0"))
    row = load_sale_row(store, store.get_sale("S000001"))

    assert row.unknown_costs == ("shipping you paid", "refunds", "other costs and credits")
    assert row.realized_profit is None


def test_a_sale_warns_about_the_listings_that_are_still_online(browser, store, item):
    _list(store, item)
    _list(store, item, platform="hardwareswap", price="500")
    answer = browser.post(f"/inventory/{item}/sale", data=_sale(marketplace="Ebay"))
    warning = (
        "Sale S000001 recorded. The item is still listed on r/hardwareswap. End it there before "
        "somebody buys it."
    )

    assert warning in _text(_follow(browser, answer))
    assert MarketplaceListings(store).get("L000001").end_reason == "sold"
    overview = browser.get(f"/inventory/{item}")
    assert "This item is sold, but still listed on r/hardwareswap." in _text(overview)
    assert f'href="/inventory/{item}/selling">End the listing</a>' in overview.text
    assert "This item is sold, but still listed on r/hardwareswap." in _text(
        browser.get(f"/inventory/{item}/selling")
    )
    ended = _press(
        browser, f"/inventory/{item}/listings/L000002/end", reason="ended", ended_on=TODAY
    )
    assert "The r/hardwareswap listing has ended." in _text(_follow(browser, ended))
    assert "still listed" not in _text(browser.get(f"/inventory/{item}"))
    assert store.get(item).status == "sold"


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"marketplace": ""}, "Choose where, or name another marketplace."),
        ({"marketplace": "", "listing": "elsewhere"}, "Name the marketplace."),
        ({"price": ""}, "Sale price is required"),
        ({"price": "500,00"}, "dollar amount"),
        ({"buyer_shipping": ""}, "enter 0 if there was none"),
        ({"sold_on": "2026-04-30"}, "before Q0001 was bought on 2026-05-01"),
        ({"sold_on": "2099-01-01"}, "future"),
        ({"fees": "a few dollars"}, "dollar amount"),
        ({"shipping_cost": "-3"}, "Shipping you paid"),
        ({"note": "n" * 501}, "at most 500"),
    ],
)
def test_a_refused_sale_keeps_the_form_and_changes_nothing(browser, store, item, change, problem):
    fields = _sale(marketplace="Swappa", fees="15.55", nothing_else="yes", note="By hand")
    page = browser.post(f"/inventory/{item}/sale", data={**fields, **change})

    assert page.status_code == 400
    alert = re.search(r'<p class="notice error" role="alert">(.*?)</p>', page.text)[1]
    assert problem in alert
    for name in ("price", "fees", "note"):
        if name not in change:
            assert _value(page, f"sale-{name}") == fields[name]
    assert re.search(r'id="sale-nothing_else"[^>]* checked', page.text)
    assert store.list_sales() == [] and store.get(item).status == "acquired"


def test_a_refused_sale_says_what_the_fees_should_come_to(browser, store, item):
    _plan(store, item)
    page = browser.post(f"/inventory/{item}/sale", data=_sale(fees="too much"))

    assert "Your “eBay, no Store” fees would come to about USD 73.84." in _text(page)


def test_double_clicks_record_one_of_each(browser, store, item):
    token = _token(browser.get(f"/inventory/{item}/selling"))
    listing = {"marketplace": "eBay", "asking_price": "520", "listed_on": "2026-06-01"}
    offer = {"marketplace": "eBay", "amount": "480", "received_on": "2026-06-10"}
    for name, path, fields in (
        ("a", "listings", listing),
        ("b", "offers", offer),
        ("c", "sale", _sale()),
    ):
        data = {**fields, "form_token": token + name}
        first, second = (browser.post(f"/inventory/{item}/{path}", data=data) for _ in range(2))
        assert first.status_code == second.status_code == 303
        assert first.headers["location"] == second.headers["location"]

    assert len(MarketplaceListings(store).list(item)) == 1
    assert len(Offers(store).list(item)) == 1
    assert len(store.list_sales()) == 1


def test_a_lot_is_not_sold_as_one_item(browser, store):
    lot = _add(store, "DDR4 kits", paid="80", quantity="4", acquired_on="2026-05-01")
    page = browser.get(f"/inventory/{lot}/selling")

    assert f"{lot} stands for 4 units, and a sale is recorded for one item." in _text(page)
    assert f'action="/inventory/{lot}/sale' not in page.text
    refused = browser.post(f"/inventory/{lot}/sale", data=_sale())
    assert refused.status_code == 400
    assert store.list_sales() == []


# After the sale


def test_a_sold_item_shows_its_result_and_no_forms(browser, store, item):
    _list(store, item)
    Offers(store).receive(item, amount="450", received_on="2026-06-05", listing_id="L000001")
    ManualSales(store).record(item, parse_sale_facts(_sale()), listing_id="L000001")
    page = browser.get(f"/inventory/{item}/selling")
    text = _text(page)

    assert "What it earned you Price USD 500.00 Marketplace fees Unknown" in text
    assert "Recorded profit (provisional) at most USD 100.00" in text
    assert 'href="/sales/S000001">Open sale S000001</a>' in page.text
    assert "1 ended eBay USD 520.00 Sold on 2026-06-20" in text
    assert "1 earlier USD 450.00 on eBay Not answered, received 2026-06-05" in text
    assert "<form" not in page.text.split("<main")[1]
    listing = _text(browser.get(f"/inventory/{item}/listings/L000001"))
    assert "Sale S000001" in listing and "Make it active again" not in listing


def test_an_item_marked_as_sold_without_a_sale_can_still_get_one(browser, store, item):
    store.transition_status(item, "listed")
    store.transition_status(item, "sold")
    page = browser.get(f"/inventory/{item}/selling")
    assert f'action="/inventory/{item}/sale#record-sale"' in page.text
    assert "Add a listing" not in page.text

    browser.post(f"/inventory/{item}/sale", data=_sale())
    assert store.get_sale("S000001").inventory_id == item


def test_sales_that_do_not_count_stay_visible(browser, store, item):
    sales = ManualSales(store)
    corrections = SaleCorrections(store)
    sales.record(item, parse_sale_facts(_sale()))
    corrections.void("S000001", reason="Wrong item")
    sales.record(item, parse_sale_facts(_sale(price="495")))
    corrections.record_return(
        "S000002",
        parse_return_facts({"returned_on": "2026-06-28", "refund": "495", "reason": "Bent pin"}),
    )
    page = browser.get(f"/inventory/{item}/selling")
    text = _text(page)

    assert "S000001 USD 500.00 on eBay Sold 2026-06-20, voided: Wrong item" in text
    assert "S000002 USD 495.00 on eBay Sold 2026-06-20, returned 2026-06-28: Bent pin" in text
    assert f'action="/inventory/{item}/sale#record-sale"' in page.text  # it can be sold again


def test_every_place_where_a_sold_item_is_still_listed_is_named(browser, store, item):
    for platform in ("ebay", "hardwareswap", "mercari", "facebook"):
        _list(store, item, platform=platform)
    answer = browser.post(f"/inventory/{item}/sale", data=_sale(marketplace="Ebay"))
    places = "still listed on r/hardwareswap, Mercari, and Facebook Marketplace."
    assert f"The item is {places}" in _text(_follow(browser, answer))
    assert f"This item is sold, but {places}" in _text(browser.get(f"/inventory/{item}/selling"))


def test_an_archived_item_can_only_be_read(browser, store, item):
    _list(store, item)
    archive_item(store, item, reason="kept", note="")
    page = browser.get(f"/inventory/{item}/selling")
    assert "This item is archived, but still listed on eBay." in _text(page)
    assert "<form" not in page.text.split("<main")[1]
    assert "Change the price" in browser.get(f"/inventory/{item}/listings/L000001").text

    refused = browser.post(f"/inventory/{item}/sale", data=_sale())
    assert refused.status_code == 400 and "is archived" in _text(refused)


def test_nothing_to_show_for_an_item_that_was_never_for_sale(browser, store, item):
    archive_item(store, item, reason="kept", note="")

    assert "It was never for sale" in _text(browser.get(f"/inventory/{item}/selling"))


# Addresses


def test_records_of_another_item_are_not_found(browser, store, item):
    other = _add(store, "Another one", paid="10", acquired_on="2026-05-01")
    _list(store, item)
    _offer(store, item)
    for path in ("listings/L000001", "offers/O000001"):
        assert browser.get(f"/inventory/{item}/{path}").status_code == 200
        assert browser.get(f"/inventory/{other}/{path}").status_code == 404
        assert browser.get(f"/inventory/{item}/{path[:-1]}9").status_code == 404
        assert _press(browser, f"/inventory/{other}/{path}/reopen").status_code == 404
        assert _press(browser, f"/inventory/{other}/{path}", amount="1").status_code == 404
    assert browser.get("/inventory/Q0999/selling").status_code == 404
    assert Offers(store).get("O000001").amount_cents == 48000


def test_every_change_is_in_the_history_without_the_notes(browser, store, item):
    _press(
        browser,
        f"/inventory/{item}/listings",
        marketplace="eBay",
        asking_price="520",
        listed_on="2026-06-01",
        note="secret listing note",
    )
    _press(
        browser,
        f"/inventory/{item}/offers",
        listing="L000001",
        amount="480",
        received_on="2026-06-10",
        note="secret offer note",
    )
    summaries = [event.summary for event in ItemHistory(store).list(item)]

    assert any("L000001" in summary for summary in summaries)
    assert any("O000001" in summary for summary in summaries)
    assert not any("secret" in summary for summary in summaries)


def test_the_costs_of_the_item_count_in_what_it_earned(browser, store):
    item = _add(store, "RTX 4080", acquired_on="2026-05-01")
    CostLedger(store).set_purchase_costs(
        item, PurchaseCosts(50000, itemized=True, tax_cents=4000, shipping_cents=0)
    )
    ManualSales(store).record(item, parse_sale_facts(_sale(price="600")))
    text = _text(browser.get(f"/inventory/{item}/selling"))

    assert "Purchase price USD -500.00 Purchase tax USD -40.00 Shipping to you USD 0.00" in text


def test_a_confirmation_is_where_the_browser_lands(browser, store, item):
    """The forms point at their own place, and a redirect without one would keep it."""
    page = f"/inventory/{item}"
    listing = {"marketplace": "eBay", "asking_price": "520", "listed_on": "2026-06-01"}
    offer = {"marketplace": "eBay", "amount": "480", "received_on": "2026-06-10"}
    day = {"decided_on": "2026-06-11"}
    for path, fields in (
        ("listings", listing),
        ("listings/L000001/price", {"price": "500", "effective_on": "2026-06-05"}),
        ("listings/L000001", {"listed_on": "2026-06-01"}),
        ("listings/L000001/end", {"reason": "ended", "ended_on": "2026-06-06"}),
        ("listings/L000001/reopen", {}),
        ("offers", offer),
        ("offers/O000001", offer),
        ("offers/O000001/counter", {"amount": "490", **day}),
        ("offers/O000001/answer", {"status": "accepted", **day}),
        ("offers/O000001/reopen", {}),
        ("sale", _sale()),
    ):
        answer = _press(browser, f"{page}/{path}", **fields)
        assert answer.status_code == 303, (path, _text(answer))
        assert answer.headers["location"].endswith("#content")
        assert 'class="notice" role="status"' in _follow(browser, answer).text


# Forms of a page that was opened before something else happened to the item


def test_a_counter_offer_that_was_never_answered_says_what_you_asked(browser, store, item):
    _list(store, item)
    _offer(store, item, amount="450")
    Offers(store).counter("O000001", amount="480", decided_on="2026-06-11")
    offer = f"/inventory/{item}/offers/O000001"
    assert "Answer Waiting for the buyer" in _text(browser.get(offer))

    ManualSales(store).record(item, parse_sale_facts(_sale()))

    text = _text(browser.get(f"/inventory/{item}/selling"))
    assert "USD 450.00 on Facebook Marketplace You asked USD 480.00, no answer noted," in text
    assert "Not answered" not in text
    text = _text(browser.get(offer))
    assert "You asked in return USD 480.00 On 2026-06-11 Answer None noted" in text


@pytest.fixture
def two_listings_and_offers(store, item):
    """L000001 has ended and O000001 is declined. L000002 and O000002 are still open."""
    _list(store, item)
    MarketplaceListings(store).end("L000001", reason="removed", ended_on="2026-06-05")
    _list(store, item, platform="facebook")
    _offer(store, item, amount="450")
    Offers(store).decide("O000001", "declined", decided_on="2026-06-11")
    _offer(store, item)
    return f"/inventory/{item}"


_LISTING = {"marketplace": "Mercari", "asking_price": "5", "listed_on": TODAY}
_SALE = {"marketplace": "Craigslist", "price": "310", "buyer_shipping": "0", "sold_on": TODAY}


@pytest.mark.parametrize(
    ("address", "fields", "sold", "problem"),
    [
        ("/listings/L000001/price", {"price": "9", "effective_on": TODAY}, False, "already ended"),
        ("/listings/L000001/end", {"reason": "removed", "ended_on": TODAY}, False, "already ended"),
        ("/offers/O000001/answer", {"status": "accepted", "decided_on": TODAY}, False, "already"),
        ("/offers/O000001/counter", {"amount": "500", "decided_on": TODAY}, False, "already"),
        ("/offers/O000001", {"amount": "500", "received_on": TODAY}, False, "already"),
        ("/offers/O000002/counter", {"amount": "500", "decided_on": TODAY}, True, "sold"),
        ("/listings", _LISTING, True, "sold"),
        ("/offers", {"marketplace": "Mercari", "amount": "5", "received_on": TODAY}, True, "sold"),
        ("/sale", _SALE, True, "already has sale S000001"),
    ],
)
def test_a_refusal_is_said_even_when_its_form_is_gone(
    browser, store, item, two_listings_and_offers, address, fields, sold, problem
):
    if sold:
        ManualSales(store).record(item, parse_sale_facts(_sale()))
    page = browser.post(two_listings_and_offers + address, data=fields)
    assert page.status_code == 400
    alerts = re.findall(r'<p class="notice error" role="alert">(.*?)</p>', page.text)
    assert len(alerts) == 1, alerts
    assert problem in alerts[0] and alerts[0].endswith("Nothing was saved.")
    assert page.text.index("notice error") < page.text.index("<h2")
