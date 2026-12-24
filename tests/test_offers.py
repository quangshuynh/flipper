import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

import marketplace.offers as offers_module
from inventory.errors import InventoryNotFoundError, InventoryValidationError
from inventory.events import ItemHistory
from inventory.store import InventoryStore
from marketplace.listings import ListingNotFoundError, MarketplaceListings
from marketplace.offers import OFFER_STATUSES, OfferNotFoundError, Offers
from sales.corrections import ReturnFacts, SaleCorrections

OFFER = {"amount": "230", "received_on": "2026-11-08", "platform": "ebay"}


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
def offers(store):
    return Offers(store)


def add(store, *, title="Example RTX 4080"):
    return store.add(
        title=title, source="Example seller", acquired_at="2026-11-01", acquisition_cost="200.00"
    )


def start_listing(store, inventory_id="Q0001", *, platform="facebook"):
    return MarketplaceListings(store).start(
        inventory_id, platform=platform, asking_price="250", listed_on="2026-11-05"
    )


def sell(store, inventory_id="Q0001"):
    return store.import_sale(
        inventory_id=inventory_id,
        marketplace="eBay",
        external_order_id=f"order-{inventory_id}",
        external_line_item_id="line-1",
        marketplace_sku=inventory_id,
        quantity=1,
        gross_amount=Decimal("240.00"),
        currency="USD",
        sold_at=datetime(2026, 11, 20, 18, 0, tzinfo=timezone.utc),
    )[0]


def offer_events(store, inventory_id="Q0001"):
    """Offer entries of the item history, oldest first."""
    history = reversed(ItemHistory(store).list(inventory_id))
    return [event for event in history if event.kind.startswith("offer_")]


def everything(store):
    """Every row of every table, to show that a refused call changed nothing at all."""
    with closing(sqlite3.connect(store.path)) as connection:
        return list(connection.iterdump())


def test_an_offer_is_countered_accepted_and_reopened_without_touching_the_item(store, offers):
    add(store)
    start_listing(store)
    item = store.get("Q0001")

    offer = offers.receive(
        "q0001", amount="$230.00", received_on="2026-11-08", listing_id=" l000001 "
    )
    assert (offer.offer_id, offer.inventory_id, offer.listing_id) == ("O000001", "Q0001", "L000001")
    # The listing decides where the offer came from.
    assert (offer.platform, offer.label) == ("facebook", "Facebook Marketplace")
    assert (offer.status, offer.undecided, offer.agreed_cents) == ("open", True, None)

    countered = offers.counter("o000001", amount="240", decided_on="2026-11-09")
    assert (countered.status, countered.counter_cents) == ("countered", 24000)
    assert (countered.amount_cents, countered.decided_on) == (23000, "2026-11-09")
    assert (countered.undecided, countered.agreed_cents) == (True, None)

    accepted = offers.decide("O000001", "accepted", decided_on="2026-11-10")
    assert (accepted.status, accepted.decided_on) == ("accepted", "2026-11-10")
    # The buyer agreed to the counter-offer, not to their own first amount.
    assert (accepted.undecided, accepted.agreed_cents) == (False, 24000)

    reopened = offers.reopen("o000001")
    assert (reopened.status, reopened.counter_cents, reopened.decided_on) == ("open", None, None)
    assert (reopened.amount_cents, reopened.undecided) == (23000, True)
    at_first_amount = offers.decide("O000001", "accepted", decided_on="2026-11-11")
    assert at_first_amount.agreed_cents == 23000

    assert store.get("Q0001") == item
    assert store.list_sales() == []
    assert [
        (event.kind, event.subject_id, dict(event.changes)) for event in offer_events(store)
    ] == [
        ("offer_received", "O000001", {}),
        (
            "offer_countered",
            "O000001",
            {
                "offer_status": ("open", "countered"),
                "counter_cents": (None, 24000),
                "decided_on": (None, "2026-11-09"),
            },
        ),
        (
            "offer_decided",
            "O000001",
            {
                "offer_status": ("countered", "accepted"),
                "decided_on": ("2026-11-09", "2026-11-10"),
            },
        ),
        (
            "offer_reopened",
            "O000001",
            {
                "offer_status": ("accepted", "open"),
                "counter_cents": (24000, None),
                "decided_on": ("2026-11-10", None),
            },
        ),
        (
            "offer_decided",
            "O000001",
            {"offer_status": ("open", "accepted"), "decided_on": (None, "2026-11-11")},
        ),
    ]
    assert [event.summary for event in offer_events(store)][:3] == [
        "O000001: offer of USD 230.00 on Facebook Marketplace received on 2026-11-08 for L000001",
        "O000001: offer of USD 230.00 countered with USD 240.00 on 2026-11-09",
        "O000001: offer of USD 230.00 accepted at USD 240.00 on 2026-11-10",
    ]


