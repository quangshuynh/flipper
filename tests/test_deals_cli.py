"""The command that works out one deal without storing anything."""

import pytest

import main

FIND = ("--title", "Estate find", "--source", "estate-sale", "--category", "electronics")
NUMBERS = (
    "base-price",
    "sold-comparable",
    "tax",
    "inbound-shipping",
    "travel-cost",
    "one-way-distance",
    "vehicle-mpg",
    "gas-price",
    "additional-travel-cost",
    "other-acquisition-cost",
    "expected-resale",
    "selling-fees",
    "outbound-shipping",
    "other-selling-cost",
)


def analyze(capsys, *options):
    """Run the command and return its exit status, its output, and its errors."""
    try:
        status = main.main(["deals", "analyze", *FIND, "--base-price", "40", *options])
    except SystemExit as stopped:  # argparse ends the program when it cannot read a value
        status = stopped.code
    return status, *capsys.readouterr()


@pytest.mark.parametrize("option", NUMBERS)
def test_an_option_that_is_no_number_is_answered_with_one_sentence(capsys, option):
    for wrong in ("abc", "", "NaN", "1e3", "12,34"):
        status, output, error = analyze(capsys, f"--{option}={wrong}")
        assert (status, output) == (2, "")
        assert error == f"Error: --{option} must be a number such as 249.99\n"


@pytest.mark.parametrize("option", ["travel-minutes", "minimum-sale-days", "maximum-sale-days"])
def test_minutes_and_days_are_whole_numbers(capsys, option):
    for wrong in ("soon", "", "1.5", "99999999999"):
        status, _, error = analyze(capsys, f"--{option}={wrong}")
        assert (status, error) == (2, f"Error: --{option} must be a whole number such as 3\n")


def test_a_number_too_long_for_exact_arithmetic_is_refused(capsys):
    status, output, error = analyze(capsys, "--expected-resale", "9" * 40)
    assert (status, output) == (2, "")
    assert error == "Error: --expected-resale must be a number with at most 18 digits\n"


def test_what_was_not_named_is_said_beside_the_profit(capsys):
    status, output, _ = analyze(
        capsys, "--expected-resale", "1,100.5", "--tax", "2.60", "--selling-fees", "0"
    )
    assert status == 0
    assert "Landed acquisition cost: USD 42.60\n" in output
    assert "Expected net profit: USD 1,057.90\nCapital tied up: USD 42.60\n" in output
    assert (
        "Expected ROI: 2,483.3%\n"
        "Not counted, because you did not name it: shipping to you, travel, other costs\n"
        "  of buying, shipping to the buyer, other costs of selling\n"
    ) in output

    everything = ("tax", "inbound-shipping", "travel-cost", "other-acquisition-cost")
    everything += ("selling-fees", "outbound-shipping", "other-selling-cost")
    options = [word for name in everything for word in (f"--{name}", "0")]
    assert "Not counted" not in analyze(capsys, "--expected-resale", "100", *options)[1]


@pytest.mark.parametrize(
    ("options", "roi"),
    [
        (("--expected-resale", "42.44"), "6.1%"),
        (("--expected-resale", "30"), "-25.0%"),
        ((), "unknown"),
        (
            ("--base-price", "0", "--expected-resale", "30"),
            "no meaningful return, because it cost nothing",
        ),
    ],
)
def test_the_return_is_a_percentage_or_says_why_there_is_none(capsys, options, roi):
    assert f"Expected ROI: {roi}\n" in analyze(capsys, *options)[1]


def test_a_trip_without_its_tolls_has_no_cost_yet(capsys):
    trip = ("--one-way-distance", "10", "--vehicle-mpg", "20", "--gas-price", "4")
    _, output, _ = analyze(capsys, "--expected-resale", "100", *trip)
    assert "Landed acquisition cost: unknown\n" in output
    assert "Estimated fuel cost: USD 4.00\nTotal modeled travel cost: unknown\n" in output
    assert "Trip input needed: tolls and parking\n" in output


def test_a_trip_is_told_in_miles_and_gallons(capsys):
    _, output, _ = analyze(
        capsys,
        *("--one-way-distance", "10.5", "--vehicle-mpg", "33", "--gas-price", "3.459"),
        *("--additional-travel-cost", "0"),
    )
    assert "Round-trip mileage: 21.0 miles\nEstimated fuel used: 0.64 gallons\n" in output
    assert "Estimated fuel cost: USD 2.20\n" in output
