import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

import marketplace.listings as listings_module
from inventory.errors import InventoryNotFoundError, InventoryValidationError
from inventory.events import ItemHistory
from inventory.store import InventoryStore
from marketplace.listings import (
    ListingNotFoundError,
    MarketplaceListings,
    PricePoint,
    end_again_for_restored_sale,
    end_for_sale,
    reopen_for_voided_sale,
)
from sales.corrections import ReturnFacts, SaleCorrections

EBAY = {"platform": "ebay", "asking_price": "250.00", "listed_on": "2026-11-05"}
FACEBOOK = {"platform": "facebook", "asking_price": "240", "listed_on": "2026-11-08"}
SOLD_AT = datetime(2026, 11, 20, 18, 0, tzinfo=timezone.utc)


def ticking_clock():
    moment = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)

    def clock():
        nonlocal moment
        moment += timedelta(seconds=1)
        return moment

    return clock


@pytest.fixture
def store(tmp_path):
    return InventoryStore(tmp_path / "inventory.db", clock=ticking_clock())


@pytest.fixture
def listings(store):
    return MarketplaceListings(store)


def add(store, *, title="Example RTX 4080"):
    return store.add(
        title=title, source="Example seller", acquired_at="2026-11-01", acquisition_cost="200.00"
    )


def sell(store, inventory_id="Q0001", *, order="order-1"):
    """An imported sale. It moves the item to sold and knows nothing about recorded listings."""
    return store.import_sale(
        inventory_id=inventory_id,
        marketplace="eBay",
        external_order_id=order,
        external_line_item_id="line-1",
        marketplace_sku=inventory_id,
        quantity=1,
        gross_amount=Decimal("240.00"),
        currency="USD",
        sold_at=SOLD_AT,
    )[0]


def close_for(store, sale, listing_id, *, on="2026-11-20"):
    with store.transaction() as connection:
        end_for_sale(
            connection,
            listing_id,
            inventory_internal_id=sale.inventory_internal_id,
            sale_internal_id=sale.internal_id,
            sale_id=sale.sale_id,
            on=on,
            at=store.now(),
        )


def reopen_after_void(store, sale):
    with store.transaction() as connection:
        reopen_for_voided_sale(connection, sale.internal_id, at=store.now())


def close_after_restore(store, sale, *, on="2026-11-20"):
    with store.transaction() as connection:
        end_again_for_restored_sale(connection, sale.internal_id, on=on, at=store.now())


def item_state(store, inventory_id="Q0001"):
    item = store.get(inventory_id)
    return item.status, item.listed_at


def events(store, inventory_id="Q0001"):
    """History without the first "added" entry, oldest first."""
    return list(reversed(ItemHistory(store).list(inventory_id)))[1:]


def everything(store):
    """Every row of every table, to show that a refused call changed nothing at all."""
    with closing(sqlite3.connect(store.path)) as connection:
        return list(connection.iterdump())


def error_chain(error):
    """An error and everything a traceback would print along with it."""
    while error is not None:
        yield error
        error = error.__cause__ or error.__context__


