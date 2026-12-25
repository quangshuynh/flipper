"""The text for selling an item: what is saved, and what a buyer may know."""

import sqlite3
from dataclasses import replace
from datetime import date

import pytest

from inventory.archive import archive_item
from inventory.details import ItemDetailsRepository, parse_details
from inventory.errors import InventoryNotFoundError, InventoryValidationError
from inventory.events import ItemHistory
from inventory.intake import add_item, parse_new_item
from inventory.store import InventoryStore
from marketplace.assistant import compose
from marketplace.listing_texts import (
    EarlierCondition,
    ListingTexts,
    listing_facts,
    warranty_for_buyers,
)
from marketplace.listings import MarketplaceListings
from marketplace.platforms import UnknownPlatformError, platform
from marketplace.pricing import ItemPricing, parse_pricing

TODAY = date(2026, 12, 22)
SERIAL = "SN-4080-FE-00137"
RTX_4080 = {
    "title": "RTX 4080 Founders Edition",
    "source": "Estate sale on Elm Street",
    "acquired_on": "2026-11-02",
    "price": "431.17",
    "all_in": "yes",
    "notes": "Paid cash to a neighbor",
    "category": "gpu",
    "brand": "NVIDIA",
    "model": "GeForce RTX 4080",
    "condition": "used_tested",
    "cosmetic_grade": "good",
    "condition_notes": "Ran 3DMark for 30 minutes.",
}


@pytest.fixture
def store(tmp_path):
    store = InventoryStore(tmp_path / "inventory.db")
    store.initialize()
    add_item(store, parse_new_item(RTX_4080, now=store.now()))
    return store


@pytest.fixture
def texts(store):
    return ListingTexts(store)


def _old_draft(
    store,
    *,
    title="",
    description="",
    condition=None,
    defects="",
    asking=None,
    saved="2026-09-05",
):
    """A draft from the page that wrote one text for eBay before there was one per marketplace."""
    with sqlite3.connect(store.path) as connection:
        connection.execute(
            """INSERT INTO listing_drafts (
                inventory_internal_id, title, description, condition, defects, asking_price_cents,
                updated_at
            ) VALUES (1, ?, ?, ?, ?, ?, ?)""",
            (title, description, condition, defects, asking, f"{saved}T10:00:00Z"),
        )
    connection.close()


def _facts(store, key="ebay", **arguments):
    return listing_facts(store, "Q0001", key, today=TODAY, **arguments)


# Saved texts


def test_each_marketplace_keeps_its_own_text(texts):
    assert texts.by_platform("Q0001") == {}

    texts.save("Q0001", "ebay", title="RTX 4080 FE", body="For eBay.")
    texts.save("Q0001", "mercari", title="4080", body="For Mercari.")
    texts.save("Q0001", "ebay", title="  RTX   4080 FE 16GB ", body="First line\r\nSecond line  \n")

    found = texts.by_platform("Q0001")
    assert set(found) == {"ebay", "mercari"}
    assert found["ebay"].title == "RTX 4080 FE 16GB"
    assert found["ebay"].body == "First line\nSecond line"
    assert found["mercari"].body == "For Mercari."


def test_latest_text_comes_first(store):
    moments = iter(("2026-12-20", "2026-12-21", "2026-12-22"))
    texts = ListingTexts(store)
    for key in ("craigslist", "ebay", "facebook"):
        texts.save("Q0001", key, title=key, body="")
        with store.transaction() as connection:
            connection.execute(
                "UPDATE listing_platform_texts SET updated_at = ? WHERE platform = ?",
                (f"{next(moments)}T09:00:00Z", key),
            )

    assert list(texts.by_platform("Q0001")) == ["facebook", "ebay", "craigslist"]