def test_only_one_offer_per_item_can_be_accepted(store, offers):
    add(store)
    add(store, title="Example Ryzen 7 7700X")
    for inventory_id in ("Q0001", "Q0001", "Q0002"):
        offers.receive(inventory_id, **OFFER)
    offers.decide("O000001", "accepted", decided_on="2026-11-10")
    before = everything(store)

    with pytest.raises(InventoryValidationError, match="O000001 is already accepted for Q0001"):
        offers.decide("O000002", "accepted", decided_on="2026-11-11")
    assert everything(store) == before
    # The other item has nothing to do with it.
    assert offers.decide("O000003", "accepted", decided_on="2026-11-11").agreed_cents == 23000

    # The first buyer never paid.
    offers.reopen("O000001")
    offers.decide("O000001", "withdrawn", decided_on="2026-11-14")
    assert offers.decide("O000002", "accepted", decided_on="2026-11-14").status == "accepted"
    assert offers.get("O000001").agreed_cents is None


@pytest.mark.parametrize("decision", ["accepted", "declined", "expired", "withdrawn"])
def test_a_decided_offer_has_to_be_reopened_before_it_changes(store, offers, decision):
    add(store)
    offers.receive("Q0001", **OFFER)
    offers.decide("O000001", decision, decided_on="2026-11-10")
    before = everything(store)

    for call in (
        lambda: offers.decide("O000001", "declined", decided_on="2026-11-11"),
        lambda: offers.counter("O000001", amount="240", decided_on="2026-11-11"),
        lambda: offers.edit("O000001", amount="231", received_on="2026-11-08", note=""),
    ):
        with pytest.raises(InventoryValidationError, match=f"already {decision}; reopen it"):
            call()
    assert everything(store) == before
    assert offers.reopen("O000001").status == "open"
    with pytest.raises(InventoryValidationError, match="offer O000001 is already open"):
        offers.reopen("O000001")


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"amount": ""}, "^offer amount is required"),
        ({"amount": "0"}, "^offer amount must be more than zero"),
        ({"amount": "230.005"}, "^offer amount must have at most two decimal places"),
        ({"received_on": ""}, "^offer date is required"),
        ({"received_on": "2026-12-03"}, "^offer date cannot be in the future"),
        ({"platform": ""}, "^marketplace is required"),
        ({"note": "x" * 501}, "^offer note .*no buyer names.* must be at most 500 characters"),
    ],
)
def test_a_refused_offer_changes_nothing_and_uses_no_number(store, offers, overrides, message):
    add(store)
    before = everything(store)
    with pytest.raises(InventoryValidationError, match=message):
        offers.receive("Q0001", **{**OFFER, **overrides})
    assert everything(store) == before
    assert offers.receive("Q0001", **OFFER).offer_id == "O000001"


def test_an_offer_belongs_to_a_listing_of_the_same_item(store, offers):
    add(store)
    add(store, title="Example Ryzen 7 7700X")
    start_listing(store, "Q0002")
    before = everything(store)

    with pytest.raises(InventoryValidationError, match="L000001 belongs to Q0002, not to Q0001"):
        offers.receive("Q0001", **OFFER, listing_id="L000001")
    with pytest.raises(ListingNotFoundError):
        offers.receive("Q0001", **OFFER, listing_id="L000009")
    with pytest.raises(InventoryNotFoundError):
        offers.receive("Q0009", **OFFER)
    assert everything(store) == before
    # Without a listing the marketplace is whatever the owner chose, their own words included.
    typed = offers.receive("Q0001", **{**OFFER, "platform": "Joe's PC Shop"})
    assert (typed.listing_id, typed.platform, typed.label) == (None, *["Joe's PC Shop"] * 2)


