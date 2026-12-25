"""Commands for sales: recording one, what selling it cost, returns, and corrections."""

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from sales.corrections import SaleCorrections
from tests.command_line import TODAY, CommandLine

SOLD = "--marketplace ebay --price 200 --buyer-shipping 0"
NOTHING_KNOWN = (
    "Still unknown: marketplace fees, shipping you paid, refunds, other costs and\n"
    "  credits (sales costs S000001)\n"
)


@pytest.fixture
def flipper(tmp_path, capsys, monkeypatch):
    return CommandLine(tmp_path / "inventory.db", capsys, monkeypatch)


@pytest.fixture
def item(flipper):
    flipper('inventory add --title "RTX 3070" --source Shop --acquired-at 2026-12-01 --cost 150')
    return flipper


@pytest.fixture
def sold(item):
    item(f"sales record Q0001 {SOLD}")
    return item


@pytest.fixture
def listed(item):
    """An item on two marketplaces."""
    item("listings add Q0001 --marketplace ebay --asking-price 249 --buyer-shipping 12")
    item("listings add Q0001 --marketplace facebook --asking-price 240 --date 2026-12-10")
    return item


def import_sale(store, *, currency="USD"):
    """Record a sale the way the eBay import does."""
    store.import_sale(
        inventory_id="Q0001",
        marketplace="eBay",
        external_order_id="10-20",
        external_line_item_id="1",
        marketplace_sku="Q0001",
        quantity=1,
        gross_amount=Decimal("210.00"),
        item_revenue=Decimal("200.00"),
        buyer_shipping=Decimal("10.00"),
        marketplace_tax=Decimal("16.80"),
        currency=currency,
        sold_at=datetime(2026, 12, 14, tzinfo=timezone.utc),
    )


# Recording a sale


def test_a_sale_with_unknown_costs_stays_provisional_until_they_are_known(item):
    assert item(
        "sales record Q0001 --marketplace local --price 200 --buyer-shipping 0 --note cash"
    ) == (
        f"Recorded S000001 | Q0001 | Local sale | USD 200.00 | {TODAY}\n"
        "Provisional profit: at most USD 50.00\n"
        f"{NOTHING_KNOWN}"
    )
    assert "  Note: cash\n" in item("sales show S000001")

    for category in ("fees", "shipping", "refunds", "adjustments"):
        confirmed = item(f"sales confirm S000001 --category {category}")
    assert confirmed == (
        "Confirmed for S000001: other costs and credits\nRealized profit: USD 50.00\n"
    )
    assert item("sales edit S000001 --price 210 --date 2026-12-14") == (
        "S000001 | Q0001 | Local sale | USD 210.00 | 2026-12-14\nRealized profit: USD 60.00\n"
    )


def test_a_sale_of_an_item_without_a_price_has_no_profit(flipper):
    flipper('inventory add --title "Mystery box"')
    output = flipper(f"sales record Q0001 {SOLD} --fees 0 --shipping-cost 0 --nothing-else")
    assert output.endswith(
        "Profit: unknown\nStill unknown: purchase price (inventory set-costs Q0001)\n"
    )
    assert "Realized" not in flipper("sales show S000001")


def test_an_unknown_cost_of_the_item_keeps_its_sale_provisional(item):
    item("inventory set-costs Q0001 --tax 12")
    output = item(f"sales record Q0001 {SOLD} --fees 0 --shipping-cost 0 --nothing-else")
    assert output.endswith(
        "Provisional profit: at most USD 38.00\n"
        "Still unknown: shipping to you (inventory set-costs Q0001)\n"
    )
    assert "  Shipping to you: unknown\n" in item("sales show S000001")


