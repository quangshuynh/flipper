import main
import pytest

from inventory.store import InventoryStore


def command(database, *arguments):
    return main.main(["inventory", "--database", str(database), *arguments])


def test_add_list_and_show(tmp_path, capsys):
    database = tmp_path / "inventory.db"
    assert (
        command(
            database,
            "add",
            "--title",
            "Recorder",
            "--source",
            "local sale",
            "--acquired-at",
            "2026-09-01",
            "--cost",
            "20.00",
            "--marketplace",
            "eBay",
            "--marketplace-item-id",
            "123",
            "--marketplace-sku",
            "Q0001",
        )
        == 0
    )
    assert "Q0001" in capsys.readouterr().out
    assert command(database, "list") == 0
    assert "Q0001 | acquired | qty 1 | USD 20.00 | Recorder" in capsys.readouterr().out
    assert command(database, "show", "Q0001") == 0
    output = capsys.readouterr().out
    assert "Purchase price: USD 20.00" in output
    assert "Acquisition" in output
    assert "Marketplace linkage" in output
    assert "Listing/item ID: 123" in output


def test_the_list_shows_everything_an_item_cost_and_not_only_its_price(tmp_path, capsys):
    database = tmp_path / "inventory.db"
    assert command(database, "add", "--title", "Fan", "--cost", "10", "--tax", "0.80") == 0
    assert command(database, "add", "--title", "Case") == 0
    capsys.readouterr()
    assert command(database, "list") == 0
    assert capsys.readouterr().out == (
        "Q0001 | acquired | qty 1 | USD 10.80 so far | Fan\n"
        "Q0002 | acquired | qty 1 | unknown | Case\n"
    )
    assert command(database, "update", "Q0001", "--notes", "black") == 0
    assert "\nacquired | qty 1 | USD 10.80 so far | Fan\n" in capsys.readouterr().out


def test_the_listing_an_item_was_bought_from_is_not_called_its_own(tmp_path, capsys):
    database = tmp_path / "inventory.db"
    for listing in ("v1|123456789|0", "123456789"):
        arguments = ("--title", "Fan", "--marketplace", "eBay", "--marketplace-item-id", listing)
        assert command(database, "add", *arguments) == 0
    capsys.readouterr()
    assert command(database, "show", "Q0001") == 0
    assert "  Listing/item ID: v1|123456789|0 (bought there)\n" in capsys.readouterr().out
    assert command(database, "show", "Q0002") == 0
    assert "  Listing/item ID: 123456789\n" in capsys.readouterr().out


def test_unknown_item_fails_cleanly(tmp_path, capsys):
    assert command(tmp_path / "inventory.db", "show", "Q9999") == 1
    assert "was not found" in capsys.readouterr().err


def test_partial_update_prints_result_and_preserves_other_fields(tmp_path, capsys):
    database = tmp_path / "inventory.db"
    assert (
        command(
            database,
            "add",
            "--title",
            "Recorder",
            "--source",
            "local sale",
            "--acquired-at",
            "2026-09-01",
            "--cost",
            "20.00",
        )
        == 0
    )
    capsys.readouterr()
    assert command(database, "update", "Q0001", "--notes", "tested") == 0
    assert "Updated inventory item Q0001" in capsys.readouterr().out
    assert command(database, "show", "Q0001") == 0
    output = capsys.readouterr().out
    assert "Notes: tested" in output
    assert "Source: local sale" in output


def test_an_amount_can_be_typed_the_way_flipper_prints_it(tmp_path, capsys):
    database = tmp_path / "inventory.db"
    assert command(database, "add", "--title", "Server", "--cost", "900") == 0
    capsys.readouterr()
    assert command(database, "update", "Q0001", "--cost", "$1,241.37") == 0
    assert "| USD 1,241.37 | Server" in capsys.readouterr().out
    for wrong in ("lots", "", "1,2", "NaN", "1e3"):
        with pytest.raises(SystemExit) as stopped:
            command(database, "update", "Q0001", "--cost", wrong)
        assert stopped.value.code == 2
        assert capsys.readouterr().err == "Error: --cost must be a number such as 249.99\n"
    # In much of the world this is more than a thousand, so nobody guesses that it is 1.25.
    with pytest.raises(SystemExit) as stopped:
        command(database, "update", "Q0001", "--cost", "1.250")
    assert stopped.value.code == 2
    assert capsys.readouterr().err == "Error: --cost must have at most two decimal places\n"
    assert InventoryStore(database).get("Q0001").acquisition_cost_cents == 124137