def test_refused_answers_leave_an_offer_as_it_was(store, offers):
    add(store)
    offers.receive("Q0001", **OFFER)
    offers.counter("O000001", amount="245", decided_on="2026-11-10")
    before = everything(store)

    def refused(message, call, *args, **values):
        with pytest.raises(InventoryValidationError, match=message):
            call("O000001", *args, **values)
        assert everything(store) == before

    refused("^counter-offer amount is", offers.counter, amount="", decided_on="2026-11-10")
    refused("^counter-offer amount must", offers.counter, amount="0", decided_on="2026-11-10")
    refused("^counter-offer date is", offers.counter, amount="240", decided_on="")
    refused(
        "^counter-offer date cannot be before the offer was received on 2026-11-08",
        offers.counter,
        amount="240",
        decided_on="2026-11-07",
    )
    for status in ("open", "countered", "sold", ""):
        refused(
            "^decision must be one of: accepted, declined, expired, withdrawn$",
            offers.decide,
            status,
            decided_on="2026-11-11",
        )
    refused(
        "^decision date cannot be in the future", offers.decide, "expired", decided_on="2027-01-01"
    )
    refused(
        "^decision date cannot be before the offer was received on 2026-11-08",
        offers.decide,
        "declined",
        decided_on="2026-11-07",
    )
    refused(
        "^decision date cannot be before the counter-offer on 2026-11-10",
        offers.decide,
        "declined",
        decided_on="2026-11-09",
    )
    refused(
        "^offer date cannot be after the counter-offer on 2026-11-10",
        offers.edit,
        amount="230",
        received_on="2026-11-11",
        note="",
    )
    refused("^offer note", offers.edit, amount="230", received_on="2026-11-08", note="x" * 501)


def test_a_new_counter_offer_replaces_the_last_one(store, offers):
    add(store)
    offers.receive("Q0001", **OFFER)
    offers.counter("O000001", amount="245", decided_on="2026-11-10")

    # A counter-offer noted with the wrong day can be corrected to an earlier one.
    offers.counter("O000001", amount="240", decided_on="2026-11-09")
    before = everything(store)
    offers.counter("O000001", amount="240.00", decided_on="2026-11-09")
    assert everything(store) == before

    assert offer_events(store)[-1].changes == {
        "counter_cents": (24500, 24000),
        "decided_on": ("2026-11-10", "2026-11-09"),
    }
    declined = offers.decide("O000001", "declined", decided_on="2026-11-09")
    # What was asked stays readable, but it is not a price anybody agreed on.
    assert (declined.counter_cents, declined.agreed_cents) == (24000, None)


def test_a_counter_offer_noted_by_mistake_can_be_taken_back(store, offers):
    add(store)
    offers.receive("Q0001", **OFFER)
    offers.counter("O000001", amount="240", decided_on="2026-11-10")

    reopened = offers.reopen("O000001")

    assert (reopened.status, reopened.counter_cents, reopened.decided_on) == ("open", None, None)
    assert offer_events(store)[-1].summary == (
        "O000001: offer of USD 230.00 reopened, it was countered"
    )
    # Without the counter-offer, a decision may be dated before it again.
    accepted = offers.decide("O000001", "accepted", decided_on="2026-11-09")
    assert accepted.agreed_cents == 23000


def test_an_edit_keeps_the_text_of_the_note_out_of_the_history(store, offers):
    add(store)
    received = offers.receive("Q0001", **OFFER, note="Sam, 555-0100, wants it today")
    before = everything(store)
    offers.edit(
        "O000001", amount="230.00", received_on="2026-11-08", note="Sam, 555-0100, wants it today"
    )
    assert everything(store) == before

    edited = offers.edit(
        "o000001", amount="231", received_on="2026-11-07", note="Wants it  this week"
    )
    offers.edit("O000001", amount="231", received_on="2026-11-07", note="")

    assert (edited.amount_cents, edited.received_on) == (23100, "2026-11-07")
    assert (edited.note, edited.status) == ("Wants it this week", "open")
    assert edited.updated_at > received.updated_at == edited.created_at
    first, second = offer_events(store)[-2:]
    assert (first.kind, first.summary) == (
        "offer_edited",
        "O000001: edited amount, date, note of the offer",
    )
    assert first.changes == {
        "amount_cents": (23000, 23100),
        "received_on": ("2026-11-08", "2026-11-07"),
    }
    assert (second.summary, second.changes) == ("O000001: edited note of the offer", {})
    # Once the owner has removed a name or number from the note, it is gone everywhere.
    assert not any("Sam" in line or "555" in line for line in everything(store))


