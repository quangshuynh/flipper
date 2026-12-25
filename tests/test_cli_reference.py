"""What holds for every command, and whether the reference page tells the truth."""

import argparse
import re
import shlex
import shutil
from decimal import Decimal
from pathlib import Path

import pytest

import main
from tests.command_line import CommandLine

ROOT = Path(__file__).parents[1]
PAGE = ROOT / "docs" / "reference" / "cli.md"


@pytest.fixture
def flipper(tmp_path, capsys, monkeypatch):
    return CommandLine(tmp_path / "inventory.db", capsys, monkeypatch)


def commands(parser=None, path=()):
    """Every command there is, with the words that call it."""
    groups = [
        action
        for action in (parser or main.build_parser())._actions
        if isinstance(action, argparse._SubParsersAction)
    ]
    if not groups:
        yield " ".join(path), parser
    for action in groups:
        for name, command in action.choices.items():
            yield from commands(command, (*path, name))


def options(parser):
    """The options of a command that its help shows. Those that ``main.py`` fills in are hidden."""
    return [
        action
        for action in parser._actions
        if action.option_strings and action.dest != "help" and action.help != argparse.SUPPRESS
    ]


def test_every_command_can_explain_itself():
    found = dict(commands())
    assert {"inventory serial add", "prospects buy", "reports monthly"} <= found.keys()
    for name, parser in found.items():
        text = parser.format_help()  # a stray percent sign in a help text would raise here
        if parser.get_default("handler"):
            assert "\N{EM DASH}" not in text, name
            assert parser.description, name


def test_every_option_says_what_to_type():
    silent = [
        f"{name} {action.option_strings[0]}"
        for name, parser in commands()
        for action in options(parser)
        if not (action.help or "").strip()
    ]
    assert silent == []


@pytest.mark.parametrize(
    "command", ["inventory list", "ebay orders", "auth hash-password", "web lan", "fees list"]
)
def test_an_option_that_does_not_exist_shows_how_that_command_is_written(capsys, command):
    with pytest.raises(SystemExit):
        main.build_parser().parse_args([*command.split(), "--nosuch"])
    usage, _, message = capsys.readouterr().err.partition("error: ")
    assert f" {command} [-h]" in usage
    assert message == "unknown option: --nosuch\n"


def test_no_option_ends_in_an_error_of_python_when_it_is_no_number():
    # argparse only catches what these raise when it is a ValueError, and that of Decimal is not.
    # A bare int or float would name the function instead of the number that belongs there.
    for name, parser in commands():
        for action in parser._actions:
            assert action.type not in (Decimal, int, float), f"{name}: {action.dest}"


@pytest.mark.parametrize(
    "command",
    [
        "inventory add --title Fan",
        "inventory list",
        "inventory show Q0001",
        "prospects list",
        "comparables list Q0001",
        "listings list",
        "offers list",
        "fees list",
        "sales return S000001",
        "reports portfolio",
    ],
)
def test_a_database_that_cannot_be_used_is_an_error_like_any_other(flipper, command):
    flipper.database.write_bytes(b"This is a text file, and not a database at all. " * 20)
    status, _, error = flipper.run(command)
    assert (status, error) == (1, f"Error: file is not a database: {flipper.database}\n")
    flipper.database.unlink()
    flipper.database.mkdir()
    status, _, error = flipper.run(command)
    assert (status, error) == (1, f"Error: unable to open database file: {flipper.database}\n")


def test_the_reference_names_every_command_in_full():
    page = PAGE.read_text("utf-8")
    missing = [name for name, _ in commands() if not re.search(rf"python main\.py {name}\b", page)]
    assert missing == []


def _explanations():
    """Each part of the page, together with what its section says before the first part."""
    for section in re.split(r"^(?=## )", PAGE.read_text("utf-8"), flags=re.MULTILINE):
        introduction, *parts = re.split(r"^(?=### )", section, flags=re.MULTILINE)
        yield from (introduction + part for part in parts or [""])


def test_the_reference_names_every_option_where_it_explains_the_command():
    explanations, missing = list(_explanations()), []
    for name, parser in commands():
        about = " ".join(
            text for text in explanations if re.search(rf"python main\.py {name}(?![\w-])", text)
        )
        for action in options(parser):
            if not re.search(rf"({'|'.join(action.option_strings)})(?![\w-])", about):
                missing.append(f"{name} {action.option_strings[0]}")
    assert missing == []


def test_no_command_of_the_manual_goes_on_in_a_second_line():
    # Only some terminals continue a line after "\\", and PowerShell is none of them.
    broken = [
        f"{page.name}: {line}"
        for page in (ROOT / "README.md", *(ROOT / "docs").rglob("*.md"))
        for line in page.read_text("utf-8").splitlines()
        if line.lstrip().startswith("python main.py") and line.endswith("\\")
    ]
    assert broken == []


def test_every_command_in_the_reference_can_be_read():
    # Those of the seller account and of the web app are only read here. They wait for a browser.
    # The commands of the demo are run by the test of its own guide.
    named = re.findall(r"python main\.py ?([^`\n]*)", PAGE.read_text("utf-8"))
    assert len(named) > 100
    for command in named:
        words = shlex.split(command.partition(" > ")[0])  # the rest is for the terminal
        if "--help" not in words:
            main.build_parser().parse_args(words)


def test_the_examples_in_the_reference_work_in_the_order_they_are_written(
    tmp_path, capsys, monkeypatch
):
    page = PAGE.read_text("utf-8")
    folder = tmp_path / "flipper"
    (folder / "data").mkdir(parents=True)
    shutil.copy(ROOT / "data" / "listings.json", folder / "data")
    flipper = CommandLine(folder / "data" / "flipper_inventory.db", capsys, monkeypatch)
    [prices] = re.findall(r"^```text\n(type,.+?)^```$", page, re.MULTILINE | re.DOTALL)
    (folder / "prices.csv").write_text(prices, encoding="utf-8")
    (folder / "receipt.pdf").write_bytes(b"%PDF-1.4 a synthetic receipt")
    monkeypatch.chdir(folder)
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(flipper.database))
    for name in ("FLIPPER_DATA_DIR", "FLIPPER_ATTACHMENT_ROOT", "DISCORD_WEBHOOK_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(main, "getpass", lambda prompt: "four words make one password")

    printed = {}
    for example in re.findall(r"^python main\.py ?(.*)$", page, re.MULTILINE):
        words = [printed.get(Path(word).name, word) for word in shlex.split(example)]
        if words[:1] in (["web"], ["demo"]):
            continue
        status, output, error = flipper.run_words(words, typed="SN-4417-XK92")
        assert status == 0, f"{example}\n{error}"
        for name, pattern in (
            ("ATTACHMENT_ID", r"^Attached (\S+) to "),
            ("EXPORT_FILE", r"^Wrote (.+\.zip)$"),
        ):
            if found := re.search(pattern, output, re.MULTILINE):
                printed[name] = found[1]
    assert printed.keys() == {"ATTACHMENT_ID", "EXPORT_FILE"}
