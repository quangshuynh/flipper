"""Commands about one item: adding and describing it, serial numbers, archive, and history."""

import io
from decimal import Decimal
from itertools import takewhile

import pytest

from inventory.details import ItemDetailsRepository
from inventory.events import ItemHistory
from tests.command_line import TODAY, CommandLine

SERIAL = "SN-4417-XK92"


@pytest.fixture
def flipper(tmp_path, capsys, monkeypatch):
    return CommandLine(tmp_path / "inventory.db", capsys, monkeypatch)


@pytest.fixture
def cpu(flipper):
    flipper(
        'inventory add --title "Core i5-12400F" --source "Local sale" --acquired-at 2026-12-01 '
        "--cost 80 --category cpu --condition used_untested"
    )
    return flipper


def details(flipper, inventory_id="Q0001"):
    return ItemDetailsRepository(flipper.store).get(inventory_id)


# Adding


def test_the_day_of_a_purchase_is_a_date_like_any_other(cpu):
    cpu("inventory update Q0001 --date 2026-12-02")
    assert cpu.store.get("Q0001").acquired_at == "2026-12-02"
    cpu("inventory add --title Fan --date 2026-12-03")
    assert cpu.store.get("Q0002").acquired_at == "2026-12-03"
    cpu("inventory add --title Fan --acquired-at 2026-12-04")
    assert cpu.store.get("Q0003").acquired_at == "2026-12-04"


@pytest.mark.parametrize("options", ["", " --source unknown --acquired-at Unknown --cost unknown"])
def test_what_is_left_out_of_a_new_item_stays_unknown(flipper, options):
    assert flipper(f'inventory add --title "Case fan"{options}') == (
        "Created inventory item Q0001\nStill unknown: source, purchase date, purchase price\n"
    )
    record = flipper.store.get("Q0001")
    assert (record.source, record.acquired_at, record.cost_basis.recorded) == (None, None, None)

    shown = flipper("inventory show Q0001")
    assert "  Source: unknown\n  Date: unknown\n  Purchase price: unknown\n" in shown
    assert "0.00" not in shown


@pytest.mark.parametrize(
    ("options", "paid", "missing"),
    [
        ("--cost 150", "150.00", ()),
        ("--cost 150 --tax 12.38", "162.38", ("shipping to you",)),
        ("--cost 150 --inbound-shipping 0", "150.00", ("purchase tax",)),
        ("--cost 150 --tax 12.38 --inbound-shipping 9.5", "171.88", ()),
        ("--cost 150 --tax unknown --inbound-shipping 9.5", "159.50", ("purchase tax",)),
        ("--cost 0", "0.00", ()),
    ],
)
def test_the_cost_is_everything_unless_tax_or_shipping_is_named(flipper, options, paid, missing):
    output = flipper(
        f'inventory add --title "Case fan" --source "Local shop" --acquired-at 2026-12-01 {options}'
    )
    basis = flipper.store.get("Q0001").cost_basis
    assert (basis.recorded, basis.missing) == (Decimal(paid), missing)
    named = f"Still unknown: {', '.join(missing)}\n" if missing else ""
    assert output == f"Created inventory item Q0001\n{named}"


def test_a_new_item_keeps_everything_that_was_typed(cpu):
    cpu(
        'inventory add --title "Case fan" --quantity 3 --notes "black" --marketplace eBay '
        "--marketplace-item-id 1234 --marketplace-sku FAN-1"
    )
    record = cpu.store.get("Q0002")
    assert (record.quantity, record.notes) == (3, "black")
    assert (record.marketplace, record.marketplace_item_id) == ("eBay", "1234")
    assert record.marketplace_sku == "FAN-1"
    assert (details(cpu).category, details(cpu).condition) == ("cpu", "used_untested")


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ('--title ""', "title is required"),
        ("--title Fan --cost free", "purchase price must be a dollar amount such as 249.99"),
        ("--title Fan --cost 5 --tax -1", "purchase tax must be a dollar amount"),
        ("--title Fan --acquired-at 2026-13-01", "purchase date must be a date such as 2026-09-01"),
        ("--title Fan --acquired-at 2027-01-01", "purchase date cannot be in the future"),
        ("--title Fan --category fans", "category must be one of: cpu, gpu,"),
        ("--title Fan --condition worn", "condition must be one of: new, open_box,"),
        ("--title Fan --quantity 0", "quantity must be a whole number from 1 to"),
        ("--title Fan --quantity two", "quantity must be a whole number from 1 to"),
    ],
)
def test_a_wrong_answer_adds_no_item_and_says_what_to_enter(flipper, options, message):
    assert flipper.refused(f"inventory add {options}").startswith(message)
    assert flipper.store.list() == []


