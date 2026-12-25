"""What a command writes keeps the characters that the owner typed, in a file and on a console."""

import io
import subprocess
import sys
from pathlib import Path

import pytest

import main
from tests.command_line import CommandLine

ROOT = Path(__file__).parents[1]
# The inch mark has no place in the old encoding that Windows gives to a file. The other two have
# one there, but it is another one than in UTF-8.
TITLE = "Samsung 870 EVO 2.5\N{DOUBLE PRIME} SSD \N{EN DASH} 1 TB, 100 \N{DEGREE SIGN}F"

# As in conftest.py, the .env of a developer stays out of it.
_PROGRAM = """
import sys
import dotenv
dotenv.load_dotenv = lambda *args, **kwargs: False
import main
sys.exit(main.main())
"""


class _Console(io.TextIOWrapper):
    def isatty(self):
        return True


@pytest.fixture
def item(tmp_path, capsys, monkeypatch):
    """An item with that title, and an environment in which nobody chose an encoding."""
    for name in ("PYTHONIOENCODING", "PYTHONUTF8"):
        monkeypatch.delenv(name, raising=False)
    flipper = CommandLine(tmp_path / "inventory.db", capsys, monkeypatch)
    flipper(f'inventory add --title "{TITLE}"')
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(flipper.database))
    return flipper


def _redirected(folder, *words):
    """Run a command as a program of its own, as ``> text.txt 2> notes.txt`` does."""
    files = folder / "text.txt", folder / "notes.txt"
    with files[0].open("wb") as text, files[1].open("wb") as notes:
        command = [sys.executable, "-c", _PROGRAM, *words]
        assert subprocess.run(command, cwd=ROOT, stdout=text, stderr=notes).returncode == 0
    return [file.read_bytes() for file in files]


def test_a_text_that_goes_into_a_file_is_written_in_utf_8(item, tmp_path):
    text, _ = _redirected(tmp_path, "inventory", "listing-text", "Q0001", "ebay")
    assert text.decode("utf-8").startswith(TITLE), "and not with a byte order mark"


def test_so_is_a_message_that_goes_into_a_file(item, tmp_path):
    target = tmp_path / f"{TITLE}.csv"
    _, notes = _redirected(tmp_path, "reports", "export", "inventory", "--output", str(target))
    assert notes.decode("utf-8").splitlines() == [f"Wrote {target}"]


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
@pytest.mark.parametrize("chosen_by", ["console", "owner"])
def test_an_encoding_that_somebody_chose_stays_and_never_stops_a_command(
    item, tmp_path, monkeypatch, stream, chosen_by
):
    if chosen_by == "owner":
        monkeypatch.setenv("PYTHONIOENCODING", "cp1252")
    kind = _Console if chosen_by == "console" else io.TextIOWrapper
    output = kind(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(sys, stream, output)
    words = {
        "stdout": ["inventory", "show", "Q0001"],
        "stderr": ["reports", "export", "inventory", "--output", str(tmp_path / f"{TITLE}.csv")],
    }[stream]
    assert main.main(words) == 0
    output.flush()
    assert b"2.5\\u2033 SSD \x96 1 TB, 100 \xb0F" in output.buffer.getvalue()
