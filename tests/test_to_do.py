"""What waits for the owner: each line on the dashboard, and the list that the line leads to."""

import html
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

import pytest

from ebay.seller_oauth import SellerOAuthConfig, credential_store_from_environment
from inventory.archive import archive_item
from inventory.costs import CostLedger, PurchaseCosts
from inventory.details import ItemDetailsRepository, parse_details
from inventory.never_known import stop_asking, stop_asking_about_sale
from inventory.store import RECONCILIATION_CATEGORIES, InventoryStore
from marketplace.listings import MarketplaceListings
from marketplace.offers import Offers
from research.values import ItemValues
from sales.corrections import ReturnFacts, SaleCorrections
from sales.recording import ManualSales, SaleFacts, SellingCosts
from tests.test_item_pages import _text
from tests.web_client import local_client
from web.app import app
from web.context import today

KNOWN = SellingCosts(0, 0, True)


@pytest.fixture
def ebay(monkeypatch, tmp_path):
    """Connect an eBay account that does not exist, and return the store of its permission."""
    settings = {
        "FLIPPER_DATA_DIR": str(tmp_path),
        "FLIPPER_CREDENTIAL_BACKEND": "file",
        "EBAY_SELLER_ENV": "sandbox",
        "EBAY_SELLER_CLIENT_ID": "test-client",
        "EBAY_SELLER_CLIENT_SECRET": "test-secret",
        "EBAY_SELLER_RUNAME": "test-runame",
    }
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    credentials = credential_store_from_environment()
    credentials.set_password(*_PERMISSION, "refresh-token")
    return credentials


_PERMISSION = ("flipper.ebay.seller.sandbox", "test-client")


@pytest.fixture
def browser(monkeypatch, tmp_path, ebay):
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "to-do.db"))
    return local_client(app, follow_redirects=False)


@pytest.fixture
def store(browser, tmp_path):
    return InventoryStore(tmp_path / "to-do.db")


def _ago(days):
    return (today() - timedelta(days=days)).isoformat()


def _ready(store, *, value_age=90, files=1, linked=True, status="listed"):
    """Add an item that waits for nothing, except for what the test takes away from it."""
    number = len(store.list()) + 1
    ebay = {"marketplace_item_id": f"11000{number}", "marketplace_sku": f"SKU-{number}"}
    item = store.add(
        title=f"Part {number}",
        source="Example seller",
        acquired_at=_ago(120),
        acquisition_cost="100",
        **({"marketplace": "eBay", **ebay} if linked else {}),
    ).inventory_id
    if value_age is not None:
        ItemValues(store).set_own(item, value="150", valued_on=_ago(value_age))
    if files:
        _photograph(store, item)
    if status == "listed":
        store.transition_status(item, "listed")
    return item


def _photograph(store, item):
    store.add_attachment_metadata(
        item,
        attachment_id=f"photo-{item}",
        original_filename="front.jpg",
        stored_filename=f"{item}.jpg",
        media_type="image/jpeg",
        byte_size=12,
        category="product_photo",
    )


def _offer(store, item):
    return Offers(store).receive(item, amount="80", received_on=_ago(2), platform="facebook")


def _list(store, item, platform="facebook"):
    return MarketplaceListings(store).start(
        item, platform=platform, asking_price="150", listed_on=_ago(20)
    )


def _sell(store, item, costs=KNOWN):
    return ManualSales(store).record(item, SaleFacts("Local sale", _ago(1), 15000, 0), costs)


def _tasks(browser):
    """The list as the dashboard shows it: each sentence with its count, detail, and link."""
    line = (
        r'<li><a href="([^"]+)"><strong[^>]*>(\d+)</strong><span>([^<]+)</span>'
        r"<small>([^<]+)</small></a></li>"
    )
    found = re.findall(line, browser.get("/").text)
    return {
        text: (int(count), html.unescape(detail), html.unescape(link))
        for link, count, text, detail in found
    }


def _rows(browser, link):
    """The numbers in the first column of a list, which are of items or of sales."""
    page = browser.get(link)
    assert page.status_code == 200
    body = page.text.partition("<tbody>")[2].partition("</tbody>")[0]
    return [re.search(r"[QS]0\d+", row)[0] for row in body.split("<tr>")[1:]]