def test_an_item_is_listed_from_its_first_listing_until_its_last_one_ends(store, listings):
    add(store)

    ebay = listings.start("q0001", **EBAY, buyer_shipping="12.50", note=" Boxed,\n tested ")
    assert (ebay.listing_id, ebay.inventory_id, ebay.platform) == ("L000001", "Q0001", "ebay")
    assert (ebay.label, ebay.active, ebay.note) == ("eBay", True, "Boxed, tested")
    assert (ebay.asking_price_cents, ebay.buyer_shipping_cents) == (25000, 1250)
    assert item_state(store) == ("listed", "2026-11-05T12:00:00Z")

    facebook = listings.start("Q0001", **FACEBOOK)
    assert facebook.listing_id == "L000002"
    assert item_state(store) == ("listed", "2026-11-05T12:00:00Z")

    listings.reprice("l000001", "240", effective_on="2026-11-10")
    listings.reprice("L000001", "$229.99", effective_on="2026-11-15")
    assert listings.get("L000001").asking_price_cents == 22999
    assert [(point.price_cents, point.effective_on) for point in listings.prices("L000001")] == [
        (25000, "2026-11-05"),
        (24000, "2026-11-10"),
        (22999, "2026-11-15"),
    ]
    assert [point.price_cents for point in listings.prices("L000002")] == [24000]

    ended = listings.end("L000001", reason="expired", ended_on="2026-11-20")
    assert (ended.active, ended.ended_on, ended.end_reason) == (False, "2026-11-20", "expired")
    assert item_state(store) == ("listed", "2026-11-05T12:00:00Z")
    assert [listing.listing_id for listing in listings.list("q0001", active_only=True)] == [
        "L000002"
    ]

    listings.end("L000002", reason="ended", ended_on="2026-11-21")
    assert item_state(store) == ("acquired", None)

    reopened = listings.reopen("l000001")
    assert (reopened.active, reopened.ended_on, reopened.end_reason) == (True, None, None)
    assert reopened.asking_price_cents == 22999
    assert len(listings.prices("L000001")) == 3
    assert item_state(store) == ("listed", "2026-11-05T12:00:00Z")

    assert [(event.kind, event.subject_id, dict(event.changes)) for event in events(store)] == [
        ("listing_started", "L000001", {"status": ("acquired", "listed")}),
        ("listing_started", "L000002", {}),
        ("listing_repriced", "L000001", {"asking_price_cents": (25000, 24000)}),
        ("listing_repriced", "L000001", {"asking_price_cents": (24000, 22999)}),
        (
            "listing_ended",
            "L000001",
            {"ended_on": (None, "2026-11-20"), "end_reason": (None, "expired")},
        ),
        (
            "listing_ended",
            "L000002",
            {
                "ended_on": (None, "2026-11-21"),
                "end_reason": (None, "ended"),
                "status": ("listed", "acquired"),
            },
        ),
        (
            "listing_reopened",
            "L000001",
            {
                "ended_on": ("2026-11-20", None),
                "end_reason": ("expired", None),
                "status": ("acquired", "listed"),
            },
        ),
    ]
    assert events(store)[3].summary == (
        "L000001: eBay price changed from USD 240.00 to USD 229.99 on 2026-11-15"
    )


def test_an_item_bought_on_ebay_is_back_in_stock_when_its_own_listing_ends(store, listings):
    add(store)
    store.update("Q0001", marketplace="ebay", marketplace_item_id="v1|999|0")
    listings.start("Q0001", **FACEBOOK)
    listings.end("L000001", reason="removed", ended_on="2026-11-09")
    assert store.get("Q0001").status == "acquired"


def test_an_ebay_linked_item_stays_listed_when_its_recorded_listings_end(store, listings):
    add(store)
    store.sync_ebay_listing("Q0001", marketplace_item_id="110000000001", marketplace_sku="Q0001")
    linked = item_state(store)
    assert linked[0] == "listed"

    listings.start("Q0001", **FACEBOOK)
    listings.end("L000001", reason="removed", ended_on="2026-11-09")

    assert item_state(store) == linked
    assert "status" not in events(store)[-1].changes
    listings.reopen("L000001")
    assert item_state(store) == linked


def test_an_item_that_was_already_listed_keeps_its_own_listed_date(store, listings):
    add(store)
    by_hand = store.transition_status("Q0001", "listed").listed_at

    listings.start("Q0001", **EBAY)
    assert item_state(store) == ("listed", by_hand)
    assert events(store)[-1].changes == {}

    listings.edit("L000001", url="", buyer_shipping="", note="", listed_on="2026-11-03")
    assert item_state(store) == ("listed", by_hand)
    listings.end("L000001", reason="ended", ended_on="2026-11-06")
    assert item_state(store) == ("acquired", None)


