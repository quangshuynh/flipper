"""Commands for research: what to buy, prices of similar items, and what an item is worth."""

from datetime import date
from decimal import Decimal

import pytest

from inventory.details import ItemDetailsRepository
from research.buying_plan import BuyingPlans, parse_buying
from research.evidence import Comparables
from research.prospects import Prospects
from research.values import ItemValues
from tests.command_line import TODAY, CommandLine


@pytest.fixture
def flipper(tmp_path, capsys, monkeypatch):
    return CommandLine(tmp_path / "inventory.db", capsys, monkeypatch)


@pytest.fixture
def prospect(flipper):
    flipper(
        'prospects add --title "RTX 3070" --source facebook --asking-price 180 '
        "--condition used_untested"
    )
    return flipper


@pytest.fixture
def item(prospect):
    """An item with two sold prices and one asking price."""
    prospect(
        "comparables add P0001 --sold 240 --shipping 12 --date 2026-12-02 --condition used_tested"
    )
    prospect("comparables add P0001 --sold 228.50 --shipping 0 --date 2026-12-05")
    prospect("comparables add P0001 --asking 265 --marketplace mercari")
    prospect("prospects buy P0001 --cost 150 --acquired-at 2026-12-06")
    return prospect


def comparables(flipper, owner):
    return Comparables(flipper.store).list(owner)


# Possible purchases


def test_a_prospect_is_listed_until_it_is_decided(prospect):
    waiting = "P0001 | watching | asking USD 180.00 | Facebook Marketplace | RTX 3070\n"
    assert prospect("prospects list") == waiting
    assert prospect('prospects pass P0001 --note "too far"') == (
        "P0001 | passed | asking USD 180.00 | Facebook Marketplace | RTX 3070\n"
        "Decision note: too far\n"
    )
    assert prospect("prospects list") == "No possible purchase waits for a decision.\n"
    assert prospect("prospects list --all").startswith("P0001 | passed |")

    prospect('prospects watch P0001 --note ""')
    assert prospect("prospects list") == waiting


def test_a_prospect_shows_what_is_unknown_and_keeps_what_is_not_named(prospect):
    added = prospect('prospects add --title "RAM kit" --source local --asking-price 0')
    assert added == (
        "Recorded P0002 | watching | asking USD 0.00 | Local seller | RAM kit\n"
        "Still unknown: condition, shipping to you\n"
    )
    shown = prospect("prospects update P0001 --condition unknown --location Springfield")
    assert "Asking price: USD 180.00\n" in shown
    assert "Shipping to you: unknown\nCondition: unknown\n" in shown
    assert "Location: Springfield\n" in shown
    assert prospect("prospects show P0001") == shown


def test_without_a_plan_it_says_what_the_limit_still_needs(prospect):
    assert prospect("prospects show P0001").endswith(
        "Pay at most: unknown\n"
        "Still unknown: expected selling price, selling fees, shipping you pay, shipping\n"
        "  to you\n"
    )
    prospect("prospects buy P0001 --cost 150")
    assert "limit" not in prospect("prospects show P0001")


@pytest.mark.parametrize(
    ("plan", "said"),
    [
        # Selling for 240.00 brings in 185.00 after fees and shipping, and the trip costs 10.00.
        ({}, "Pay at most: USD 175.00 | to lose nothing\n"),
        ({"target_profit": "20"}, "Pay at most: USD 155.00 | to reach your target\n"),
        ({"target_profit": "300"}, "Pay at most: no price is low enough to reach your target\n"),
        (
            {"selling_fees": "", "tax": ""},
            "Pay at most: unknown\nStill unknown: selling fees, tax on the purchase\n",
        ),
    ],
)
def test_the_limit_of_a_saved_plan_is_shown(prospect, plan, said):
    known = {"expected_resale": "240", "selling_fees": "40", "outbound_shipping": "15"}
    known |= {"travel_cost": "10"}
    known |= dict.fromkeys(("other_selling_cost", "tax", "other_acquisition_cost"), "0")
    prospect("prospects update P0001 --inbound-shipping 0")

    BuyingPlans(prospect.store).save("P0001", parse_buying(known | plan, currency="USD"))
    assert prospect("prospects show P0001").endswith(said)
    prospect("prospects buy P0001 --cost 150")
    assert said.replace("Pay at most", "Your limit was") in prospect("prospects show P0001")