def test_text_from_before_belongs_to_ebay_until_it_is_replaced(store, texts):
    _old_draft(store, title="Old title", description="Old text", defects="Scuff", asking=75_000)

    assert texts.by_platform("Q0001")["ebay"].title == "Old title"
    assert texts.by_platform("Q0001")["ebay"].body == "Old text"
    assert texts.flaws("Q0001") == "Scuff"

    texts.save("Q0001", "ebay", title="New title", body="New text")
    assert texts.by_platform("Q0001")["ebay"].title == "New title"

    texts.remove("Q0001", "ebay")
    assert texts.by_platform("Q0001") == {}
    # Only the text is gone. The flaws and the price belong to the item.
    assert texts.flaws("Q0001") == "Scuff"
    assert ItemPricing(store).inputs("Q0001").asking_price_cents == 75_000


def test_text_from_before_keeps_the_day_it_was_saved_on(store, texts):
    _old_draft(store, title="Old title", description="Old text", saved="2026-09-05")
    ItemPricing(store).save("Q0001", parse_pricing({"asking_price": "750"}))
    texts.save_flaws("Q0001", "Scuff")
    assert texts.by_platform("Q0001")["ebay"].saved_at == "2026-09-05T10:00:00Z"


def test_draft_without_a_text_is_not_a_saved_text(store, texts):
    _old_draft(store, defects="Scuff", asking=75_000)
    assert texts.by_platform("Q0001") == {}


@pytest.mark.parametrize(
    ("drafted", "label", "same"),
    [
        ("new", "New", "new"),
        ("open_box", "Open box", "open_box"),
        ("used", "Used", None),  # it did not say whether the item had been tested
        ("for_parts", "For parts or not working", "for_parts"),
    ],
)
def test_condition_from_before_is_offered_while_the_item_has_none(
    store, texts, drafted, label, same
):
    _old_draft(store, condition=drafted)
    assert texts.earlier_condition("Q0001") is None  # it has one of its own

    details = ItemDetailsRepository(store)
    details.save("Q0001", replace(details.get("Q0001"), condition=None))

    assert texts.earlier_condition("Q0001") == EarlierCondition(label, same)
    # It is only an offer. Nothing about the item follows from it.
    assert details.get("Q0001").condition is None
    assert _facts(store).condition is None


def test_draft_that_says_nothing_about_the_condition_offers_none(store, texts):
    details = ItemDetailsRepository(store)
    details.save("Q0001", replace(details.get("Q0001"), condition=None))
    assert texts.earlier_condition("Q0001") is None

    texts.save_flaws("Q0001", "Scuff")
    assert texts.earlier_condition("Q0001") is None


def test_removing_a_text_leaves_the_other_marketplaces_alone(texts):
    texts.save("Q0001", "ebay", title="For eBay", body="")
    texts.save("Q0001", "plain", title="", body="For anywhere")

    texts.remove("Q0001", "ebay")
    texts.remove("Q0001", "hardwareswap")  # never had one

    assert list(texts.by_platform("Q0001")) == ["plain"]


@pytest.mark.parametrize(
    ("title", "body", "problem"),
    [
        ("", " \n ", "write a title or a description first"),
        ("x" * 301, "", "300"),
        ("", "x" * 10_001, "10000"),
    ],
)
def test_unusable_text_is_refused(texts, title, body, problem):
    with pytest.raises(InventoryValidationError, match=problem):
        texts.save("Q0001", "ebay", title=title, body=body)
    assert texts.by_platform("Q0001") == {}


def test_unknown_marketplaces_and_items_are_refused(texts):
    with pytest.raises(UnknownPlatformError):
        texts.save("Q0001", "myspace", title="RTX 4080", body="")
    with pytest.raises(InventoryNotFoundError):
        texts.save("Q0009", "ebay", title="RTX 4080", body="")
    with pytest.raises(InventoryNotFoundError):
        texts.by_platform("Q0009")


def test_text_of_an_archived_item_can_be_read_but_not_changed(store, texts):
    texts.save("Q0001", "ebay", title="RTX 4080", body="Works.")
    texts.save_flaws("Q0001", "Scratch")
    archive_item(store, "Q0001", reason="kept")

    for change in (
        lambda: texts.save("Q0001", "ebay", title="Other", body=""),
        lambda: texts.remove("Q0001", "ebay"),
        lambda: texts.save_flaws("Q0001", "None"),
    ):
        with pytest.raises(InventoryValidationError, match="Q0001 is archived"):
            change()
    assert texts.by_platform("Q0001")["ebay"].body == "Works."
    assert texts.flaws("Q0001") == "Scratch"