# Describing


def test_answers_that_are_not_named_stay_as_they_are(cpu):
    cpu('inventory describe Q0001 --set brand=Intel model="Core i5-12400F" cores=6')
    output = cpu("inventory describe Q0001 --set condition=used_tested stress_tested=yes")

    known = details(cpu)
    assert (known.brand, known.model, known.condition) == ("Intel", "Core i5-12400F", "used_tested")
    assert known.attributes == {"cores": 6, "stress_tested": True}
    assert "Condition: Used, tested working\n" in output
    assert "Cores: 6\n" in output
    # What is not known is named under the word that records it.
    unanswered = output.partition("Not recorded: ")[2]
    assert "threads" in unanswered
    assert "stress_tested" not in unanswered


def test_unknown_clears_what_was_said_about_an_item(cpu):
    cpu("inventory update Q0001 --notes boxed --marketplace-item-id 1234 --marketplace-sku S-1")
    cpu(
        "inventory update Q0001 --notes unknown --marketplace unknown "
        "--marketplace-item-id Unknown --marketplace-sku unknown"
    )
    record = cpu.store.get("Q0001")
    assert record.notes == ""
    assert (record.marketplace, record.marketplace_item_id) == (None, None)
    assert record.marketplace_sku is None


def test_a_blank_or_unknown_answer_clears_it(cpu):
    cpu("inventory describe Q0001 --set brand=Intel cores=6")
    cpu("inventory describe Q0001 --set brand= cores=unknown")
    assert (details(cpu).brand, details(cpu).attributes) == ("", {})


def test_accessories_are_added_one_by_one_and_cleared_together(cpu):
    cpu('inventory describe Q0001 --set included="Stock cooler" included="thermal paste"')
    cpu("inventory describe Q0001 --set included=box missing=screws")
    assert details(cpu).included == ("Stock cooler", "thermal paste", "box")
    assert details(cpu).missing == ("screws",)

    cpu("inventory describe Q0001 --set included= missing=")
    assert (details(cpu).included, details(cpu).missing) == ((), ())


def test_a_new_category_keeps_the_answers_that_fit_and_names_the_dropped_ones(cpu):
    cpu("inventory describe Q0001 --set brand=Intel cores=6 stress_tested=yes")
    output = cpu("inventory describe Q0001 --set category=gpu memory_gb=8")
    assert output.startswith("Dropped, because the new category has no place for it: Cores 6\n")
    assert details(cpu).category == "gpu"
    assert details(cpu).attributes == {"memory_gb": 8, "stress_tested": True}
    assert details(cpu).brand == "Intel"


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        ("colour=red", "colour is not a key for Processor (CPU); the keys are: category, brand,"),
        ("memory_gb=8", "memory_gb is not a key for Processor (CPU)"),
        ("brand", "write every answer as KEY=VALUE, such as condition=used_tested (answer 2 "),
        ("condition=broken", "condition must be one of: new,"),
        ("cores=six", "Cores must be a whole number"),
        ("category=toaster", "category must be one of: cpu,"),
        ("warranty_expires_on=soon", "warranty expiry date must be a date"),
    ],
)
def test_one_wrong_answer_stores_none_of_them(cpu, answer, message):
    refusal = cpu.refused(f"inventory describe Q0001 --set brand=Intel {answer}")
    assert refusal.startswith(message)


def test_a_wrong_key_lists_the_keys_of_the_category(cpu):
    assert "cores, threads, socket," in cpu.refused("inventory describe Q0001 --set colour=red")


def test_the_same_answer_again_is_not_a_change(cpu):
    cpu("inventory describe Q0001 --set brand=Intel")
    events = len(ItemHistory(cpu.store).list("Q0001"))
    assert cpu("inventory describe Q0001 --set brand=Intel").startswith("Nothing changed\n")
    assert len(ItemHistory(cpu.store).list("Q0001")) == events


def test_categories_say_which_keys_there_are_and_what_they_accept(flipper):
    assert "gpu | Graphics card (GPU)\n" in flipper("inventory categories")

    keys = flipper("inventory categories gpu")
    assert "  condition | new, open_box, used_tested, used_untested, for_parts\n" in keys
    assert "  memory_gb | Video memory | size, such as 16 GB or 2 TB\n" in keys
    assert "  length_mm | Length | whole number (mm)\n" in keys
    assert "  stress_tested | Stress tested | yes, no\n" in keys
    assert flipper.refused("inventory categories toaster").startswith("category must be one of:")