@dataclass(frozen=True)
class Case:
    """One thing that can wait: how it comes about, how it is said, and how it is done."""

    cause: Callable  # returns the number that the list has to show
    one: str
    place: str  # where the link of a single one leads
    several: str
    list_at: str
    done: Callable


def _wait_for_an_answer(store):
    item = _ready(store)
    _offer(store, item)
    return item


def _decline(store, item):
    (offer,) = Offers(store).list(item)
    Offers(store).decide(offer.offer_id, "declined", decided_on=_ago(0))


def _agree(store):
    item = _wait_for_an_answer(store)
    (offer,) = Offers(store).list(item)
    Offers(store).decide(offer.offer_id, "accepted", decided_on=_ago(1))
    return item


def _leave_online(store):
    item = _ready(store)
    _list(store, item)
    _sell(store, item)
    return item


def _take_down(store, item):
    (listing,) = MarketplaceListings(store).list(item, active_only=True)
    MarketplaceListings(store).end(listing.listing_id, reason="ended", ended_on=_ago(0))


def _leave_unchanged(store):
    item = _ready(store)
    MarketplaceListings(store).start(
        item, platform="facebook", asking_price="150", listed_on=_ago(31)
    )
    return item


def _keep_price(store, item):
    (listing,) = MarketplaceListings(store).list(item, active_only=True)
    MarketplaceListings(store).keep_price(listing.listing_id, on=_ago(0))


def _forget_price(store):
    item = _ready(store)
    CostLedger(store).set_purchase_costs(item, PurchaseCosts(None))
    return item


def _sell_with_unknown_costs(store):
    return _sell(store, _ready(store), SellingCosts(1500)).sale_id


def _confirm_costs(store, sale_id):
    for category in RECONCILIATION_CATEGORIES:
        store.set_reconciliation_confirmation(sale_id, category, confirmed=True)


def _value_today(store, item):
    ItemValues(store).set_own(item, value="140", valued_on=_ago(0))


CASES = {
    "offer": Case(
        _wait_for_an_answer,
        "offer is waiting for your answer",
        "/inventory/{0}/offers/O000001",
        "offers are waiting for your answer",
        "/inventory?needs=answer",
        _decline,
    ),
    "listing of something gone": Case(
        _leave_online,
        "listing is still online for an item that is gone",
        "/inventory/{0}/selling#listings",
        "listings are still online for items that are gone",
        "/inventory?needs=ending",
        _take_down,
    ),
    "accepted offer": Case(
        _agree,
        "accepted offer has no sale yet",
        "/inventory/{0}/selling#record-sale",
        "accepted offers have no sale yet",
        "/inventory?needs=sale",
        _sell,
    ),
    "not listed": Case(
        lambda store: _ready(store, status="acquired"),
        "item is not listed yet",
        "/inventory/{0}",
        "items are not listed yet",
        "/inventory?status=acquired",
        lambda store, item: store.transition_status(item, "listed"),
    ),
    "no purchase price": Case(
        _forget_price,
        "item has no purchase price",
        "/inventory/{0}/costs",
        "items have no purchase price",
        "/inventory?needs=price",
        # A gift has a price, and that price is zero.
        lambda store, item: CostLedger(store).set_purchase_costs(item, PurchaseCosts(0, True)),
    ),
    "unknown selling costs": Case(
        _sell_with_unknown_costs,
        "sale has unknown costs, so its profit is not final",
        "/sales/{0}",
        "sales have unknown costs, so their profit is not final",
        "/sales?state=to_enter",
        _confirm_costs,
    ),
    "no value": Case(
        lambda store: _ready(store, value_age=None),
        "item has no value yet",
        "/inventory/{0}/research",
        "items have no value yet",
        "/inventory?needs=value",
        _value_today,
    ),
    "old value": Case(
        lambda store: _ready(store, value_age=91),
        "item needs a newer value",
        "/inventory/{0}/research",
        "items have a value older than 90 days",
        "/inventory?needs=value",
        _value_today,
    ),
    "old asking price": Case(
        _leave_unchanged,
        "listing has had the same price for 31 days",
        "/inventory/{0}/listings/L000001#price",
        "listings have had the same price for more than 30 days",
        "/inventory?needs=asking",
        _keep_price,
    ),
    "no files": Case(
        lambda store: _ready(store, files=0),
        "item has no photos or files",
        "/inventory/{0}#files-title",
        "items have no photos or files",
        "/inventory?needs=files",
        _photograph,
    ),
    "no eBay link": Case(
        lambda store: _ready(store, linked=False),
        "listed item is not linked to eBay",
        "/inventory/{0}/edit",
        "listed items are not linked to eBay",
        "/inventory?needs=ebay",
        lambda store, item: store.update(
            item, marketplace="eBay", marketplace_item_id=f"99{item}", marketplace_sku=item
        ),
    ),
}