def test_the_limit_ends_with_the_condition_it_was_planned_for(prospect):
    known = dict.fromkeys(("tax", "travel_cost", "other_acquisition_cost"), "0")
    known |= {"expected_resale": "240", "selling_fees": "40", "outbound_shipping": "15"}
    prospect("prospects update P0001 --inbound-shipping 0")
    plan = parse_buying(known | {"other_selling_cost": "0"}, currency="USD")
    BuyingPlans(prospect.store).save("P0001", plan)
    assert prospect("prospects update P0001 --condition for_parts").endswith(
        "Pay at most: unknown\n"
        "Still unknown: expected selling price\n"
        "Does not count: USD 240.00 was for an untested one\n"
    )


def test_buying_records_what_was_paid_and_never_the_asking_price(prospect):
    prospect("comparables add P0001 --sold 240 --date 2026-12-02")
    assert prospect("prospects buy P0001 --cost 150 --tax 12 --category gpu") == (
        "Bought P0001 as Q0001: RTX 3070\n"
        f"Acquired on: {TODAY}\n"
        "Asking price: USD 180.00\n"
        "Cost so far: USD 162.00\n"
        "Still unknown: shipping to you\n"
        "Prices moved to Q0001: 1\n"
    )
    record = prospect.store.get("Q0001")
    details = ItemDetailsRepository(prospect.store).get("Q0001")
    assert record.cost_basis.purchase_price == Decimal("150.00")
    assert (record.source, record.acquired_at) == ("Facebook Marketplace", TODAY)
    assert (details.category, details.condition) == ("gpu", "used_untested")
    assert Prospects(prospect.store).get("P0001").inventory_id == "Q0001"
    assert prospect.refused("prospects buy P0001 --cost 150").startswith(
        "prospect P0001 was already bought as Q0001 and can no longer be changed"
    )


def test_a_purchase_that_was_entered_by_mistake_is_taken_back(prospect):
    prospect("comparables add P0001 --sold 240 --date 2026-12-02")
    prospect("prospects buy P0001 --cost 150")
    assert prospect.refused("prospects watch P0001").startswith(
        "prospect P0001 was already bought as Q0001; if that was a mistake, archive Q0001 as "
        "entered by mistake first"
    )
    assert prospect("inventory archive Q0001 --reason entered_in_error") == (
        "Archived Q0001: Entered by mistake\n"
        "If you still want to buy it, watch P0001 again (prospects watch P0001).\n"
    )
    assert prospect("prospects watch P0001").startswith("P0001 | watching | ")
    assert "Prices found: 1\n" in prospect("prospects show P0001")
    assert prospect("inventory archive Q0001 --reason entered_in_error") == (
        "Archived Q0001: Entered by mistake\n"
    )


@pytest.mark.parametrize(
    ("options", "category"), [("", "gpu"), (" --category ram", "ram"), (" --category unknown", "")]
)
def test_the_kind_of_hardware_goes_along_to_the_item(prospect, options, category):
    assert "Category: Electronics\n" in prospect("prospects show P0001")
    changed = prospect("prospects update P0001 --category gpu")
    assert "Category: Graphics card (GPU)\n" in changed
    prospect(f"prospects buy P0001 --cost 150{options}")
    details = ItemDetailsRepository(prospect.store).get("Q0001")
    assert details.category == (category or "general")


@pytest.mark.parametrize(
    ("source", "name"), [("hardwareswap", "r/hardwareswap"), ("swappa", "Swappa")]
)
def test_a_find_among_enthusiasts_keeps_where_it_was_found(flipper, source, name):
    added = flipper(f'prospects add --title "RTX 3080" --source {source} --asking-price 300')
    assert f"| {name} |" in added
    flipper("prospects buy P0001 --cost 300")
    assert flipper.store.get("Q0001").source == name


def test_the_help_says_that_a_lot_is_priced_as_a_whole(flipper):
    _, output, _ = flipper.run("comparables add --help")
    assert "what a buyer paid, for a lot the price of the whole lot" in " ".join(output.split())