def test_an_update_without_anything_to_change_does_not_say_that_it_changed_something(
    tmp_path, capsys
):
    database = tmp_path / "inventory.db"
    assert command(database, "add", "--title", "Fan", "--source", "Shop", "--cost", "5") == 0
    capsys.readouterr()
    assert command(database, "update", "Q0001") == 1
    message = "nothing to change; name what to change with an option"
    assert capsys.readouterr() == ("", f"Error: {message}\n")
    assert InventoryStore(database).get("Q0001").source == "Shop"


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (("--title", " "), "title is required"),
        (("--title", "x" * 301), "title must be at most 300 characters"),
        (("--acquired-at", "2099-01-01"), "purchase date cannot be in the future"),
        (("--quantity", "0"), "quantity must be a whole number from 1 to 9,999"),
        (("--cost", "99999999999"), "acquisition cost is too large"),
    ],
)
def test_an_update_follows_the_same_rules_as_a_new_item(tmp_path, capsys, arguments, message):
    database = tmp_path / "inventory.db"
    assert command(database, "add", "--title", "Fan") == 0
    capsys.readouterr()
    assert command(database, "update", "Q0001", *arguments) == 1
    assert capsys.readouterr() == ("", f"Error: {message}\n")


def test_the_word_unknown_clears_a_source_and_a_date(tmp_path, capsys):
    """It stands for a missing answer everywhere, so it must not become the name of a shop."""
    database = tmp_path / "inventory.db"
    bought = ("--source", "Shop", "--acquired-at", "2026-12-01", "--cost", "5")
    assert command(database, "add", "--title", "Fan", *bought) == 0
    for name in ("--source", "--acquired-at"):
        assert command(database, "update", "Q0001", name, "unknown") == 0
    record = InventoryStore(database).get("Q0001")
    assert (record.source, record.acquired_at) == (None, None)


def test_cli_can_clear_marketplace_field(tmp_path, capsys):
    database = tmp_path / "inventory.db"
    assert (
        command(
            database,
            "add",
            "--title",
            "Recorder",
            "--source",
            "sale",
            "--acquired-at",
            "2026-09-01",
            "--cost",
            "20",
            "--marketplace-item-id",
            "123",
        )
        == 0
    )
    assert command(database, "update", "Q0001", "--marketplace-item-id", "") == 0
    assert command(database, "show", "Q0001") == 0
    assert "Listing/item ID: none" in capsys.readouterr().out


def test_cli_does_not_offer_inventory_id_mutation(tmp_path):
    with pytest.raises(SystemExit):
        command(tmp_path / "inventory.db", "update", "Q0001", "--inventory-id", "Q0002")


def test_status_command_applies_lifecycle_and_show_displays_timestamps(tmp_path, capsys):
    database = tmp_path / "inventory.db"
    assert (
        command(
            database,
            "add",
            "--title",
            "Recorder",
            "--source",
            "sale",
            "--acquired-at",
            "2026-09-01",
            "--cost",
            "20",
        )
        == 0
    )
    assert command(database, "status", "Q0001", "listed") == 0
    assert "Inventory item Q0001: listed" in capsys.readouterr().out
    assert command(database, "show", "Q0001") == 0
    output = capsys.readouterr().out
    listed_on = InventoryStore(database).get("Q0001").listed_at[:10]
    assert f"  Listed on: {listed_on}\n  Sold on: none\n" in output


def test_update_cli_does_not_offer_status_bypass(tmp_path):
    with pytest.raises(SystemExit):
        command(tmp_path / "inventory.db", "update", "Q0001", "--status", "listed")


def test_attachment_cli_add_list_and_remove(tmp_path, capsys):
    database = tmp_path / "inventory.db"
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(b"\xff\xd8\xffsynthetic")
    assert (
        command(
            database,
            "add",
            "--title",
            "Recorder",
            "--source",
            "sale",
            "--acquired-at",
            "2026-09-01",
            "--cost",
            "20",
        )
        == 0
    )
    capsys.readouterr()

    assert command(database, "attach", "Q0001", str(photo)) == 0
    output = capsys.readouterr().out
    attachment_id = output.splitlines()[0].split()[1]
    assert "product_photo | photo.jpg | image/jpeg" in output
    assert command(database, "attachments", "Q0001") == 0
    assert attachment_id in capsys.readouterr().out
    assert command(database, "remove-attachment", "Q0001", attachment_id) == 0
    assert "Removed attachment" in capsys.readouterr().out
    assert command(database, "attachments", "Q0001") == 0
    assert "No attachments found" in capsys.readouterr().out