def test_a_trip_without_every_amount_keeps_the_sale_provisional(item):
    item("inventory travel Q0001 --fuel 3.10")
    item("inventory set-costs Q0001 --tax 12")
    output = item(f"sales record Q0001 {SOLD} --fees 0 --shipping-cost 0 --nothing-else")
    assert output.endswith(
        "Provisional profit: at most USD 34.90\n"
        "Still unknown: shipping to you (inventory set-costs Q0001)\n"
        "Still unknown: other expenses of the trip (inventory travel Q0001)\n"
    )
    assert "  Other expenses of the trip: unknown\n" in item("sales show S000001")
    item("inventory set-costs Q0001 --inbound-shipping 0")
    item("inventory travel Q0001 --other 0")
    assert "\nRealized profit: USD 34.90\n" in item("sales show S000001")


def test_what_the_plan_expected_is_named_beside_a_cost_that_is_unknown(item):
    item('fees add --name "My eBay" --marketplace ebay --percent 13 --fixed 0.40')
    item("inventory price Q0001 --fee-profile 1 --shipping-cost 14")
    expected = (
        "Your \u201cMy eBay\u201d fees would come to about USD 26.40. Enter what was really\n"
        "  charged.\n"
    )
    planned = "You planned USD 14.00 for the label, box, and packing.\n"
    assert item(f"sales record Q0001 {SOLD}").endswith(expected + planned)
    assert item("sales costs S000001").endswith(expected + planned)
    assert expected not in item("sales costs S000001 --fees 26.40")
    assert item("sales costs S000001").endswith(planned)


def test_what_the_plan_expected_is_for_all_of_a_cost_that_is_recorded_in_part(item):
    """As it is after an import from eBay. Nobody should enter the whole amount once more."""
    item('fees add --name "My eBay" --marketplace ebay --percent 13 --fixed 0.40')
    item("inventory price Q0001 --fee-profile 1 --shipping-cost 14")
    item(f"sales record Q0001 {SOLD}")
    item("sales add-cost S000001 --type marketplace_fee --amount 20")
    item("sales add-cost S000001 --type shipping_cost --amount 9")
    assert item("sales costs S000001").endswith(
        "Your \u201cMy eBay\u201d fees would come to about USD 26.40 in all.\n"
        "You planned USD 14.00 in all for the label, box, and packing.\n"
    )


# What selling it cost


def test_every_selling_cost_can_be_entered_in_one_step(sold):
    assert sold(
        "sales costs S000001 --fees 26.40 --shipping-cost 13.95 --refund 5 --other-costs 0"
    ) == (
        f"S000001 | Q0001 | eBay | USD 200.00 | {TODAY}\n"
        "  Price: USD 200.00\n"
        "  Marketplace fees: USD -26.40\n"
        "  Shipping you paid: USD -13.95\n"
        "  Refunds: USD -5.00\n"
        "  Other costs and credits: USD 0.00\n"
        "  Left after selling costs: USD 154.65\n"
        "  Purchase price: USD -150.00\n"
        "Realized profit: USD 4.65\n"
        "Margin: 2.3%\n"
        "Return on its cost: 3.1%\n"
        "Every cost is confirmed, so this result is final.\n"
    )
    assert sold.store.reconciliation_status("S000001") == ("fully_reconciled", ())


def test_what_is_left_out_stays_unknown_and_a_zero_is_known(sold):
    output = sold("sales costs S000001 --fees 0 --shipping-cost unknown --refund 0")
    assert "  Marketplace fees: USD 0.00\n  Shipping you paid: unknown\n" in output
    assert "  Refunds: USD 0.00\n  Other costs and credits: unknown\n" in output
    assert "  Left after known selling costs: USD 200.00\n" in output
    assert "Provisional profit: at most USD 50.00\n" in output
    assert "Margin: at most 25.0%\nReturn on its cost: at most 33.3%\n" in output
    assert sold.store.list_sale_costs("S000001") == []

    assert "Realized profit: USD 36.00\n" in sold(
        "sales costs S000001 --shipping-cost 14 --nothing-else"
    )