def test_buying_names_the_costs_that_were_planned_and_copies_none(prospect):
    plan = {"travel_cost": "16.80", "other_acquisition_cost": "25"}
    BuyingPlans(prospect.store).save("P0001", parse_buying(plan, currency="USD"))
    output = prospect("prospects buy P0001 --cost 150")
    assert "Cost so far: USD 150.00\n" in output
    assert (
        "You planned USD 16.80 for the trip and USD 25.00 for other buying costs. This is not "
        "copied. Enter what you really spent with inventory travel and inventory expense add."
    ) in " ".join(output.split())
    assert "Taken over" not in output


def test_buying_names_what_the_item_takes_over_from_the_plan(prospect):
    prospect("comparables add P0001 --sold 240 --shipping 12 --date 2026-12-02")
    plan = {"selling_fees": "30", "outbound_shipping": "12", "target_profit": "40"}
    BuyingPlans(prospect.store).save("P0001", parse_buying(plan, currency="USD"))
    output = prospect("prospects buy P0001 --cost 150")
    assert output.endswith(
        "Prices moved to Q0001: 1\n"
        "Taken over from your plan: the shipping you pay, what you want to earn\n"
    )


def test_buying_takes_other_answers_than_those_of_the_prospect(prospect):
    output = prospect(
        'prospects buy P0001 --title "MSI RTX 3070" --source "Garage sale" --condition for_parts '
        "--cost 60 --acquired-at unknown"
    )
    assert "Bought P0001 as Q0001: MSI RTX 3070\nAcquired on: unknown\n" in output
    prospect("prospects add --title Fan --source local --asking-price 5")
    prospect("prospects buy P0002 --cost 5 --source unknown")
    assert prospect.store.get("Q0002").source is None
    record = prospect.store.get("Q0001")
    assert (record.title, record.source, record.acquired_at) == (
        "MSI RTX 3070",
        "Garage sale",
        None,
    )
    assert ItemDetailsRepository(prospect.store).get("Q0001").condition == "for_parts"


@pytest.mark.parametrize(
    ("options", "notes"),
    [
        ("", "Fan rattles\nSource URL: https://example.com/3070"),
        ('--notes "Fan is fine"', "Fan is fine"),
        ('--notes ""', ""),
    ],
)
def test_what_the_seller_said_goes_along_with_the_item(prospect, options, notes):
    prospect('prospects update P0001 --notes "Fan rattles" --url https://example.com/3070')
    prospect(f"prospects buy P0001 --cost 150 {options}")
    assert prospect.store.get("Q0001").notes == notes


def test_buying_without_a_price_is_not_possible(prospect):
    assert prospect.run("prospects buy P0001")[0] == 2
    assert prospect.store.list() == []


@pytest.mark.parametrize(
    ("command", "message"),
    [
        ('add --title "" --source local --asking-price 5', "title is required"),
        ("add --title RAM --source local --asking-price lots", "asking price must be a dollar"),
        ("update P0001", "nothing to change; name what to change with an option"),
        ("update P0001 --asking-price unknown", "asking price is required"),
        ("show P0009", "prospect P0009 was not found"),
        ("pass P0009", "prospect P0009 was not found"),
        ("buy P0009 --cost 5", "prospect P0009 was not found"),
        ("buy P0001 --cost free", "purchase price must be a dollar amount"),
        ("buy P0001 --cost 5 --category toaster", "category must be one of:"),
    ],
)
def test_a_wrong_answer_changes_no_prospect(prospect, command, message):
    assert prospect.refused(f"prospects {command}").startswith(message)


# Comparables


def test_a_recorded_price_says_what_it_is_and_what_is_unknown(prospect):
    assert prospect(
        "comparables add P0001 --sold 240 --shipping 12 --date 2026-12-02 --marketplace ebay "
        '--condition used_tested --adjust-percent -10 --adjust-note "no box" --title "FE card"'
    ) == (
        "Recorded M000001 | sold USD 240.00 | shipping USD 12.00 | 2026-12-02 | used_tested | "
        "eBay | adjusted by -10% to USD 226.80: no box | FE card\n"
        f"For P0001, seen on {TODAY}\n"
    )
    assert prospect("comparables add P0001 --asking 265").startswith(
        "Recorded M000002 | asking USD 265.00 | shipping unknown | date unknown | condition unknown"
    )


