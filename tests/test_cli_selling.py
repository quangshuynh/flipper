"""Commands for selling: price plans, listings, offers, and expected fees."""

import re
from decimal import Decimal

import pytest

from inventory.details import ItemDetailsRepository
from inventory.events import ItemHistory
from marketplace.fee_profiles import FeeProfiles
from marketplace.fees import FEE_PRESETS
from marketplace.listings import MarketplaceListings
from marketplace.offers import Offers
from marketplace.price_ladder import price_ladder
from marketplace.pricing import ItemPricing
from research.buying_plan import BuyingPlans, parse_buying
from research.values import ItemValues
from tests.command_line import TODAY, CommandLine


@pytest.fixture
def flipper(tmp_path, capsys, monkeypatch):
    return CommandLine(tmp_path / "inventory.db", capsys, monkeypatch)


@pytest.fixture
def item(flipper):
    flipper('inventory add --title "RTX 3070" --source Shop --acquired-at 2026-12-01 --cost 150')
    return flipper


@pytest.fixture
def listed(item):
    """An item on two marketplaces."""
    item("listings add Q0001 --marketplace ebay --asking-price 249 --buyer-shipping 12")
    item("listings add Q0001 --marketplace facebook --asking-price 240 --date 2026-12-10")
    return item


# The whole path


def test_from_a_find_to_a_return(flipper):
    flipper(
        'prospects add --title "RTX 3070" --source facebook --asking-price 180 '
        "--condition used_untested"
    )
    for price, day in ((240, "2026-12-02"), (228, "2026-12-04"), (235, "2026-12-05")):
        flipper(f"comparables add P0001 --sold {price} --shipping 0 --date {day}")
    assert "Estimated value: USD 235.00\n" in flipper("comparables estimate P0001")
    flipper("prospects buy P0001 --cost 150 --tax 9 --category gpu --acquired-at 2026-12-06")
    flipper("inventory describe Q0001 --set brand=NVIDIA memory_gb=8 condition=used_tested")
    flipper("inventory expense add Q0001 --category repair --amount 8.50 --date 2026-12-07")
    flipper("inventory set-costs Q0001 --inbound-shipping 0")
    flipper("inventory value Q0001 --from-comparables")

    plan = flipper(
        "inventory price Q0001 --asking-price 245 --minimum-offer 220 --fee-rate 13 "
        "--fixed-fee 0.40 --buyer-shipping 12 --shipping-cost 14"
    )
    assert "Cost so far: USD 167.50\n" in plan
    assert (
        "  Your asking price: USD 245.00\n"
        "    fees USD 33.81, you receive USD 209.19, profit USD 41.69, 24.9% of its cost\n"
    ) in plan
    flipper("listings add Q0001 --marketplace ebay --asking-price 245 --buyer-shipping 12")
    assert flipper("offers add Q0001 --amount 230").endswith(
        "At USD 230.00: fees USD 31.86, you receive USD 196.14, profit USD 28.64, 17.1%\n"
        "  of its cost. USD 10.00 above the lowest you accept. 94% of the USD 245.00 you\n"
        "  ask there.\n"
    )
    flipper("offers accept O000001")
    assert flipper(
        "sales record Q0001 --price 230 --buyer-shipping 12 --fees 31.86 --shipping-cost 13.95 "
        "--nothing-else"
    ) == (
        f"Recorded S000001 | Q0001 | eBay | USD 242.00 with USD 12.00 shipping | {TODAY}\n"
        "Closed as sold: L000001 on eBay\n"
        "Realized profit: USD 28.69\n"
    )
    assert flipper.store.get("Q0001").status == "sold"

    # The buyer sends it back: the sale keeps its costs, and the item is in stock at full cost.
    assert flipper(
        "sales return S000001 --refund 242 --fee-credit 31.46 --return-shipping 0 --reason loud"
    ) == (
        f"Recorded R000001 | S000001 | {TODAY}\n"
        "Refund: USD 242.00\n"
        "Realized loss: USD 14.35\n"
        "Q0001 is now acquired\n"
    )
    record = flipper.store.get("Q0001")
    assert (record.status, record.cost_basis.recorded) == ("acquired", Decimal("167.50"))
    assert ItemDetailsRepository(flipper.store).get("Q0001").condition == "used_tested"
    assert ItemValues(flipper.store).current("Q0001").value_cents == 23500
    assert flipper("reports check").endswith(": no problems\n")
    recorded = {event.subject_id for event in ItemHistory(flipper.store).list("Q0001")}
    assert {"P0001", "E000001", "L000001", "O000001", "S000001", "R000001"} <= recorded