@pytest.mark.parametrize("case", CASES.values(), ids=CASES)
def test_a_line_leads_to_exactly_what_it_counts_until_that_is_done(browser, store, case):
    _ready(store)
    assert _tasks(browser) == {}

    first = case.cause(store)
    # Nothing else is said to wait, so no line can hide a fault of another one.
    ((sentence, (count, _detail, link)),) = _tasks(browser).items()
    assert (sentence, count, link) == (case.one, 1, case.place.format(first))
    path, _, anchor = link.partition("#")
    place = browser.get(path)
    assert place.status_code == 200
    assert not anchor or f'id="{anchor}"' in place.text

    second = case.cause(store)
    ((sentence, (count, detail, link)),) = _tasks(browser).items()
    assert (sentence, count, link) == (case.several, 2, case.list_at)
    assert detail == f"{first} and {second}"
    assert sorted(_rows(browser, link)) == [first, second]

    case.done(store, second)
    assert list(_tasks(browser)) == [case.one]
    assert _rows(browser, link) == [first]
    case.done(store, first)
    assert _tasks(browser) == {}
    assert _rows(browser, link) == []


def test_a_tidy_shelf_is_said_once_and_points_to_the_next_purchase(browser, store):
    _ready(store)

    page = browser.get("/").text

    assert page.count("Shelf is tidy. Go find the next flip.") == 1
    assert 'class="to-do"' not in page
    assert '<a class="button secondary" href="/deals">Look for a deal</a>' in page


def test_the_most_pressing_things_come_first(browser, store):
    for case in reversed(CASES.values()):
        case.cause(store)

    lines = list(_tasks(browser))

    assert lines == [
        CASES["offer"].one,
        CASES["listing of something gone"].one,
        CASES["accepted offer"].one,
        CASES["not listed"].one,
        CASES["no purchase price"].one,
        CASES["unknown selling costs"].one,
        "items need a value",
        CASES["old asking price"].one,
        CASES["no files"].one,
        CASES["no eBay link"].one,
    ]
    # Somebody else waits for the first two. Only these stand out.
    assert browser.get("/").text.count('<strong class="is-urgent">') == 2


def test_two_listings_of_one_item_are_named_with_their_marketplaces(browser, store):
    item = _leave_unchanged(store)
    MarketplaceListings(store).start(item, platform="ebay", asking_price="160", listed_on=_ago(40))
    MarketplaceListings(store).start(item, platform="mercari", asking_price="5", listed_on=_ago(30))

    assert _tasks(browser) == {
        "listings have had the same price for more than 30 days": (
            2,
            f"{item} on eBay and Facebook Marketplace",
            f"/inventory/{item}/selling#listings",
        )
    }
    rows = browser.get(f"/inventory/{item}/selling").text
    assert (rows.count("Same price for 40 days."), rows.count("Same price for 31 days.")) == (1, 1)
    assert "Same price for 30 days" not in rows


def test_the_price_is_no_question_once_a_buyer_has_agreed_on_one(browser, store):
    item = _leave_unchanged(store)
    offer = _offer(store, item)
    Offers(store).decide(offer.offer_id, "accepted", decided_on=_ago(1))

    assert list(_tasks(browser)) == [CASES["accepted offer"].one]


def test_the_price_is_no_question_once_the_item_is_gone(browser, store):
    item = _leave_unchanged(store)
    _sell(store, item)
    assert list(_tasks(browser)) == [CASES["listing of something gone"].one]


def test_missing_and_old_values_are_told_apart(browser, store):
    _ready(store, value_age=None)
    _ready(store, value_age=400)
    _ready(store, value_age=91)
    _ready(store, value_age=90)

    count, detail, link = _tasks(browser)["items need a value"]

    assert (count, detail) == (3, "1 has none, 2 are older than 90 days")
    assert sorted(_rows(browser, link)) == ["Q0001", "Q0002", "Q0003"]