def test_a_correction_keeps_what_is_not_named(prospect):
    prospect(
        "comparables add P0001 --sold 240 --shipping 12 --date 2026-12-02 --marketplace ebay "
        '--condition used_tested --adjust-percent -7.5 --adjust-amount 3 --adjust-note "no box" '
        '--title "FE card" --url https://example.com/1 --notes "two pictures" --seen 2026-12-04'
    )
    [before] = comparables(prospect, "P0001")
    prospect("comparables update M000001 --sold 235")
    [after] = comparables(prospect, "P0001")
    assert after.price_cents == 23500
    assert {name for name in vars(before) if getattr(before, name) != getattr(after, name)} == {
        "price_cents"
    }

    prospect("comparables update M000001 --asking 235 --shipping unknown --adjust-percent 0")
    [after] = comparables(prospect, "P0001")
    assert (after.evidence_type.value, after.buyer_shipping_cents) == ("active_asking", None)
    assert (after.adjustment_bps, after.adjustment_cents) == (0, 300)


def test_an_excluded_price_does_not_count_until_it_is_included(item):
    assert "Estimated value: USD 240.25\n" in item("comparables estimate Q0001")
    assert item("comparables exclude M000001").startswith("M000001 | excluded | sold USD 240.00")
    assert "Estimated value: USD 228.50\n" in item("comparables estimate Q0001")
    assert item("comparables include M000001").startswith("M000001 | sold USD 240.00")
    assert "Estimated value: USD 240.25\n" in item("comparables estimate Q0001")

    assert item("comparables remove M000001").startswith("Removed M000001 | sold USD 240.00")
    assert [record.comparable_id for record in comparables(item, "Q0001")] == ["M000002", "M000003"]


def test_an_estimate_shows_asking_prices_beside_it_and_says_what_weakens_it(item):
    output = item("comparables estimate Q0001")
    assert output.startswith(
        "Q0001: RTX 3070\n"
        "Estimated value: USD 240.25\n"
        "Range: USD 228.50 to USD 252.00\n"
        "Confidence: low\n"
        "Why: "
    )
    assert output.endswith("Asking prices, not part of the estimate: USD 265.00 (1)\n")
    assert max(map(len, output.splitlines())) <= 80
    # Nothing is stored for the item until the owner asks for it.
    assert ItemValues(item.store).history("Q0001") == []


def test_asking_prices_alone_are_no_estimate(prospect):
    prospect("comparables add P0001 --asking 265")
    assert prospect("comparables estimate P0001") == (
        "P0001: RTX 3070\n"
        "Estimated value: unknown\n"
        "Why: Only asking prices are recorded, and asking prices are not sales.\n"
        "Asking prices, not part of the estimate: USD 265.00 (1)\n"
    )


def test_a_possible_purchase_in_another_currency_is_priced_in_it(prospect, tmp_path):
    prospect('prospects add --title "RX 6800" --source ebay --asking-price 180 --currency EUR')
    assert prospect("comparables add P0002 --sold 240 --shipping 0 --date 2026-12-02").startswith(
        "Recorded M000001 | sold EUR 240.00 | shipping EUR 0.00 | "
    )
    prospect("comparables add P0002 --sold 300 --currency USD --date 2026-12-03")
    prospect("comparables add P0002 --asking 265")
    output = prospect("comparables estimate P0002")
    assert "Estimated value: EUR 240.00\nRange: EUR 240.00\n" in output
    assert "Note: 1 sold price in USD is left out, because Flipper never converts" in output
    assert output.endswith("Asking prices, not part of the estimate: EUR 265.00 (1)\n")

    # The rows of a file have no currency, and a price must not get a wrong one.
    prices = tmp_path / "prices.csv"
    prices.write_text("type,price\nsold,228.50\n", encoding="utf-8")
    assert prospect.refused(f'comparables import P0002 "{prices.as_posix()}"') == (
        "a file has prices in US dollars, and P0002 is in EUR; enter its prices one by one with "
        "comparables add"
    )

    # An item is counted in US dollars, whatever currency it was offered in.
    prospect("prospects buy P0002 --cost 200")
    assert "Estimated value: USD 300.00\n" in prospect("comparables estimate Q0001")
    assert " | sold USD 5.00 | " in prospect("comparables add Q0001 --sold 5")