def test_a_cost_that_was_noted_before_counts_but_is_not_final(sold):
    sold("sales add-cost S000001 --type shipping_cost --amount 9.80 --note label")
    shown = sold("sales costs S000001")
    assert "  Shipping you paid: USD -9.80 so far\n" in shown
    assert "  Left after known selling costs: USD 190.20\n" in shown
    # Is that the box on top of the label, or the label again? Only the owner knows.
    assert sold.refused("sales costs S000001 --shipping-cost 3.20") == (
        "shipping you paid: USD 9.80 is already recorded for S000001; enter 0 if that was all, "
        "correct it (sales change-cost C000001 --amount 3.20), or add another amount (sales "
        "add-cost S000001 --type shipping_cost --amount 3.20)"
    )
    sold("sales add-cost S000001 --type shipping_cost --amount 3.20")
    assert "correct C000001 or C000002 (sales change-cost)," in sold.refused(
        "sales costs S000001 --shipping-cost 13"
    )
    assert "  Shipping you paid: USD -13.00\n" in sold("sales costs S000001 --shipping-cost 0")


def test_a_mistyped_cost_is_corrected_and_never_doubled(sold):
    sold("sales costs S000001 --fees 63.80 --shipping-cost 12 --nothing-else")
    ways = (
        "correct it (sales change-cost C000001 --amount 36.80), or add another amount (sales "
        "add-cost S000001 --type marketplace_fee --amount 36.80)"
    )
    recorded = "marketplace fees: USD 63.80 is already recorded for S000001"
    assert sold.refused("sales costs S000001 --fees 36.80") == (
        f"{recorded}, so nothing was changed; {ways}"
    )
    sold("sales unconfirm S000001 --category fees")
    assert sold.refused("sales costs S000001 --fees 36.80") == (
        f"{recorded}; enter 0 if that was all, {ways}"
    )
    sold("sales change-cost C000001 --amount 36.80")
    assert "Realized profit: USD 1.20\n" in sold("sales costs S000001 --fees 0")


def test_after_a_return_the_way_back_is_a_shipping_cost_of_its_own(sold):
    sold("sales costs S000001 --fees 20 --shipping-cost 9.80 --nothing-else")
    sold("sales return S000001 --refund 200 --fee-credit 20")
    # It often costs exactly as much as the way to the buyer.
    assert "Realized loss: USD 19.60\n" in sold("sales costs S000001 --shipping-cost 9.80")


@pytest.mark.parametrize(
    ("command", "message"),
    [
        ("S000001 --fees some", "marketplace fees must be a dollar amount"),
        ("S000001 --other-costs -5", "other costs must be a dollar amount"),
        ("S000001 --fees unknown", "enter at least one amount, with 0 where there was none"),
        (
            "S000001 --refund 5",
            "refund: you confirmed that there was none for S000001, so nothing was changed; add it "
            "(sales add-cost S000001 --type refund --amount 5.00)",
        ),
        ("S000009 --fees 5", "sale S000009 was not found"),
    ],
)
def test_wrong_selling_costs_change_nothing(sold, command, message):
    sold("sales confirm S000001 --category refunds")
    assert sold.refused(f"sales costs {command}").startswith(message)


def test_single_costs_can_be_recorded_and_removed(sold):
    assert sold("sales add-cost S000001 --type marketplace_fee --amount $26.40") == (
        "Recorded for S000001: C000001 | marketplace fees | USD -26.40 | recorded by you\n"
        "Provisional profit: at most USD 23.60\n"
        f"{NOTHING_KNOWN}"
    )
    assert sold(
        "sales add-cost S000001 --type marketplace_fee --amount 1.5 --effect increase --note credit"
    ).startswith(
        "Recorded for S000001: C000002 | marketplace fees | USD 1.50 | recorded by you | credit\n"
        "Provisional profit: at most USD 25.10\n"
    )
    sold("sales confirm S000001 --category fees")
    assert sold.refused("sales remove-cost C000001") == (
        "without C000001, the USD 1.50 you got back (C000002) would be more than the USD 0.00 of "
        "marketplace fees left; remove that first, or change C000001"
    )
    # Without the amount, the confirmation would turn it into a known zero.
    assert sold("sales remove-cost C000002") == (
        "Removed from S000001: C000002 | marketplace fees | USD 1.50 | recorded by you | credit\n"
        "Provisional profit: at most USD 23.60\n"
        f"{NOTHING_KNOWN}"
    )
    sold("sales remove-cost C000001")
    assert "C00000" not in sold("sales show S000001").partition("History")[0]


