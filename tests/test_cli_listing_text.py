"""The command that prints the text to sell an item with, and what to settle before posting it."""

import pytest

from inventory.attachments import AttachmentService
from marketplace.listing_texts import ListingTexts
from tests.command_line import TODAY, CommandLine

SERIAL = "SN-4417-XK92"
NO_PHOTO = "\n  Take photos of this very item, with every flaw close up.\n"


@pytest.fixture
def item(tmp_path, capsys, monkeypatch):
    flipper = CommandLine(tmp_path / "inventory.db", capsys, monkeypatch)
    flipper(
        'inventory add --title "RTX 3070" --category gpu --source "Garage of a friend" --cost 150 '
        '--notes "bought too dear"'
    )
    flipper("inventory describe Q0001 --set brand=NVIDIA memory_gb=8 condition=used_tested")
    flipper("inventory serial add Q0001", typed=SERIAL)
    return flipper


def texts(flipper, command):
    """The text itself, and what is said about it."""
    status, output, error = flipper.run(f"inventory listing-text {command}")
    assert status == 0
    return output, error


def test_a_text_is_written_from_the_records_and_tells_nothing_private(item):
    text, notes = texts(item, "Q0001 ebay")
    title, blank, *body = text.splitlines()
    assert title.startswith("NVIDIA")
    assert blank == ""
    assert any("8 GB" in line for line in body)
    for private in (SERIAL, "150", "Garage", "dear"):
        assert private not in text + notes
    assert notes.startswith("Written for eBay from the records of Q0001\nBefore you post\n")
    assert "  Set an asking price.\n" in notes
    assert "\nWhat to test on it\n" in notes


def test_the_text_that_the_owner_saved_is_the_one_that_is_printed(item):
    long_title = "NVIDIA RTX 3070 " * 6
    ListingTexts(item.store).save("Q0001", "ebay", title=long_title, body="Works.\n\nFast.")
    text, notes = texts(item, "Q0001 eBay")
    assert text == f"{long_title.strip()}\n\nWorks.\n\nFast.\n"
    assert notes.startswith(f"Your own version for eBay, saved {TODAY} 15:00 UTC\n")
    assert "\n  The title has 95 characters" in notes
    # Every marketplace has a text of its own.
    assert "Written for Mercari" in texts(item, "Q0001 mercari")[1]


def test_nothing_is_missing_once_everything_is_settled(item, tmp_path):
    item("inventory price Q0001 --asking-price 249 --buyer-shipping 12")
    item('inventory describe Q0001 --set included="card, box" warranty_status=none')
    ListingTexts(item.store).save_flaws("Q0001", "None")
    photo = tmp_path / "front.png"
    photo.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(200))
    files = AttachmentService(item.store)
    files.add("Q0001", photo, category="receipt")  # a photographed receipt does not show the item
    assert NO_PHOTO in texts(item, "Q0001 ebay")[1]
    files.add("Q0001", photo, category="product_photo")
    notes = texts(item, "Q0001 ebay")[1]
    assert "Before you post\n  Nothing is missing.\n" in notes
    assert NO_PHOTO not in notes


def test_several_units_are_offered_as_one_lot(item):
    item("inventory update Q0001 --quantity 3")
    text, notes = texts(item, "Q0001 ebay")
    assert text.startswith("3x NVIDIA RTX 3070 8GB\n\nLot of 3, sold together for one price. ")

    ListingTexts(item.store).save("Q0001", "ebay", title="RTX 3070", body="Tested and working.")
    text, notes = texts(item, "Q0001 ebay")
    assert text == "RTX 3070\n\nTested and working.\n"
    assert "\n  This is a lot of 3, but the text does not say so.\n" in notes


def test_the_text_of_an_item_that_was_sold_is_only_to_read(item):
    item("sales record Q0001 --marketplace local --price 200 --buyer-shipping 0")
    text, notes = texts(item, "Q0001 plain")
    assert "NVIDIA" in text
    assert notes.endswith("Q0001 is sold, so there is nothing left to check.\n")
    assert "Before you post" not in notes


@pytest.mark.parametrize("name", ["local", '""', "amazon"])
def test_a_marketplace_without_a_text_is_answered_with_the_ones_that_have_one(item, name):
    assert item.refused(f"inventory listing-text Q0001 {name}") == (
        "there is no listing text for that marketplace; choose one of: ebay, facebook, "
        "hardwareswap, mercari, craigslist, plain"
    )