# Planning a price


def test_a_plan_names_what_it_still_needs_and_the_option_that_answers_it(item):
    output = item("inventory price Q0001 --asking-price 249")
    assert "Fees: unknown\n" in output
    assert "Shipping you pay: unknown\n" in output
    assert "Break even" not in output
    assert output.endswith(
        "What each price would leave you, estimated before anything is sold\n"
        "  Your asking price: USD 249.00\n"
        "    what it would leave you is not known yet\n"
        "Still unknown: selling fees (--fee-profile, or --fee-rate and --fixed-fee)\n"
        "Still unknown: shipping you pay (--shipping-cost)\n"
    )


def test_every_input_that_is_missing_comes_with_the_option_that_answers_it(item):
    item("fees add --name Taxed --marketplace ebay --percent 13 --fixed 0 --on-sales-tax yes")
    output = item(
        "inventory price Q0001 --asking-price 249 --fee-profile Taxed --buyer-shipping unknown "
        "--other-costs unknown"
    )
    assert output.endswith(
        "Still unknown: shipping the buyer pays (--buyer-shipping)\n"
        "Still unknown: buyer's sales tax rate (fees update --buyer-tax)\n"
        "Still unknown: shipping you pay (--shipping-cost)\n"
        "Still unknown: other selling costs (--other-costs)\n"
    )


def test_options_change_a_plan_and_the_rest_of_it_stays(item):
    item("inventory price Q0001 --asking-price 249 --fee-rate 13.25 --fixed-fee 0.30")
    item("inventory price Q0001 --shipping-cost 14 --buyer-shipping 12 --other-costs 1")
    output = item("inventory price Q0001 --minimum-offer 200 --target-profit 50 --target-return 25")
    assert output == (
        "Q0001: RTX 3070\n"
        "Asking price: USD 249.00\n"
        "Lowest offer you accept: USD 200.00\n"
        "Fees: 13.25% of price + shipping, USD 0.30 per order\n"
        "Shipping the buyer pays: USD 12.00\n"
        "Shipping you pay: USD 14.00\n"
        "Other selling costs: USD 1.00\n"
        "Cost so far: USD 150.00\n"
        "What each price would leave you, estimated before anything is sold\n"
        "  Break even: USD 178.55\n"
        "    fees USD 25.55, you receive USD 150.00, profit USD 0.00, 0.0% of its cost\n"
        "  Your lowest offer: USD 200.00\n"
        "    fees USD 28.39, you receive USD 168.61, profit USD 18.61, 12.4% of its cost\n"
        "  To earn 25% on its cost: USD 221.77\n"
        "    fees USD 31.27, you receive USD 187.50, profit USD 37.50, 25.0% of its cost\n"
        "  To earn USD 50.00: USD 236.18\n"
        "    fees USD 33.18, you receive USD 200.00, profit USD 50.00, 33.3% of its cost\n"
        "  Your asking price: USD 249.00\n"
        "    fees USD 34.88, you receive USD 211.12, profit USD 61.12, 40.7% of its cost\n"
    )
    # Without options the same plan is shown, and nothing is stored.
    assert item("inventory price Q0001") == output

    output = item("inventory price Q0001 --minimum-offer unknown --target-profit unknown")
    assert "Lowest offer you accept: unknown\n" in output
    assert "Your lowest offer" not in output
    assert "To earn USD" not in output
    inputs = ItemPricing(item.store).inputs("Q0001")
    assert (inputs.asking_price_cents, inputs.target_roi_bps) == (24900, 2500)


def test_a_plan_uses_a_fee_profile_until_the_item_gets_fees_of_its_own(item):
    item('fees add --name "My eBay" --marketplace ebay --percent 13.25 --fixed 0.30')
    output = item(
        'inventory price Q0001 --asking-price 249 --shipping-cost 14 --fee-profile "my ebay"'
    )
    asking = "  Your asking price: USD 249.00\n    fees USD "
    assert "Fee profile: 1 | My eBay\n" in output
    assert f"{asking}33.29, " in output

    item("fees update 1 --percent 10")
    assert f"{asking}25.20, " in item("inventory price Q0001")

    output = item("inventory price Q0001 --fee-rate 0 --fixed-fee 0")
    assert "Fee profile" not in output
    assert f"{asking}0.00, " in output
    assert "Fee profile: 1 | My eBay\n" in item("inventory price Q0001 --fee-profile 1")