def test_an_amount_can_be_corrected(sold):
    sold("sales costs S000001 --fees 34.60 --shipping-cost 5 --nothing-else")
    assert sold("sales change-cost C000001 --amount 35.60").startswith(
        "Changed on S000001: C000001 | marketplace fees | USD -35.60 | recorded by you\nRealized "
    )
    changed = sold("sales change-cost C000002 --effect increase --amount 0 --note refunded")
    assert "C000002 | shipping you paid | USD 0.00 | recorded by you | refunded\n" in changed
    cleared = sold("sales change-cost C000002 --note unknown")
    assert "C000002 | shipping you paid | USD 0.00 | recorded by you\n" in cleared
    assert sold.refused("sales change-cost C000001") == (
        "nothing to change; name what to change with an option"
    )
    assert "cannot be negative" in sold.refused("sales change-cost C000001 --amount -3")


@pytest.mark.parametrize(
    "command", ["change-cost C000001", "add-cost S000001 --type other_adjustment"]
)
def test_a_single_cost_follows_the_rules_for_every_typed_amount(sold, command):
    sold("sales costs S000001 --fees 34.60")
    for wrong in ("1.234", "1.250"):
        assert sold.refused(f"sales {command} --amount {wrong}") == (
            "--amount must have at most two decimal places"
        )
    assert sold.refused(f"sales {command} --amount 100000000") == "cost amount is too large"
    assert [cost.amount for cost in sold.store.list_sale_costs("S000001")] == [Decimal("34.60")]


def test_a_confirmation_can_be_taken_back(sold):
    sold("sales costs S000001 --fees 0 --shipping-cost 0 --nothing-else")
    assert sold("sales unconfirm S000001 --category shipping") == (
        "Not confirmed any more for S000001: shipping you paid\n"
        "Provisional profit: at most USD 50.00\n"
        "Still unknown: shipping you paid (sales costs S000001)\n"
    )


# Looking at a sale


def test_a_recorded_sale_shows_how_it_adds_up(sold):
    sold("sales costs S000001 --fees 26.40 --shipping-cost 14 --other-costs 1 --refund 0")
    assert sold("sales show S000001") == (
        "Sale S000001\n"
        "  Item: Q0001: RTX 3070\n"
        "  Marketplace: eBay\n"
        f"  Sold on: {TODAY}\n"
        f"  Recorded by you: {TODAY} 15:00 UTC\n"
        "How it adds up\n"
        "  Price: USD 200.00\n"
        "  Marketplace fees: USD -26.40\n"
        "  Shipping you paid: USD -14.00\n"
        "  Refunds: USD 0.00\n"
        "  Other costs and credits: USD -1.00\n"
        "  Left after selling costs: USD 158.60\n"
        "  Purchase price: USD -150.00\n"
        "Realized profit: USD 8.60\n"
        "Margin: 4.3%\n"
        "Return on its cost: 5.7%\n"
        "Every cost is confirmed, so this result is final.\n"
        "Recorded selling costs\n"
        "  C000001 | marketplace fees | USD -26.40 | recorded by you\n"
        "  C000002 | shipping you paid | USD -14.00 | recorded by you\n"
        "  C000003 | other costs and credits | USD -1.00 | recorded by you\n"
    )