def test_saving_text_or_flaws_changes_no_other_record(store, texts):
    ItemPricing(store).save("Q0001", parse_pricing({"asking_price": "789.99"}))
    item, prices = store.get("Q0001"), ItemPricing(store).inputs("Q0001")

    texts.save("Q0001", "ebay", title="RTX 4080", body="Works.")
    texts.save_flaws("Q0001", "Scratch on the backplate\nFan rattles")

    assert store.get("Q0001") == item
    assert ItemPricing(store).inputs("Q0001") == prices
    assert store.list_sales() == []
    assert MarketplaceListings(store).list("Q0001") == []


# History


def test_history_says_that_a_text_changed_but_never_what_it_said(store, texts):
    text = {"title": "RTX 4080 FE", "body": "Ask Sam about pickup."}
    texts.save("Q0001", "ebay", **text)
    texts.save("Q0001", "ebay", **text)  # the same again is no change
    texts.save("Q0001", "ebay", title="RTX 4080 FE", body="Pickup possible.")
    texts.save("Q0001", "plain", title="", body="For anywhere")
    texts.remove("Q0001", "ebay")
    texts.remove("Q0001", "ebay")  # there is none any more
    texts.remove("Q0001", "mercari")  # and never was one

    events = ItemHistory(store).list("Q0001")
    assert [event.summary for event in events[:-1]] == [
        "Listing text for eBay cleared, so it follows the records again",
        "Plain listing text saved",
        "Listing text for eBay saved",
        "Listing text for eBay saved",
    ]
    assert {event.kind for event in events[:-1]} == {"listing_text_saved", "listing_text_cleared"}
    assert all(not event.changes for event in events)
    assert "Sam" not in repr(events)


def test_history_says_so_when_a_text_from_before_is_cleared(store, texts):
    _old_draft(store, title="Old title", description="Old text")
    texts.save("Q0001", "ebay", title="Old title", body="Old text")
    assert [event.kind for event in ItemHistory(store).list("Q0001")] == ["added"]

    texts.remove("Q0001", "ebay")
    assert ItemHistory(store).list("Q0001")[0].kind == "listing_text_cleared"


def test_history_keeps_the_flaws_that_were_replaced(store, texts):
    texts.save_flaws("Q0001", "None")
    texts.save_flaws("Q0001", "Scuff on the shroud\nOne fan rattles")
    texts.save_flaws("Q0001", "Scuff on the shroud\nOne fan rattles")
    texts.save_flaws("Q0001", "")

    cleared, changed, first, _added = ItemHistory(store).list("Q0001")
    assert {event.kind for event in (cleared, changed, first)} == {"flaws_edited"}
    assert first.summary == "Flaws to disclose: None"
    assert changed.summary == ("Flaws to disclose: Scuff on the shroud; One fan rattles (was None)")
    assert changed.changes == {"flaws": ("None", "Scuff on the shroud\nOne fan rattles")}
    assert cleared.summary == (
        "Flaws to disclose cleared (was Scuff on the shroud; One fan rattles)"
    )


# What a buyer may know


def test_private_facts_never_reach_a_text(store):
    ItemDetailsRepository(store).add_serial("Q0001", SERIAL)

    for key in ("ebay", "facebook", "hardwareswap", "mercari", "craigslist", "plain"):
        draft = compose(_facts(store, key), platform(key))
        text = f"{draft.title}\n{draft.body}"
        assert "4080" in text
        for private in ("Elm Street", "431.17", "neighbor", SERIAL, "2026-11-02"):
            assert private not in text


def test_flaws_reach_every_text(store, texts):
    texts.save_flaws("Q0001", "Scratch on the backplate\nFan rattles")
    for key in ("ebay", "hardwareswap", "plain"):
        body = compose(_facts(store, key), platform(key)).body
        assert "Scratch on the backplate" in body
        assert "Fan rattles" in body