def test_a_plan_says_when_the_cost_is_not_complete(item):
    item("inventory set-costs Q0001 --tax 5")
    output = item(
        "inventory price Q0001 --asking-price 249 --shipping-cost 14 --fee-rate 0 --fixed-fee 0"
    )
    assert "  Break even: at least USD 169.00\n" in output
    assert ", profit at most USD 80.00, at most\n      51.6% of its cost\n" in output
    # What is unknown makes breaking even the best that can happen at this price.
    assert ", profit at most USD 0.00, at most 0.0%\n      of its cost\n" in output
    assert output.endswith(
        "Still unknown: shipping to you (inventory set-costs Q0001)\n"
        "The estimates leave this out, so the real profit can be lower.\n"
    )
    item("inventory set-costs Q0001 --inbound-shipping 0")
    item("inventory travel Q0001 --other 4")
    assert item("inventory price Q0001").endswith(
        "Still unknown: fuel for the trip (inventory travel Q0001)\n"
        "The estimates leave this out, so the real profit can be lower.\n"
    )


def test_every_price_is_judged_by_the_fees_of_its_marketplace_as_on_the_page(listed):
    listed('fees add --name "My eBay" --marketplace ebay --percent 13 --fixed 0.40')
    listed('fees add --name "Pickup" --marketplace facebook --percent 0 --fixed 0')
    listed("listings edit L000002 --buyer-shipping 0")
    listed("inventory value Q0001 --set 235")
    listed("offers add Q0001 --amount 150 --marketplace facebook")
    output = listed(
        "inventory price Q0001 --fee-profile 1 --shipping-cost 0 --buyer-shipping 0 "
        "--minimum-offer 210 --target-return 1000"
    )
    assert (
        f"  Offer on Facebook Marketplace, {TODAY}: USD 150.00\n"
        "    fees USD 0.00, you receive USD 150.00, profit USD 0.00, 0.0% of its cost\n"
        "    With your \u201cPickup\u201d fees\n"
    ) in output
    assert "  You ask on Facebook Marketplace: USD 240.00\n    fees USD 0.00, " in output
    # 13 % of the price and of the 12.00 that the buyer pays for shipping there, and 0.40.
    assert "  You ask on eBay: USD 249.00\n    fees USD 34.33, " in output

    # The page builds its table from the same list.
    store = listed.store
    ladder = price_ladder(
        ItemPricing(store).plan("Q0001"),
        value=ItemValues(store).current("Q0001"),
        listings=MarketplaceListings(store).list("Q0001"),
        offers=Offers(store).list("Q0001"),
        profiles=FeeProfiles(store).list(),
    )
    assert len(ladder.rungs) == 7
    for rung in ladder.rungs:
        assert f"  {rung.label}: USD {rung.outcome.price_cents / 100:,.2f}\n" in output


def test_the_shipping_noted_with_a_listing_counts_for_its_offers_too(listed):
    listed(
        "inventory price Q0001 --asking-price 249 --fee-rate 10 --fixed-fee 0 --shipping-cost 14 "
        "--buyer-shipping 30"
    )
    # 200.00 and the 12.00 that buyers pay on eBay, less 21.20 and 14.00.
    assert "At USD 200.00: fees USD 21.20, you receive USD 176.80, profit USD 26.80" in listed(
        "offers add Q0001 --amount 200 --listing L000001"
    )
    # Nobody noted what the buyer pays on Facebook, and what is planned does not stand for it.
    how = "Shipping the buyer pays is not noted (listings edit L000002 --buyer-shipping)"
    unknown = listed("offers add Q0001 --amount 210 --listing L000002")
    assert "At USD 210.00: what it would leave you is not known yet." in " ".join(unknown.split())
    assert how in " ".join(unknown.split())
    assert "Still unknown" not in unknown  # it was just said, with the way to enter it
    assert how in " ".join(listed("offers list").split())
    plan = listed("inventory price Q0001")
    assert (
        "  You ask on Facebook Marketplace: USD 240.00\n"
        "    what it would leave you is not known yet\n"
        f"    {how}\n"
    ) in plan
    assert "Still unknown" not in plan

    listed("listings edit L000002 --buyer-shipping 0")
    assert "Shipping the buyer pays is not noted" not in listed("inventory price Q0001")
    assert "At USD 210.00: fees USD 21.00, you receive USD 175.00, profit USD 25.00" in listed(
        "offers list"
    )


