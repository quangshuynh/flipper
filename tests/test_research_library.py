"""Prospects, the prices they are compared with, and the values that items are given from them."""

import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest

from deals.categories import DealCategory
from deals.comparables import MAX_COMPARABLES, ComparableCondition, ComparableType
from deals.models import AmountStatus, Money, SourceIdentity
from hardware.catalog import CATEGORIES
from inventory.archive import archive_item, bring_back
from inventory.details import CONDITIONS, ItemDetailsRepository, parse_details
from inventory.errors import InventoryNotFoundError, InventoryValidationError
from inventory.events import ItemHistory
from inventory.store import InventoryStore
from research.comparable_import import parse_comparables
from research.estimate import METHOD_VERSION, Confidence
from research.evidence import (
    ComparableInput,
    ComparableNotFoundError,
    Comparables,
    evidence_set,
    parse_comparable,
)
from research.prospects import (
    PROSPECT_CATEGORIES,
    PROSPECT_FIELDS,
    ProspectNotFoundError,
    Prospects,
    mark_bought,
)
from research.values import ItemValues

TODAY = date(2026, 12, 22)
FORM = {
    "source": "facebook-marketplace",
    "title": "RTX 3080 Founders Edition",
    "category": "electronics",
    "base_price": "$1,250",
    "currency": "USD",
    "source_url": "https://www.facebook.com/marketplace/item/1",
    "location_text": "Example City",
    "condition": "used_tested",
    "inbound_shipping": "",
    "notes": "Box included.\nPickup only.",
}


@pytest.fixture
def store(tmp_path):
    moment = datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc)

    def clock():
        nonlocal moment
        moment += timedelta(seconds=1)
        return moment

    return InventoryStore(tmp_path / "inventory.db", clock=clock)


@pytest.fixture
def prospects(store):
    return Prospects(store)


@pytest.fixture
def comparables(store):
    return Comparables(store)


@pytest.fixture
def values(store):
    return ItemValues(store)


def sold(price="300", **changes):
    """A sale from twelve days ago with free shipping, in the condition of the item."""
    fields = {
        "evidence_type": "sold",
        "price": price,
        "shipping": "0",
        "event_date": "2026-12-10",
        "observed_date": "2026-12-22",
        "condition": "used_tested",
        "source": "eBay",
    }
    return parse_comparable(fields | changes, today=TODAY)


def asking(price="300", **changes):
    return sold(price, **({"evidence_type": "active_asking", "event_date": ""} | changes))


def paste(comparables, sheet, owner="Q0001"):
    """Import a sheet the way the owner does it, by pasting the text."""
    rows = parse_comparables(sheet, today=TODAY)
    return comparables.add_imported(owner, rows, observed_on=TODAY)


def sales(*prices):
    """A sheet that says nothing about its sales except the price."""
    return "type,price\n" + "".join(f"sold,{price}\n" for price in prices)


def add_item(store):
    return store.add(
        title="RTX 3080", source="Example seller", acquired_at="2026-12-01", acquisition_cost="250"
    )


def buy(store, connection, prospect_id="P0001"):
    """Create an item and mark the prospect as bought, the way one purchase does both."""
    inventory_id = store.next_identifier(connection, "inventory_id_sequence", "Q", 4)
    item = connection.execute(
        """INSERT INTO inventory_items (
            inventory_id, title, source, acquired_at, acquisition_cost_cents, quantity, status
        ) VALUES (?, 'RTX 3080', 'Example seller', '2026-12-22', 120000, 1, 'acquired')""",
        (inventory_id,),
    )
    mark_bought(connection, prospect_id, inventory_internal_id=item.lastrowid, at=store.now())
    return inventory_id


def describe(store, condition, inventory_id="Q0001"):
    """Say what condition an item is in, or with an empty text that nobody knows."""
    details = parse_details({"category": "gpu", "condition": condition})
    ItemDetailsRepository(store).save(inventory_id, details)


def events(store, inventory_id="Q0001"):
    """What happened to an item after it was added, oldest first."""
    return ItemHistory(store).list(inventory_id)[-2::-1]


# Prospects


def test_a_prospect_is_researched_passed_on_brought_back_and_bought(
    store, prospects, comparables, values
):
    created = prospects.create(FORM)
    assert (created.prospect_id, created.status, created.inventory_id) == (
        "P0001",
        "watching",
        None,
    )
    edited = prospects.update("p0001", FORM | {"title": "RTX 3080 Ti", "base_price": "900"})
    assert edited.title == "RTX 3080 Ti"
    assert edited.opportunity().opportunity.base_price == Money.of("900")

    sale = comparables.add("p0001", sold("300"))
    offer = comparables.add(" P0001 ", asking("400"))
    assert [sale.owner, offer.owner] == ["P0001", "P0001"]
    prospects.create(FORM)
    elsewhere = comparables.add("P0002", sold("50"))
    estimate = comparables.estimate("P0001", condition="used_tested", today=TODAY)

    passed = prospects.set_status("P0001", "passed", note="Too expensive")
    assert (passed.status, passed.decided_at) == ("passed", passed.updated_at)
    watching = prospects.set_status("P0001", "watching")
    assert (watching.status, watching.decided_at, watching.note) == (
        "watching",
        None,
        "Too expensive",
    )

    with store.transaction() as connection:
        assert buy(store, connection, "p0001") == "Q0001"

    bought = prospects.get("P0001")
    assert (bought.status, bought.inventory_id) == ("bought", "Q0001")
    assert bought.note == ""  # it was not too expensive after all
    assert bought.decided_at == bought.updated_at > watching.updated_at
    assert bought.fields == edited.fields
    # The prices are now evidence for the item, unchanged except for whose they are.
    assert comparables.list("P0001") == []
    assert comparables.list("P0002") == [elsewhere]
    assert comparables.list("Q0001") == [
        replace(sale, owner="Q0001"),
        replace(offer, owner="Q0001"),
    ]
    assert values.adopt("Q0001", estimate, valued_on=TODAY).value_cents == 300_00


def test_a_purchase_that_fails_leaves_everything_as_it_was(store, prospects, comparables):
    prospects.create(FORM)
    comparables.add("P0001", sold())
    before = prospects.get("P0001"), comparables.list("P0001")
    with pytest.raises(RuntimeError, match="costs"):
        with store.transaction() as connection:
            buy(store, connection)
            raise RuntimeError("the costs could not be saved")
    assert (prospects.get("P0001"), comparables.list("P0001")) == before
    assert store.list() == []
    with store.transaction() as connection:
        assert buy(store, connection) == "Q0001"