def test_price_on_the_marketplace_wins_over_the_plan(store):
    ItemPricing(store).save(
        "Q0001", parse_pricing({"asking_price": "789.99", "buyer_shipping": "12"})
    )
    listings = MarketplaceListings(store)
    listings.start("Q0001", platform="mercari", asking_price="815", listed_on="2026-12-01")
    listings.start(
        "Q0001",
        platform="facebook",
        asking_price="750",
        listed_on="2026-12-01",
        buyer_shipping="0",
    )

    def prices(key):
        facts = _facts(store, key)
        return facts.asking_price_cents, facts.buyer_shipping_cents

    assert prices("ebay") == (78_999, 1_200)
    assert prices("facebook") == (75_000, 0)
    assert prices("mercari") == (81_500, None)

    ended = next(entry for entry in listings.list("Q0001") if entry.platform == "facebook")
    listings.end(ended.listing_id, reason="ended", ended_on="2026-12-10")
    assert prices("facebook") == (78_999, 1_200)


def test_number_of_units_is_a_fact_for_buyers(store):
    assert _facts(store).quantity == 1
    store.update("Q0001", quantity=3)
    assert _facts(store).quantity == 3


def test_item_without_any_details_still_has_facts(store):
    add_item(store, parse_new_item({"title": "Box of cables"}, now=store.now()))
    facts = listing_facts(store, "Q0002", "ebay", today=TODAY)

    assert (facts.title, facts.category) == ("Box of cables", "general")
    assert (facts.condition, facts.cosmetic_grade, facts.asking_price_cents) == (None, None, None)


def test_category_from_a_newer_version_is_treated_as_any_other_product(store):
    with store.transaction() as connection:
        connection.execute("UPDATE item_details SET category = 'quantum_card'")
    facts = _facts(store)
    assert (facts.category, facts.attributes, facts.brand) == ("general", {}, "NVIDIA")


# Warranty


@pytest.mark.parametrize(
    ("fields", "sentence"),
    [
        ({}, ""),
        ({"warranty_status": "none"}, "No warranty."),
        ({"warranty_status": "expired"}, "The warranty has expired."),
        (
            {"warranty_status": "active", "warranty_expires_on": "2026-12-21"},
            "The warranty has expired.",
        ),
        (
            {"warranty_status": "active"},
            "Under warranty. Ask the manufacturer whether it moves to a new owner.",
        ),
        (
            {"warranty_status": "active", "warranty_expires_on": "2027-05-01"},
            "Under warranty until May 1, 2027. Ask the manufacturer whether it moves to a new"
            " owner.",
        ),
        (
            {
                "warranty_status": "active",
                "warranty_expires_on": "2027-05-01",
                "warranty_transferable": "yes",
            },
            "Under warranty until May 1, 2027, and the warranty moves to the new owner.",
        ),
        (
            {
                "warranty_status": "active",
                "warranty_expires_on": "2027-05-01",
                "warranty_transferable": "no",
            },
            "The remaining warranty does not move to a new owner.",
        ),
    ],
)
def test_warranty_sentence_promises_no_more_than_the_record(fields, sentence):
    details = parse_details({"category": "gpu", **fields})
    assert warranty_for_buyers(details, today=TODAY) == sentence


# The table that the old drafts live in


def test_migration_adds_only_the_draft_table_and_preserves_existing_rows(store):
    item = store.get("Q0001")
    with sqlite3.connect(store.path) as connection:
        connection.execute("DROP TABLE listing_drafts")
        connection.execute("DELETE FROM schema_migrations WHERE version = 15")
    connection.close()

    store.initialize()

    assert store.get("Q0001") == item
    with sqlite3.connect(store.path) as connection:
        assert connection.execute(
            "SELECT version FROM schema_migrations WHERE version = 15"
        ).fetchone() == (15,)
        assert connection.execute("SELECT COUNT(*) FROM listing_drafts").fetchone() == (0,)
    connection.close()
