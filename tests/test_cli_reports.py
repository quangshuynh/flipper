"""Reports on the whole business, and the check of the books."""

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from tests.command_line import TODAY, CommandLine


@pytest.fixture
def flipper(tmp_path, capsys, monkeypatch):
    return CommandLine(tmp_path / "inventory.db", capsys, monkeypatch)


@pytest.fixture
def fan(flipper):
    flipper(
        'inventory add --title "Case fan" --source "Local shop" --acquired-at 2026-12-01 --cost 10'
    )
    return flipper


@pytest.fixture
def busy(flipper):
    """One sale of every kind: final, provisional, without a purchase price, and returned."""
    flipper('inventory add --title "Case fan" --cost 10 --acquired-at 2026-11-01')
    flipper('inventory add --title "Memory" --cost 20 --tax 1 --acquired-at 2026-11-05')
    flipper('inventory add --title "Mystery box"')
    flipper('inventory add --title "Case" --cost 40 --acquired-at 2026-12-01')
    flipper('inventory add --title "Mainboard" --cost 1200 --acquired-at 2026-12-02')
    known = "--fees 0 --shipping-cost 0 --nothing-else"
    for command in (
        "Q0001 --marketplace ebay --price 30 --buyer-shipping 5 --date 2026-12-10 --fees 4 "
        "--shipping-cost 6 --nothing-else",
        "Q0002 --marketplace mercari --price 45 --buyer-shipping 0 --date 2026-12-12 --fees 4.50",
        f"Q0003 --marketplace local --price 60 --buyer-shipping 0 --date 2026-12-12 {known}",
        "Q0004 --marketplace local --price 90 --buyer-shipping 0 --date 2026-12-13",
    ):
        flipper(f"sales record {command}")
    flipper("sales return S000004")
    return flipper


def test_the_summary_adds_up_one_kind_of_result_at_a_time(busy):
    assert busy("reports summary") == (
        "Reseller Business Summary\n"
        f"Stock on {TODAY}\n"
        "  In stock: 2 items, 0 of them listed\n"
        "  Cost so far: USD 1,240.00\n"
        "  Average cost: USD 620.00\n"
        "  Oldest item: Q0004, in stock for 14 days\n"
        "  No longer in stock: 3 sold, 0 archived\n"
        "Sales: 4\n"
        "  Realized: 1 sale, every cost is known\n"
        "    Revenue: USD 35.00\n"
        "    Item costs: USD 10.00\n"
        "    Selling costs: USD 10.00\n"
        "    Profit: USD 15.00, a margin of 42.9%\n"
        "  Provisional: 1 sale, some cost is still unknown\n"
        "    Revenue: USD 45.00\n"
        "    Item costs: USD 21.00 so far\n"
        "    Selling costs: USD 4.50 so far\n"
        "    Profit: at most USD 19.50, a margin of at most 43.3%\n"
        "  Without a result: 2 sales, the purchase price or the refund is unknown\n"
        "    Revenue: USD 150.00\n"
        "    Item costs: unknown\n"
        "    Selling costs: unknown\n"
        "  Returned: 1 sale, counted in the revenue. A refund is a selling cost.\n"
        "  No result until the refund is entered: S000004\n"
        "  Days until sold: 38 on average, 38 median (2 sales)\n"
    )


def test_what_came_back_is_named_beside_what_selling_cost(fan):
    sale = "--marketplace ebay --price 100 --buyer-shipping 0 --fees 13 --shipping-cost 5"
    fan(f"sales record Q0001 {sale} --nothing-else")
    fan("sales return S000001 --refund 100 --fee-credit 13 --return-shipping 0")
    assert (
        "  Realized: 1 sale, every cost is known\n"
        "    Revenue: USD 100.00\n"
        "    Item costs: USD 0.00\n"
        "    Selling costs: USD 118.00, and USD 13.00 credited back\n"
        "    Loss: USD 5.00, a margin of -5.0%\n"
        "  Returned: 1 sale, "
    ) in fan("reports summary")
    assert "\n  selling costs: USD 105.00 | realized loss: USD 5.00 | " in fan("reports sales")
    assert "the refund" not in fan("reports summary") + fan("reports monthly")


def test_the_summary_of_some_days_says_that_the_stock_is_that_of_today(busy):
    output = busy("reports summary --from 2026-12-10 --to 2026-12-11")
    assert f"Stock on {TODAY}, whatever dates were chosen\n" in output
    assert "\nSales from 2026-12-10 to 2026-12-11: 1\n  Realized: 1 sale, " in output
    assert "Provisional" not in output
    assert busy("reports summary --from 2026-12-14").endswith("\nSales since 2026-12-14: none\n")