def test_blank_buyer_shipping_stays_unknown_and_zero_is_a_known_amount(store, listings):
    add(store)
    unknown = listings.start("Q0001", **EBAY)
    free = listings.start("Q0001", **FACEBOOK, buyer_shipping="0")
    assert (unknown.buyer_shipping_cents, free.buyer_shipping_cents) == (None, 0)

    listings.edit("L000001", url="", buyer_shipping="0.00", note="", listed_on="2026-11-05")
    listings.edit("L000002", url="", buyer_shipping=" ", note="", listed_on="2026-11-08")

    assert listings.get("L000001").buyer_shipping_cents == 0
    assert listings.get("L000002").buyer_shipping_cents is None
    assert [event.changes for event in events(store)[-2:]] == [
        {"buyer_shipping_cents": (None, 0)},
        {"buyer_shipping_cents": (0, None)},
    ]


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"platform": "  "}, "^marketplace is required"),
        ({"platform": None}, "^marketplace is required"),
        ({"platform": "x" * 61}, "^marketplace must be at most 60 characters"),
        ({"asking_price": ""}, "^asking price is required"),
        ({"asking_price": "-5"}, "^asking price must be a dollar amount"),
        ({"buyer_shipping": "free"}, "^buyer shipping must be a dollar amount"),
        ({"listed_on": ""}, "^listing date is required"),
        ({"listed_on": "11/05/2026"}, "^listing date must be a date"),
        ({"listed_on": "2026-12-03"}, "^listing date cannot be in the future"),
        ({"note": "x" * 501}, "^listing note must be at most 500 characters"),
        ({"url": "http://example.com/item"}, "^listing URL must be an HTTPS address"),
        ({"url": "https://owner:hunter2@example.com/item"}, "^listing URL must be"),
        ({"url": "https://owner:hunter2@[broken"}, "^listing URL must be"),
        # The standard library's own message for this one repeats the user name and password.
        ({"url": "https://owner:hunter2@example.com\u2100/item"}, "^listing URL must be"),
        ({"url": "https://example.com/an item"}, "^listing URL must be"),
        ({"url": "https://example.com/item\nnext"}, "^listing URL must be"),
        ({"url": "https://example.com/" + "x" * 2000}, "^listing URL must be"),
        ({"url": "javascript:alert(1)"}, "^listing URL must be"),
    ],
)
def test_a_refused_start_changes_nothing_and_uses_no_number(store, listings, overrides, message):
    add(store)
    before = everything(store)

    with pytest.raises(InventoryValidationError, match=message) as refusal:
        listings.start("Q0001", **{**EBAY, **overrides})

    assert not any("hunter2" in str(error) for error in error_chain(refusal.value))
    assert everything(store) == before
    assert listings.start("Q0001", **EBAY).listing_id == "L000001"


def test_one_active_listing_per_item_and_marketplace(store, listings):
    add(store)
    add(store, title="Example Ryzen 7 7700X")
    listings.start("Q0001", **EBAY)
    listings.start("Q0001", **{**FACEBOOK, "platform": "Joe's PC Shop"})
    before = everything(store)

    for same in ("ebay", "eBay", " EBAY "):
        with pytest.raises(InventoryValidationError, match="^marketplace eBay .*L000001"):
            listings.start("Q0001", **{**EBAY, "platform": same})
    with pytest.raises(InventoryValidationError, match="Joe's PC Shop .*L000002"):
        listings.start("Q0001", **{**EBAY, "platform": "joe's pc  shop"})
    assert everything(store) == before

    # Another item may use the same marketplace, and so may this one after the first has ended.
    assert listings.start("Q0002", **EBAY).listing_id == "L000003"
    listings.end("L000001", reason="ended", ended_on="2026-11-10")
    assert listings.start("Q0001", **EBAY).listing_id == "L000004"

    # The older one cannot come back next to its replacement.
    before = everything(store)
    with pytest.raises(InventoryValidationError, match="L000004"):
        listings.reopen("L000001")
    assert everything(store) == before