def test_a_purchase_that_was_entered_by_mistake_can_be_taken_back(store, prospects, comparables):
    prospects.create(FORM)
    found = comparables.add("P0001", sold("300"))
    with store.transaction() as connection:
        buy(store, connection)
    later = comparables.add("Q0001", asking("400"))

    # A purchase that merely went wrong stays one.
    bought = prospects.get("P0001")
    for left in (False, True):
        if left:
            archive_item(store, "Q0001", reason="lost")
        with pytest.raises(InventoryValidationError, match="if that was a mistake, archive Q0001"):
            prospects.set_status("P0001", "watching")
        assert prospects.get("P0001") == bought
    assert bought.bought_by_mistake is False
    archive_item(store, "Q0001", reason="entered_in_error")
    assert prospects.get("P0001").bought_by_mistake is True

    watched = prospects.set_status("P0001", "watching")
    assert (watched.status, watched.inventory_id, watched.decided_at) == ("watching", None, None)
    # What was found for the item since then is about the same product.
    assert comparables.list("Q0001") == []
    assert comparables.list("P0001") == [found, replace(later, owner="P0001")]
    told = ItemHistory(store).list("Q0001")[0]
    assert (told.subject_id, told.summary) == (
        "P0001",
        "P0001 is watched again, and the prices found moved back to it",
    )
    with store.transaction() as connection:
        assert buy(store, connection) == "Q0002"
    assert [price.owner for price in comparables.list("Q0002")] == ["Q0002", "Q0002"]


def test_an_item_brought_back_does_not_belong_to_what_is_watched_again(store, prospects):
    prospects.create(FORM)
    with store.transaction() as connection:
        buy(store, connection)
    archive_item(store, "Q0001", reason="entered_in_error")
    bring_back(store, "Q0001")
    with pytest.raises(InventoryValidationError, match="P0001 was already bought as Q0001"):
        prospects.set_status("P0001", "watching")
    archive_item(store, "Q0001", reason="entered_in_error")
    prospects.set_status("P0001", "watching")
    assert ItemHistory(store).list("Q0001")[0].summary == "P0001 is watched again"
    bring_back(store, "Q0001")
    assert prospects.bought_as(store.get("Q0001").internal_id) is None
    assert prospects.get("P0001").status == "watching"


def _buy_again(store):
    with store.transaction() as connection:
        buy(store, connection)


@pytest.mark.parametrize(
    "change",
    [
        lambda store: Prospects(store).update("P0001", FORM),
        lambda store: Prospects(store).set_status("P0001", "passed"),
        lambda store: Comparables(store).add("P0001", sold()),
        lambda store: paste(Comparables(store), sales(300), "P0001"),
        _buy_again,
    ],
    ids=["edit", "pass", "add comparable", "import", "buy again"],
)
def test_a_bought_prospect_is_read_only(store, prospects, comparables, change):
    prospects.create(FORM)
    with store.transaction() as connection:
        buy(store, connection)
    before = prospects.get("P0001")
    with pytest.raises(InventoryValidationError, match="P0001 was already bought as Q0001"):
        change(store)
    assert prospects.get("P0001") == before
    assert [item.inventory_id for item in store.list()] == ["Q0001"]
    assert comparables.list("P0001") == comparables.list("Q0001") == []


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("source", "", "say where you found it"),
        ("source", "a friend", "source must be"),
        ("title", "  ", "title is required"),
        ("title", "x" * 301, "title must be at most 300"),
        ("category", "spaceships", "category must be"),
        ("base_price", "", "asking price is required"),
        ("base_price", "-5", "asking price must be"),
        ("base_price", "1e999999", "asking price must be"),
        ("currency", "", "currency must be"),
        ("currency", "ÄÖÜ", "currency must be"),
        ("source_url", "http://example.com/1", "the link must"),
        ("source_url", "https://name:secret@example.com/1", "the link must"),
        ("source_url", "https://[broken", "the link must"),
        ("condition", "mint", "condition must be"),
        ("inbound_shipping", "free", "shipping to you must be"),
        ("notes", "x" * 2001, "notes must be at most 2000"),
    ],
)
def test_a_rejected_prospect_names_the_field_and_uses_no_number(prospects, field, value, message):
    with pytest.raises(InventoryValidationError, match=f"^{message}"):
        prospects.create(FORM | {field: value})
    created = prospects.create(FORM)
    assert created.prospect_id == "P0001"
    with pytest.raises(InventoryValidationError, match=f"^{message}"):
        prospects.update("P0001", FORM | {field: value})
    assert prospects.list() == [created]


def test_the_kinds_of_hardware_come_first_and_an_item_keeps_them(prospects):
    hardware = [spec.key for spec in CATEGORIES]
    assert list(PROSPECT_CATEGORIES)[: len(hardware)] == hardware
    assert PROSPECT_CATEGORIES["gpu"] == "Graphics card (GPU)"

    card = prospects.create(FORM | {"category": " GPU "})
    assert (card.fields["category"], card.item_category) == ("gpu", "gpu")
    assert card.opportunity().opportunity.category is DealCategory.ELECTRONICS
    # The wider categories stay valid, and they do not say what kind of thing it is.
    older = prospects.create(FORM | {"category": "Toys & Hobbies"})
    assert (older.fields["category"], older.item_category) == ("toys-hobbies", "")
    for key in PROSPECT_CATEGORIES:
        assert prospects.update("P0001", FORM | {"category": key}).fields["category"] == key


def test_a_stored_form_gives_back_the_same_opportunity(prospects):
    record = prospects.create(
        FORM | {"category": "PC", "currency": "cad", "inbound_shipping": "$15", "session": "x"}
    )
    assert tuple(record.fields) == PROSPECT_FIELDS
    assert (record.fields["base_price"], record.fields["inbound_shipping"]) == ("1250.00", "15.00")
    manual = record.opportunity()
    assert manual.opportunity.base_price == Money.of("1250", "CAD")
    assert manual.opportunity.category is DealCategory.ELECTRONICS
    assert manual.opportunity.source is SourceIdentity.FACEBOOK_MARKETPLACE
    assert manual.inbound_shipping.money == Money.of("15", "CAD")
    assert manual.notes == "Box included.\nPickup only."

    without_shipping = prospects.create(FORM).opportunity()
    assert without_shipping.inbound_shipping.status is AmountStatus.UNKNOWN