def test_a_loss_is_a_loss_in_the_summary(fan):
    fan(
        "sales record Q0001 --marketplace local --price 8 --buyer-shipping 0 --fees 0 "
        "--shipping-cost 1 --nothing-else"
    )
    assert "    Loss: USD 3.00, a margin of -37.5%\n" in fan("reports summary")
    assert " | realized loss: USD 3.00 | margin: -37.5%\n" in fan("reports sales")


def test_money_in_another_currency_is_never_added_to_dollars(fan):
    fan.set_clock("2026-12-10T15:00:00Z")
    fan("inventory value Q0001 --set 30 --date 2026-12-10")
    fan.set_clock(f"{TODAY}T15:00:00Z")
    fan.store.import_sale(
        inventory_id="Q0001",
        marketplace="eBay",
        external_order_id="10-20",
        external_line_item_id="1",
        marketplace_sku="Q0001",
        quantity=1,
        gross_amount=Decimal("1210.00"),
        item_revenue=Decimal("1200.00"),
        buyer_shipping=Decimal("10.00"),
        marketplace_tax=None,
        currency="EUR",
        sold_at=datetime(2026, 12, 14, tzinfo=timezone.utc),
    )
    fan("sales add-cost S000001 --type marketplace_fee --amount 5")
    assert (
        "Sales: 1\n"
        "  Without a result: 1 sale in EUR, which Flipper does not convert\n"
        "    Revenue: EUR 1,210.00\n"
        "    Item costs: USD 10.00\n"
        "    Selling costs: EUR 5.00 so far\n"
    ) in fan("reports summary")
    listed = fan("reports sales")
    assert "revenue: EUR 1,210.00 | item cost: USD 10.00\n" in listed
    assert "profit: unknown, because Flipper converts no currency\n" in listed
    assert "margin" not in listed
    assert (
        "Q0001 | estimated resale: USD 30.00 | actual gross: EUR 1,210.00 | "
        "resale error: unknown, because Flipper converts no currency\n"
        "  Your own judgment, 2026-12-10\n"
        "Comparable sales: 0\n"
        "Average absolute resale error: unknown\n"
    ) in fan("reports valuation")
    assert "2026-12 | 1 sold | revenue: EUR 1,210.00 | profit: unknown (1 sale)\n" in fan(
        "reports monthly"
    )
    fan('inventory add --title "Second fan" --cost 10 --acquired-at 2026-12-01')
    known = "--buyer-shipping 0 --fees 0 --shipping-cost 0 --nothing-else"
    fan(f"sales record Q0002 --marketplace local --price 30 --date 2026-12-10 {known}")
    months = fan("reports monthly")
    assert "2026-12 | 2 sold | revenue: USD 30.00 and EUR 1,210.00 | realized profit: " in months
    assert "All time | 2 sold | revenue: USD 30.00 and EUR 1,210.00 | realized profit: " in months


def test_every_sale_is_listed_with_what_it_earned(busy):
    assert busy("reports sales --to 2026-12-12") == (
        "Sales Report until 2026-12-12\n"
        "S000001 | Q0001 | eBay | 2026-12-10 | revenue: USD 35.00 | item cost: USD 10.00\n"
        "  selling costs: USD 10.00 | realized profit: USD 15.00 | margin: 42.9%\n"
        "S000002 | Q0002 | Mercari | 2026-12-12 | revenue: USD 45.00 | "
        "item cost: USD 21.00 so far\n"
        "  selling costs: USD 4.50 so far | provisional profit: at most USD 19.50 | "
        "margin: at most 43.3%\n"
        "  still unknown: shipping to you, shipping you paid, refunds, other costs and\n"
        "    credits\n"
        "S000003 | Q0003 | Local sale | 2026-12-12 | revenue: USD 60.00 | item cost: unknown\n"
        "  selling costs: USD 0.00 | profit: unknown\n"
        "  still unknown: purchase price\n"
    )
    assert busy("reports sales --from 2026-12-13") == (
        "Sales Report since 2026-12-13\n"
        "S000004 | Q0004 | Local sale | 2026-12-13 | revenue: USD 90.00 | "
        "item cost: not counted, it came back\n"
        "  selling costs: unknown | profit: unknown until the refund is entered\n"
        "  still unknown: marketplace fees, shipping you paid, refunds, other costs and\n"
        "    credits\n"
    )
    assert busy("reports sales --from 2026-12-14") == (
        "Sales Report since 2026-12-14\nNo sales found.\n"
    )