def test_a_value_is_shown_as_the_price_that_its_shipping_leaves(item):
    item("inventory value Q0001 --set 235")
    output = item(
        "inventory price Q0001 --fee-rate 10 --fixed-fee 0 --shipping-cost 10 --buyer-shipping 15"
    )
    assert (
        "  What it is worth: USD 220.00, USD 235.00 with shipping\n"
        "    fees USD 23.50, you receive USD 201.50, profit USD 51.50, 34.3% of its cost\n"
    ) in output

    output = item("inventory price Q0001 --buyer-shipping unknown")
    assert "What it is worth" not in output
    assert "  It is worth USD 235.00 with shipping. Which price that leaves depends" in output


def test_a_target_that_no_price_can_reach_says_why(item):
    item('fees add --name "Everything" --marketplace ebay --percent 100 --fixed 0')
    output = item("inventory price Q0001 --fee-profile 1 --shipping-cost 0")
    assert "Break even" not in output
    assert "fees take" in output or "no price" in output.casefold()


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ("--asking-price lots", "asking price must be a dollar amount"),
        ("--asking-price 20 --minimum-offer 30", "lowest offer cannot be more than the asking"),
        ("--fee-rate 13", "enter both the fee rate and the fixed fee"),
        ("--fee-profile nothing", "there is no fee profile nothing; add one with fees add"),
        ("--fee-profile 1 --fee-rate 3", "use either a fee profile or your own --fee-rate"),
    ],
)
def test_a_wrong_answer_changes_no_plan(item, options, message):
    assert item.refused(f"inventory price Q0001 {options}").startswith(message)
    assert item.refused(f"inventory price Q0009 {options}").endswith("Q0009 was not found")


# Listings


def test_a_listing_is_noted_repriced_and_ended(item):
    assert item(
        'listings add Q0001 --marketplace "Garage group" --asking-price 249 --date 2026-12-10'
    ) == (
        "Recorded L000001 | Q0001 | Garage group | USD 249.00 | since 2026-12-10 (5 days)\n"
        "Still unknown: shipping the buyer pays\n"
    )
    assert item("listings reprice L000001 235 --date 2026-12-12") == (
        "L000001: USD 249.00 -> USD 235.00 on 2026-12-12\n"
    )
    assert item("listings reprice L000001 235") == (
        "L000001 stays at USD 235.00, kept on 2026-12-15\n"
    )
    assert item("listings reprice L000001 235") == (
        "Nothing changed: L000001 already asks USD 235.00\n"
    )
    item("listings edit L000001 --buyer-shipping 12 --note pictures --url https://example.com/1")
    assert item("listings show L000001") == (
        "L000001 | Q0001 | Garage group | USD 235.00 | since 2026-12-10 (5 days)\n"
        "Shipping the buyer pays: USD 12.00\n"
        "URL: https://example.com/1\n"
        "Note: pictures\n"
        "Prices\n"
        "  2026-12-10 | USD 249.00\n"
        "  2026-12-12 | USD 235.00 | kept on 2026-12-15\n"
    )
    ended = "L000001 | Q0001 | Garage group | USD 235.00 | 2026-12-10 to 2026-12-14 | Expired\n"
    assert item("listings end L000001 --reason expired --date 2026-12-14") == (
        f"Ended {ended}Q0001 is now acquired\n"
    )
    assert item("listings list") == "Nothing is listed.\n"
    assert item("listings list Q0001 --all") == ended
    assert item("listings reopen L000001").startswith("Reopened L000001 | Q0001 | Garage group |")
    assert item.store.get("Q0001").status == "listed"


def test_a_price_that_stood_still_is_named_in_the_list(item):
    item("listings add Q0001 --marketplace ebay --asking-price 249 --date 2026-12-10")
    item.set_clock("2027-01-09T12:00:00Z")
    assert item("listings list").endswith(" | since 2026-12-10 (30 days)\n")
    item.set_clock("2027-01-10T12:00:00Z")
    assert item("listings list").endswith(
        " | since 2026-12-10 (31 days) | same price for 31 days\n"
    )