def test_a_file_can_be_imported_again_after_it_has_grown(prospect, tmp_path):
    columns = prospect("comparables template").strip()
    assert columns.startswith("type,price,shipping,date,")
    prices = tmp_path / "prices.csv"
    first = f"{columns}\nsold,228.50,0,2026-11-28,used_tested,eBay,RTX 3070 FE,,\n"
    prices.write_text(first, encoding="utf-8")
    assert prospect(f'comparables import P0001 "{prices.as_posix()}"') == (
        f"Imported for P0001: 1 price, seen on {TODAY}\n"
        "M000001 | sold USD 228.50 | shipping USD 0.00 | 2026-11-28 | used_tested | eBay | "
        "RTX 3070 FE\n"
    )
    prices.write_text(f"{first}asking,265,,,,,,,\n", encoding="utf-8-sig")
    output = prospect(f'comparables import P0001 "{prices.as_posix()}" --seen 2026-12-10')
    assert output.startswith(
        "Imported for P0001: 1 price, seen on 2026-12-10\nSkipped: 1 row already recorded\nM000002"
    )
    assert [record.observed_on for record in comparables(prospect, "P0001")] == [
        date.fromisoformat(TODAY),
        date(2026, 12, 10),
    ]


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"type,price\nsold,228.50\nsold,many\n", "nothing was imported from {file}\n  Row 3: "),
        (b"", "nothing was imported from {file}\n  "),
        ("type,price,title\nsold,5,Lüfter\n".encode("latin-1"), "{file} is not UTF-8 text"),
        (None, "cannot read {file}: No such file"),
    ],
)
def test_a_file_with_a_problem_imports_nothing(prospect, tmp_path, content, message):
    prices = tmp_path / "prices.csv"
    if content is not None:
        prices.write_bytes(content)
    refusal = prospect.refused(f'comparables import P0001 "{prices.as_posix()}"')
    assert refusal.startswith(message.format(file=prices))


def test_links_are_printed_for_the_title_or_for_other_words(item):
    assert "sold | eBay sold listings | https://www.ebay.com/sch/i.html?_nkw=RTX%203070&" in item(
        "comparables links Q0001"
    )
    assert "_nkw=3070%20FE&" in item('comparables links P0001 --query "3070 FE"')


def test_links_search_for_the_model_once_it_is_recorded(item):
    item(
        'inventory describe Q0001 --set category=gpu brand=NVIDIA model="GeForce RTX 3070" '
        "memory_gb=8"
    )
    assert "?_nkw=NVIDIA%20GeForce%20RTX%203070%208GB&" in item("comparables links Q0001")
    # What somebody else sells has no recorded model, so its title has to do.
    assert "?_nkw=RTX%203070&" in item("comparables links P0001")


@pytest.mark.parametrize(
    ("command", "message"),
    [
        ("add P0001 --sold lots", "price must be a dollar amount"),
        ("add P0001 --sold 240 --date 2027-01-01", "sold date cannot be in the future"),
        ("add P0009 --sold 240", "prospect P0009 was not found"),
        ("add Q0009 --sold 240", "inventory item Q0009 was not found"),
        ("list Q0009", "inventory item Q0009 was not found"),
        ("update M000001", "nothing to change"),
        ("update M000009 --sold 5", "comparable M000009 was not found"),
        ("exclude M000009", "comparable M000009 was not found"),
        ("remove M000009", "comparable M000009 was not found"),
        ('links P0001 --query ""', "Enter what to search for."),
    ],
)
def test_a_wrong_answer_changes_no_price(prospect, command, message):
    prospect("comparables add P0001 --sold 240")
    assert prospect.refused(f"comparables {command}").startswith(message)


def test_a_price_is_either_sold_or_asked(prospect):
    for options in ("--sold 240 --asking 265", "--shipping 12"):
        assert prospect.run(f"comparables add P0001 {options}")[0] == 2
    assert comparables(prospect, "P0001") == []


# What an item is worth


def test_a_value_of_several_units_is_for_all_of_them(item):
    commands = ("inventory value Q0001", "comparables estimate Q0001")
    for command in commands:
        assert "units" not in item(command)
    item("inventory update Q0001 --quantity 3")
    for command in commands:
        assert item(command).startswith(
            "Q0001: RTX 3070\nEvery amount is for all 3 units together, as its cost is\n"
        )