def test_passing_is_dated_once_and_the_note_changes_only_when_given(prospects):
    prospects.create(FORM)
    first = prospects.set_status("P0001", "passed", note="Too far away")
    again = prospects.set_status("P0001", "passed")
    assert (again.decided_at, again.note) == (first.decided_at, "Too far away")
    cleared = prospects.set_status("P0001", "passed", note="")
    assert (cleared.decided_at, cleared.note) == (first.decided_at, "")


def test_only_a_purchase_marks_a_prospect_as_bought(prospects):
    created = prospects.create(FORM)
    for status in ("bought", "", "sold"):
        with pytest.raises(InventoryValidationError, match="^status must be watching or passed"):
            prospects.set_status("P0001", status)
    assert prospects.get("P0001") == created


def test_an_item_knows_the_prospect_it_came_from(store, prospects):
    prospects.create(FORM)
    other = add_item(store)
    with store.transaction() as connection:
        buy(store, connection)
    bought = store.get("Q0002")
    assert prospects.bought_as(bought.internal_id).prospect_id == "P0001"
    assert prospects.bought_as(other.internal_id) is None


def test_prospects_are_listed_newest_first_and_by_status(prospects):
    for title in ("First", "Second", "Third"):
        prospects.create(FORM | {"title": title})
    prospects.set_status("P0002", "passed")
    assert [record.title for record in prospects.list()] == ["Third", "Second", "First"]
    assert [record.title for record in prospects.list(status="watching")] == ["Third", "First"]
    assert [record.title for record in prospects.list(status="passed")] == ["Second"]
    with pytest.raises(InventoryValidationError, match="^status must be one of"):
        prospects.list(status="sold")


# Entering comparables


def test_a_complete_form_is_read_exactly():
    item = parse_comparable(
        {
            "evidence_type": "sold",
            "price": "$1,249.99",
            "currency": "usd",
            "shipping": "15",
            "event_date": "2026-12-01",
            "observed_date": "2026-12-22",
            "condition": "open_box",
            "source": "r/hardwareswap",
            "title": " RTX 4090  FE ",
            "source_url": "https://example.com/1",
            "notes": "Box\r\nincluded",
            "adjustment_percent": "-10",
            "adjustment_amount": "-15.00",
            "adjustment_note": "No original box",
        },
        today=TODAY,
    )
    assert item == ComparableInput(
        evidence_type=ComparableType.SOLD,
        price_cents=1_249_99,
        buyer_shipping_cents=15_00,
        currency="USD",
        event_date=date(2026, 12, 1),
        observed_on=TODAY,
        condition=ComparableCondition.OPEN_BOX,
        marketplace="r/hardwareswap",
        title="RTX 4090 FE",
        url="https://example.com/1",
        notes="Box\nincluded",
        adjustment_bps=-10_00,
        adjustment_cents=-15_00,
        adjustment_note="No original box",
    )


def test_what_is_left_blank_stays_unknown():
    fields = {"evidence_type": "sold", "price": "250", "observed_date": "2026-12-22"}
    item = parse_comparable(fields, today=TODAY)
    assert (item.buyer_shipping_cents, item.event_date, item.url) == (None, None, None)
    assert item.condition is ComparableCondition.UNKNOWN
    assert (item.adjustment_bps, item.adjustment_cents) == (0, 0)
    assert parse_comparable(fields | {"shipping": "0"}, today=TODAY).buyer_shipping_cents == 0


@pytest.mark.parametrize(
    ("text", "bps"),
    [
        ("-10", -10_00),
        ("7.5", 7_50),
        ("+12.25 %", 12_25),
        ("-.5", -50),
        ("-100", -100_00),
        ("1000", 1000_00),
    ],
)
def test_a_percentage_adjustment_is_exact(text, bps):
    assert sold(adjustment_percent=text).adjustment_bps == bps


@pytest.mark.parametrize(
    ("text", "cents"), [("-15.00", -15_00), ("+15", 15_00), ("-$1,249.99", -1_249_99), ("0", 0)]
)
def test_an_amount_adjustment_is_exact(text, cents):
    assert sold(adjustment_amount=text).adjustment_cents == cents


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("evidence_type", "", "evidence type must be"),
        ("evidence_type", "estimate", "evidence type must be"),
        ("price", "", "price is required"),
        ("price", "-1", "price must be"),
        ("currency", " ", "currency must be"),
        ("shipping", "free", "shipping must be"),
        ("event_date", "12/10/2026", "sold date must be a date"),
        ("event_date", "2026-12-24", "sold date cannot be in the future"),
        ("observed_date", "", "observed date is required"),
        ("observed_date", "2026-12-09", "sold date cannot be after the observed date"),
        ("condition", "mint", "condition must be"),
        ("source", "x" * 101, "marketplace must be at most 100"),
        ("title", "x" * 301, "title must be at most 300"),
        ("source_url", "http://example.com/1", "the link must"),
        ("notes", "x" * 1001, "notes must be at most 1000"),
        ("adjustment_percent", "ten", "percentage adjustment must be a percentage"),
        ("adjustment_percent", "7.125", "percentage adjustment must have at most two"),
        ("adjustment_percent", "-100.01", "percentage adjustment must be between -100"),
        ("adjustment_percent", "1000.01", "percentage adjustment must be at most 1000"),
        ("adjustment_amount", "-", "amount adjustment needs a number"),
        ("adjustment_amount", "--5", "amount adjustment must be"),
        ("adjustment_amount", "1.005", "amount adjustment must have"),
        ("adjustment_note", "x" * 201, "adjustment note must be at most 200"),
    ],
)
def test_a_rejected_comparable_names_the_field(field, value, message):
    with pytest.raises(InventoryValidationError, match=f"^{message}"):
        sold(**{field: value})


@pytest.mark.parametrize(
    ("facts", "message"),
    [
        ({"title": "x" * 301}, "title must be at most 300"),
        ({"adjustment_bps": -10_001}, "percentage adjustment must be between"),
        ({"adjustment_bps": 100_001}, "percentage adjustment must be between"),
    ],
)
def test_a_price_keeps_to_the_limits_wherever_it_comes_from(facts, message):
    """A form has checked its text already. This also holds for what a program puts together."""
    price = {"evidence_type": ComparableType.SOLD, "price_cents": 300_00, "observed_on": TODAY}
    assert ComparableInput(**price, title="x" * 300, adjustment_bps=100_000).url is None
    with pytest.raises(InventoryValidationError, match=f"^{message}"):
        ComparableInput(**price, **facts)


