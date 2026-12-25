"""Where exactly the limits of typed amounts, dates, texts, and addresses lie."""

from decimal import Decimal

import pytest

from inventory.amounts import MAX_USD_CENTS, clean_text, parse_day, parse_url, parse_usd
from inventory.errors import InventoryValidationError


def test_the_highest_amount_counts_and_a_cent_more_is_refused():
    assert parse_usd("99,999,999.99", "price") == MAX_USD_CENTS == 9_999_999_999
    with pytest.raises(InventoryValidationError, match="price is too large"):
        parse_usd("100000000", "price")


def test_an_amount_that_was_worked_out_has_to_be_whole_cents():
    assert parse_usd(Decimal("1.25"), "price") == 125
    with pytest.raises(InventoryValidationError, match="price must have at most two decimal"):
        parse_usd(Decimal("1.255"), "price")


def test_years_count_from_1900_on():
    assert parse_day("1900-01-01", "purchase date") == "1900-01-01"
    with pytest.raises(InventoryValidationError, match="purchase date is in the year 1899"):
        parse_day("1899-12-31", "purchase date")


def test_a_text_may_be_exactly_as_long_as_its_limit():
    assert clean_text("x" * 40, "note", 40) == "x" * 40
    with pytest.raises(InventoryValidationError, match="note must be at most 40 characters"):
        clean_text("x" * 41, "note", 40)


@pytest.mark.parametrize("wrong", ["\x00", "\x1f", "\ud800", "\udfff"], ids=ascii)
def test_a_character_that_cannot_be_stored_or_shown_is_refused(wrong):
    with pytest.raises(InventoryValidationError, match="note contains characters that cannot be"):
        clean_text(f"a{wrong}b", "note", 40, multiline=True)


@pytest.mark.parametrize("right", [" ", "\n", "\t", "~", "é", "\ud7ff", "\ue000"], ids=ascii)
def test_every_other_character_is_kept(right):
    assert clean_text(f"a{right}b", "note", 40, multiline=True) == f"a{right}b"


def test_an_address_may_have_2000_characters():
    address = "https://example.com/".ljust(2000, "a")
    assert parse_url(address, "link") == address
    with pytest.raises(InventoryValidationError, match="link must be an HTTPS address of at most"):
        parse_url(address + "a", "link")