def test_every_item_is_listed_and_the_ones_without_a_date_are_counted(busy):
    assert busy("reports inventory --from 2026-12-02") == (
        "Inventory Report since 2026-12-02\n"
        "Q0005 | acquired | cost: USD 1,200.00 | marketplace: none | SKU: none | Mainboard\n"
        "  acquired: 2026-12-02 | listed: none | sold: none | days held: 13 | sale: none\n"
        "Left out: 1 item without a purchase date\n"
    )
    everything = busy("reports inventory")
    assert (
        "Q0003 | sold | cost: unknown | marketplace: none | SKU: none | Mystery box\n"
        "  acquired: unknown | listed: none | sold: 2026-12-12 | days held: unknown | "
        "sale: S000003\n"
    ) in everything
    assert "Left out" not in everything


def test_the_months_name_a_return_whose_refund_is_unknown(busy):
    months = busy("reports monthly")
    assert (
        "| provisional profit: at most USD 19.50 (1 sale) | profit: unknown (2 sales) |" in months
    )
    assert months.endswith("No result until the refund is entered: S000004\n")
    busy("sales costs S000004 --refund 90")
    months = busy("reports monthly")
    assert (
        "| provisional profit: at most USD 19.50 (2 sales) | profit: unknown (1 sale) |" in months
    )
    assert "the refund" not in months and "make it better" not in months
    # Only fees that are recorded can come back.
    busy("sales add-cost S000004 --type marketplace_fee --amount 9")
    months = busy("reports monthly")
    assert "| provisional profit: USD 10.50 so far (2 sales) |" in months
    assert months.endswith(
        "Provisional means that a cost is still unknown, which can only make it worse.\n"
        "  After a return, fees that come back can also make it better.\n"
    )


def test_an_average_says_when_a_cost_in_it_is_not_complete(fan):
    assert "  Average cost: USD 10.00\n" in fan("reports summary")
    fan("inventory set-costs Q0001 --tax 1")
    summary = fan("reports summary")
    assert "  other costs unknown: 1 item\n  Average cost: USD 11.00 so far\n" in summary
    fan("inventory archive Q0001 --reason lost")
    fan('inventory add --title "Another fan" --cost 7')
    assert "  Average cost: USD 7.00\n" in fan("reports summary")


def test_the_months_name_a_loss_whose_cost_is_not_complete(fan):
    fan("inventory set-costs Q0001 --tax 1")
    fan("inventory archive Q0001 --reason lost")
    months = fan("reports monthly")
    assert "| provisional loss: at least USD 11.00 (1 write-off)\n" in months
    assert "realized result" not in months and "written off:" not in months
    assert months.endswith("Written off with a cost still unknown: Q0001\n")
    fan("inventory set-costs Q0001 --inbound-shipping 0")
    months = fan("reports monthly")
    assert "| written off: USD 11.00 (1 item) | realized result: USD -11.00\n" in months
    assert "Written off with" not in months and "Provisional means" not in months


def test_the_summary_names_what_was_lost_without_a_sale(fan):
    fan('inventory add --title "Old fan" --cost 7 --acquired-at 2026-11-01')
    fan('inventory add --title "Third fan" --cost 9 --tax 1 --acquired-at 2026-11-01')
    fan('inventory add --title "Box of fans"')
    assert "ritten off" not in fan("reports summary")
    known = "--buyer-shipping 0 --fees 0 --shipping-cost 0 --nothing-else"
    fan(f"sales record Q0001 --marketplace local --price 30 --date 2026-12-10 {known}")
    fan("inventory archive Q0002 --reason lost --date 2026-11-30")
    fan("inventory archive Q0003 --reason lost --date 2026-12-01")
    fan("inventory archive Q0004 --reason disposed --date 2026-12-02")
    assert fan("reports summary").endswith(
        "Written off: 3 items\n"
        "  Loss: USD 7.00 (1 item)\n"
        "  Loss: at least USD 10.00 (1 item), some cost is still unknown\n"
        "  Loss: unknown (1 item)\n"
        "Realized result: USD 13.00, sales and write-offs together\n"
    )
    # The dates choose what was written off as they choose the sales.
    assert fan("reports summary --from 2026-12-02").endswith(
        "Written off since 2026-12-02: 1 item\n  Loss: unknown (1 item)\n"
    )
    november = fan("reports summary --from 2026-11-30 --to 2026-11-30")
    assert november.endswith(
        "Sales from 2026-11-30 to 2026-11-30: none\n"
        "Written off from 2026-11-30 to 2026-11-30: 1 item\n"
        "  Loss: USD 7.00 (1 item)\n"
        "Realized result: USD -7.00, sales and write-offs together\n"
    )