def test_a_form_without_the_kind_of_price_is_refused():
    with pytest.raises(InventoryValidationError, match="^evidence type must be"):
        parse_comparable({"price": "300", "observed_date": "2026-12-22"}, today=TODAY)


def test_the_date_of_an_asking_price_is_when_it_was_listed(store, comparables):
    with pytest.raises(InventoryValidationError, match="^listing date cannot be after"):
        asking(event_date="2026-12-23")
    add_item(store)
    comparables.add("Q0001", sold())
    listed = comparables.add("Q0001", asking(event_date="2026-12-20"))
    assert listed.event_date == date(2026, 12, 20)
    estimate = comparables.estimate("Q0001", condition=None, today=TODAY)
    assert (estimate.sold.latest, estimate.asking.latest) == (date(2026, 12, 10), None)


# Keeping comparables


def test_editing_keeps_the_number_the_owner_the_origin_and_the_exclusion(store, comparables):
    add_item(store)
    [row] = paste(comparables, sales(300))
    comparables.set_excluded("m000001", True)
    edited = comparables.update(" m000001 ", asking("280", title="RTX 3080 FE"))
    assert edited == comparables.get("M000001")
    assert (edited.evidence_type, edited.price_cents) == (ComparableType.ACTIVE_ASKING, 280_00)
    assert (edited.comparable_id, edited.owner) == ("M000001", "Q0001")
    assert (edited.origin, edited.excluded, edited.created_at) == ("import", True, row.created_at)
    assert edited.updated_at > row.updated_at


def test_a_removed_number_is_never_used_again(prospects, comparables):
    prospects.create(FORM)
    comparables.add("P0001", sold())
    comparables.remove("m000001")
    assert comparables.list("P0001") == []
    with pytest.raises(ComparableNotFoundError):
        comparables.get("M000001")
    assert comparables.add("P0001", sold()).comparable_id == "M000002"


def test_the_deal_views_get_the_observed_price(prospects, comparables):
    prospects.create(FORM)
    row = comparables.add(
        "P0001", sold("300", shipping="20", adjustment_percent="-10", source="Facebook Marketplace")
    )
    shown = row.comparable()
    assert (shown.evidence_type, shown.price) == (ComparableType.SOLD, Money.of("300"))
    assert (shown.event_date, shown.observed_date) == (date(2026, 12, 10), TODAY)
    assert (shown.source, shown.source_identity) == (
        "Facebook Marketplace",
        SourceIdentity.FACEBOOK_MARKETPLACE,
    )
    for name, identity in (
        ("r/hardwareswap", SourceIdentity.HARDWARESWAP),
        ("Swappa", SourceIdentity.SWAPPA),
        ("A shop in town", SourceIdentity.OTHER),
    ):
        named = comparables.add("P0001", sold(source=name)).comparable()
        assert (named.source, named.source_identity) == (name, identity)
    unnamed = comparables.add("P0001", sold(source="")).comparable()
    assert (unnamed.source, unnamed.source_identity) == (
        "Marketplace not recorded",
        SourceIdentity.OTHER,
    )


def test_the_item_history_never_calls_an_asking_price_a_sale(store, comparables):
    add_item(store)
    comparables.add("Q0001", sold("300"))
    comparables.add("Q0001", asking("1250", currency="CAD"))
    for _ in range(2):  # saving the same thing again is not a change
        comparables.update("M000001", sold("310", condition="open_box"))
        comparables.set_excluded("M000002", True)
    comparables.set_excluded("M000002", False)
    comparables.remove("M000002")
    history = events(store)
    assert [(event.kind, event.subject_id, event.summary) for event in history] == [
        ("comparable_added", "M000001", "M000001: sold price USD 300.00 added"),
        ("comparable_added", "M000002", "M000002: asking price CAD 1,250.00 added"),
        (
            "comparable_edited",
            "M000001",
            "M000001: edited price, condition, now sold price USD 310.00",
        ),
        ("comparable_edited", "M000002", "M000002: asking price CAD 1,250.00 left out"),
        ("comparable_edited", "M000002", "M000002: asking price CAD 1,250.00 counted again"),
        ("comparable_removed", "M000002", "M000002: asking price CAD 1,250.00 removed"),
    ]
    assert history[2].changes == {
        "price_cents": (300_00, 310_00),
        "condition": ("used_tested", "open_box"),
    }
    removed = history[-1].changes
    assert (removed["evidence_type"], removed["price_cents"]) == (
        ("active_asking", None),
        (1250_00, None),
    )
    assert "notes" not in removed


@pytest.mark.parametrize(
    ("error", "lookup"),
    [
        (ProspectNotFoundError, lambda store: Prospects(store).get("P0009")),
        (ProspectNotFoundError, lambda store: Comparables(store).add("P0009", sold())),
        (InventoryNotFoundError, lambda store: Comparables(store).add("Q0009", sold())),
        (ComparableNotFoundError, lambda store: Comparables(store).update("M000009", sold())),
        (ComparableNotFoundError, lambda store: Comparables(store).remove("M000009")),
        (InventoryNotFoundError, lambda store: ItemValues(store).current("Q0009")),
    ],
)
def test_an_unknown_number_is_reported_as_missing(store, comparables, error, lookup):
    with pytest.raises(error, match="0009 was not found"):
        lookup(store)
    add_item(store)
    assert comparables.add("Q0001", sold()).comparable_id == "M000001"


# Importing comparables


def test_an_import_adds_every_row_with_one_history_event(store, comparables):
    add_item(store)
    rows = parse_comparables(
        "type,price,shipping,date,condition,marketplace,title,url,notes\n"
        "sold,300,0,2026-12-10,used tested,eBay,RTX 3080,https://example.com/1,boxed\n"
        "asking,350,,,,,,,\n",
        today=TODAY,
    )
    added = comparables.add_imported(" q0001 ", rows, observed_on="2026-12-22")
    assert added == comparables.list("Q0001")
    sale, offer = added
    assert (sale.price_cents, sale.buyer_shipping_cents, sale.currency) == (300_00, 0, "USD")
    assert (sale.event_date, sale.observed_on) == (date(2026, 12, 10), TODAY)
    assert (sale.marketplace, sale.title, sale.notes) == ("eBay", "RTX 3080", "boxed")
    assert (sale.url, sale.origin) == ("https://example.com/1", "import")
    assert (offer.evidence_type, offer.price_cents) == (ComparableType.ACTIVE_ASKING, 350_00)
    assert (offer.buyer_shipping_cents, offer.event_date, offer.url) == (None, None, None)
    paste(comparables, sales(300))
    paste(comparables, sales(310, 320, 330))
    assert [(event.kind, event.summary) for event in events(store)] == [
        (
            "comparables_imported",
            "Imported 1 sold price and 1 asking price: M000001 to M000002",
        ),
        ("comparables_imported", "Imported 1 sold price: M000003"),
        ("comparables_imported", "Imported 3 sold prices: M000004 to M000006"),
    ]