def test_refused_changes_to_a_listing_leave_everything_as_it_was(store, listings):
    add(store)
    listings.start("Q0001", **EBAY)
    listings.reprice("L000001", "240", effective_on="2026-11-10")
    facts = {"url": "", "buyer_shipping": "", "note": "", "listed_on": "2026-11-05"}
    before = everything(store)

    def refused(message, call, *args, **values):
        with pytest.raises(InventoryValidationError, match=message):
            call(*args, **values)
        assert everything(store) == before

    refused("^asking price is required", listings.reprice, "L000001", "", effective_on="2026-11-11")
    refused(
        "^price date cannot be before 2026-11-10",
        listings.reprice,
        "L000001",
        "230",
        effective_on="2026-11-09",
    )
    refused(
        "^price date cannot be in the future",
        listings.reprice,
        "L000001",
        "230",
        effective_on="2026-12-24",
    )
    refused(
        "record the sale instead", listings.end, "L000001", reason="sold", ended_on="2026-11-20"
    )
    refused(
        "^end reason must be one of: ended, expired, removed$",
        listings.end,
        "L000001",
        reason="lost",
        ended_on="2026-11-20",
    )
    refused(
        "^end date cannot be before the listing date 2026-11-05",
        listings.end,
        "L000001",
        reason="ended",
        ended_on="2026-11-04",
    )
    refused("^end date is required", listings.end, "L000001", reason="ended", ended_on="")
    refused("^listing L000001 is still active", listings.reopen, "L000001")
    refused(
        "^listing date cannot be after the price change on 2026-11-10",
        listings.edit,
        "L000001",
        **{**facts, "listed_on": "2026-11-11"},
    )
    refused("^listing URL", listings.edit, "L000001", **{**facts, "url": "ftp://example.com"})
    refused("^listing note", listings.edit, "L000001", **{**facts, "note": "x" * 501})

    listings.end("L000001", reason="ended", ended_on="2026-11-20")
    before = everything(store)
    refused(
        "^listing L000001 already ended on 2026-11-20",
        listings.end,
        "L000001",
        reason="ended",
        ended_on="2026-11-21",
    )
    refused(
        "^listing L000001 already ended on 2026-11-20",
        listings.reprice,
        "L000001",
        "230",
        effective_on="2026-11-21",
    )


def test_an_unchanged_price_or_edit_adds_nothing(store, listings):
    add(store)
    listings.start("Q0001", **EBAY, url="https://www.ebay.com/itm/110000000001", note="Boxed")
    before = everything(store)

    same = listings.reprice("L000001", "250", effective_on="2026-11-05")
    listings.edit(
        "L000001",
        url=" https://www.ebay.com/itm/110000000001 ",
        buyer_shipping="",
        note="Boxed",
        listed_on="2026-11-05",
    )

    assert same.asking_price_cents == 25000
    assert everything(store) == before


def test_a_price_is_old_after_thirty_days_until_it_is_kept_or_changed(store, listings):
    add(store)
    started = listings.start("Q0001", platform="ebay", asking_price="250", listed_on="2026-10-01")
    assert (started.priced_on, started.price_kept_on) == ("2026-10-01", None)

    def is_old(day):
        return listings.get("L000001").price_is_old(date.fromisoformat(day))

    assert (is_old("2026-10-31"), is_old("2026-11-01")) == (False, True)
    # On the day before, which a calendar behind UTC may still show, it is no negative number.
    days = [started.days_at_price(date(2026, *day)) for day in ((9, 30), (10, 1), (10, 2))]
    assert days == [0, 0, 1]

    kept = listings.keep_price("l000001", on="2026-11-05")
    assert (kept.asking_price_cents, kept.priced_on) == (25000, "2026-10-01")
    assert kept.price_kept_on == "2026-11-05"
    assert (is_old("2026-12-05"), is_old("2026-12-06")) == (False, True)
    # What it cost before is a list of changes, and nothing has changed.
    assert [point.price_cents for point in listings.prices("L000001")] == [25000]
    event = events(store)[-1]
    assert (event.kind, event.subject_id) == ("listing_price_kept", "L000001")
    assert event.summary == "L000001: eBay price kept at USD 250.00 on 2026-11-05"

    changed = listings.reprice("L000001", "240", effective_on="2026-11-20")
    assert (changed.priced_on, changed.price_kept_on) == ("2026-11-20", None)
    assert (is_old("2026-12-20"), is_old("2026-12-21")) == (False, True)

    listings.end("L000001", reason="ended", ended_on="2026-11-30")
    assert not is_old("2027-06-01")