# Serial numbers


def test_only_reveal_prints_a_serial_number(cpu):
    added = cpu("inventory serial add Q0001 --label CPU", typed=f"{SERIAL}\n")
    assert added == "Recorded for Q0001: 1 | ****XK92 | CPU\n"
    cpu("inventory describe Q0001 --set brand=Intel")
    cpu("listings add Q0001 --marketplace ebay --asking-price 100")

    everything = added + "".join(
        cpu(command)
        for command in (
            "inventory list",
            "inventory show Q0001",
            "inventory details Q0001",
            "inventory describe Q0001 --set brand=Intel",
            "inventory serial list Q0001",
            "inventory history Q0001",
            "inventory costs Q0001",
            "inventory price Q0001",
            "inventory value Q0001",
            "listings list",
            "reports portfolio",
            "reports check",
        )
    )
    everything += cpu("inventory serial find", typed="sn 4417 xk92")
    assert "Q0001 | listed | Core i5-12400F" in everything
    assert "4417" not in everything

    assert cpu("inventory serial reveal Q0001 1") == f"{SERIAL}\n"
    cpu("inventory serial remove Q0001 1")
    assert "4417" not in cpu("inventory history Q0001")
    assert cpu("inventory serial find", typed=SERIAL) == "No item has this serial number.\n"


@pytest.mark.parametrize(
    ("command", "typed", "message"),
    [
        (f"serial add Q0001 {SERIAL}", "", "leave the serial number out of the command"),
        (f"serial find {SERIAL}", "", "leave the serial number out of the command"),
        (f"serial reveal Q0001 {SERIAL}", "", "serial number was not found for Q0001"),
        (f"serial remove Q0001 {SERIAL}", "", "serial number was not found for Q0001"),
        ("serial add Q0001", "", "serial number is required"),
        ("serial add Q0001", f"{SERIAL}\n{SERIAL}-B\n", "enter one serial number at a time"),
        ("serial add Q0001", f"{SERIAL}\x07", "serial number contains characters"),
        (f"serial add Q0001 --label {SERIAL}", SERIAL, "serial number label must not contain"),
        ("serial add Q0009", SERIAL, "inventory item Q0009 was not found"),
        # Without the number of the item, the serial number stands where that one belongs.
        (f"serial add {SERIAL}", "", "an item is named by its number, such as Q0001"),
        (f"serial list {SERIAL}", "", "an item is named by its number, such as Q0001"),
        (f"serial reveal {SERIAL} 1", "", "an item is named by its number, such as Q0001"),
        (f"serial remove {SERIAL} 1", "", "an item is named by its number, such as Q0001"),
        (f"show {SERIAL}", "", "an item is named by its number, such as Q0001"),
        (f"describe Q0001 --set brand=Intel {SERIAL}", "", "write every answer as KEY=VALUE"),
        (f"describe Q0001 --set serial={SERIAL}", "", "serial is not a key for Processor (CPU)"),
    ],
)
def test_no_refusal_repeats_a_serial_number(cpu, command, typed, message):
    refusal = cpu.refused(f"inventory {command}", typed=typed)
    assert refusal.startswith(message)
    assert "4417" not in refusal


@pytest.mark.parametrize(
    ("command", "message"),
    [
        (f"inventory serial {SERIAL}", "what was typed is not repeated"),
        (f"inventory serial list Q0001 {SERIAL}", "there is more here than the command takes"),
        (f"inventory serial add Q0001 --number {SERIAL}", "unknown option: --number"),
        (f"inventory add --title Fan --serial {SERIAL}", "unknown option: --serial"),
        (f"inventory add --title Fan --serial={SERIAL}", "unknown option: --serial"),
        (f"inventory show Q0001 {SERIAL}", "there is more here than the command takes"),
        (f"comparables list Q0001 {SERIAL}", "there is more here than the command takes"),
    ],
)
def test_a_command_that_cannot_be_read_does_not_repeat_a_serial_number(cpu, command, message):
    status, *output = cpu.run(command)
    printed = "".join(output)
    assert status == 2
    assert message in printed
    assert "4417" not in printed


# Leaving stock and coming back