def test_an_imported_sale_names_its_order_and_belongs_to_ebay(item):
    import_sale(item.store)
    shown = item("sales show S000001")
    assert (
        "  Sold on: 2026-12-14\n"
        f"  Imported: {TODAY} 15:00 UTC\n"
        "  Order: 10-20\n"
        "  Order line: 1\n"
        "  SKU: Q0001\n"
        "  Quantity: 1\n"
        "  Sales tax collected by eBay, not part of the sale: USD 16.80\n"
        "How it adds up\n"
        "  Price: USD 200.00\n"
        "  Shipping the buyer paid: USD 10.00\n"
    ) in shown
    assert item("sales list") == (
        "S000001 | Q0001 | eBay | USD 210.00 with USD 10.00 shipping | 2026-12-14\n"
    )
    assert item.refused("sales edit S000001 --price 5").startswith("S000001 was imported")


def test_a_sale_in_another_currency_is_never_shown_in_dollars(item):
    import_sale(item.store, currency="EUR")
    sale = "S000001 | Q0001 | eBay | EUR 210.00 with EUR 10.00 shipping | 2026-12-14\n"
    unknown = "Profit: unknown, because Flipper converts no currency\n"
    assert item("sales void S000001").startswith(f"Voided {sale}")
    assert item("sales restore S000001").startswith(f"Restored {sale}{unknown}")
    shown = item("sales show S000001")
    assert "  Left after known selling costs: EUR 210.00\n  Purchase price: USD -150.00\n" in shown
    assert "(sales add-cost S000001)" in " ".join(shown.split())
    assert "Margin" not in shown
    # The short way takes dollars only.
    assert item.refused("sales costs S000001 --fees 5").startswith("S000001 was paid in EUR")
    assert "| EUR -5.00 |" in item("sales add-cost S000001 --type marketplace_fee --amount 5")
    assert item("sales return S000001 --refund 0").startswith(
        f"Recorded R000001 | S000001 | {TODAY}\nRefund: EUR 0.00\n{unknown}"
    )


# Taking something back


def test_a_voided_sale_leaves_the_books_and_can_come_back(listed):
    listed("sales record Q0001 --listing L000001 --price 230 --buyer-shipping 12")
    assert listed('sales void S000001 --reason "wrong item"') == (
        f"Voided S000001 | Q0001 | eBay | USD 242.00 with USD 12.00 shipping | {TODAY}\n"
        "Q0001 is now listed\n"
        "Active listing: L000002 | Q0001 | Facebook Marketplace | USD 240.00 | "
        "since 2026-12-10 (5 days)\n"
        f"Active listing: L000001 | Q0001 | eBay | USD 249.00 | since {TODAY} (0 days)\n"
    )
    assert listed("sales list") == "No sales found.\n"
    assert listed("sales list --all").endswith(" | voided\n")
    shown = listed("sales show S000001")
    assert f"  Voided: {TODAY} 15:00 UTC | wrong item\n" in shown
    assert "A voided sale has no result.\n" in shown
    assert "profit" not in shown

    assert listed("sales restore S000001").startswith("Restored S000001 | Q0001 | eBay |")
    assert not listed("sales list").endswith(" | voided\n")
    assert listed.store.get("Q0001").status == "sold"


def test_a_return_with_an_unknown_refund_has_no_final_result(item):
    # The return can change the fees again, so without the credit they are unknown once more.
    item(f"sales record Q0001 {SOLD} --fees 27")
    assert item("sales return S000001 --reason broken") == (
        f"Recorded R000001 | S000001 | {TODAY}\n"
        "Refund: unknown\n"
        "Profit: unknown until the refund is entered\n"
        f"{NOTHING_KNOWN}"
        "Q0001 is now acquired\n"
    )
    assert item("sales list").endswith(" | returned as R000001\n")
    shown = item("sales show S000001")
    assert f"  Returned: R000001 | {TODAY} | broken\n" in shown
    assert "  Refunds: unknown\n" in shown
    assert "\nProfit: unknown until the refund is entered\n" in shown and "Margin" not in shown
    assert "Every cost is confirmed" not in shown
    assert "The item came back, so what it cost you is not counted here." in shown

    # Fees can still come back, so there is no limit to a loss.
    output = item("sales costs S000001 --refund 200")
    assert "Provisional loss: USD 27.00 so far\n" in output
    shown = item("sales show S000001")
    assert "Provisional loss: USD 27.00 so far\n" in shown and "Margin: -13.5% so far\n" in shown
    assert item("sales cancel-return R000001").startswith(
        f"Canceled R000001. The sale stands again: S000001 | Q0001 | eBay | USD 200.00 | {TODAY}\n"
        "Entered after the return and still counted: C000002 | refunds | USD -200.00 | "
        "recorded by you\n"
        "  Take it out if it belonged to the return: sales remove-cost C000002\n"
        "Provisional loss: at least USD 177.00\n"
    )
    assert not SaleCorrections(item.store).get_return("R000001").active


