"""Fee profiles: the owner's own assumptions, complete, editable, and separate from any sale."""

from dataclasses import replace

import pytest

from inventory.amounts import format_percent, parse_percent, parse_url
from inventory.errors import InventoryValidationError
from inventory.store import InventoryStore
from marketplace.fee_profiles import (
    FeeProfileNotFoundError,
    FeeProfiles,
    ProfileFacts,
    describe_fees,
    parse_profile,
    preset_facts,
    profile_fields,
)
from marketplace.fees import FEE_PRESETS, preset
from marketplace.pricing import ItemPricing, PricingInputs
from sales.profitability import FeeSchedule

NO_FEES = {
    "name": "Local cash",
    "platform": "local",
    "percent": "0",
    "fixed": "0",
    "minimum": "0",
    "promoted": "0",
    "payment_percent": "0",
    "payment_fixed": "0",
}


@pytest.fixture
def store(tmp_path):
    return InventoryStore(tmp_path / "inventory.db")


@pytest.fixture
def profiles(store):
    return FeeProfiles(store)


def add_item(store):
    return store.add(
        title="Example RTX 4080",
        source="Example seller",
        acquired_at="2026-11-01",
        acquisition_cost="500.00",
    ).inventory_id


def test_a_new_database_has_no_fee_assumptions(profiles):
    assert profiles.list() == []
    assert profiles.unused_presets() == list(FEE_PRESETS)


@pytest.mark.parametrize("item", FEE_PRESETS, ids=lambda item: item.key)
def test_published_fees_survive_copying_editing_and_storing(profiles, item):
    facts = preset_facts(item)

    assert parse_profile(profile_fields(facts)) == facts
    assert profiles.create(facts).facts == facts
    # Whoever copies published fees must also get every caveat that comes with them.
    assert all(note in facts.note for note in item.notes)
    assert item.key not in {left.key for left in profiles.unused_presets()}


def test_a_form_reads_rates_amounts_and_what_they_apply_to():
    facts = parse_profile(
        {
            "name": "  My   eBay ",
            "platform": "eBay",
            "percent": "13.6 %",
            "fixed": "$0.40",
            "minimum": "0",
            "promoted": "2.5",
            "payment_percent": "0",
            "payment_fixed": "0.00",
            "on_buyer_shipping": "yes",
            "on_sales_tax": "yes",
            "buyer_tax": "8.25",
            "source_url": "https://www.ebay.com/help",
            "checked_on": "2026-12-22",
            "note": "Line one\r\nLine two",
        }
    )

    assert facts == ProfileFacts(
        name="My eBay",
        platform="ebay",
        schedule=FeeSchedule(percent_bps=1360, fixed_cents=40, promoted_bps=250, on_sales_tax=True),
        buyer_tax_bps=825,
        source_url="https://www.ebay.com/help",
        checked_on="2026-12-22",
        note="Line one\nLine two",
    )


def test_switches_that_are_not_ticked_are_off_and_an_unknown_tax_rate_stays_unknown():
    facts = parse_profile(NO_FEES)

    assert facts.schedule == FeeSchedule(on_buyer_shipping=False, on_sales_tax=False)
    assert facts.buyer_tax_bps is None
    assert (facts.source_url, facts.checked_on, facts.note) == ("", None, "")
    # Sent back to the form, what is unknown is a blank field and not a word.
    sent_back = profile_fields(facts)
    assert (sent_back["buyer_tax"], sent_back["checked_on"], sent_back["note"]) == ("", "", "")


@pytest.mark.parametrize(
    "field", ["percent", "fixed", "minimum", "promoted", "payment_percent", "payment_fixed"]
)
def test_a_fee_that_was_left_blank_does_not_become_no_fee(field):
    with pytest.raises(InventoryValidationError, match="is required; enter 0 if there is none"):
        parse_profile({**NO_FEES, field: " "})


@pytest.mark.parametrize(
    ("wrong", "message"),
    [
        ({"name": " "}, "^profile name is required"),
        ({"name": "x" * 81}, "^profile name must be at most 80"),
        ({"platform": ""}, "^marketplace is required"),
        ({"percent": "a lot"}, "^marketplace percentage must be a percentage such as 13.6"),
        ({"percent": "-1"}, "^marketplace percentage must be a percentage"),
        ({"percent": "100.01"}, "^marketplace percentage must be at most 100%"),
        ({"percent": "13.605"}, "^marketplace percentage must have at most two decimal places"),
        ({"fixed": "0.405"}, "^fixed fee per order must have at most two decimal places"),
        ({"buyer_tax": "8,25"}, "^buyer's sales tax rate must be a percentage"),
        ({"source_url": "http://example.com"}, "^source address must be an HTTPS address"),
        ({"source_url": "https://e.com/" + "x" * 500}, "^source address must be .* 500 char"),
        ({"checked_on": "yesterday"}, "^date checked must be a date"),
        ({"note": "x" * 1001}, "^note must be at most 1000"),
    ],
)
def test_unusable_text_is_refused_by_name(wrong, message):
    with pytest.raises(InventoryValidationError, match=message):
        parse_profile({**NO_FEES, **wrong})


def test_fees_cannot_have_been_checked_in_the_future():
    fields = {**NO_FEES, "checked_on": "2099-01-01"}
    with pytest.raises(InventoryValidationError, match="^date checked cannot be in the future"):
        parse_profile(fields, now="2026-12-22T10:00:00Z")