def test_an_archived_item_says_why_it_left_and_what_was_lost(cpu):
    cpu("inventory set-costs Q0001 --tax 6.60")
    cpu("listings add Q0001 --marketplace mercari --asking-price 100 --buyer-shipping 0")
    assert cpu('inventory archive Q0001 --reason lost --note "gone in the post"') == (
        "Archived Q0001: Lost, stolen, or destroyed\n"
        "Counted as a loss: at least USD 86.60\n"
        "Still unknown: shipping to you (inventory set-costs Q0001)\n"
        f"Still online: L000001 | Q0001 | Mercari | USD 100.00 | since {TODAY} (0 days)\n"
        "  Take it down on Mercari, then: listings end L000001\n"
    )
    # A corrected reason must not lose the note.
    cpu("inventory archive Q0001 --reason disposed")
    assert f"Archived\n  {TODAY} | Thrown away or recycled | gone in the post\n" in cpu(
        "inventory show Q0001"
    )

    cpu("listings end L000001")
    assert cpu("inventory bring-back Q0001") == "Brought back Q0001: acquired\n"


def test_an_item_that_was_kept_is_no_loss(cpu):
    assert cpu("inventory archive Q0001 --reason kept") == (
        "Archived Q0001: Kept for my own use\nNot a loss, but no longer in any total: USD 80.00\n"
    )
    assert cpu("inventory archive Q0001 --reason split") == (
        "Archived Q0001: Split into other items\n"
        "Not a loss, but no longer in any total: USD 80.00\n"
        "Give its parts that cost when you add them.\n"
    )
    assert cpu("inventory archive Q0001 --reason entered_in_error") == (
        "Archived Q0001: Entered by mistake\n"
    )


def test_an_item_that_was_sent_back_costs_what_was_not_refunded(cpu):
    cpu("inventory set-costs Q0001 --tax 6.60 --inbound-shipping 0")
    assert cpu.refused("inventory archive Q0001 --reason sent_back").startswith(
        "enter what the seller paid back, or 0 if nothing came back"
    )
    assert cpu("inventory archive Q0001 --reason sent_back --refund 80 --date 2026-12-14") == (
        "Archived Q0001: Sent back to the seller\nCounted as a loss: USD 6.60\n"
    )
    assert "Archived\n  2026-12-14 | Sent back to the seller\n" in cpu("inventory show Q0001")
    refund = "E000001 | 2026-12-14 | Refund from the seller | USD -80.00\n"
    assert refund in cpu("inventory costs Q0001")
    assert cpu.refused("inventory archive Q0001 --reason sent_back --refund 80").startswith(
        "Q0001 was sent back already; correct what was refunded among its costs"
    )
    back = (
        "Brought back Q0001: acquired\n"
        "Still among its costs since it left. Void what no longer applies:\n"
    )
    assert cpu("inventory bring-back Q0001") == f"{back}  {refund}"
    again = "inventory archive Q0001 --reason lost --refund 10"
    assert cpu.refused(again).startswith(
        "Q0001 left your stock before, and USD 80.00 from the seller (E000001) still counts; "
    )
    assert cpu("inventory archive Q0001 --reason lost") == (
        "Archived Q0001: Lost, stolen, or destroyed\nCounted as a loss: USD 6.60\n"
    )
    assert cpu("inventory bring-back Q0001") == f"{back}  {refund}"  # whatever the reason was


def test_sending_an_item_back_can_cost_something(cpu):
    cpu("inventory set-costs Q0001 --tax 0 --inbound-shipping 0")
    cpu("inventory archive Q0001 --reason sent_back --refund 0 --return-shipping 12.50")
    assert "Cost so far: USD 92.50" in cpu("inventory costs Q0001")
    assert cpu("inventory bring-back Q0001").endswith(
        "Void what no longer applies:\n"
        "  E000001 | 2026-12-15 | Other cost | USD 12.50 | Sending it back to the seller\n"
    )


@pytest.mark.parametrize(
    ("command", "message"),
    [
        ("archive Q0001 --reason broken", "archive reason must be one of: kept, disposed,"),
        ("archive Q0009 --reason kept", "inventory item Q0009 was not found"),
        (
            "archive Q0001 --reason lost --date 2026-11-30",
            "Q0001 cannot have left your stock on 2026-11-30, because you bought it on 2026-12-01",
        ),
        ("bring-back Q0001", "Q0001 is acquired, not archived"),
        ("undo Q0001 1", "this history entry is not an edit that can be undone"),
        ("undo Q0001 99", "history event 99 was not found"),
        ("history Q0009", "inventory item Q0009 was not found"),
    ],
)
def test_a_step_that_makes_no_sense_changes_nothing(cpu, command, message):
    assert cpu.refused(f"inventory {command}").startswith(message)