def test_ages_are_counted_to_the_same_day_as_on_the_pages(item):
    """West of Greenwich, the day of the reports begins before the evening is over."""
    item("listings add Q0001 --marketplace ebay --asking-price 249 --date 2026-12-10")
    item("inventory value Q0001 --set 200 --date 2026-09-16")
    assert "days old" not in item("inventory value Q0001")
    item.set_clock("2026-12-16T01:00:00Z")
    assert " | since 2026-12-10 (6 days)\n" in item("listings list")
    assert " | 91 days old\n" in item("inventory value Q0001")
    assert item("reports portfolio").startswith("Stock on 2026-12-16\n")
    # What the owner records today still gets the day on the owner's calendar.
    assert f" | received {TODAY} | " in item("offers add Q0001 --amount 200")


def test_ending_one_of_two_listings_leaves_the_item_listed(listed):
    assert "is now" not in listed("listings end L000002")
    assert listed.store.get("Q0001").status == "listed"
    assert listed("listings list").count("\n") == 1


def test_an_item_that_was_only_marked_as_listed_asks_where(item):
    where = "Marked as listed, but it is not recorded where: Q0001 (listings add)\n"
    assert item("inventory status Q0001 listed") == f"Inventory item Q0001: listed\n{where}"
    assert item("listings list") == f"No listings found.\n{where}"
    assert item("listings list q0001 --all") == f"No listings found.\n{where}"

    item("listings add Q0001 --marketplace ebay --asking-price 249")
    assert "not recorded where" not in item("listings list")
    item('inventory add --title "Case fan"')
    item("inventory status Q0002 listed")
    assert item("listings list").endswith(where.replace("Q0001", "Q0002"))
    assert "not recorded where" not in item("listings list Q0001")


def test_an_item_that_was_only_marked_as_sold_names_the_ways_on(item):
    item("inventory status Q0001 listed")
    missing = "Marked as sold, but no sale is recorded: Q0001 (sales record)\n"
    assert item("inventory status Q0001 sold") == f"Inventory item Q0001: sold\n{missing}"
    assert item("inventory show Q0001").endswith(f"Sales\n  {missing}")

    for command in (
        "listings add Q0001 --marketplace ebay --asking-price 249",
        "offers add Q0001 --marketplace ebay --amount 200",
        "inventory archive Q0001 --reason lost",
        "inventory status Q0001 acquired",
    ):
        assert item.refused(command) == (
            "Q0001 is marked as sold, but no sale is recorded; record the sale, or mark it as "
            "listed again if it was not sold"
        )

    item("inventory status Q0001 listed")
    item("inventory status Q0001 sold")
    item("sales record Q0001 --marketplace ebay --price 230 --buyer-shipping 0")
    assert "no sale is recorded" not in item("inventory show Q0001")
    # From here on the sale itself has to be taken back.
    refused = item.refused("listings add Q0001 --marketplace ebay --asking-price 249")
    assert refused == "Q0001 is sold; void its sale or record a return before listing it"


def test_a_listing_that_outlives_its_item_is_pointed_out(listed):
    output = listed("sales record Q0001 --marketplace ebay --price 230 --buyer-shipping 12")
    facebook = "L000002 | Q0001 | Facebook Marketplace | USD 240.00 | since 2026-12-10 (5 days)"
    assert output.endswith(
        f"Still online: {facebook}\n"
        "  Take it down on Facebook Marketplace, then: listings end L000002\n"
    )
    assert listed("listings list") == f"{facebook} | the item is gone, take it down\n"


@pytest.mark.parametrize(
    ("command", "message"),
    [
        ('add Q0001 --marketplace "" --asking-price 5', "marketplace is required"),
        ("add Q0001 --marketplace mercari --asking-price lots", "asking price must be a dollar"),
        ("add Q0001 --marketplace eBay --asking-price 5", "marketplace eBay already has active"),
        ("add Q0009 --marketplace ebay --asking-price 5", "inventory item Q0009 was not found"),
        ("reprice L000001 free", "asking price must be a dollar amount"),
        ("reprice L000009 5", "listing L000009 was not found"),
        ("end L000001 --reason gone", "end reason must be one of: ended, expired, removed"),
        ("end L000001 --reason sold", "end reason cannot be sold; record the sale instead"),
        ("reopen L000001", "listing L000001 is still active"),
        ("edit L000001", "nothing to change"),
        ("list Q0009", "inventory item Q0009 was not found"),
    ],
)
def test_a_wrong_answer_changes_no_listing(listed, command, message):
    assert listed.refused(f"listings {command}").startswith(message)


# Offers