def test_a_refund_above_the_cost_is_a_gain(fan):
    fan("inventory archive Q0001 --reason sent_back --refund 12.50")
    assert "Written off: 1 item\n  Gained on refunds: USD 2.50 (1 item)\n" in fan("reports summary")
    months = fan("reports monthly")
    assert "| gained on refunds: USD 2.50 (1 item) | realized result: USD 2.50\n" in months


@pytest.mark.parametrize("report", ["portfolio", "monthly"])
def test_what_was_archived_without_a_loss_is_named(fan, report):
    fan('inventory add --title "Whole computer" --cost 300 --tax 5')
    fan('inventory add --title "Mystery box"')
    fan("inventory archive Q0001 --reason kept")
    assert (
        "Archived without a loss, so in no result:\n  Kept for my own use: USD 10.00 (1 item)\n"
    ) in fan(f"reports {report}")
    fan("inventory archive Q0002 --reason split")
    fan("inventory archive Q0003 --reason kept")
    assert (
        "Archived without a loss, so in no result:\n"
        "  Kept for my own use: USD 10.00 so far (2 items)\n"
        "  Split into other items: USD 305.00 so far (1 item)\n"
    ) in fan(f"reports {report}")
    assert "Archived without" not in fan("reports summary")


def test_the_months_say_that_their_revenue_leaves_out_what_came_back(flipper):
    flipper('inventory add --title "Case fan" --acquired-at 2026-11-01 --cost 10')
    flipper("sales record Q0001 --marketplace ebay --price 30 --buyer-shipping 0 --date 2026-11-10")
    assert "came back" not in flipper("reports monthly")
    flipper("sales return S000001 --refund 30")
    # "All time" is in every list, so the return is too, however few months there are.
    months = flipper("reports monthly --months 1")
    assert months.startswith("2026-12 | 0 sold\nAll time | 0 sold | provisional profit: ")
    assert " | 1 returned\nRevenue leaves out sales that came back.\n" in months
    flipper("sales cancel-return R000001")
    assert "came back" not in flipper("reports monthly")


def test_more_than_one_year_has_a_line_for_each(flipper):
    known = "--marketplace local --buyer-shipping 0 --fees 0 --shipping-cost 0 --nothing-else"
    sold = (("2025-12-31", 30), ("2026-01-01", 25), ("2026-12-01", 40))
    for number, (day, price) in enumerate(sold, start=1):
        flipper('inventory add --title "Fan" --acquired-at 2025-01-01 --cost 10')
        flipper(f"sales record Q000{number} --price {price} --date {day} {known}")
    lines = flipper("reports monthly --months 1").splitlines()
    assert [text.partition(" | ")[0] for text in lines[:4]] == [
        "2026-12",
        "2025",
        "2026",
        "All time",
    ]
    assert lines[1] == ("2025 | 1 sold | revenue: USD 30.00 | realized profit: USD 20.00 (1 sale)")
    assert lines[2].startswith("2026 | 2 sold | revenue: USD 65.00 | realized profit: USD 45.00")


@pytest.mark.parametrize("report", ["summary", "inventory", "sales"])
def test_a_report_answers_a_wrong_day_with_a_sentence(fan, report):
    must = "must be a date such as 2026-09-01"
    assert fan.refused(f"reports {report} --from yesterday") == f"--from {must}"
    assert fan.refused(f"reports {report} --to 2026-13-01") == f"--to {must}"
    assert fan.refused(f"reports {report} --from 2026-12-02 --to 2026-12-01") == (
        "report start date must be on or before end date"
    )