def test_noting_the_same_price_on_a_later_day_keeps_it(store, listings):
    add(store)
    listings.start("Q0001", **EBAY)

    listings.reprice("L000001", "250.00", effective_on="2026-11-12")
    assert listings.get("L000001").price_kept_on == "2026-11-12"

    before = everything(store)
    listings.reprice("L000001", "250", effective_on="2026-11-12")
    listings.keep_price("L000001", on="2026-11-10")
    assert everything(store) == before


def test_a_price_cannot_be_kept_before_it_was_asked_or_after_the_end(store, listings):
    add(store)
    listings.start("Q0001", **EBAY)
    before = everything(store)
    for day, message in (
        ("2026-11-04", "^price date cannot be before 2026-11-05, when the current price took"),
        ("2026-12-09", "^price date cannot be in the future"),
    ):
        with pytest.raises(InventoryValidationError, match=message):
            listings.keep_price("L000001", on=day)
    assert everything(store) == before

    listings.end("L000001", reason="ended", ended_on="2026-11-20")
    with pytest.raises(InventoryValidationError, match="already ended on 2026-11-20"):
        listings.keep_price("L000001", on="2026-11-21")


def test_a_mistyped_price_can_be_corrected_on_the_same_day(store, listings):
    add(store)
    listings.start("Q0001", **EBAY)
    listings.reprice("L000001", "2400", effective_on="2026-11-10")

    assert listings.reprice("L000001", "240", effective_on="2026-11-10").asking_price_cents == 24000
    # Both stay in the history, in the order they were entered.
    assert [(point.price_cents, point.effective_on) for point in listings.prices("L000001")] == [
        (25000, "2026-11-05"),
        (240000, "2026-11-10"),
        (24000, "2026-11-10"),
    ]


def test_an_edit_records_what_changed_but_not_the_text_of_the_note(store, listings):
    add(store)
    started = listings.start("Q0001", **EBAY, note="Ask Sam about pickup")

    edited = listings.edit(
        "l000001",
        url="https://www.ebay.com/itm/110000000001",
        buyer_shipping="9.95",
        note="Local pickup possible",
        listed_on="2026-11-05",
    )

    assert edited.url == "https://www.ebay.com/itm/110000000001"
    assert (edited.buyer_shipping_cents, edited.note) == (995, "Local pickup possible")
    assert edited.updated_at > started.updated_at == started.created_at == edited.created_at
    event = events(store)[-1]
    assert (event.kind, event.subject_id) == ("listing_edited", "L000001")
    assert event.summary == "L000001: edited URL, buyer shipping, note of the eBay listing"
    assert event.changes == {
        "url": (None, "https://www.ebay.com/itm/110000000001"),
        "buyer_shipping_cents": (None, 995),
    }
    assert "Sam" not in repr(events(store))


def test_a_corrected_listing_date_moves_the_first_price_and_the_items_listed_date(store, listings):
    add(store)
    listings.start("Q0001", **EBAY)
    listings.reprice("L000001", "240", effective_on="2026-11-15")
    facts = {"url": "", "buyer_shipping": "", "note": ""}

    listings.edit("L000001", **facts, listed_on="2026-11-03")
    assert item_state(store) == ("listed", "2026-11-03T12:00:00Z")
    assert [point.effective_on for point in listings.prices("L000001")] == [
        "2026-11-03",
        "2026-11-15",
    ]
    assert events(store)[-1].changes == {"listed_on": ("2026-11-05", "2026-11-03")}

    # Facebook has been online since the 8th, so the item was listed no later than that.
    listings.start("Q0001", **FACEBOOK)
    listings.edit("L000001", **facts, listed_on="2026-11-12")
    assert item_state(store) == ("listed", "2026-11-08T12:00:00Z")

    # An ended listing can be corrected too, but not to a date after its end.
    listings.end("L000001", reason="ended", ended_on="2026-11-20")
    assert listings.edit("L000001", **facts, listed_on="2026-11-15").listed_on == "2026-11-15"
    with pytest.raises(InventoryValidationError, match="after the price change on 2026-11-15"):
        listings.edit("L000001", **facts, listed_on="2026-11-18")
    listings.end("L000002", reason="ended", ended_on="2026-11-09")
    with pytest.raises(InventoryValidationError, match="after the listing ended on 2026-11-09"):
        listings.edit("L000002", **facts, listed_on="2026-11-10")
    assert listings.edit("L000002", **facts, listed_on="2026-11-09").days_listed(date.max) == 0
    assert item_state(store) == ("acquired", None)