def test_a_number_of_another_item_is_refused_by_name(flipper):
    flipper("inventory add --title First")
    flipper("inventory add --title Second")
    flipper("inventory update Q0001 --marketplace eBay --marketplace-sku SKU-1")

    # Without a marketplace, a SKU or the number of a listing is one on eBay.
    for marketplace in ("--marketplace ebay ", ""):
        refusal = flipper.refused(f"inventory update Q0002 {marketplace}--marketplace-sku SKU-1")
        assert refusal == "the SKU SKU-1 already belongs to Q0001"
    refusal = flipper.refused("inventory add --title Third --marketplace-sku SKU-1")
    assert refusal == "the SKU SKU-1 already belongs to Q0001"


def test_a_link_without_a_marketplace_is_one_to_ebay(flipper):
    flipper("inventory add --title First --marketplace-item-id 123456789012")
    assert flipper.store.get("Q0001").marketplace == "eBay"
    flipper("inventory add --title Second")
    flipper("inventory update Q0002 --marketplace-sku Q0002")
    assert flipper.store.get("Q0002").marketplace == "eBay"

    refusal = flipper.refused("inventory update Q0002 --marketplace=")
    assert refusal == "clear the listing ID and the SKU too, or name their marketplace"
    flipper("inventory update Q0002 --marketplace= --marketplace-sku=")
    assert flipper.store.get("Q0002").marketplace is None


# History


def test_the_history_shows_what_an_edit_replaced_and_undo_puts_it_back(cpu):
    cpu("inventory describe Q0001 --set condition=used_tested cores=6")
    cpu("inventory set-costs Q0001 --price 75")
    assert cpu("inventory history Q0001") == (
        "Q0001: Core i5-12400F\n"
        f"3 | {TODAY} 15:00 UTC | Edited purchase price | can be undone\n"
        "    Purchase price: USD 80.00 -> USD 75.00\n"
        f"2 | {TODAY} 15:00 UTC | Edited condition, cores | can be undone\n"
        "    Condition: Used, not tested -> Used, tested working\n"
        "    Cores: not recorded -> 6\n"
        f"1 | {TODAY} 15:00 UTC | Added to inventory\n"
    )
    assert "    Purchase price: USD 75.00 -> USD 80.00\n" in cpu("inventory undo Q0001 3")
    assert cpu.store.get("Q0001").cost_basis.purchase_price == Decimal("80.00")
    # The edit is still in the history, and cannot be undone twice.
    assert cpu.refused("inventory undo Q0001 3") == "this edit was already undone"


def test_the_history_uses_the_words_and_units_that_each_edit_had(cpu):
    def replaced(command):
        """Run a command, and return the lines below the newest entry."""
        cpu(command)
        below = cpu("inventory history Q0001").splitlines()[2:]
        return [text.strip() for text in takewhile(lambda text: text.startswith(" "), below)]

    # A computer and a graphics card have their own words for memory.
    cpu("inventory describe Q0001 --set category=computer memory_gb=16")
    assert replaced("inventory describe Q0001 --set category=gpu memory_gb=8") == [
        "Category: Complete computer -> Graphics card (GPU)",
        "Video memory: 16 GB -> 8 GB",
    ]
    assert "    Memory: not recorded -> 16 GB\n" in cpu("inventory history Q0001")
    assert replaced("inventory travel Q0001 --fuel 3.10 --minutes 0") == [
        "Fuel: not recorded -> USD 3.10",
        "Minutes: not recorded -> 0",
    ]
    # These amounts are euros, which only the summary of the entry says.
    cpu("comparables add Q0001 --asking 1240 --currency EUR --adjust-percent -10")
    assert replaced("comparables update M000001 --sold 1200 --adjust-percent 2.5") == [
        "Kind of price: asking price -> sold price",
        "Price: 1,240.00 -> 1,200.00",
        "Adjusted by percent: -10% -> 2.5%",
    ]
    cpu("listings add Q0001 --marketplace ebay --asking-price 99")
    assert replaced("listings edit L000001 --buyer-shipping 0 --url https://example.com/1") == [
        "Link: not recorded -> https://example.com/1",
        "Shipping the buyer pays: not recorded -> USD 0.00",
    ]


# Showing