def test_profiles_are_listed_by_name_and_edited_in_place(profiles):
    later = profiles.create(replace(parse_profile(NO_FEES), name="mercari"))
    first = profiles.create(parse_profile(NO_FEES))
    assert [profile.name for profile in profiles.list()] == ["Local cash", "mercari"]

    edited = profiles.update(
        later.internal_id,
        replace(later.facts, name="Mercari", schedule=FeeSchedule(percent_bps=1000)),
    )

    assert (edited.internal_id, edited.name, edited.schedule.percent_bps) == (
        later.internal_id,
        "Mercari",
        1000,
    )
    assert profiles.get(first.internal_id) == first


def test_two_profiles_cannot_share_a_name(profiles):
    cash = profiles.create(parse_profile(NO_FEES))
    other = profiles.create(replace(cash.facts, name="Énergie"))

    for taken in ("Local cash", "LOCAL CASH"):
        with pytest.raises(InventoryValidationError, match="already a fee profile named Local"):
            profiles.create(replace(cash.facts, name=taken))
        with pytest.raises(InventoryValidationError, match="already a fee profile named Local"):
            profiles.update(other.internal_id, replace(cash.facts, name=taken))
    # The database compares only English letters without case.
    with pytest.raises(InventoryValidationError, match="already a fee profile named Énergie"):
        profiles.create(replace(cash.facts, name="énergie"))
    assert profiles.update(cash.internal_id, cash.facts).facts == cash.facts
    assert len(profiles.list()) == 2


def test_removing_a_profile_leaves_its_items_without_fees_instead_of_with_none(store, profiles):
    item = add_item(store)
    chosen = profiles.create(parse_profile(NO_FEES))
    pricing = ItemPricing(store)
    pricing.save(item, PricingInputs(10000, fee_profile_id=chosen.internal_id))
    assert pricing.plan(item).schedule == chosen.schedule
    assert profiles.get(chosen.internal_id).item_count == 1

    profiles.delete(chosen.internal_id)

    plan = pricing.plan(item)
    assert (plan.profile, plan.schedule) == (None, None)
    assert "selling fees" in plan.missing
    for gone in (lambda: profiles.get(chosen.internal_id), lambda: profiles.delete(99)):
        with pytest.raises(FeeProfileNotFoundError):
            gone()
    # An open page that still names the removed profile must not reach the next one.
    assert profiles.create(chosen.facts).internal_id != chosen.internal_id


@pytest.mark.parametrize(
    ("schedule", "tax", "text"),
    [
        (FeeSchedule(), None, "No fees"),
        (FeeSchedule(on_buyer_shipping=False, percent_bps=300), None, "3% of price"),
        (
            preset("ebay_no_store").schedule,
            800,
            "13.6% of price + shipping + sales tax, USD 0.40 per order, assumes 8% sales tax",
        ),
        (
            FeeSchedule(percent_bps=1000, minimum_cents=80, promoted_bps=205, on_sales_tax=True),
            None,
            "10% of price + shipping + sales tax, at least USD 0.80, 2.05% promotion on price + "
            "shipping + sales tax, sales tax rate unknown",
        ),
        (
            FeeSchedule(payment_percent_bps=349, payment_fixed_cents=49),
            0,
            "3.49% payment processing on everything the buyer pays, USD 0.49 payment processing, "
            "assumes 0% sales tax",
        ),
    ],
)
def test_fees_are_described_so_they_can_be_checked_by_hand(schedule, tax, text):
    assert describe_fees(schedule, tax) == text


@pytest.mark.parametrize(
    ("text", "points"),
    [("0", 0), ("13.6", 1360), (" 8 % ", 800), (".5%", 50), ("7.35", 735), ("100", 10000)],
)
def test_percentages_are_whole_basis_points(text, points):
    assert parse_percent(text, "rate") == points
    assert parse_percent(format_percent(points), "rate") == points


@pytest.mark.parametrize(
    ("points", "text"), [(-1050, "-10.5"), (-1000, "-10"), (-50, "-0.5"), (-5, "-0.05"), (0, "0")]
)
def test_a_rate_below_zero_keeps_its_size(points, text):
    assert format_percent(points) == text


def test_a_blank_percentage_is_unknown():
    with pytest.raises(InventoryValidationError, match="^rate must have at most two decimal"):
        parse_percent("1.000", "rate")  # 1 % or 1000 %?
    assert parse_percent(" ", "rate") is None
    assert parse_percent(None, "rate") is None
    assert parse_percent("%", "rate") is None


@pytest.mark.parametrize(
    "wrong",
    [
        "http://example.com",
        "https://",
        "https:///path",
        "//example.com",
        "javascript:alert(1)",
        "https://owner:secret@example.com",
        "https://@example.com",
        "https://[broken",
        "https://example.com/a b",
        "https://example.com/\u202e",
        "https://example.com/" + "x" * 2000,
    ],
)
def test_only_plain_https_addresses_become_links(wrong):
    with pytest.raises(InventoryValidationError) as refusal:
        parse_url(wrong, "address")
    assert "secret" not in str(refusal.value)
    assert refusal.value.__context__ is None

    assert parse_url(" https://example.com/item?id=1#top ", "address") == (
        "https://example.com/item?id=1#top"
    )
    assert parse_url("  ", "address") is None