def test_a_value_for_another_condition_needs_a_new_one(browser, store):
    item = _ready(store)
    for condition in ("used_tested", "for_parts"):
        details = parse_details({"category": "gpu", "condition": condition})
        ItemDetailsRepository(store).save(item, details)
        if condition == "used_tested":
            ItemValues(store).set_own(item, value="340", valued_on=_ago(0))

    assert _tasks(browser)["item needs a value"] == (
        1,
        f"{item}, USD 340.00 was for a tested one",
        f"/inventory/{item}/research",
    )

    other = _ready(store, value_age=None)
    count, detail, link = _tasks(browser)["items need a value"]
    assert (count, detail) == (2, f"{item} and {other}")
    assert sorted(_rows(browser, link)) == [item, other]


def test_a_single_offer_is_named_with_its_amount_and_a_counter_offer_waits_for_the_buyer(
    browser, store
):
    item = _ready(store)
    offer = _offer(store, item)
    assert _tasks(browser)["offer is waiting for your answer"] == (
        1,
        "USD 80.00 for Q0001, on Facebook Marketplace",
        "/inventory/Q0001/offers/O000001",
    )

    Offers(store).counter(offer.offer_id, amount="95", decided_on=_ago(1))
    assert _tasks(browser) == {}
    assert _rows(browser, "/inventory?needs=answer") == []

    # Once the buyer agrees, the price is the one that you asked.
    Offers(store).decide(offer.offer_id, "accepted", decided_on=_ago(1))
    assert _tasks(browser)["accepted offer has no sale yet"] == (
        1,
        "USD 95.00 for Q0001, on Facebook Marketplace",
        "/inventory/Q0001/selling#record-sale",
    )


def test_two_offers_for_one_item_lead_to_the_offers_of_that_item(browser, store):
    item = _ready(store)
    _offer(store, item)
    _offer(store, item)

    assert _tasks(browser)["offers are waiting for your answer"] == (
        2,
        "Q0001",
        "/inventory/Q0001/selling#offers",
    )
    assert '<strong class="is-urgent">2</strong>' in browser.get("/").text


def test_every_marketplace_where_something_gone_is_still_online_is_named(browser, store):
    item = _ready(store)
    _list(store, item)
    _list(store, item, "craigslist")
    archive_item(store, item, reason="kept")

    assert _tasks(browser)["listings are still online for items that are gone"] == (
        2,
        "Q0001 on Facebook Marketplace and Craigslist",
        "/inventory/Q0001/selling#listings",
    )


def test_what_is_gone_needs_no_value_or_photo_but_a_loss_needs_its_price(browser, store):
    kept, lost, sold = (_ready(store, value_age=None, files=0) for _ in range(3))
    for item in (kept, lost, sold):
        CostLedger(store).set_purchase_costs(item, PurchaseCosts(None))
    archive_item(store, kept, reason="kept")
    archive_item(store, lost, reason="lost")
    sale = _sell(store, sold)

    assert _tasks(browser) == {
        "item has no purchase price": (1, f"{lost}, Part 2", f"/inventory/{lost}/costs"),
        "sale has unknown costs, so its profit is not final": (
            1,
            f"{sale.sale_id}: purchase price",
            f"/sales/{sale.sale_id}",
        ),
    }


def test_nobody_is_asked_for_a_cost_that_they_will_never_know(browser, store):
    unpriced, item = _ready(store), _ready(store)
    for number in (unpriced, item):
        CostLedger(store).set_purchase_costs(number, PurchaseCosts(None))
    sale = _sell(store, item, SellingCosts(1500)).sale_id
    assert list(_tasks(browser)) == [
        "item has no purchase price",
        "sale has unknown costs, so its profit is not final",
    ]
    assert _rows(browser, "/sales?state=to_enter") == [sale]

    stop_asking(store, unpriced)
    stop_asking_about_sale(store, sale)
    assert _tasks(browser) == {}
    assert _rows(browser, "/inventory?needs=price") == []
    assert _rows(browser, "/sales?state=to_enter") == []

    # They are still unknown, and whoever looks for unknown costs finds them.
    assert _rows(browser, "/inventory?needs=costs") == [unpriced]
    assert _rows(browser, "/sales?state=unknown_costs") == [sale]