def test_a_sale_ends_its_listing_a_void_reopens_it_and_a_restore_ends_it_again(store, listings):
    add(store)
    listings.start("Q0001", **EBAY)
    listings.start("Q0001", **FACEBOOK)
    sale = sell(store)
    sold = store.get("Q0001")
    assert (sold.status, sold.sold_at) == ("sold", "2026-11-20T18:00:00Z")

    close_for(store, sale, "l000001")
    ended = listings.get("L000001")
    assert (ended.ended_on, ended.end_reason) == ("2026-11-20", "sold")
    assert ended.sale_internal_id == sale.internal_id
    # Facebook does not know about the sale, so that listing is really still online.
    assert [listing.listing_id for listing in listings.still_online()] == ["L000002"]

    reopen_after_void(store, sale)
    reopened = listings.get("L000001")
    assert (reopened.active, reopened.end_reason) == (True, None)
    assert reopened.sale_internal_id == sale.internal_id

    close_after_restore(store, sale)
    assert listings.get("L000001").end_reason == "sold"
    assert listings.get("L000002").active

    # Only the sale decides about the item: none of the three steps touched it.
    assert store.get("Q0001") == sold
    assert [
        (event.kind, event.subject_id, dict(event.changes)) for event in events(store)[-3:]
    ] == [
        (
            "listing_ended",
            "L000001",
            {"ended_on": (None, "2026-11-20"), "end_reason": (None, "sold")},
        ),
        (
            "listing_reopened",
            "L000001",
            {"ended_on": ("2026-11-20", None), "end_reason": ("sold", None)},
        ),
        (
            "listing_ended",
            "L000001",
            {"ended_on": (None, "2026-11-20"), "end_reason": (None, "sold")},
        ),
    ]
    assert "sale S000001 was voided" in events(store)[-2].summary


def test_a_void_and_a_restore_respect_what_the_owner_ended_in_between(store, listings):
    add(store)
    listings.start("Q0001", **EBAY)
    listings.start("Q0001", **FACEBOOK)
    listings.end("L000002", reason="ended", ended_on="2026-11-10")
    sale = sell(store)
    close_for(store, sale, "L000001")

    reopen_after_void(store, sale)
    assert not listings.get("L000002").active

    # The owner takes the reopened listing down. Neither step may touch it after that.
    listings.end("L000001", reason="removed", ended_on="2026-11-25")
    before = everything(store)
    close_after_restore(store, sale)
    reopen_after_void(store, sale)
    assert everything(store) == before
    assert listings.get("L000001").end_reason == "removed"


def test_a_listing_reopened_by_hand_is_still_found_when_the_sale_is_restored(store, listings):
    add(store)
    listings.start("Q0001", **EBAY)
    sale = sell(store)
    close_for(store, sale, "L000001")
    reopen_after_void(store, sale)
    # What the sale code does to the item when it voids a sale.
    with store.transaction() as connection:
        connection.execute("UPDATE inventory_items SET status = 'listed', sold_at = NULL")
    listings.end("L000001", reason="ended", ended_on="2026-11-22")
    assert item_state(store) == ("acquired", None)
    listings.reopen("L000001")
    assert item_state(store) == ("listed", "2026-11-05T12:00:00Z")

    close_after_restore(store, sale)

    assert listings.get("L000001").end_reason == "sold"