def test_a_return_says_what_had_been_refunded_before(sold):
    sold("sales add-cost S000001 --type refund --amount 20 --note scratch")
    assert "\nRefund: USD 180.00 on top of USD 20.00 recorded before\n" in sold(
        "sales return S000001 --refund 180"
    )
    sold("sales cancel-return R000001")
    assert "\nRefund: USD 20.00, recorded before\n" in sold("sales return S000001 --refund 0")
    sold("sales cancel-return R000002")
    assert "\nRefund: USD 20.00, recorded before\n" in sold("sales return S000001")
    sold("sales cancel-return R000003")
    sold("sales change-cost C000001 --amount 200")
    assert sold.refused("sales return S000001 --refund 200") == (
        "S000001 is refunded in full already, so enter 0 as the refund"
    )


def test_fees_that_came_back_are_entered_with_the_other_costs(item):
    item(f"sales record Q0001 {SOLD} --fees 27 --shipping-cost 9 --nothing-else")
    returned = item("sales return S000001 --refund 200 --return-shipping 0")
    assert "Provisional loss: USD 36.00 so far\n" in returned
    assert item.refused("sales costs S000001 --fee-credit 27.01") == (
        "USD 27.01 back is more than the USD 27.00 of marketplace fees recorded for S000001; "
        "enter what you paid first"
    )
    done = item("sales costs S000001 --fee-credit 26.60")
    assert "  Marketplace fees: USD -0.40\n" in done and "Realized loss: USD 9.40\n" in done


def test_more_can_neither_be_refunded_nor_come_back_than_was_paid(item):
    beyond = "refunds of USD 200.01 are more than the USD 200.00 that the buyer paid for "
    assert item.refused(f"sales record Q0001 {SOLD} --refund 200.01").startswith(beyond)
    assert item.refused("sales show S000001") == "sale S000001 was not found"

    item(f"sales record Q0001 {SOLD} --fees 27")
    for command in (
        "sales costs {} --refund 200.01",
        "sales add-cost {} --type refund --amount 200.01",
    ):
        sale = item.store.list_sales()[0].sale_id
        assert item.refused(command.format(sale)).startswith(beyond)
    credit = "--type marketplace_fee --effect increase --amount 27.01"
    assert item.refused(f"sales add-cost {sale} {credit}").startswith(
        "USD 27.01 back is more than the USD 27.00 of marketplace fees recorded"
    )
    assert [cost.amount for cost in item.store.list_sale_costs(sale)] == [27]


def test_the_item_of_two_sales_stays_sold_while_one_of_them_counts(item):
    """Versions without returns let an item be sold again while its first sale stayed attached."""
    item(f"sales record Q0001 {SOLD} --date 2026-12-05")
    item("sales return S000001 --date 2026-12-08")
    item(f"sales record Q0001 {SOLD} --date 2026-12-10")
    with item.store.transaction() as connection:
        connection.execute("DELETE FROM sale_returns")
    output = item("sales return S000001 --date 2026-12-08 --refund 200")
    assert output.endswith("Q0001 stays sold, because S000002 still counts\n")
    assert item("sales void S000002").endswith("Q0001 is now acquired\n")