def test_show_adds_what_is_known_below_the_lines_it_always_had(cpu):
    cpu(
        "inventory describe Q0001 --set warranty_status=active warranty_expires_on=2027-02-01 "
        "condition=used_tested"
    )
    cpu("inventory set-costs Q0001 --tax 6.60")
    cpu('inventory expense add Q0001 --category supplies --amount 2.40 --note "thermal paste"')
    cpu("listings add Q0001 --marketplace ebay --asking-price 110 --date 2026-12-10")
    cpu("offers add Q0001 --amount 95")
    cpu("inventory value Q0001 --set 105 --low 95")

    above, _, added = cpu("inventory show Q0001").partition("  SKU/custom label: none\n")
    assert above.startswith("Q0001: Core i5-12400F\nAcquisition\n  Source: Local sale\n")
    assert added == (
        "Costs\n"
        "  Cost so far: USD 89.00\n"
        "  Still unknown: shipping to you\n"
        "Details\n"
        "  Category: Processor (CPU)\n"
        "  Condition: Used, tested working\n"
        "  Warranty: Under warranty until 2027-02-01, 48 days left.\n"
        "Listings and offers\n"
        "  L000001 | Q0001 | eBay | USD 110.00 | since 2026-12-10 (5 days)\n"
        f"  O000001 | Q0001 | eBay | USD 95.00 | received {TODAY} | open\n"
        "Estimated value\n"
        f"  USD 105.00 | {TODAY} | Your own judgment | at least USD 95.00\n"
    )


def test_show_names_the_days_that_were_entered_and_no_time_of_day(cpu):
    """Flipper stores a day as its noon, which is no time that anybody named."""
    cpu("listings add Q0001 --marketplace ebay --asking-price 120 --date 2026-12-03")
    cpu("sales record Q0001 --marketplace ebay --price 120 --buyer-shipping 0 --date 2026-12-10")
    shown = cpu("inventory show Q0001")
    assert "  Listed on: 2026-12-03\n  Sold on: 2026-12-10\n" in shown
    assert "12:00" not in shown


def test_show_names_costs_that_are_recorded_while_the_price_is_unknown(flipper):
    flipper('inventory add --title "Mystery box"')
    assert "Costs\n" not in flipper("inventory show Q0001")
    flipper("inventory expense add Q0001 --category repair --amount 12.50")
    assert flipper("inventory show Q0001").endswith(
        "Costs\n"
        "  Cost so far: unknown\n"
        "  Known without the purchase price: USD 12.50\n"
        "  Still unknown: purchase price\n"
    )


def test_an_item_names_its_sales_and_what_they_earned(cpu):
    cpu("sales record Q0001 --marketplace ebay --price 120 --buyer-shipping 0 --date 2026-12-05")
    assert cpu("inventory show Q0001").endswith(
        "Sales\n"
        "  S000001 | eBay | USD 120.00 | 2026-12-05 | provisional profit: at most USD 40.00\n"
    )
    cpu("sales costs S000001 --fees 16 --shipping-cost 4 --nothing-else")
    cpu("sales return S000001 --date 2026-12-08 --refund 120 --fee-credit 15 --return-shipping 6")
    cpu(
        "sales record Q0001 --marketplace local --price 70 --buyer-shipping 0 --date 2026-12-10 "
        "--fees 0 --shipping-cost 0 --nothing-else"
    )
    assert cpu("inventory show Q0001").endswith(
        "Sales\n"
        "  S000001 | eBay | USD 120.00 | 2026-12-05 | returned 2026-12-08 | "
        "realized loss: USD 11.00\n"
        "  S000002 | Local sale | USD 70.00 | 2026-12-10 | realized loss: USD 10.00\n"
        "  Over both sales: realized loss: USD 21.00\n"
    )


@pytest.mark.parametrize(
    "command",
    [
        "inventory list",
        "inventory show Q0002",
        "inventory history Q0002",
        "inventory set-costs Q0002 --price 5",
        "inventory listing-text Q0002 plain",
        'prospects add --title "Fan \N{BLACK STAR} 120 mm" --asking-price 5 --source local',
    ],
)
def test_a_title_that_redirected_output_cannot_show_does_not_stop_a_command(
    cpu, monkeypatch, command
):
    cpu('inventory add --title "Fan \N{BLACK STAR} 120 mm"')
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")
    redirected = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr("sys.stdout", redirected)
    status, _, _ = cpu.run(command)
    redirected.flush()
    assert status == 0
    assert rb"Fan \u2605 120 mm" in redirected.buffer.getvalue()