def test_an_import_beyond_the_limit_adds_nothing_at_all(prospects, comparables):
    prospects.create(FORM)
    prospects.create(FORM)
    known = range(1, 99)
    assert len(paste(comparables, sales(*known), "P0001")) == 98
    with pytest.raises(InventoryValidationError, match="P0001 already has 98$"):
        paste(comparables, sales(201, 202, 203), "P0001")
    assert len(comparables.list("P0001")) == 98

    # Only new rows need room, so the same sheet fits again with two more sales in it.
    added = paste(comparables, sales(*known, 201, 202), "P0001")
    assert [row.comparable_id for row in added] == ["M000099", "M000100"]
    assert paste(comparables, sales(*known, 201, 202), "P0001") == []
    with pytest.raises(InventoryValidationError, match="^comparables are limited to 100"):
        comparables.add("P0001", sold())
    assert comparables.add("P0002", sold()).comparable_id == "M000101"


def test_an_import_with_nothing_in_it_or_a_wrong_date_is_refused(store, comparables):
    add_item(store)
    rows = parse_comparables(
        "type,price,date\nsold,300,2026-12-01\nsold,310,2026-12-20\n", today=TODAY
    )
    with pytest.raises(InventoryValidationError, match="^import has no rows"):
        comparables.add_imported("Q0001", (), observed_on=TODAY)
    with pytest.raises(InventoryValidationError, match="^observed date .* 2026-12-20$"):
        comparables.add_imported("Q0001", rows, observed_on="2026-12-19")
    with pytest.raises(InventoryValidationError, match="^observed date cannot be in the future"):
        comparables.add_imported("Q0001", rows, observed_on="2026-12-24")
    assert (comparables.list("Q0001"), events(store)) == ([], [])


# Pasting a sheet again

SHEET = (
    "type,price,shipping,date,condition,marketplace,title,url\n"
    "sold,300,0,2026-12-10,used tested,eBay,RTX 3080,https://example.com/1\n"
    "sold,310,,2026-12-12,used tested,Mercari,,\n"
    "asking,350,,,,,,\n"
)


def test_pasting_the_same_sheet_again_changes_nothing(store, comparables):
    add_item(store)
    rows = paste(comparables, SHEET)
    estimate = comparables.estimate("Q0001", condition=None, today=TODAY)
    history = events(store)
    assert paste(comparables, SHEET) == []
    assert comparables.list("Q0001") == rows
    assert comparables.estimate("Q0001", condition=None, today=TODAY) == estimate
    assert events(store) == history
    assert comparables.add("Q0001", sold()).comparable_id == "M000004"


def test_a_sheet_that_has_grown_adds_only_its_new_rows(store, comparables):
    add_item(store)
    before = paste(comparables, SHEET)
    header, *known = SHEET.splitlines(keepends=True)
    grown = [header, "sold,320,,,,,,\n", *known, "asking,360,,,,,,\n"]
    added = paste(comparables, "".join(grown))
    assert [row.price_cents for row in added] == [320_00, 360_00]
    assert comparables.list("Q0001") == [*before, *added]
    assert events(store)[-1].summary == (
        "Imported 1 sold price and 1 asking price: M000004 to M000005"
    )


def test_identical_rows_in_one_paste_are_separate_sales(store, comparables):
    add_item(store)
    assert len(paste(comparables, sales(300, 300))) == 2
    [third] = paste(comparables, sales(300, 300, 300))
    assert third.comparable_id == "M000003"
    assert paste(comparables, sales(300)) == []


@pytest.mark.parametrize(
    "correction",
    [
        {"condition": "for_parts"},
        {"adjustment_percent": "-10", "adjustment_amount": "-5", "adjustment_note": "No box"},
        {"notes": "The fans are noisy"},
        {"observed_date": "2026-12-20"},
        {"currency": "CAD"},
    ],
    ids=["condition", "adjustment", "notes", "observed date", "currency"],
)
def test_a_row_corrected_after_its_import_does_not_come_back(store, comparables, correction):
    add_item(store)
    sheet = "type,price,shipping,date,condition,marketplace\nsold,300,0,2026-12-10,,eBay\n"
    [row] = paste(comparables, sheet)
    corrected = comparables.update(row.comparable_id, sold("300", **correction))
    assert paste(comparables, sheet) == []
    assert comparables.list("Q0001") == [corrected]


def test_an_excluded_row_stays_excluded_when_it_is_pasted_again(store, comparables):
    add_item(store)
    kept, wrong = paste(comparables, sales(300, 900))
    excluded = comparables.set_excluded(wrong.comparable_id, True)
    assert paste(comparables, sales(300, 900)) == []
    assert comparables.list("Q0001") == [kept, excluded]
    assert comparables.estimate("Q0001", condition=None, today=TODAY).value_cents == 300_00


def test_the_same_rows_are_new_to_another_owner(store, prospects, comparables):
    prospects.create(FORM)
    add_item(store)
    assert [row.owner for row in paste(comparables, sales(300, 310), "P0001")] == ["P0001"] * 2
    assert [row.owner for row in paste(comparables, sales(300, 310), "Q0001")] == ["Q0001"] * 2


def test_rows_typed_by_hand_or_brought_by_a_prospect_are_recognized(store, prospects, comparables):
    prospects.create(FORM)
    typed = comparables.add("P0001", sold("300"))
    sheet = (
        "type,price,shipping,date,condition,marketplace\n"
        "sold,300,0,2026-12-10,used tested,eBay\n"
        "sold,310,0,2026-12-10,used tested,eBay\n"
    )
    [pasted] = paste(comparables, sheet, "P0001")
    with store.transaction() as connection:
        buy(store, connection)
    assert paste(comparables, sheet, "Q0001") == []
    assert [row.comparable_id for row in comparables.list("Q0001")] == [
        typed.comparable_id,
        pasted.comparable_id,
    ]