def test_an_offer_is_countered_and_accepted_and_is_still_no_sale(item):
    item("listings add Q0001 --marketplace ebay --asking-price 249 --buyer-shipping 12")
    # The only active listing is where an offer comes from.
    received = f"O000001 | Q0001 | eBay | USD 200.00 | received {TODAY}"
    assert item("offers add Q0001 --amount 200 --note first") == (
        f"Recorded {received} | open\n"
        "At USD 200.00: what it would leave you is not known yet. 80% of the USD 249.00\n"
        "  you ask there. No fees are set up for eBay.\n"
        "Still unknown: selling fees on eBay, shipping you pay\n"
    )
    assert item("offers list") == (
        f"{received} | open | first\n"
        "  At USD 200.00: what it would leave you is not known yet. 80% of the USD 249.00\n"
        "    you ask there. No fees are set up for eBay.\n"
    )
    assert item("offers counter O000001 230").startswith(
        f"Recorded {received} | countered with USD 230.00 on {TODAY}\nAt USD 230.00: what "
    )
    assert item("offers accept O000001") == (
        f"Recorded {received} | accepted at USD 230.00 on {TODAY}\n"
        "Not a sale yet. Once you are paid: sales record Q0001\n"
    )
    accepted = f"{received} | accepted at USD 230.00 on {TODAY}"
    assert item("offers list") == f"{accepted} | no sale is recorded yet | first\n"
    assert item("offers list --all") == item("offers list")
    assert "accepted at USD 230.00" in item("inventory show Q0001")
    assert item("sales list") == "No sales found.\n"
    assert Offers(item.store).get("O000001").listing_id == "L000001"

    item("sales record Q0001 --price 230 --buyer-shipping 12")
    assert item("offers list") == "No offer is waiting.\n"
    assert item("offers list --all") == f"{accepted} | first\n"


def test_an_offer_accepted_for_something_gone_asks_for_no_sale(item):
    """The sale is often recorded first, and the offers are tidied up afterwards."""
    for amount in (225, 230, 235):
        item(f"offers add Q0001 --marketplace ebay --amount {amount} --date 2026-12-10")
    sold = "--marketplace ebay --price 230 --buyer-shipping 12 --date 2026-12-12"
    item(f"sales record Q0001 {sold}")
    told = item("offers accept O000001 --date 2026-12-12")
    assert told.splitlines()[1:] == ["Q0001 is sold already."]

    item("sales return S000001 --date 2026-12-14")
    told = item("offers accept O000002 --date 2026-12-11")
    assert told.splitlines()[1:] == [
        "Q0001 was sold and came back since then, so this offer is over."
    ]
    item("inventory archive Q0001 --reason kept")
    told = item("offers accept O000003")
    assert told.splitlines()[1:] == ["Q0001 is archived."]


def test_the_list_of_offers_says_who_has_to_answer(item):
    for amount in (215, 220):
        item(f"offers add Q0001 --marketplace ebay --amount {amount}")
    item("offers counter O000001 230")
    listed = item("offers list")
    waiting = f"countered with USD 230.00 on {TODAY} | the buyer has not answered yet\n"
    assert waiting in listed
    assert f"O000002 | Q0001 | eBay | USD 220.00 | received {TODAY} | open\n" in listed
    # Nobody answers any more once the item is gone.
    item("inventory archive Q0001 --reason other")
    assert item("offers list") == "No offer is waiting.\n"
    assert "not answered" not in item("offers list --all")


def test_an_offer_is_judged_by_the_fees_of_its_own_marketplace(item):
    item('fees add --name "My eBay" --marketplace ebay --percent 13 --fixed 0.40')
    item('fees add --name "My Mercari" --marketplace mercari --percent 10 --fixed 0')
    item("inventory price Q0001 --fee-profile 1 --shipping-cost 0")
    assert item("offers add Q0001 --amount 200 --marketplace ebay").endswith(
        "At USD 200.00: fees USD 26.40, you receive USD 173.60, profit USD 23.60, 15.7%\n"
        "  of its cost.\n"
    )
    assert item("offers add Q0001 --amount 200 --marketplace mercari").endswith(
        "At USD 200.00: fees USD 20.00, you receive USD 180.00, profit USD 30.00, 20.0%\n"
        "  of its cost. With your \u201cMy Mercari\u201d fees.\n"
    )
    assert item("offers add Q0001 --amount 200 --marketplace local").endswith(
        "At USD 200.00: what it would leave you is not known yet. No fees are set up for\n"
        "  Local sale.\n"
        "Still unknown: selling fees on Local sale\n"
    )


