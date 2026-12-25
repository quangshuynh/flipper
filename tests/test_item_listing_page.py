"""The listing text of an item: writing it, checking it, and copying it, in the browser."""

import html
import re
from datetime import datetime, timezone

import pytest

from inventory.archive import archive_item
from inventory.attachments import AttachmentService
from inventory.details import ItemDetailsRepository, parse_details
from inventory.store import InventoryStore
from marketplace.fee_profiles import FeeProfiles
from marketplace.listing_texts import ListingTexts
from marketplace.listings import MarketplaceListings
from marketplace.platforms import PLATFORMS
from marketplace.pricing import ItemPricing, parse_pricing
from tests.test_item_pages import _add, _follow, _text
from tests.test_listing_texts import _old_draft
from tests.web_client import local_client
from web import security
from web.app import app

LISTING = "/inventory/Q0001/listing"
DETAILS = "/inventory/Q0001/details"
GPU = {
    "category": "gpu",
    "brand": "NVIDIA",
    "model": "GeForce RTX 4080",
    "condition": "used_tested",
    "cosmetic_grade": "good",
    "condition_notes": "Ran 3DMark for 30 minutes.",
    "notes": "Paid cash to a neighbor",
}


@pytest.fixture
def browser(monkeypatch, tmp_path):
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "listing.db"))
    return local_client(app, follow_redirects=False)


@pytest.fixture
def store(browser, tmp_path):
    return InventoryStore(tmp_path / "listing.db")


@pytest.fixture
def card(store):
    return _add(store, "RTX 4080 Founders Edition", paid="431.17", **GPU)


def _typed(page, field) -> str:
    found = re.search(rf'<textarea id="{field}"[^>]*>(.*?)</textarea>', page.text, re.S)
    return html.unescape(found[1])


def _title(page) -> str:
    return _typed(page, "listing-title")


def _body(page) -> str:
    return _typed(page, "listing-body")


def _chosen(page) -> str:
    return re.search(r'listing\?for=(\w+)" aria-current="true"', page.text)[1]


def _checks(page) -> str:
    """What the page says to settle before posting."""
    section = re.search(r'<h2 id="checks-heading">.*?</section>', page.text, re.S)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", section[0])).split())


def _save(browser, *, key="ebay", action="save", **fields):
    return browser.post(LISTING, data={"platform": key, "action": action, **fields})


# Reading


def test_text_is_written_from_the_records_for_every_marketplace(browser, store, card):
    for entry in PLATFORMS:
        page = browser.get(f"{LISTING}?for={entry.key}")
        assert page.status_code == 200
        assert _chosen(page) == entry.key
        assert "4080" in _title(page)
        assert "Ran 3DMark for 30 minutes." in _body(page)
        assert "Written from the records of Q0001" in _text(page)
        assert "Flipper does not publish to eBay or any other marketplace." in _text(page)
        assert "neighbor" not in page.text and "431.17" not in page.text


def test_unsaved_text_follows_the_records(browser, store, card):
    assert "Good cosmetic condition" in _body(browser.get(LISTING))

    details = parse_details({**GPU, "cosmetic_grade": "fair", "included_other": "Riser cable"})
    ItemDetailsRepository(store).save("Q0001", details)

    body = _body(browser.get(LISTING))
    assert "Good cosmetic condition" not in body
    assert "Riser cable" in body


def test_page_opens_on_the_marketplace_where_the_item_is_sold(browser, store, card):
    assert _chosen(browser.get(LISTING)) == "ebay"

    mercari = next(entry for entry in FeeProfiles(store).unused_presets() if entry.key == "mercari")
    profile = FeeProfiles(store).from_preset(mercari.key)
    ItemPricing(store).save("Q0001", parse_pricing({"fee_profile": str(profile.internal_id)}))
    assert _chosen(browser.get(LISTING)) == "mercari"

    ListingTexts(store).save("Q0001", "craigslist", title="RTX 4080", body="Works.")
    assert _chosen(browser.get(LISTING)) == "craigslist"

    MarketplaceListings(store).start(
        "Q0001", platform="facebook", asking_price="750", listed_on="2026-12-01"
    )
    assert _chosen(browser.get(LISTING)) == "facebook"


def test_marketplace_without_a_format_of_its_own_falls_back_to_ebay(browser, store, card):
    MarketplaceListings(store).start(
        "Q0001", platform="swappa", asking_price="750", listed_on="2026-12-01"
    )
    assert _chosen(browser.get(LISTING)) == "ebay"


