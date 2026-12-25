"""Commands for what an item cost: its purchase, expenses, and trips."""

from decimal import Decimal

import pytest

from inventory.costs import CostLedger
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


def test_costs_are_shown_part_by_part_with_what_is_unknown(fan):
    fan("inventory set-costs Q0001 --price 9 --tax 0.80")
    fan("inventory expense add Q0001 --category repair --amount 5 --date 2026-12-02 --note oil")
    fan("inventory expense add Q0001 --category rebate --amount 2")
    fan("inventory travel Q0001 --fuel 3.10")
    assert fan("inventory costs Q0001") == (
        "Q0001: Case fan\n"
        "Purchase price: USD 9.00, without tax and shipping\n"
        "Purchase tax: USD 0.80\n"
        "Shipping to you: unknown\n"
        "Expense: E000001 | 2026-12-02 | Repair or service | USD 5.00 | oil\n"
        f"Expense: E000002 | {TODAY} | Rebate or cashback | USD -2.00\n"
        "Sourcing travel: USD 3.10, other expenses unknown\n"
        "Cost so far: USD 15.90\n"
        "Still unknown: shipping to you, other expenses of the trip\n"
    )


def test_a_long_list_of_unknown_costs_fits_a_terminal(fan):
    fan("inventory set-costs Q0001 --tax 1")
    fan("inventory set-costs Q0001 --tax unknown")
    assert fan("inventory travel Q0001 --miles 24").endswith(
        "Cost so far: USD 10.00\n"
        "Still unknown: purchase tax, shipping to you, fuel for the trip, other expenses\n"
        "  of the trip\n"
    )


def test_an_unknown_price_is_never_shown_as_zero(fan):
    fan("inventory expense add Q0001 --category repair --amount 5")
    output = fan("inventory set-costs Q0001 --price unknown")
    assert "Purchase price: unknown\n" in output
    assert output.endswith(
        "Cost so far: unknown\n"
        "Known without the purchase price: USD 5.00\n"
        "Still unknown: purchase price\n"
    )
    assert "Cost so far: unknown\n" in fan("reports portfolio")


@pytest.mark.parametrize(
    ("options", "price", "tax", "shipping", "itemized"),
    [
        ("--price 12", "12.00", None, None, False),
        ("--cost 12", "12.00", None, None, False),
        ("--tax 1", "10.00", "1.00", None, True),
        ("--price 12 --tax 0 --inbound-shipping 0", "12.00", "0.00", "0.00", True),
        ("--price unknown", None, None, None, False),
    ],
)
def test_only_the_named_costs_change(fan, options, price, tax, shipping, itemized):
    fan(f"inventory set-costs Q0001 {options}")
    basis = fan.store.get("Q0001").cost_basis
    expected = [None if text is None else Decimal(text) for text in (price, tax, shipping)]
    assert [basis.purchase_price, basis.purchase_tax, basis.inbound_shipping] == expected
    assert basis.itemized is itemized


def test_the_price_can_become_everything_that_was_paid(fan):
    fan("inventory set-costs Q0001 --tax 1 --inbound-shipping 2")
    assert "Purchase price: USD 10.00, tax and shipping included\n" in fan(
        "inventory set-costs Q0001 --all-in"
    )
    assert fan("inventory set-costs Q0001 --price 10").startswith("Nothing changed\n")
    assert fan.store.get("Q0001").cost_basis.recorded == Decimal("10.00")


def test_a_voided_expense_is_kept_and_does_not_count(fan):
    assert fan('inventory expense add Q0001 --category repair --amount 5 --note "bearing"') == (
        f"Recorded for Q0001: E000001 | {TODAY} | Repair or service | USD 5.00 | bearing\n"
        "Cost so far: USD 15.00\n"
    )
    assert fan('inventory expense void E000001 --reason "wrong item"') == (
        f"Voided for Q0001: E000001 | {TODAY} | Repair or service | USD 5.00 | bearing | "
        "voided: wrong item\n"
        "Cost so far: USD 10.00\n"
    )
    assert "| voided: wrong item\n" in fan("inventory costs Q0001")
    assert fan("inventory expense restore E000001").endswith("Cost so far: USD 15.00\n")
    assert CostLedger(fan.store).get_expense("E000001").voided_at is None