def test_every_price_of_several_units_is_for_all_of_them(item):
    item('fees add --name "My eBay" --marketplace ebay --percent 13 --fixed 0')
    item("offers add Q0001 --marketplace ebay --amount 200")
    commands = ("inventory price Q0001 --fee-profile 1 --shipping-cost 0", "offers list")
    for command in commands:
        assert "units" not in item(command)

    item("inventory update Q0001 --quantity 3")
    plan, offers = map(item, commands)
    assert plan.startswith(
        "Q0001: RTX 3070\nEvery amount is for all 3 units together, as its cost is\n"
    )
    assert offers.endswith("of its cost. For all 3 units together.\n")


def test_no_line_ends_between_a_currency_and_its_amount(item):
    item("inventory price Q0001 --fee-rate 13 --fixed-fee 0.40 --shipping-cost 14")
    item("inventory set-costs Q0001 --tax 9")  # so shipping is unknown, and a profit is a limit
    for price in (95, 215, 1235):
        item(f"offers add Q0001 --marketplace ebay --amount {price}")
    listed = item("offers list")
    assert "\n  At USD 215.00: fees USD 28.35, you receive USD 172.65, profit at most\n" in listed
    assert not re.search("USD$", listed, re.MULTILINE)


def test_an_item_whose_rebate_was_more_than_its_price_can_still_be_sold(item):
    item("inventory expense add Q0001 --category rebate --amount 152")
    item("inventory price Q0001 --fee-rate 0 --fixed-fee 0 --shipping-cost 0 --target-return 20")
    assert item("offers add Q0001 --amount 5 --marketplace local").endswith(
        "At USD 5.00: fees USD 0.00, you receive USD 5.00, profit USD 7.00.\n"
    )
    plan = item("inventory price Q0001")
    assert "Cost so far: USD -2.00\n" in plan
    assert "  Break even: USD 0.00\n    fees USD 0.00, you receive USD 0.00, " in plan
    assert "\n  This item cost nothing, " in plan
    assert max(map(len, plan.splitlines())) <= 80
    assert "Realized profit: USD 7.00\n" in item(
        "sales record Q0001 --price 5 --buyer-shipping 0 --marketplace local --fees 0 "
        "--shipping-cost 0 --nothing-else"
    )


@pytest.mark.parametrize(
    ("decision", "status"),
    [("decline", "declined"), ("withdraw", "withdrawn"), ("expire", "expired")],
)
def test_every_other_decision_can_be_taken_back(item, decision, status):
    item("offers add Q0001 --amount 200 --marketplace local")
    assert f" | {status} on 2026-12-15\n" in item(f"offers {decision} O000001")
    assert item("offers reopen O000001").endswith(" | open\n")
    assert " | USD 210.00 | " in item("offers edit O000001 --amount 210")


def test_where_an_offer_came_from_is_no_question_for_an_item_that_is_gone(item):
    item("sales record Q0001 --marketplace ebay --price 230 --buyer-shipping 0")
    refused = item.refused("offers add Q0001 --amount 200")
    assert refused == "Q0001 is sold; void its sale or record a return before recording an offer"

    item('inventory add --title "Old case"')
    item("inventory archive Q0002 --reason disposed")
    refused = item.refused("offers add Q0002 --amount 5")
    assert refused == "Q0002 is archived; bring it back to inventory before recording an offer"


def test_an_offer_on_an_item_with_two_listings_needs_a_marketplace(listed):
    message = "say where the offer came from with --marketplace or --listing"
    assert listed.refused("offers add Q0001 --amount 200") == message
    listed("offers add Q0001 --amount 200 --marketplace facebook")
    listed("offers add Q0001 --amount 205 --listing L000001")
    listed("offers add Q0001 --amount 210 --marketplace mercari")
    assert [offer.listing_id for offer in Offers(listed.store).list("Q0001")] == [
        "L000002",
        "L000001",
        None,
    ]