@pytest.mark.parametrize(
    "other",
    [
        "asking,300,0,2026-12-10,eBay,RTX 3080,https://example.com/1",
        "sold,301,0,2026-12-10,eBay,RTX 3080,https://example.com/1",
        "sold,300,,2026-12-10,eBay,RTX 3080,https://example.com/1",
        "sold,300,0,2026-12-11,eBay,RTX 3080,https://example.com/1",
        "sold,300,0,2026-12-10,Mercari,RTX 3080,https://example.com/1",
        "sold,300,0,2026-12-10,eBay,RTX 3080 Ti,https://example.com/1",
        "sold,300,0,2026-12-10,eBay,RTX 3080,https://example.com/2",
    ],
    ids=["type", "price", "shipping", "date", "marketplace", "title", "url"],
)
def test_a_row_that_differs_in_one_fact_is_another_listing(store, comparables, other):
    add_item(store)
    header = "type,price,shipping,date,marketplace,title,url\n"
    paste(comparables, header + "sold,300,0,2026-12-10,eBay,RTX 3080,https://example.com/1\n")
    assert len(paste(comparables, header + other + "\n")) == 1
    assert len(comparables.list("Q0001")) == 2


# Estimates


def test_an_estimate_follows_what_the_owner_excludes(store, comparables):
    add_item(store)
    for price in ("300", "310", "500"):
        comparables.add("Q0001", sold(price))
    comparables.add("Q0001", asking("900"))

    def estimate():
        return comparables.estimate("q0001", condition="used_tested", today=TODAY)

    before = estimate()
    assert (before.value_cents, before.range_low_cents) == (310_00, 300_00)
    assert (before.range_high_cents, before.asking.median_cents) == (500_00, 900_00)

    comparables.set_excluded("M000003", True)
    after = estimate()
    assert (after.value_cents, after.range_high_cents) == (305_00, 310_00)
    assert (after.used, after.excluded) == (("M000001", "M000002"), 1)

    comparables.set_excluded("M000003", False)
    assert estimate() == before


def test_an_estimate_adds_shipping_and_then_the_owners_adjustment(store, comparables):
    add_item(store)
    comparables.add(
        "Q0001", sold("300", shipping="20", adjustment_percent="-10", adjustment_amount="-5")
    )
    estimate = comparables.estimate("Q0001", condition="used_tested", today=TODAY)
    assert estimate.value_cents == 283_00


def test_a_condition_counts_the_same_as_text_and_as_a_member(store, comparables):
    add_item(store)
    comparables.add("Q0001", sold())
    text, member, unknown = (
        comparables.estimate("Q0001", condition=condition, today=TODAY)
        for condition in ("used_tested", ComparableCondition.USED_TESTED, None)
    )
    assert text == member != unknown


def test_other_currencies_are_counted_in_the_limitations_and_never_converted(store, comparables):
    add_item(store)
    comparables.add("Q0001", sold("300"))
    for price in ("400", "410"):
        comparables.add("Q0001", sold(price, currency="CAD"))
    comparables.add("Q0001", asking("450", currency="CAD"))
    comparables.add("Q0001", asking("280", currency="EUR"))
    estimate = comparables.estimate("Q0001", condition="used_tested", today=TODAY)
    assert (estimate.value_cents, estimate.used, estimate.asking) == (300_00, ("M000001",), None)
    assert estimate.limitations[-3:] == (
        "2 sold prices in CAD are left out, because Flipper never converts currencies.",
        "1 asking price in CAD is left out, because Flipper never converts currencies.",
        "1 asking price in EUR is left out, because Flipper never converts currencies.",
    )


def test_prices_in_other_currencies_alone_are_not_reported_as_nothing_recorded(store, comparables):
    add_item(store)
    comparables.add("Q0001", sold("400", currency="CAD"))
    estimate = comparables.estimate("Q0001", condition=None, today=TODAY)
    assert (estimate.value_cents, estimate.confidence) == (None, Confidence.NONE)
    assert estimate.reasons == (
        "No sold price in US dollars counts, so there is no price to estimate.",
    )
    assert estimate.limitations == (
        "1 sold price in CAD is left out, because Flipper never converts currencies.",
    )


def test_a_prospect_is_estimated_in_its_own_currency(prospects, comparables):
    prospects.create(FORM | {"currency": "EUR"})
    comparables.add("P0001", sold("400", currency="EUR"))
    comparables.add("P0001", sold("300"))
    estimate = comparables.estimate("P0001", condition=None, today=TODAY, currency="EUR")
    assert (estimate.value_cents, estimate.used) == (400_00, ("M000001",))
    assert estimate.limitations[-1] == (
        "1 sold price in USD is left out, because Flipper never converts currencies."
    )
    alone = comparables.estimate("P0001", condition=None, today=TODAY, currency="GBP")
    assert alone.reasons == ("No sold price in GBP counts, so there is no price to estimate.",)


def test_the_comparables_of_every_prospect_are_read_at_once(store, prospects, comparables):
    add_item(store)
    for _ in range(3):
        prospects.create(FORM)
    comparables.add("P0001", sold("310"))
    comparables.add("Q0001", sold("500"))
    comparables.add("P0003", asking("290"))
    comparables.add("P0001", sold("320"))
    comparables.set_excluded("M000004", True)
    found = comparables.by_prospect()
    # One without any price is not in it, and the prices of an item are not either.
    assert {number: [row.price_cents for row in rows] for number, rows in found.items()} == {
        "P0001": [310_00, 320_00],
        "P0003": [290_00],
    }
    assert found["P0001"] == comparables.list("P0001")


def test_a_saved_copy_gets_the_newest_prices_that_count(prospects, comparables):
    prospects.create(FORM)
    oldest = TODAY - timedelta(days=MAX_COMPARABLES + 1)
    for day in range(MAX_COMPARABLES + 2):
        when = (oldest + timedelta(days=day)).isoformat()
        comparables.add("P0001", sold(str(300 + day), event_date=when))
    comparables.set_excluded(f"M{MAX_COMPARABLES + 2:06}", True)
    given = evidence_set(comparables.list("P0001"), as_of=TODAY)
    # The newest price was left out by the owner, and the oldest one no longer fits.
    assert len(given.records) == MAX_COMPARABLES
    newest_first = [row.price.amount for row in given.records]
    assert newest_first == list(range(300 + MAX_COMPARABLES, 300, -1))


# Adopted values