@pytest.mark.parametrize("marketplace", PLATFORMS, ids=lambda entry: entry.key)
def test_the_sources_of_a_marketplaces_rules_are_named_links(browser, card, marketplace):
    page = browser.get(f"{LISTING}?for={marketplace.key}").text
    about = page.partition(f"About {marketplace.label}</summary>")[2].partition("</details>")[0]
    links = re.findall(r'<a href="(https://[^"]+)"[^>]*>([^<]+)</a>', about)

    assert [(html.unescape(name), html.unescape(address)) for address, name in links] == [
        (source.name, source.address) for source in marketplace.sources
    ]
    assert "://" not in re.sub(r"<[^>]*>", "", about)  # an address is never printed as text


def test_values_for_the_marketplace_form_stand_next_to_the_text(browser, store, card):
    page = _text(browser.get(LISTING))
    assert "Also enter on eBay Condition Used Price Not set" in page

    ItemPricing(store).save(
        "Q0001", parse_pricing({"asking_price": "789.99", "buyer_shipping": "0"})
    )
    page = _text(browser.get(LISTING))
    assert "Price USD 789.99 Shipping the buyer pays Free" in page
    # A post on r/hardwareswap is only a title and a text.
    assert "Also enter on" not in _text(browser.get(f"{LISTING}?for=hardwareswap"))


def test_unknown_marketplaces_and_items_are_not_found(browser, card):
    assert browser.get(f"{LISTING}?for=myspace").status_code == 404
    assert browser.get("/inventory/Q9999/listing").status_code == 404
    assert _save(browser, key="myspace", title="RTX 4080").status_code == 404
    assert browser.post("/inventory/Q9999/listing", data={"platform": "ebay"}).status_code == 404


# Checks


def test_missing_facts_are_named_with_the_place_to_enter_them(browser, store):
    _add(store, "Ryzen 7 7700X", category="cpu")
    page = browser.get(LISTING)

    required = _checks(page).partition("Worth a look")[0]
    assert "price" in required and "condition" in required
    assert f'href="{LISTING.removesuffix("/listing")}/pricing">Open pricing</a>' in page.text
    assert '/details#details-condition">Open details</a>' in page.text


def test_condition_of_an_old_draft_is_taken_over_only_by_its_owner(browser, store):
    _add(store, "RTX 4080")
    _old_draft(store, condition="for_parts")

    page = browser.get(LISTING)
    named = "Your draft from an earlier version says For parts or not working ."
    assert named in _checks(page)
    assert "Condition Not decided" in _text(page)
    form = browser.get(DETAILS)
    assert "says For parts or not working . Choose it here if it is still right." in _text(form)
    assert '<option value="for_parts" selected>' not in form.text

    # Saving the form for another reason does not adopt it by the way.
    browser.post(DETAILS, data={"category": "gpu", "brand": "NVIDIA", "condition": ""})
    assert ItemDetailsRepository(store).get("Q0001").condition is None
    assert named in _checks(browser.get(LISTING))

    link = re.search(r'<a href="([^"]+)">Take it over</a>', page.text)[1]
    assert link == f"{DETAILS}?condition=for_parts#details-condition"
    form = browser.get(link.partition("#")[0])
    assert '<option value="for_parts" selected>' in form.text
    assert "It is filled in here. Nothing changes until you save." in _text(form)
    assert ItemDetailsRepository(store).get("Q0001").condition is None

    browser.post(DETAILS, data={"category": "gpu", "brand": "NVIDIA", "condition": "for_parts"})
    for path in (LISTING, DETAILS):
        assert "earlier version" not in _text(browser.get(path))
    assert "Condition For parts or not working" in _text(browser.get(LISTING))


def test_used_in_an_old_draft_leaves_open_whether_it_was_tested(browser, store):
    _add(store, "RTX 4080")
    _old_draft(store, condition="used")

    page = browser.get(LISTING)
    assert "says Used . Choose whether you have tested it" in _checks(page)
    assert "Take it over" not in page.text
    form = browser.get(DETAILS)
    assert "says Used . Choose whether you have tested it." in _text(form)


def test_address_of_the_details_form_cannot_replace_a_recorded_condition(browser, store, card):
    for query in ("condition=for_parts", "condition=nonsense"):
        page = browser.get(f"{DETAILS}?{query}")
        assert '<option value="used_tested" selected>' in page.text


def test_missing_flaws_are_entered_on_the_same_page(browser, card):
    page = browser.get(LISTING)
    assert "enter None if you found none. Enter flaws" in _checks(page)
    assert '<a href="#flaws">Enter flaws</a>' in page.text and 'id="flaws"' in page.text


