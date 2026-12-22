"""The commands that write everything that is recorded into one file, and check such a file."""

import re
import sqlite3
import zipfile
from contextlib import closing
from pathlib import Path

import pytest

import main
from inventory.attachments import AttachmentService
from tests.command_line import CommandLine

SERIAL = "SN-4417-XK92"
PHOTO = b"\x89PNG\r\n\x1a\n" + bytes(200)
PRIVATE = (
    "Keep the file private. It is not a backup, because Flipper cannot load it again.\n"
    "  For that, use backup create.\n"
)


@pytest.fixture
def flipper(tmp_path, capsys, monkeypatch):
    return CommandLine(tmp_path / "inventory.db", capsys, monkeypatch)


@pytest.fixture
def stock(flipper, tmp_path):
    """Two items, one of them with a photo and a serial number."""
    flipper('inventory add --title "Case fan" --cost 10')
    flipper('inventory add --title "Ryzen 5 5600"')
    photo = tmp_path / "front.png"
    photo.write_bytes(PHOTO)
    AttachmentService(flipper.store).add("Q0001", photo, category="product_photo")
    flipper("inventory serial add Q0001", typed=SERIAL)
    return flipper


def written_by(output):
    first, rest = output.split("\n", 1)
    return first.removeprefix("Wrote "), rest


def test_an_export_says_what_it_holds_and_what_it_left_out(stock, tmp_path):
    path, rest = written_by(stock(f'export create --output "{(tmp_path / "out").as_posix()}"'))
    assert rest == (
        "  2 items, 0 sales, 0 possible purchases, and everything recorded about them\n"
        "  Without 1 attached file (add --attachments)\n"
        "  Without 1 serial number (add --serials)\n"
        f"{PRIVATE}"
    )
    with zipfile.ZipFile(path) as archive:
        everything = b"".join(archive.read(name) for name in archive.namelist())
        assert b"Case fan" in everything
        assert SERIAL.encode() not in everything
        assert not any("front" in name for name in archive.namelist())
    assert stock(f'export verify "{path}"'.replace("\\", "/")).endswith(rest.removesuffix(PRIVATE))


def test_attached_files_and_serial_numbers_are_added_on_request(stock, tmp_path):
    path, rest = written_by(
        stock(f'export create --output "{tmp_path.as_posix()}" --attachments --serials')
    )
    assert "  1 attached file\n  1 serial number\n" in rest
    with zipfile.ZipFile(path) as archive:
        assert PHOTO in [archive.read(name) for name in archive.namelist()]
        assert any(SERIAL.encode() in archive.read(name) for name in archive.namelist())


def test_without_a_folder_the_file_lands_where_the_command_runs(stock, tmp_path, monkeypatch):
    folder = tmp_path / "here"
    folder.mkdir()
    monkeypatch.chdir(folder)
    path, _ = written_by(stock("export create"))
    assert [str(found) for found in folder.iterdir()] == [path]


def test_the_page_about_your_data_names_the_command_that_adds_attached_files():
    page = Path(main.__file__).parent / "web" / "templates" / "data.html"
    [command] = re.findall(r"python main\.py (export[^<]+)", page.read_text("utf-8"))
    assert main.build_parser().parse_args(command.split()).attachments


def test_a_damaged_export_is_not_called_complete(stock, tmp_path):
    path, _ = written_by(stock(f'export create --output "{tmp_path.as_posix()}"'))
    with open(path, "r+b") as file:
        file.seek(400)
        file.write(b"damage")
    status, output, error = stock.run(f'export verify "{path}"'.replace("\\", "/"))
    assert (status, output) == (1, "")
    assert error.startswith("Error: ")


@pytest.mark.parametrize(
    ("command", "message"),
    [
        ("verify nothing.zip", "the export file does not exist"),
        ("create --output inventory.db", "the export could not be completed: "),
    ],
)
def test_what_cannot_be_exported_or_checked_is_said(stock, tmp_path, monkeypatch, command, message):
    monkeypatch.chdir(tmp_path)
    assert stock.refused(f"export {command}").startswith(message)


def test_a_damaged_record_is_explained_and_leaves_no_file(stock, tmp_path):
    stock("sales record Q0001 --price 30 --buyer-shipping 0 --marketplace local --fees 1")
    with closing(sqlite3.connect(stock.database)) as connection:
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute("UPDATE sales SET gross_amount_scale = 9e99")
        connection.commit()
    folder = tmp_path / "out"
    status, output, error = stock.run(f'export create --output "{folder.as_posix()}"')
    assert (status, output) == (1, "")
    assert error == "Error: export failed: a recorded amount is not a number\n"
    assert not folder.exists()


def test_an_export_of_a_database_that_is_not_there_creates_nothing(flipper, tmp_path):
    flipper.database.unlink()
    status, _, error = flipper.run(f'export create --output "{(tmp_path / "out").as_posix()}"')
    assert (status, error) == (1, "Error: the inventory database does not exist\n")
    assert not flipper.database.exists()