def test_what_is_not_known_can_be_found_although_nothing_waits_for_it(browser, store):
    known, *_ = items = [_ready(store) for _ in range(5)]
    store.transition_status(unsold := _ready(store), "sold")
    for item in (*items[:-1], unsold):
        details = parse_details({"category": "gpu", "condition": "used_tested"})
        ItemDetailsRepository(store).save(item, details)
    store.update(known, acquired_at=_ago(5))
    _, without_tax, without_fuel, undated, undescribed = items
    # Tax that nobody has entered, and a trip whose fuel is still blank.
    CostLedger(store).set_purchase_costs(without_tax, PurchaseCosts(10000, True, None, 500))
    store.set_sourcing_travel(without_fuel, additional_expense="4")
    store.update(undated, acquired_at=None)
    assert _tasks(browser) == {}

    for gap, fact, found, place, action in (
        ("costs", "Cost incomplete", [without_tax, without_fuel], "/costs", "Open its costs"),
        ("date", "No purchase date", [undated], "/edit", "Enter the date"),
        ("condition", "No condition", [undescribed], "/details", "Describe it"),
        ("unsold", "No sale recorded", [unsold], "/selling#record-sale", "Record the sale"),
    ):
        assert sorted(_rows(browser, f"/inventory?needs={gap}")) == found
        page = browser.get(f"/inventory?needs={gap}").text
        assert f'href="/inventory/{found[0]}{place}">{action}</a>' in page
        assert browser.get(f"/inventory/{found[0]}{place}").status_code == 200
        # Closed, the field shows only the chosen option, so its words have to do without the group.
        chosen = rf'<option value="{gap}" selected>{fact}</option>'
        assert re.search(rf'<optgroup label="Gaps in your records">.*{chosen}', page)


def test_a_condition_is_only_missing_from_what_is_in_stock(browser, store):
    without_details, without_condition, sold = (_ready(store) for _ in range(3))
    details = parse_details({"category": "gpu", "brand": "MSI"})
    ItemDetailsRepository(store).save(without_condition, details)
    _sell(store, sold)
    missing = sorted(_rows(browser, "/inventory?needs=condition"))
    assert missing == [without_details, without_condition]


def test_the_cost_of_the_stock_leads_to_the_items_whose_cost_is_not_complete(browser, store):
    _ready(store)
    unpriced, untaxed, sold, kept = (_ready(store) for _ in range(4))
    CostLedger(store).set_purchase_costs(unpriced, PurchaseCosts(None))
    for item in (untaxed, sold, kept):
        CostLedger(store).set_purchase_costs(item, PurchaseCosts(10000, True, None, 500))
    _sell(store, sold)
    archive_item(store, kept, reason="kept")

    page = browser.get("/").text
    note = "At least. 1 item has no purchase price and 1 item has other unknown costs"
    figure = re.search(rf'<a href="([^"]+)">(?:(?!</a>).)*{note}', page, re.DOTALL)
    assert figure is not None and figure[1] == "/inventory?needs=costs"
    assert sorted(_rows(browser, figure[1])) == [unpriced, untaxed]

    for item in (unpriced, untaxed):
        CostLedger(store).set_purchase_costs(item, PurchaseCosts(10000))
    assert "Every cost is known" in browser.get("/").text
    assert "needs=costs" not in browser.get("/").text


def test_an_item_that_is_only_listed_somewhere_else_needs_no_ebay_link(browser, store):
    elsewhere = _ready(store, linked=False)
    _list(store, elsewhere)
    named = _ready(store, linked=False)
    store.update(named, marketplace="Facebook Marketplace")
    assert _tasks(browser) == {}

    _list(store, elsewhere, "ebay")
    assert list(_tasks(browser)) == ["listed item is not linked to eBay"]


def test_only_a_listed_item_needs_both_numbers_of_its_ebay_listing(browser, store):
    _ready(store, linked=False, status="acquired")
    assert list(_tasks(browser)) == [CASES["not listed"].one]

    half = _ready(store, linked=False)
    store.update(half, marketplace="eBay", marketplace_item_id="110000000001")
    assert _rows(browser, "/inventory?needs=ebay") == [half]
    store.update(half, marketplace_sku=half)
    assert list(_tasks(browser)) == [CASES["not listed"].one]