def test_a_void_leaves_a_listing_closed_when_a_newer_one_took_its_place(store, listings):
    add(store)
    listings.start("Q0001", **EBAY)
    sale = sell(store)
    close_for(store, sale, "L000001")
    # The buyer returned the item, so the sale code put it back in stock and it was listed again.
    with store.transaction() as connection:
        connection.execute(
            "UPDATE inventory_items SET status = 'acquired', listed_at = NULL, sold_at = NULL"
        )
    listings.start("Q0001", **{**EBAY, "listed_on": "2026-11-28"})
    before = everything(store)

    reopen_after_void(store, sale)

    assert everything(store) == before
    # The way back stays open to the owner: end the newer one, then reopen the older one.
    listings.end("L000002", reason="ended", ended_on="2026-11-29")
    assert listings.reopen("L000001").active


def test_a_sale_dated_before_the_listing_ends_it_on_the_listing_date(store, listings):
    add(store)
    listings.start("Q0001", **EBAY)
    sale = sell(store)
    close_for(store, sale, "L000001", on="2026-11-03")
    assert listings.get("L000001").ended_on == "2026-11-05"
    reopen_after_void(store, sale)
    close_after_restore(store, sale, on="2026-11-04")
    assert listings.get("L000001").ended_on == "2026-11-05"


def test_a_sale_cannot_close_a_listing_that_is_not_its_own_or_has_ended(store, listings):
    add(store)
    add(store, title="Example Ryzen 7 7700X")
    listings.start("Q0001", **EBAY)
    listings.start("Q0002", **EBAY)
    listings.end("L000001", reason="ended", ended_on="2026-11-10")
    sale = sell(store)
    before = everything(store)

    with pytest.raises(InventoryValidationError, match="^listing L000002 belongs to Q0002"):
        close_for(store, sale, "L000002")
    with pytest.raises(InventoryValidationError, match="^listing L000001 already ended"):
        close_for(store, sale, "L000001")
    with pytest.raises(ListingNotFoundError, match="L000009"):
        close_for(store, sale, "L000009")
    assert everything(store) == before


def test_the_second_sale_of_a_listing_replaces_the_link_to_the_first(store, listings):
    add(store)
    listings.start("Q0001", **EBAY)
    first = sell(store)
    close_for(store, first, "L000001")
    reopen_after_void(store, first)
    with store.transaction() as connection:
        connection.execute(
            "INSERT INTO sale_voids (sale_internal_id, voided_at) VALUES (?, ?)",
            (first.internal_id, "2026-12-01T09:00:00Z"),
        )
        connection.execute("UPDATE inventory_items SET status = 'listed', sold_at = NULL")
    second = sell(store, order="order-2")
    close_for(store, second, "L000001")

    assert listings.get("L000001").sale_internal_id == second.internal_id
    before = everything(store)
    reopen_after_void(store, first)
    assert everything(store) == before
    reopen_after_void(store, second)
    assert listings.get("L000001").active


def test_listings_of_items_that_are_gone_stay_online_until_the_owner_ends_them(store, listings):
    for title in ("Sold item", "Archived item", "Item in stock"):
        add(store, title=title)
    listings.start("Q0001", **FACEBOOK)
    listings.start("Q0002", **EBAY)
    listings.start("Q0003", **EBAY)
    sell(store)
    store.transition_status("Q0002", "archived")

    # Oldest listing first.
    assert [listing.listing_id for listing in listings.still_online()] == ["L000002", "L000001"]
    before = everything(store)
    for inventory_id, status in (("Q0001", "sold"), ("Q0002", "archived")):
        with pytest.raises(InventoryValidationError, match=f"^{inventory_id} is {status}"):
            listings.start(inventory_id, **{**EBAY, "platform": "mercari"})
    assert everything(store) == before

    sold_item = store.get("Q0001")
    listings.end("L000001", reason="ended", ended_on="2026-11-21")
    listings.end("L000002", reason="ended", ended_on="2026-11-21")
    assert listings.still_online() == []
    assert store.get("Q0001") == sold_item
    assert store.get("Q0002").status == "archived"
    for listing_id, status in (("L000001", "sold"), ("L000002", "archived")):
        with pytest.raises(InventoryValidationError, match=f"is {status}; .* {listing_id}"):
            listings.reopen(listing_id)