def test_the_portfolio_counts_what_it_cannot_add_up(fan):
    fan('inventory add --title "Free cable" --cost 0 --tax 0')
    fan('inventory add --title "Mystery box"')
    fan("listings add Q0001 --marketplace ebay --asking-price 20")
    fan("inventory value Q0001 --set 18 --date 2026-08-01")
    fan("inventory value Q0003 --set 5")
    assert fan("reports portfolio") == (
        f"Stock on {TODAY}\n"
        "In stock: 3 items, 1 of them listed\n"
        "Cost so far: USD 10.00\n"
        "  not counted: 1 item without a purchase price\n"
        "  other costs unknown: 1 item\n"
        "Estimated value: USD 23.00\n"
        "  not counted: 1 item without a value\n"
        "  older than 90 days: 1 value\n"
        "Unrealized profit: USD 8.00\n"
        "  1 item with a price and a value: worth USD 18.00, cost USD 10.00\n"
        "  an estimate before selling costs, not income\n"
        "Average days held: 14\n"
        "  not counted: 2 items without a purchase date\n"
    )


def test_an_unknown_cost_makes_the_unrealized_result_a_limit(fan):
    fan("inventory value Q0001 --set 18")
    assert "\nUnrealized profit: USD 8.00\n" in fan("reports portfolio")
    fan("inventory set-costs Q0001 --tax 1")
    portfolio = fan("reports portfolio")
    assert "\nUnrealized profit: at most USD 7.00\n" in portfolio
    assert "\nAverage days held without a listing: 14\n" in portfolio
    fan("inventory value Q0001 --set 4")
    assert "\nUnrealized loss: at least USD 7.00\n" in fan("reports portfolio")
    fan("listings add Q0001 --marketplace ebay --asking-price 20")
    assert "without a listing" not in fan("reports portfolio")


def test_every_estimate_says_where_it_came_from_and_how_close_it_was(fan):
    fan.set_clock(f"{TODAY}T11:00:00Z")  # the day of a sale ends at midnight wherever this runs
    assert "\nNo sold item had an estimate from before its sale yet" in fan("reports valuation")
    fan("inventory value Q0001 --set 30")
    fan("sales record Q0001 --marketplace local --price 28 --buyer-shipping 0")
    fan('inventory add --title "Computer" --acquired-at 2026-12-01 --cost 500')
    fan(
        "inventory attach-valuation Q0002 --market-value 720 --estimated-resale 700 "
        "--asking-price 500 --ideal-buy-price 480 --estimated-profit 200 --deal-score 60"
    )
    saved = fan("inventory valuation Q0002").splitlines()[0][-20:-10]
    assert fan("reports valuation") == (
        "Valuation Accuracy Report\n"
        "Q0001 | estimated resale: USD 30.00 | actual gross: USD 28.00 | resale error: USD -2.00\n"
        f"  Your own judgment, {TODAY} | provisional profit: at most USD 18.00\n"
        "Q0002 | estimated resale: USD 700.00 | not sold yet\n"
        f"  From its analysis, {saved}\n"
        "Comparable sales: 1\n"
        "Average absolute resale error: USD 2.00\n"
    )


def test_half_a_day_is_rounded_like_on_the_page(flipper):
    for number, day in (("Q0001", "2026-12-06"), ("Q0002", "2026-12-03")):
        flipper(f"inventory add --title Fan --acquired-at {day} --cost 10")
        flipper(f"listings add {number} --marketplace ebay --asking-price 20 --date {day}")
    assert "\nAverage days held: 11\n" in flipper("reports portfolio")
    assert "\n  Average days listed: 11\n" in flipper("reports summary")
    sale = "--marketplace local --price 30 --buyer-shipping 0"
    flipper(f"sales record Q0001 {sale} --date 2026-12-08")
    flipper(f"sales record Q0002 {sale} --date 2026-12-06")
    assert "\nDays until sold: 3 on average, 3 median (2 sales)\n" in flipper("reports monthly")


def test_an_empty_business_has_no_figures(flipper):
    assert flipper("reports portfolio") == (
        f"Stock on {TODAY}\nIn stock: 0 items, 0 of them listed\n"
    )
    assert flipper("reports monthly") == "No sales and no write-offs recorded.\n"
    assert flipper("reports summary") == (
        "Reseller Business Summary\n"
        f"Stock on {TODAY}\n"
        "  In stock: 0 items, 0 of them listed\n"
        "  No longer in stock: 0 sold, 0 archived\n"
        "Sales: none\n"
    )
    assert flipper("reports sales") == "Sales Report\nNo sales found.\n"
    assert flipper("reports inventory") == "Inventory Report\nNo inventory items found.\n"