def test_a_value_is_dated_and_the_earlier_ones_stay(item):
    assert item("inventory value Q0001").startswith("Q0001: RTX 3070\nCurrent value: unknown")
    assert item(
        'inventory value Q0001 --set 250 --low 220 --high 260 --date 2026-08-01 --note "a guess"'
    ) == (
        "Recorded for Q0001: USD 250.00 | 2026-08-01 | Your own judgment | "
        "USD 220.00 to USD 260.00 | 136 days old | a guess\n"
    )
    output = item("inventory value Q0001 --from-comparables")
    assert "Range: USD 228.50 to USD 252.00\nConfidence: low\nWhy: " in output
    assert output.endswith(f"Recorded as the value of Q0001 on {TODAY}\n")

    assert item("inventory value Q0001") == (
        "Q0001: RTX 3070\n"
        f"Current value: USD 240.25 | {TODAY} | Estimated from sold prices, low confidence | "
        "USD 228.50 to USD 252.00\n"
        "Earlier value: USD 250.00 | 2026-08-01 | Your own judgment | "
        "USD 220.00 to USD 260.00 | 136 days old | a guess\n"
    )
    assert [value.value_cents for value in ItemValues(item.store).history("Q0001")] == [
        24025,
        25000,
    ]


def test_a_value_for_another_condition_is_not_the_current_one(item):
    item("inventory describe Q0001 --set category=gpu condition=used_tested")
    item("inventory value Q0001 --set 340")
    item("inventory price Q0001 --asking-price 360 --fee-rate 0 --fixed-fee 0 --shipping-cost 0")
    assert "What it is worth: USD 340.00\n" in item("inventory price Q0001")

    item("inventory describe Q0001 --set condition=for_parts")
    value = f"USD 340.00 | {TODAY} | Your own judgment"
    assert item("inventory value Q0001") == (
        "Q0001: RTX 3070\n"
        "Current value: unknown | USD 340.00 was for a tested one\n"
        f"Earlier value: {value} | for a tested one\n"
    )
    assert item("inventory show Q0001").endswith(
        "Estimated value\n  unknown | USD 340.00 was for a tested one\n"
    )
    ladder = item("inventory price Q0001")
    assert "What it is worth: " not in ladder
    assert (
        "  USD 340.00 was for a tested one, so there is no line for what it is worth.\n" in ladder
    )
    assert "Estimated value: unknown\n" in item("reports portfolio")

    assert item("inventory value Q0001 --set 95") == (
        f"Recorded for Q0001: USD 95.00 | {TODAY} | Your own judgment\n"
    )
    assert f"Current value: USD 95.00 | {TODAY} | Your own judgment\n" in item(
        "inventory value Q0001"
    )


def test_the_prices_found_are_named_while_no_value_is_chosen(item):
    assert item("inventory value Q0001") == (
        "Q0001: RTX 3070\nCurrent value: unknown | 2 sold prices found, no value chosen yet\n"
    )


def test_a_value_for_an_earlier_day_is_not_the_current_one(item):
    item("inventory value Q0001 --set 250")
    assert item("inventory value Q0001 --set 90 --date 2026-12-01") == (
        "Recorded for Q0001: USD 90.00 | 2026-12-01 | Your own judgment\n"
        f"Current value: USD 250.00 | {TODAY} | Your own judgment\n"
    )
    assert item("inventory value Q0001") == (
        "Q0001: RTX 3070\n"
        f"Current value: USD 250.00 | {TODAY} | Your own judgment\n"
        "Earlier value: USD 90.00 | 2026-12-01 | Your own judgment\n"
    )


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ("--set lots", "value must be a dollar amount"),
        ("--set 100 --low 120", "lowest value cannot be more than the value itself"),
        ("--set 100 --date 2027-01-01", "value date cannot be in the future"),
        ("--low 90", "--low, --high, and --date need a value of yours in --set"),
        ("--from-comparables --high 90", "--low, --high, and --date need a value of yours"),
        ("--note x", "--note needs a value, from --set or --from-comparables"),
    ],
)
def test_a_wrong_value_is_not_recorded(item, options, message):
    assert item.refused(f"inventory value Q0001 {options}").startswith(message)


def test_without_a_sold_price_there_is_nothing_to_record(flipper):
    flipper('inventory add --title "Case fan"')
    flipper("comparables add Q0001 --asking 15")
    assert flipper.refused("inventory value Q0001 --from-comparables").startswith(
        "estimate has no value to adopt"
    )