def test_a_link_to_ebay_is_only_asked_for_while_ebay_is_connected(browser, store, ebay):
    item = _ready(store, linked=False)
    assert SellerOAuthConfig.connection_status_from_environment().connected is True
    assert list(_tasks(browser)) == ["listed item is not linked to eBay"]
    assert _rows(browser, "/inventory?needs=ebay") == [item]
    assert "Link it to eBay" in browser.get("/inventory").text

    # Without it, Flipper reads nothing from eBay in which it would have to find the item.
    ebay.delete_password(*_PERMISSION)
    assert _tasks(browser) == {}
    assert _rows(browser, "/inventory?needs=ebay") == []
    assert "Link it to eBay" not in browser.get("/inventory").text

    # A store of permissions that cannot be read must not take the dashboard with it.
    ebay.path.write_text("damaged", encoding="utf-8")
    assert SellerOAuthConfig.connection_status_from_environment().connected is None
    assert _tasks(browser) == {}


def test_the_listing_something_was_bought_from_is_no_link_to_ebay(browser, store):
    item = _ready(store, linked=False)
    store.update(item, marketplace="eBay", marketplace_item_id="v1|123|0", marketplace_sku=item)

    assert list(_tasks(browser)) == ["listed item is not linked to eBay"]


def test_many_numbers_are_cut_short(browser, store):
    items = [_ready(store, files=0) for _ in range(5)]
    waiting = "items have no photos or files"
    # "And 1 more" would take as much room as the number itself.
    assert _tasks(browser)[waiting][:2] == (5, "Q0001, Q0002, Q0003, Q0004, and Q0005")

    items += [_ready(store, files=0) for _ in range(2)]
    count, detail, link = _tasks(browser)[waiting]
    assert (count, detail) == (7, "Q0001, Q0002, Q0003, Q0004, and 3 more")
    assert sorted(_rows(browser, link)) == items


def test_each_row_of_a_narrowed_list_leads_to_where_the_thing_is_done(browser, store):
    item = _ready(store, files=0)
    _ready(store)

    narrowed = browser.get("/inventory?needs=files").text
    assert f'href="/inventory/{item}#files-title">Add photos</a>' in narrowed
    assert '<option value="files" selected>Add photos</option>' in narrowed
    assert "Listing text" not in narrowed
    # It works together with the other filters, and a made-up one changes nothing.
    assert _rows(browser, "/inventory?needs=files&status=acquired") == []
    assert len(_rows(browser, "/inventory?needs=nonsense")) == 2
    assert "Listing text" in browser.get("/inventory?needs=nonsense").text


def test_two_agreements_on_one_item_are_both_named(browser, store):
    """A canceled return and a voided sale bring the first agreement back beside the second."""
    item = _agree(store)
    corrections = SaleCorrections(store)
    sale = ManualSales(store).record(item, SaleFacts("eBay", _ago(1), 8000, 0), KNOWN)
    back = corrections.record_return(sale.sale_id, ReturnFacts(_ago(0), 8000, 0, 0))
    second = Offers(store).receive(item, amount="90", received_on=_ago(0), platform="local")
    Offers(store).decide(second.offer_id, "accepted", decided_on=_ago(0))
    corrections.cancel_return(back.return_id)
    corrections.void(sale.sale_id, reason="Mistake")

    both = f"USD 80.00 on Facebook Marketplace and USD 90.00 on Local sale for {item}"
    link = f"/inventory/{item}/selling#record-sale"
    assert _tasks(browser)["accepted offers have no sale yet"] == (2, both, link)
    page = _text(browser.get(f"/inventory/{item}"))
    assert (
        "You agreed on USD 80.00 on Facebook Marketplace and USD 90.00 on Local sale. Only one of "
        "these buyers can get it, so reopen the other offer. Open the offers" in page
    )
    # Which price it was cannot be known, so none is filled in.
    selling = browser.get(f"/inventory/{item}/selling")
    assert re.search(r'id="sale-price" name="price" value=""', selling.text)

    # Another item with an agreement leads to the list, which counts items.
    other = _agree(store)
    count, detail, link = _tasks(browser)["accepted offers have no sale yet"]
    assert (count, detail) == (3, f"{item} and {other}")
    assert sorted(_rows(browser, link)) == [item, other]

    Offers(store).reopen(second.offer_id)
    assert _tasks(browser)["accepted offers have no sale yet"][0] == 2