def test_an_item_back_in_stock_is_listed_while_one_of_its_listings_is_active(store, listings):
    add(store)
    listings.start("Q0001", **EBAY)
    listings.start("Q0001", **FACEBOOK)
    store.transition_status("Q0001", "archived")

    # Neither listing went offline, so the item comes back as listed since the first of them.
    assert store.transition_status("Q0001", "acquired").status == "listed"
    assert item_state(store) == ("listed", "2026-11-05T12:00:00Z")
    assert events(store)[-1].changes == {"status": ("archived", "listed")}

    sale = sell(store)
    close_for(store, sale, "L000001")
    SaleCorrections(store).record_return(sale.sale_id, ReturnFacts("2026-11-25"))
    assert item_state(store) == ("listed", "2026-11-08T12:00:00Z")
    assert events(store)[-1].changes == {"status": ("sold", "listed")}

    listings.end("L000002", reason="ended", ended_on="2026-11-26")
    assert item_state(store) == ("acquired", None)
    store.transition_status("Q0001", "archived")
    assert store.transition_status("Q0001", "acquired").status == "acquired"


def test_an_item_cannot_be_unlisted_while_a_listing_is_active(store, listings):
    add(store)
    listings.start("Q0001", **EBAY)
    before = everything(store)

    with pytest.raises(InventoryValidationError, match="^Q0001 still has active listing L000001"):
        store.transition_status("Q0001", "acquired")

    assert everything(store) == before


def test_the_item_and_its_listing_change_together_or_not_at_all(store, listings, monkeypatch):
    add(store)
    before = everything(store)

    def fail(*args, **kwargs):
        raise RuntimeError("history could not be written")

    with monkeypatch.context() as patched:
        patched.setattr(listings_module, "record_event", fail)
        with pytest.raises(RuntimeError):
            listings.start("Q0001", **EBAY)
    assert everything(store) == before

    listings.start("Q0001", **EBAY)
    before = everything(store)
    with monkeypatch.context() as patched:
        patched.setattr(listings_module, "record_event", fail)
        with pytest.raises(RuntimeError):
            listings.end("L000001", reason="ended", ended_on="2026-11-20")
    assert everything(store) == before


def test_days_listed_stop_at_the_end_date(store, listings):
    add(store)
    active = listings.start("Q0001", **EBAY)
    assert active.days_listed(date(2026, 11, 5)) == 0
    assert active.days_listed(date(2026, 12, 1)) == 26
    # Someone east of UTC may list "tomorrow" as far as a UTC clock is concerned.
    assert active.days_listed(date(2026, 11, 4)) == 0
    ended = listings.end("L000001", reason="expired", ended_on="2026-11-15")
    assert ended.days_listed(date(2026, 12, 1)) == 10


def test_listings_are_read_by_item_or_all_together(store, listings):
    add(store)
    add(store, title="Example Ryzen 7 7700X")
    listings.start("Q0002", **EBAY)
    listings.start("Q0001", **{**EBAY, "listed_on": "2026-11-02"})

    assert [listing.inventory_id for listing in listings.list()] == ["Q0001", "Q0002"]
    assert [listing.listing_id for listing in listings.list("q0002")] == ["L000001"]
    listings.end("L000001", reason="ended", ended_on="2026-11-06")
    assert listings.list("Q0002", active_only=True) == []
    assert [listing.listing_id for listing in listings.list(active_only=True)] == ["L000002"]
    assert listings.prices("l000002") == [
        PricePoint(25000, "2026-11-02", listings.get("L000002").created_at)
    ]

    for call in (
        lambda: listings.get("L000009"),
        lambda: listings.prices("L000009"),
        lambda: listings.reopen("L000009"),
        lambda: listings.reprice("L000009", "5", effective_on="2026-11-10"),
    ):
        with pytest.raises(ListingNotFoundError, match="listing L000009 was not found"):
            call()
    for call in (lambda: listings.list("Q0009"), lambda: listings.start("Q0009", **EBAY)):
        with pytest.raises(InventoryNotFoundError):
            call()