def test_an_adopted_value_keeps_its_evidence_when_the_comparables_change(
    store, comparables, values
):
    add_item(store)
    comparables.add("Q0001", sold("300", shipping="20", adjustment_percent="-10"))
    comparables.add("Q0001", sold("310", event_date="", condition="open_box"))
    comparables.add("Q0001", asking("900"))
    estimate = comparables.estimate("Q0001", condition="used_tested", today=TODAY)
    adopted = values.adopt("q0001", estimate, valued_on="2026-12-20", note="Before listing it")

    assert (adopted.inventory_id, adopted.value_cents) == ("Q0001", 299_00)
    assert (adopted.range_low_cents, adopted.range_high_cents) == (288_00, 310_00)
    assert (adopted.basis, adopted.label) == ("comparables", "Estimated from sold prices")
    assert (adopted.confidence, adopted.valued_on) == (estimate.confidence, date(2026, 12, 20))
    assert adopted.evidence == {
        "method_version": METHOD_VERSION,
        "reasons": list(estimate.reasons),
        "limitations": list(estimate.limitations),
        "sold_comparables": [
            {
                "comparable_id": "M000001",
                "base_cents": 320_00,
                "adjusted_cents": 288_00,
                "event_date": "2026-12-10",
                "condition": "used_tested",
            },
            {
                "comparable_id": "M000002",
                "base_cents": 310_00,
                "adjusted_cents": 310_00,
                "event_date": None,
                "condition": "open_box",
            },
        ],
    }

    comparables.update("M000001", sold("100"))
    comparables.remove("M000002")
    assert values.current("Q0001") == adopted


def test_an_estimate_is_adopted_only_for_the_comparables_it_came_from(store, comparables, values):
    add_item(store)
    add_item(store)
    comparables.add("Q0001", sold("300"))
    estimate = comparables.estimate("Q0001", condition=None, today=TODAY)
    with pytest.raises(InventoryValidationError, match="^estimate no longer .* of Q0002"):
        values.adopt("Q0002", estimate, valued_on=TODAY)
    for changed in (sold("200"), sold("300", event_date="2024-12-10")):
        comparables.update("M000001", changed)
        with pytest.raises(InventoryValidationError, match="^estimate no longer .* of Q0001"):
            values.adopt("Q0001", estimate, valued_on=TODAY)
    assert values.current_by_item() == {}


def test_a_value_is_not_adopted_without_a_sale_or_from_before_that_sale(store, comparables, values):
    add_item(store)
    comparables.add("Q0001", asking("300"))
    with pytest.raises(InventoryValidationError, match="^estimate has no value to adopt"):
        values.adopt(
            "Q0001", comparables.estimate("Q0001", condition=None, today=TODAY), valued_on=TODAY
        )
    comparables.add("Q0001", sold(event_date="2026-12-10"))
    estimate = comparables.estimate("Q0001", condition=None, today=TODAY)
    for day, message in (
        ("", "value date is required"),
        ("2026-12-24", "value date cannot be in the future"),
        ("2026-12-08", "value date cannot be before the newest sale behind it, from 2026-12-10"),
    ):
        with pytest.raises(InventoryValidationError, match=f"^{message}$"):
            values.adopt("Q0001", estimate, valued_on=day)
    assert values.history("Q0001") == []


def test_an_estimate_from_sales_without_a_date_can_be_used(store, comparables, values):
    add_item(store)
    comparables.add("Q0001", sold(event_date=""))
    estimate = comparables.estimate("Q0001", condition=None, today=TODAY)
    assert values.adopt("Q0001", estimate, valued_on="2026-01-05").value_cents == 300_00


def test_a_sale_dated_by_a_calendar_ahead_of_utc_can_be_used_at_once(store, comparables, values):
    add_item(store)
    comparables.add("Q0001", sold(event_date="2026-12-23", observed_date="2026-12-23"))
    estimate = comparables.estimate("Q0001", condition="used_tested", today=TODAY)
    assert values.adopt("Q0001", estimate, valued_on=TODAY).value_cents == 300_00


def test_the_owners_judgment_is_never_shown_as_an_estimate(store, comparables, values):
    add_item(store)
    assert values.current("Q0001") is None
    comparables.add("Q0001", sold("300"))
    estimate = comparables.estimate("Q0001", condition="used_tested", today=TODAY)
    adopted = values.adopt("Q0001", estimate, valued_on=TODAY)
    own = values.set_own(
        "q0001", value="$280", valued_on=TODAY, low="250", high="300", note="Noisy"
    )
    assert (own.value_cents, own.range_low_cents, own.range_high_cents) == (280_00, 250_00, 300_00)
    assert (own.basis, own.label) == ("own_judgement", "Your own judgment")
    assert (own.confidence, own.evidence, own.note) == (Confidence.NONE, {}, "Noisy")
    # Of two values for the same day, the one that was entered last is current.
    assert values.current("Q0001") == own
    assert values.history("Q0001") == [own, adopted]
    estimated, judged = events(store)[-2:]
    assert estimated.summary == "Value estimated at USD 300.00 from 1 sold price, low confidence"
    assert judged.summary == "Value set to USD 280.00 by your own judgment"
    assert (estimated.kind, judged.kind) == ("value_recorded", "value_recorded")
    assert judged.changes == {
        "value_cents": (300_00, 280_00),
        "basis": ("comparables", "own_judgement"),
    }


def test_a_value_for_an_earlier_day_does_not_replace_a_later_one(store, values):
    item = add_item(store)
    december = values.set_own("Q0001", value="300", valued_on="2026-12-20")
    june = values.set_own("Q0001", value="90", valued_on="2026-06-01", note="Copied from paper")
    # What was entered comes back, although it is not what the item is worth now.
    assert (june.value_cents, june.valued_on) == (90_00, date(2026, 6, 1))
    assert values.current("Q0001") == december
    assert values.current_by_item() == {item.internal_id: december}
    assert values.history("Q0001") == values.by_item()[item.internal_id] == [december, june]
    # The history of the item does not claim that its value fell.
    recorded = events(store)[-1]
    assert recorded.summary == "Value on 2026-06-01 set to USD 90.00 by your own judgment"
    assert recorded.changes == {}