def test_months_keep_realized_and_provisional_profit_apart(flipper):
    for number in range(1, 6):
        flipper(f'inventory add --title "Part {number}" --acquired-at 2026-09-01 --cost 10')
    flipper('inventory add --title "Part 6"')
    everything = "--buyer-shipping 0 --marketplace local --fees 0 --shipping-cost 0 --nothing-else"
    flipper(f"sales record Q0001 --price 30 --date 2026-10-31 {everything}")
    flipper(f"sales record Q0002 --price 25 --date 2026-12-01 {everything}")
    flipper("sales record Q0003 --price 40 --buyer-shipping 0 --marketplace ebay --date 2026-12-02")
    flipper(f"sales record Q0004 --price 15 --date 2026-12-03 {everything}")
    flipper("sales return S000004 --refund 15 --return-shipping 4 --fee-credit 0")
    flipper("inventory archive Q0005 --reason lost")
    flipper("inventory archive Q0006 --reason disposed")

    december = (
        "2 sold | revenue: USD 65.00 | realized profit: USD 11.00 (2 sales) | "
        "provisional profit: at most USD 30.00 (1 sale) | 1 returned | "
        "written off: USD 10.00 (1 item) | written off: unknown (1 item) | "
        "realized result: USD 1.00\n"
    )
    output = flipper("reports monthly --months 2")
    assert output.startswith(f"2026-11 | 0 sold\n2026-12 | {december}")
    assert (
        "\nAll time | 3 sold | revenue: USD 95.00 | realized profit: USD 31.00 (3 sales) | "
    ) in output
    assert "\nDays until sold: " in output
    assert output.endswith(
        "Provisional means that a cost is still unknown, which can only make it worse.\n"
    )
    assert flipper("reports monthly").startswith("2026-10 | 1 sold | revenue: USD 30.00 | realized")
    assert flipper.refused("reports monthly --months 0") == "--months must be 1 or more"


def test_the_check_of_the_books_fails_when_records_contradict_each_other(fan):
    fan("sales record Q0001 --price 30 --buyer-shipping 0 --marketplace local --fees 1")
    assert fan("reports check") == "Checked 1 item, 1 sale, 1 selling cost: no problems\n"

    damage(fan, "UPDATE inventory_items SET status = 'acquired', sold_at = NULL")
    status, output, error = fan.run("reports check")
    assert (status, error) == (1, "")
    assert output.startswith("Problem: Q0001 is acquired, but sale S000001 still counts.")
    assert output.endswith("Checked 1 item, 1 sale, 1 selling cost: 1 problem\n")


def damage(flipper, statement):
    """Change the records in a way that Flipper itself never would."""
    with closing(sqlite3.connect(flipper.database)) as connection:
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute(statement)
        connection.commit()


@pytest.mark.parametrize("report", ["summary", "sales", "portfolio", "monthly", "valuation"])
def test_a_report_on_a_damaged_record_names_the_command_that_finds_it(fan, report):
    fan("sales record Q0001 --price 30 --buyer-shipping 0 --marketplace local --fees 1")
    damage(fan, "UPDATE sales SET gross_amount_scale = 9e99")
    status, output, error = fan.run(f"reports {report}")
    assert (status, output) == (1, "")
    assert error.startswith("Error: a record cannot be read (")
    assert error.endswith("; to look for a damaged one: reports check\n")


def test_a_table_with_a_damaged_record_is_not_exported(fan):
    fan("sales record Q0001 --price 30 --buyer-shipping 0 --marketplace local --fees 1")
    damage(fan, "UPDATE sales SET gross_amount_scale = 9e99")
    status, output, error = fan.run("reports export sales")
    assert (status, output) == (1, "")
    assert error == "Error: export failed: a recorded amount is not a number\n"


def test_a_finding_about_no_single_record_reads_as_a_sentence(fan):
    damage(fan, "UPDATE inventory_id_sequence SET last_value = 0")
    status, output, _ = fan.run("reports check")
    assert status == 1
    assert output.startswith("Problem: The counter for inventory ids is at 0, below the highest")


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE inventory_items SET acquisition_cost_cents = 'much'",
        "UPDATE sale_costs SET amount_minor = 'much'",
        "UPDATE sales SET gross_amount_scale = 9e99",
    ],
)
def test_records_that_cannot_be_read_end_the_check_with_a_sentence(fan, statement):
    fan("sales record Q0001 --price 30 --buyer-shipping 0 --marketplace local --fees 1")
    damage(fan, statement)
    status, output, error = fan.run("reports check")
    assert (status, output) == (1, "")
    assert error.startswith("Error: the check did not finish, because something in the database ")
    assert error.endswith("go back to your newest backup\n")