@pytest.mark.parametrize(
    ("command", "message"),
    [
        ("add Q0001 --amount 0 --marketplace ebay", "offer amount must be more than zero"),
        ("add Q0009 --amount 5", "inventory item Q0009 was not found"),
        ("add Q0001 --amount 5 --listing L000009", "listing L000009 was not found"),
        ("counter O000001 lots", "counter-offer amount must be a dollar amount"),
        ("accept O000009", "offer O000009 was not found"),
        ("accept O000002", "offer O000002 cannot be accepted, because O000001 is already"),
        ("edit O000002", "nothing to change"),
        ("list Q0009", "inventory item Q0009 was not found"),
    ],
)
def test_a_wrong_answer_changes_no_offer(listed, command, message):
    listed("offers add Q0001 --amount 200 --marketplace ebay")
    listed("offers add Q0001 --amount 205 --marketplace ebay")
    listed("offers accept O000001")
    assert listed.refused(f"offers {command}").startswith(message)


# Expected fees


def test_published_fees_become_a_profile_of_the_owner(item):
    item.set_clock(f"{FEE_PRESETS[0].checked_on}T15:00:00Z")  # nobody can copy them earlier
    assert item("fees list") == (
        "No fee profiles yet. Published fees to start from: fees presets\n"
    )
    assert "ebay_no_store | eBay, no Store | checked " in item("fees presets")
    output = item("fees copy-preset ebay_no_store")
    [profile] = FeeProfiles(item.store).list()
    assert output.startswith("Added fee profile\n1: eBay, no Store\nMarketplace: eBay\nFees: 13.6")
    assert "Source: https://www.ebay.com/" in output
    assert max(map(len, output.splitlines())) <= 80 or "https://" in output
    assert item("fees list") == f"1 | eBay, no Store | eBay | {profile.summary}\n"
    assert item('fees show "EBAY, no store"') == output.removeprefix("Added fee profile\n")

    # Copying them again changes nothing, as on the page of the fees.
    item("fees update 1 --percent 12")
    assert item("fees copy-preset ebay_no_store").startswith(
        "You have these fees already\n1: eBay, no Store\nMarketplace: eBay\nFees: 12%"
    )
    assert len(FeeProfiles(item.store).list()) == 1


def test_a_profile_changes_only_where_it_is_told_to(item):
    item('fees add --name "My eBay" --marketplace ebay --percent 13.25 --fixed 0.30 --promoted 2')
    before = FeeProfiles(item.store).get(1).facts
    assert (before.schedule.fixed_cents, before.schedule.promoted_bps) == (30, 200)
    assert (before.schedule.on_buyer_shipping, before.schedule.on_sales_tax) == (True, False)

    item('fees update "my ebay" --percent 12 --on-buyer-shipping no')
    after = FeeProfiles(item.store).get(1).facts
    assert (after.schedule.percent_bps, after.schedule.on_buyer_shipping) == (1200, False)
    assert (after.schedule.fixed_cents, after.schedule.promoted_bps) == (30, 200)

    item("inventory price Q0001 --fee-profile 1")
    item("prospects add --title RAM --source ebay --asking-price 20")
    BuyingPlans(item.store).save("P0001", parse_buying({"fee_profile": "1"}, currency="USD"))
    assert item("fees list").endswith(" | used by 1 item and 1 possible purchase\n")
    assert "\nUsed by: 1 item and 1 possible purchase\n" in item("fees show 1")
    assert item("fees delete 1") == (
        "Deleted fee profile 1: My eBay\n"
        "Without fees until you choose others: 1 item and 1 possible purchase\n"
    )
    assert "Fees: unknown\n" in item("inventory price Q0001")


@pytest.mark.parametrize(
    ("command", "message"),
    [
        ("add --name x --marketplace ebay --percent lots --fixed 0", "marketplace percentage must"),
        ("add --name mine --marketplace ebay --percent 1 --fixed 0", "there is already a fee"),
        ("update Mine", "nothing to change"),
        ("update 9 --percent 1", "there is no fee profile 9; there are: 1 (Mine)"),
        ("delete 9", "there is no fee profile 9"),
        ("copy-preset nothing", "there is no preset nothing; choose one of: ebay_no_store,"),
    ],
)
def test_a_wrong_answer_changes_no_fees(item, command, message):
    item("fees add --name Mine --marketplace ebay --percent 10 --fixed 0")
    assert item.refused(f"fees {command}").startswith(message)


def test_a_new_marketplace_name_is_kept_as_it_was_typed(item):
    item('listings add Q0001 --marketplace "Radio Club" --asking-price 200')
    assert MarketplaceListings(item.store).get("L000001").platform == "Radio Club"
    assert "| Radio Club |" in item("sales record Q0001 --price 190 --buyer-shipping 0")