def test_a_trip_keeps_zero_and_unknown_apart(fan):
    assert "No trip recorded\n" in fan("inventory travel Q0001")
    fan("inventory travel Q0001 --miles 24.5 --fuel 3.10 --note pickup")
    assert fan("inventory travel Q0001 --minutes 0") == (
        "Q0001: Case fan\n"
        "Miles there and back: 24.5\n"
        "Minutes there and back: 0\n"
        "Fuel: USD 3.10\n"
        "Other expenses: unknown\n"
        "Note: pickup\n"
        "Cost so far: USD 13.10\n"
        "Still unknown: other expenses of the trip\n"
    )
    assert fan("inventory travel Q0001 --other 0").endswith("Cost so far: USD 13.10\n")
    assert "No trip recorded\n" in fan("inventory travel Q0001 --clear")
    assert fan.store.get("Q0001").cost_basis.recorded == Decimal("10.00")


def test_a_note_can_be_added_to_a_trip_with_a_fraction_of_a_cent(fan):
    """Earlier versions took one, and nobody can enter one any more."""
    fan("inventory travel Q0001 --fuel 7 --other 0")
    with fan.store.transaction() as connection:
        connection.execute("UPDATE sourcing_travel SET fuel_cost_minor = 7125, fuel_cost_scale = 3")
    assert "Fuel: USD 7.13\n" in fan("inventory travel Q0001")
    assert fan("inventory travel Q0001 --note pickup").endswith(
        "Fuel: USD 7.13\nOther expenses: USD 0.00\nNote: pickup\nCost so far: USD 17.13\n"
    )


def test_a_number_that_no_trip_can_have_is_refused_with_a_sentence(fan):
    for option in ("--fuel", "--other", "--miles", "--minutes"):
        refused = fan.refused(f"inventory travel Q0001 {option} {'9' * 20}")
        assert refused.startswith(f"{option} must be a ")
        fan(f"inventory travel Q0001 {option} unknown --note pickup")
    assert "\nFuel: USD 1,200.50\n" in fan("inventory travel Q0001 --fuel $1,200.50")
    assert "\nFuel: unknown\n" in fan("inventory travel Q0001 --fuel ' ' --other 1")


@pytest.mark.parametrize(
    ("command", "message"),
    [
        ("set-costs Q0001", "nothing to change; name what to change with an option"),
        ("set-costs Q0001 --price lots", "purchase price must be a dollar amount"),
        ("set-costs Q0001 --all-in --tax 4", "the purchase price is marked as everything you paid"),
        ("set-costs Q0009 --price 1", "inventory item Q0009 was not found"),
        ("costs Q0009", "inventory item Q0009 was not found"),
        ("expense add Q0001 --category repairs --amount 5", "expense category must be one of:"),
        ("expense add Q0001 --category repair --amount 0", "expense amount must be more than zero"),
        (
            "expense add Q0001 --category repair --amount 5 --date 2027-01-01",
            "expense date cannot be in the future",
        ),
        ("expense void E000009", "expense E000009 was not found"),
        ("travel Q0001 --miles lots", "--miles must be a number such as 249.99"),
        ("travel Q0001 --fuel -4", "fuel expense must be a number of 0 or more"),
        ("travel Q0001 --fuel 7.125", "fuel expense must have at most two decimal places"),
        ("travel Q0001 --clear --miles 4", "use --clear without other options"),
        ("travel Q0001 --clear", "no trip is recorded for Q0001, so there is nothing to clear"),
    ],
)
def test_a_wrong_answer_changes_no_cost(fan, command, message):
    assert fan.refused(f"inventory {command}").startswith(message)