def test_edited_text_is_checked_as_it_is(browser, store, card):
    ListingTexts(store).save_flaws("Q0001", "Scratch on the backplate")
    page = _follow(
        browser,
        _save(
            browser,
            title="RTX 4080 " + "very fast " * 8,
            description="Works great. Text me at 555-123-4567.",
        ),
    )
    found = _checks(page)

    assert "more than the 80 that eBay takes" in found
    assert "The text contains a phone number. Leave it out on eBay." in found
    assert "The text does not mention this flaw: Scratch on the backplate." in found
    assert 'class="field-hint is-over"' in page.text


def test_gap_in_a_text_is_reported_once_and_goes_away_when_filled(browser, store, card):
    page = browser.get(f"{LISTING}?for=hardwareswap")
    assert _checks(page).count("Fill in or delete [USA-XX].") == 1

    page = _follow(
        browser,
        _save(
            browser,
            key="hardwareswap",
            title=_title(page).replace("[USA-XX]", "[USA-CA]"),
            description=_body(page),
        ),
    )
    assert "[USA-XX]" not in _checks(page)
    assert _checks(page).count("Fill in or delete [timestamp photo link].") == 1


# Saving


def test_own_version_is_kept_for_one_marketplace(browser, store, card):
    page = _follow(browser, _save(browser, title="My title", description="My text.\r\n\r\nTwice."))
    assert "Your text for eBay is saved." in _text(page)
    assert "Your own version, saved" in _text(page)
    assert (_title(page), _body(page)) == ("My title", "My text.\n\nTwice.")
    assert "Written from the records" in _text(browser.get(f"{LISTING}?for=mercari"))

    ItemDetailsRepository(store).save("Q0001", parse_details({**GPU, "brand": "MSI"}))
    assert _title(browser.get(LISTING)) == "My title"


def test_saving_what_the_records_say_keeps_following_them(browser, store, card):
    page = browser.get(LISTING)
    # Browsers send line breaks as CR LF.
    typed = {"title": _title(page), "description": _body(page).replace("\n", "\r\n")}

    page = _follow(browser, _save(browser, **typed))
    assert "it keeps following them" in _text(page)
    assert ListingTexts(store).by_platform("Q0001") == {}

    # The same goes for an edited text that is put back.
    _save(browser, title="My title", description="My text.")
    _save(browser, **typed)
    assert ListingTexts(store).by_platform("Q0001") == {}
    assert "Written from the records" in _text(browser.get(LISTING))


def test_starting_over_shows_the_text_from_the_records_without_saving_it(browser, store, card):
    written = _body(browser.get(LISTING))
    _save(browser, title="My title", description="My text.")

    page = _save(browser, action="rewrite", title="Half typed", description="")

    assert page.status_code == 200
    assert _body(page) == written
    assert "Save the text to keep it." in _text(page)
    assert "Not saved. Your version from" in _text(page)
    assert ListingTexts(store).by_platform("Q0001")["ebay"].title == "My title"

    page = _follow(browser, _save(browser, title=_title(page), description=_body(page)))
    assert ListingTexts(store).by_platform("Q0001") == {}


def test_refused_text_stays_in_the_form(browser, store, card):
    page = _save(browser, title="", description="  ")
    assert page.status_code == 400
    assert "Write a title or a description first" in _text(page)

    page = _save(browser, title="Keep <this>", description="x" * 10_001)
    assert page.status_code == 400
    assert _title(page) == "Keep <this>"
    assert len(_body(page)) == 10_001
    assert ListingTexts(store).by_platform("Q0001") == {}


def test_long_text_in_any_script_fits_through_the_form(browser, store, card):
    text = "ein schönes Gerät 🖥️ " * 450
    page = _follow(browser, _save(browser, title="RTX 4080", description=text))
    assert _body(page) == text.strip()


def test_flaws_are_saved_and_named_in_every_text(browser, store, card):
    answer = browser.post(
        f"{LISTING}/flaws",
        data={"platform": "mercari", "flaws": "Scratch on the backplate\r\nFan rattles"},
    )
    page = _follow(browser, answer)

    assert "Flaws saved." in _text(page)
    assert _chosen(page) == "mercari"
    for key in ("mercari", "ebay", "hardwareswap"):
        body = _body(browser.get(f"{LISTING}?for={key}"))
        assert "Scratch on the backplate" in body and "Fan rattles" in body
    assert ">Scratch on the backplate\nFan rattles</textarea>" in page.text


def test_refused_flaws_stay_in_the_form(browser, store, card):
    page = browser.post(f"{LISTING}/flaws", data={"platform": "ebay", "flaws": "x" * 2_001})
    assert page.status_code == 400
    assert "x" * 2_001 + "</textarea>" in page.text
    assert ListingTexts(store).flaws("Q0001") == ""