@pytest.mark.parametrize(
    ("made_for", "now", "counts"),
    [
        ("used_tested", "used_tested", True),
        ("used_tested", "for_parts", False),
        ("used_untested", "used_tested", False),
        ("for_parts", "used_tested", False),
        ("for_parts", "for_parts", True),
        # Nobody had said what condition it was in. That contradicts nothing unless it is broken.
        ("", "used_tested", True),
        ("", "for_parts", False),
        # Nobody says what condition it is in now.
        ("used_tested", "", True),
        ("", "", True),
    ],
)
def test_a_value_counts_for_the_condition_it_was_made_for(store, values, made_for, now, counts):
    item = add_item(store)
    describe(store, made_for)
    made = values.set_own("Q0001", value="340", valued_on=TODAY)
    assert (made.condition, made.is_outdated, made.mismatch) == (made_for or None, False, "")

    describe(store, now)

    [kept] = values.history("Q0001")
    assert (kept.internal_id, kept.is_outdated) == (made.internal_id, not counts)
    assert values.current("Q0001") == (kept if counts else None)
    assert values.current_by_item() == ({item.internal_id: kept} if counts else {})


def test_an_estimate_is_kept_with_the_condition_of_the_item_too(store, comparables, values):
    add_item(store)
    describe(store, "used_tested")
    comparables.add("Q0001", sold("300"))
    estimate = comparables.estimate("Q0001", condition="used_tested", today=TODAY)
    assert values.adopt("Q0001", estimate, valued_on=TODAY).condition == "used_tested"
    describe(store, "for_parts")
    assert values.current("Q0001") is None


def test_the_last_value_for_the_present_condition_counts_again(store, values):
    """It broke, was valued as a broken one, and works again."""
    add_item(store)
    describe(store, "used_tested")
    working = values.set_own("Q0001", value="340", valued_on="2026-12-01")
    describe(store, "for_parts")
    broken = values.set_own("Q0001", value="95", valued_on="2026-12-10")
    assert values.current("Q0001") == broken
    describe(store, "used_tested")
    assert values.current("Q0001") == working

    # For the item, this is a new value after the one of 340, although 95 has a later day.
    repaired = values.set_own("Q0001", value="320", valued_on="2026-12-05")
    assert values.current("Q0001") == repaired
    assert [value.value_cents for value in values.history("Q0001")] == [95_00, 320_00, 340_00]
    recorded = events(store)[-1]
    assert recorded.summary == "Value set to USD 320.00 by your own judgment"
    assert recorded.changes == {"value_cents": (340_00, 320_00)}


def test_an_outdated_value_says_what_it_was_for(store, values):
    add_item(store)
    values.set_own("Q0001", value="1", valued_on=TODAY)
    for condition in CONDITIONS:
        describe(store, condition)
        values.set_own("Q0001", value="1", valued_on=TODAY)
    assert [value.mismatch for value in values.history("Q0001")] == [
        "",
        "for an untested one",
        "for a tested one",
        "for an open-box one",
        "for a new one",
        "noted without a condition",
    ]
    describe(store, "new")
    assert values.history("Q0001")[0].mismatch == "for a broken one"


def test_why_an_item_has_no_value_is_said_once_somebody_looked(store, comparables, values):
    for _ in range(8):
        add_item(store)
    # Q0001 was never looked at. Q0002 to Q0004 have prices of similar ones.
    for price in ("300", "310", "320"):
        comparables.add("Q0002", sold(price))
    comparables.set_excluded("M000003", True)
    comparables.add("Q0002", asking("900"))
    comparables.add("Q0003", sold("300"))
    comparables.add("Q0004", asking("300"))
    comparables.add("Q0004", sold("300", currency="EUR"))
    # Q0005 has a value, and Q0006 had one until it broke. Q0007 and Q0008 are gone.
    for number in ("Q0005", "Q0006", "Q0007"):
        comparables.add(number, sold("300"))
        describe(store, "used_tested", number)
    for number in ("Q0005", "Q0006"):
        values.set_own(number, value="1340", valued_on=TODAY)
    describe(store, "for_parts", "Q0006")
    archive_item(store, "Q0007", reason="lost")

    reasons = {
        store.get(number).internal_id: reason
        for number, reason in {
            "Q0002": "2 sold prices found, no value chosen yet",
            "Q0003": "1 sold price found, no value chosen yet",
            "Q0004": "No sold price counts yet",
            "Q0006": "USD 1,340.00 was for a tested one",
        }.items()
    }
    assert values.why_none_by_item() == reasons
    for item in store.list():
        if item.inventory_id != "Q0007":
            assert values.why_none(item.inventory_id) == reasons.get(item.internal_id, "")


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"value": ""}, "value is required"),
        ({"low": "300.01"}, "lowest value cannot be more"),
        ({"high": "299.99"}, "highest value cannot be less"),
        ({"note": "x" * 501}, "note must be at most 500"),
        ({"valued_on": "2026-12-24"}, "value date cannot be in the future"),
    ],
)
def test_a_rejected_judgment_records_nothing(store, values, changes, message):
    add_item(store)
    with pytest.raises(InventoryValidationError, match=f"^{message}"):
        values.set_own("Q0001", **({"value": "300", "valued_on": TODAY} | changes))
    assert (values.history("Q0001"), events(store)) == ([], [])


def test_a_value_that_is_certain_has_no_range_around_it(store, values):
    add_item(store)
    value = values.set_own("Q0001", value="300", low="300", high="300", valued_on=TODAY)
    assert (value.range_low_cents, value.value_cents, value.range_high_cents) == (30000,) * 3


def test_the_current_value_of_every_item_is_read_at_once(store, values):
    first, second, _without_a_value = [add_item(store) for _ in range(3)]
    values.set_own("Q0001", value="300", valued_on=TODAY)
    values.set_own("Q0002", value="50", valued_on=TODAY)
    latest = values.set_own("Q0001", value="280", valued_on=TODAY)
    assert values.current_by_item() == {
        first.internal_id: latest,
        second.internal_id: values.current("Q0002"),
    }


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE market_values SET value_cents = 1",
        "DELETE FROM market_values",
        """INSERT OR REPLACE INTO market_values
            (internal_id, inventory_internal_id, value_cents, basis, confidence, evidence_json,
             valued_on, created_at)
            VALUES (1, 1, 1, 'own_judgement', 'none', '{}', '2026-01-01', '2026-01-01T00:00:00Z')
        """,
    ],
    ids=["update", "delete", "replace"],
)
def test_the_database_refuses_to_rewrite_a_recorded_value(store, values, statement):
    add_item(store)
    recorded = values.set_own("Q0001", value="300", valued_on=TODAY)
    with closing(sqlite3.connect(store.path)) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(statement)
    assert values.history("Q0001") == [recorded]