def test_a_countered_offer_can_be_corrected_up_to_the_day_of_the_counter_offer(store, offers):
    add(store)
    offers.receive("Q0001", **OFFER)
    offers.counter("O000001", amount="245", decided_on="2026-11-10")
    with pytest.raises(InventoryValidationError, match="after the counter-offer on 2026-11-10"):
        offers.edit("O000001", amount="230", received_on="2026-11-11", note="")
    edited = offers.edit("O000001", amount="235", received_on="2026-11-10", note="")
    assert (edited.amount_cents, edited.received_on) == (23500, "2026-11-10")
    assert (edited.status, edited.counter_cents) == ("countered", 24500)


def test_offers_need_an_item_in_stock_but_can_be_tidied_up_after_it_is_gone(store, offers):
    add(store)
    add(store, title="Example Ryzen 7 7700X")
    offers.receive("Q0001", **OFFER)
    offers.receive("Q0001", **{**OFFER, "amount": "240", "received_on": "2026-11-07"})
    offers.receive("Q0002", **OFFER)
    assert [offer.offer_id for offer in offers.waiting()] == [
        "O000002",
        "O000001",
        "O000003",
    ]
    sell(store)
    store.transition_status("Q0002", "archived")
    sold = store.get("Q0001")

    # Nobody has to answer an offer on something that is gone.
    assert offers.waiting() == []
    assert offers.waiting("Q0001") == []
    assert len(offers.list("q0001")) == 2
    before = everything(store)
    for inventory_id, offer_id, status in (
        ("Q0001", "O000001", "sold"),
        ("Q0002", "O000003", "archived"),
    ):
        with pytest.raises(InventoryValidationError, match=f"^{inventory_id} is {status}"):
            offers.receive(inventory_id, **OFFER)
        with pytest.raises(InventoryValidationError, match=f"^{inventory_id} is {status}"):
            offers.counter(offer_id, amount="250", decided_on="2026-11-21")
    assert everything(store) == before

    # The imported sale came from the second offer, and the owner first picks the wrong one.
    offers.decide("O000001", "accepted", decided_on="2026-11-20")
    offers.reopen("O000001")
    offers.decide("O000001", "declined", decided_on="2026-11-20")
    assert offers.decide("O000002", "accepted", decided_on="2026-11-20").agreed_cents == 24000
    assert store.get("Q0001") == sold


def _waiting_for_the_sale(offers):
    return [offer.offer_id for offer in offers.waiting("Q0001") if offer.awaits_sale]


def test_an_accepted_offer_waits_for_its_sale(store, offers):
    add(store)
    offers.receive("Q0001", **OFFER)
    assert _waiting_for_the_sale(offers) == []
    offers.decide("O000001", "accepted", decided_on="2026-11-10")
    assert _waiting_for_the_sale(offers) == ["O000001"]

    sale = sell(store)
    assert _waiting_for_the_sale(offers) == []
    # A sale that never happened leaves the agreement as it was.
    SaleCorrections(store).void(sale.sale_id, reason="Wrong item")
    assert _waiting_for_the_sale(offers) == ["O000001"]