def test_text_of_an_archived_item_is_read_only(browser, store, card):
    ListingTexts(store).save("Q0001", "ebay", title="My title", body="My text.")
    archive_item(store, "Q0001", reason="kept")

    page = browser.get(LISTING)
    assert (_title(page), _body(page)) == ("My title", "My text.")
    assert "This item is archived, so its text is read-only." in _text(page)
    assert page.text.count(" readonly>") == 2
    assert "Save text" not in page.text and 'id="flaws"' not in page.text
    # Copying does not change anything, so it stays.
    assert page.text.count("data-copy=") == 2

    for path, fields in ((LISTING, {"title": "Other"}), (f"{LISTING}/flaws", {"flaws": "None"})):
        answer = browser.post(path, data={"platform": "ebay", **fields})
        assert answer.status_code == 400
        assert "Q0001 is archived" in _text(answer)


def test_writing_a_text_changes_no_price_status_or_sale(browser, store, card):
    before = store.get("Q0001")
    _save(browser, title="My title", description="My text.")
    browser.post(f"{LISTING}/flaws", data={"platform": "ebay", "flaws": "None"})

    assert store.get("Q0001") == before
    assert MarketplaceListings(store).list("Q0001") == []
    assert store.list_sales() == []


# Links from other pages


def test_overview_and_list_lead_to_the_text(browser, store):
    _add(store, "Ryzen 7 7700X", paid="150")
    assert f'href="{LISTING}">Prepare listing</a>' in browser.get("/inventory/Q0001").text
    assert f'href="{LISTING}"' in browser.get("/inventory").text


# The script


def test_only_the_listing_page_may_run_a_script(browser, store, card):
    listing = browser.get(LISTING)
    scripts = re.findall(r"<script.*?</script>", listing.text, re.S)
    assert len(scripts) == 1
    assert re.fullmatch(
        r'<script src="/static/listing\.js\?v=[0-9a-f]{12}" defer></script>', scripts[0]
    )
    assert listing.headers["content-security-policy"] == (
        f"{security.CONTENT_SECURITY_POLICY}; script-src 'self'"
    )
    # A refused form shows the same page again.
    assert "script-src 'self'" in _save(browser).headers["content-security-policy"]

    for path in ("/", "/inventory", "/inventory/Q0001", "/inventory/Q0001/pricing", "/settings"):
        response = browser.get(path)
        assert "<script" not in response.text, path
        assert response.headers["content-security-policy"] == security.CONTENT_SECURITY_POLICY


def test_script_file_has_the_type_that_browsers_insist_on(browser):
    response = browser.get("/static/listing.js")
    assert response.status_code == 200
    assert response.headers["content-type"].split(";")[0] == "text/javascript"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_copy_buttons_stay_hidden_without_the_script(browser, card):
    page = browser.get(LISTING).text
    buttons = re.findall(r"<button[^>]*data-copy=[^>]*>", page)
    targets = {re.search(r'data-copy="([^"]+)"', button)[1] for button in buttons}

    assert targets == {"listing-title", "listing-body"}
    assert all(" hidden>" in button and 'type="button"' in button for button in buttons)
    for target in targets:
        assert f'id="{target}"' in page
        assert f'data-count="{target}"' in page
    assert 'id="copy-status" role="status"' in page


def test_a_saved_moment_is_shown_with_its_time_zone(browser, store, card):
    page = _follow(browser, _save(browser, title="My title", description=""))
    today = datetime.now(timezone.utc).date().isoformat()
    assert re.search(rf"Your own version, saved {today} \d\d:\d\d UTC\.", _text(page))


def test_a_photographed_receipt_is_no_photo_of_the_item(browser, store, card, tmp_path):
    attachments = AttachmentService(store)
    for name, category in (("receipt.jpg", "receipt"), ("invoice.jpg", "supporting_document")):
        (tmp_path / name).write_bytes(b"\xff\xd8\xff\xe0 a document")
        attachments.add("Q0001", tmp_path / name, category=category)

    page, overview = browser.get(LISTING), browser.get("/inventory/Q0001")
    assert "receipt.jpg" not in page.text and "invoice.jpg" not in page.text
    assert "Stored with this item" not in page.text
    assert "inventory-photo-lead" not in overview.text
    assert "receipt.jpg" in overview.text  # it stays among the files

    # A picture that nobody sorted into a category is taken for one of the item.
    (tmp_path / "front.jpg").write_bytes(b"\xff\xd8\xff\xe0 a photo")
    attachments.add("Q0001", tmp_path / "front.jpg")
    page, overview = browser.get(LISTING), browser.get("/inventory/Q0001")
    assert "Stored with this item" in page.text and 'alt="front.jpg"' in page.text
    lead = re.search(r'class="inventory-photo-lead".*?alt="([^"]+)"', overview.text)
    assert lead[1] == "front.jpg"