def test_a_canceled_return_names_the_costs_that_are_open_again(item):
    item(f"sales record Q0001 {SOLD} --fees 27 --shipping-cost 9 --nothing-else")
    item("sales return S000001 --refund 200 --fee-credit 0 --return-shipping 0")
    item("sales remove-cost C000001")
    assert item("sales cancel-return R000001") == (
        f"Canceled R000001. The sale stands again: S000001 | Q0001 | eBay | USD 200.00 | {TODAY}\n"
        "Changed after the return, so check and confirm: marketplace fees\n"
        "Provisional profit: at most USD 41.00\n"
        "Still unknown: marketplace fees (sales costs S000001)\n"
    )


@pytest.mark.parametrize(
    ("command", "message"),
    [
        ("record Q0002 --price 5 --buyer-shipping 0", "say where it was sold with --marketplace"),
        ("record Q0002 --price lots --buyer-shipping 0 --marketplace ebay", "sale price must be"),
        (
            "record Q0002 --price 5 --buyer-shipping unknown --marketplace ebay",
            "shipping the buyer paid is required; enter 0 if there was none",
        ),
        (
            "record Q0002 --price 5 --buyer-shipping 0 --marketplace ebay --date 2027-01-01",
            "sale date cannot be in the future",
        ),
        (
            "record Q0002 --price 5 --buyer-shipping 0 --marketplace ebay --fees some",
            "marketplace fees must be a dollar amount",
        ),
        (
            "record Q0001 --price 5 --buyer-shipping 0 --marketplace ebay",
            "Q0001 already has sale S000001; void that sale",
        ),
        # Where it was sold is no question for an item that cannot be sold.
        (
            "record Q0001 --price 5 --buyer-shipping 0",
            "Q0001 already has sale S000001; void that sale",
        ),
        ("record Q0003 --price 5 --buyer-shipping 0", "Q0003 is archived; bring it back"),
        ("record Q0004 --price 5 --buyer-shipping 0", "Q0004 stands for 3 units; split it"),
        ("record Q0009 --price 5 --buyer-shipping 0", "inventory item Q0009 was not found"),
        ("edit S000001", "nothing to change"),
        ("edit S000001 --price free", "sale price must be a dollar amount"),
        ("add-cost S000001 --type refund --amount abc", "--amount must be a number such as 249.99"),
        ("add-cost S000001 --type refund --amount NaN", "--amount must be a number such as 249.99"),
        ('add-cost S000001 --type refund --amount ""', "--amount must be a number such as 249.99"),
        (
            "add-cost S000001 --type refund --amount 1234567890123456.789",
            "--amount must be a number with at most 18 digits",
        ),
        ("add-cost S000001 --type refund --amount -5", "--amount cannot be negative; for money"),
        ("add-cost S000009 --type refund --amount 5", "sale S000009 was not found"),
        ("remove-cost C000009", "sale cost C000009 was not found"),
        ("change-cost C000009 --amount 3", "sale cost C000009 was not found"),
        ("confirm S000009 --category fees", "sale S000009 was not found"),
        ("show S000009", "sale S000009 was not found"),
        ("void S000009", "sale S000009 was not found"),
        ("restore S000001", "S000001 is not voided"),
        ("return S000001 --refund some", "refund must be a dollar amount"),
        ("return S000001 --date 2026-12-01", "return date 2026-12-01 is before the sale on"),
        ("cancel-return R000009", "return R000009 was not found"),
    ],
)
def test_a_wrong_answer_changes_no_sale(sold, command, message):
    sold('inventory add --title "Case fan"')
    sold('inventory add --title "Old case"')
    sold("inventory archive Q0003 --reason disposed")
    sold('inventory add --title "Fans" --quantity 3')
    assert sold.refused(f"sales {command}").startswith(message)


def test_a_sale_needs_its_price_and_what_the_buyer_paid_for_shipping(item):
    for options in ("--price 5", "--buyer-shipping 0"):
        assert item.run(f"sales record Q0001 --marketplace ebay {options}")[0] == 2
    assert item.store.list_sales() == []