def test_an_offer_does_not_count_again_when_its_sale_comes_back(store, offers):
    add(store)
    offers.receive("Q0001", **OFFER)
    offers.decide("O000001", "accepted", decided_on="2026-11-10")
    sale = sell(store)
    corrections = SaleCorrections(store)
    returned = corrections.record_return(sale.sale_id, ReturnFacts("2026-11-25"))
    assert _waiting_for_the_sale(offers) == []
    assert offers.get("O000001").agreed_cents == 23000  # it still says what was agreed

    # The next buyer can be a buyer of the same day.
    offers.receive("Q0001", amount="210", received_on="2026-11-25", platform="local")
    assert offers.decide("O000002", "accepted", decided_on="2026-11-25").awaits_sale
    assert _waiting_for_the_sale(offers) == ["O000002"]
    offers.reopen("O000002")

    corrections.cancel_return(returned.return_id)
    assert _waiting_for_the_sale(offers) == []


def test_an_answer_that_is_noted_late_belongs_to_the_sale_too(store, offers):
    add(store)
    offers.receive("Q0001", **OFFER)
    sale = sell(store)
    offers.decide("O000001", "accepted", decided_on="2026-11-22")
    SaleCorrections(store).record_return(sale.sale_id, ReturnFacts("2026-11-25"))
    assert _waiting_for_the_sale(offers) == []


def test_nothing_can_be_agreed_while_the_item_was_at_a_buyer(store, offers):
    add(store)
    offers.receive("Q0001", **OFFER)
    offers.receive("Q0001", **OFFER)
    offers.receive("Q0001", **OFFER)
    SaleCorrections(store).record_return(sell(store).sale_id, ReturnFacts("2026-11-25"))
    refusal = "Q0001 was sold as S000001 then and came back on 2026-11-25; enter the day you agreed"
    for day in ("2026-11-21", "2026-11-24"):
        with pytest.raises(InventoryValidationError, match=f"^{refusal}$"):
            offers.decide("O000001", "accepted", decided_on=day)
        # The buyer can have lost interest on any day.
        offers.reopen(offers.decide("O000001", "declined", decided_on=day).offer_id)

    # An agreement from before belongs to the sale that it led to. One from afterwards is new.
    assert not offers.decide("O000001", "accepted", decided_on="2026-11-20").awaits_sale
    assert offers.decide("O000002", "accepted", decided_on="2026-11-25").awaits_sale


def test_waiting_offers_can_be_listed_for_one_item(store, offers):
    add(store)
    add(store, title="Example Ryzen 7 7700X")
    for inventory_id in ("Q0001", "Q0002", "Q0001", "Q0001"):
        offers.receive(inventory_id, **OFFER)
    offers.decide("O000001", "declined", decided_on="2026-11-10")
    offers.counter("O000004", amount="240", decided_on="2026-11-10")

    offers.receive("Q0001", **OFFER)
    offers.decide("O000005", "accepted", decided_on="2026-11-10")

    waiting = offers.waiting("Q0001")

    assert [(offer.offer_id, offer.status) for offer in waiting] == [
        ("O000003", "open"),
        ("O000004", "countered"),
        ("O000005", "accepted"),
    ]
    assert [offer.undecided for offer in waiting] == [True, True, False]
    assert {offer.status for offer in offers.list()} <= OFFER_STATUSES.keys()
    for listed in (offers.list, offers.waiting):
        with pytest.raises(InventoryNotFoundError):
            listed("Q0009")


def test_an_unknown_offer_is_reported_by_its_number(store, offers):
    add(store)
    for call in (
        lambda: offers.get("O000009"),
        lambda: offers.reopen("O000009"),
        lambda: offers.counter("O000009", amount="5", decided_on="2026-11-10"),
        lambda: offers.decide("O000009", "declined", decided_on="2026-11-10"),
        lambda: offers.edit("O000009", amount="5", received_on="2026-11-10", note=""),
    ):
        with pytest.raises(OfferNotFoundError, match="offer O000009 was not found"):
            call()


def test_an_offer_and_its_history_are_written_together_or_not_at_all(store, offers, monkeypatch):
    add(store)
    offers.receive("Q0001", **OFFER)
    before = everything(store)

    def fail(*args, **kwargs):
        raise RuntimeError("history could not be written")

    monkeypatch.setattr(offers_module, "record_event", fail)
    with pytest.raises(RuntimeError):
        offers.receive("Q0001", **OFFER)
    with pytest.raises(RuntimeError):
        offers.decide("O000001", "accepted", decided_on="2026-11-10")
    assert everything(store) == before
