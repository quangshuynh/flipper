"""The page about the owner's data: backups, the export, and the records check."""

import asyncio
import errno
import html
import json
import os
import re
import shlex
import shutil
import sqlite3
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from dotenv import dotenv_values

import main
import web.routes.data as data_page
from backup import service
from backup.portable import verify_export
from backup.service import verify_backup
from inventory.attachments import AttachmentService
from inventory.profile import mark_as_demo
from inventory.store import InventoryStore
from reports.records_check import RecordsBusyError
from sales.recording import ManualSales, SaleFacts, SellingCosts
from tests.web_client import local_client
from web.app import app
from web.context import open_store

ROOT = Path(__file__).parents[1]
NOW = datetime(2026, 12, 22, 15, 4, 5, tzinfo=timezone.utc)
NAME = "flipper-backup-20261222-150405"
SERIAL = "SN-4080-FE-00137"


@pytest.fixture
def browser(monkeypatch, tmp_path):
    """An empty database in a folder of its own. Backups go beside that folder by default."""
    for unset in ("FLIPPER_DATA_DIR", "FLIPPER_ATTACHMENT_ROOT", "FLIPPER_BACKUP_DIR"):
        monkeypatch.setenv(unset, "")
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "data" / "inventory.db"))
    monkeypatch.setattr(data_page, "_now", lambda: NOW)
    return local_client(app, follow_redirects=False)


@pytest.fixture
def backups(browser, tmp_path):
    return tmp_path / "backups"


@pytest.fixture
def store(browser, tmp_path):
    """One item with a serial number and a photo, and one that was sold."""
    store = InventoryStore(tmp_path / "data" / "inventory.db")
    for title, cost in (("RTX 4080", "560.00"), ("Ryzen 7 7700X", "165.00")):
        store.add(
            title=title, source="Local seller", acquired_at="2026-10-01", acquisition_cost=cost
        )
    browser.post("/inventory/Q0001/serials", data={"serial_number": SERIAL, "label": "Card"})
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(b"\xff\xd8\xff" + bytes(range(256)))
    AttachmentService(store).add("Q0001", photo)
    ManualSales(store).record(
        "Q0002", SaleFacts("eBay", "2026-11-02", 24000, 0), SellingCosts(3180, 895, True)
    )
    return store


def _text(response) -> str:
    """What a person reads: the page without its markup."""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", response.text)).split())


def _token(page) -> str:
    return re.search(r'name="form_token" value="([0-9a-f]+)"', page.text)[1]


def _back_up(browser, token=None):
    """Press "Back up now" on a page that was just opened."""
    token = token or _token(browser.get("/settings/data"))
    return browser.post("/settings/data/backup", data={"form_token": token})


def _follow(browser, response):
    assert response.status_code == 303, response.text[:400]
    return browser.get(response.headers["location"])


def _names(folder: Path) -> list[str]:
    return sorted(entry.name for entry in folder.iterdir()) if folder.exists() else []


def _listed(page) -> list[str]:
    return re.findall(r"<li><div><strong>([^<]+)</strong><small>", page.text)


def _put_backup(folder: Path, created: datetime, *, name: str = "", **changes) -> Path:
    """A backup as far as a listing looks at it: its manifest, and a database of that size."""
    backup = folder / (name or f"flipper-backup-{created:%Y%m%d-%H%M%S}")
    backup.mkdir(parents=True)
    (backup / "flipper_inventory.db").write_bytes(bytes(2048))
    manifest = {
        "format": "flipper-backup",
        "created_at": f"{created:%Y-%m-%dT%H:%M:%SZ}",
        "database": {"size_bytes": 2048},
        "attachments": {"count": 1, "total_bytes": 1_000_000},
    }
    (backup / "manifest.json").write_text(json.dumps(manifest | changes), encoding="utf-8")
    return backup


def _change(store, statement: str) -> None:
    """Break the records in a way that Flipper itself never would."""
    connection = sqlite3.connect(store.path)
    try:
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute(statement)
        connection.commit()
    finally:
        connection.close()


# The page


def test_the_settings_lead_to_a_page_that_works_without_any_record(browser, tmp_path):
    settings = browser.get("/settings")
    page = browser.get("/settings/data")

    assert 'href="/settings/data"' in settings.text
    assert page.status_code == 200
    assert "<h1>Your data</h1>" in page.text
    text = _text(page)
    assert "There is no backup yet." in text
    assert str(tmp_path / "backups") in text
    assert "A copy on the same drive as your records does not help when that drive fails" in text
    # Looking at the page changes nothing, not even an empty folder.
    assert not (tmp_path / "backups").exists()


@pytest.mark.parametrize("kept_apart", [False, True])
def test_the_page_says_where_the_records_are(browser, monkeypatch, tmp_path, kept_apart):
    monkeypatch.chdir(tmp_path)
    # A path in the settings can also begin at the folder in which Flipper was started.
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", "mine/inventory.db")
    files = tmp_path / ("photos" if kept_apart else "mine/attachments")
    monkeypatch.setenv("FLIPPER_ATTACHMENT_ROOT", "photos" if kept_apart else "")

    text = _text(browser.get("/settings/data"))

    assert (
        f"Where your records are {tmp_path / 'mine' / 'inventory.db'} "
        f"Attached files are in {files} ." in text
    )


def test_no_page_needs_a_script_or_an_inline_style(browser, store, backups):
    _put_backup(backups, NOW - timedelta(days=60))
    _change(store, "UPDATE inventory_items SET status = 'listed' WHERE inventory_id = 'Q0002'")
    for path in ("/settings/data", "/settings/data/check"):
        text = browser.get(path).text
        assert "<script" not in text and " style=" not in text and 'type="number"' not in text


# Backups


def test_back_up_now_stores_a_backup_that_passes_its_check(browser, store, backups):
    answer = _back_up(browser)

    assert _names(backups) == [NAME]
    assert verify_backup(backups / NAME).ok
    # Addresses end up in the access log, which is no place for the owner's folders.
    assert backups.parent.name not in answer.headers["location"]
    page = _follow(browser, answer)
    text = _text(page)
    assert (
        "Backup made and checked: 2 items, 1 sale, and 1 attached file. "
        f"It is called {NAME} and lies in the folder shown below." in text
    )
    assert "The newest backup is from 2026-12-22 15:04 UTC." in text
    assert "There is no backup yet" not in text
    assert _listed(page) == [NAME]


def test_an_empty_database_can_be_backed_up_too(browser, backups):
    text = _text(_follow(browser, _back_up(browser)))

    assert "Backup made and checked: 0 items, 0 sales, and 0 attached files." in text
    assert verify_backup(backups / NAME).ok


def test_files_that_belong_to_no_item_are_mentioned_because_they_are_not_in_the_backup(
    browser, store, tmp_path
):
    (tmp_path / "data" / "attachments" / "scan.pdf").write_bytes(b"%PDF-1.7")

    text = _text(_follow(browser, _back_up(browser)))

    assert "Not in it: 1 file from the attachment folder that no item uses." in text


def test_a_missing_file_is_named_with_the_command_that_lets_backups_go_on(
    browser, store, backups, monkeypatch
):
    monkeypatch.setattr(service, "time", SimpleNamespace(sleep=lambda seconds: None))
    [photo] = AttachmentService(store).list("Q0001")
    (store.path.parent / "attachments" / photo.stored_filename).unlink()

    answer = _back_up(browser)

    assert answer.status_code == 503
    text = _text(answer)
    assert f"No backup was made. Attachment {photo.attachment_id} of Q0001 is missing" in text
    [command] = re.findall(r"python main\.py (inventory remove-attachment \S+ \S+) removes", text)
    assert main.main(command.split()) == 0
    assert _back_up(browser).status_code == 303
    assert _names(backups) == [NAME]


def test_a_backup_goes_to_the_configured_folder(browser, store, backups, monkeypatch, tmp_path):
    monkeypatch.setenv("FLIPPER_BACKUP_DIR", str(tmp_path / "usb stick" / "flipper"))

    page = _follow(browser, _back_up(browser))

    assert _names(tmp_path / "usb stick" / "flipper") == [NAME]
    assert not backups.exists()
    assert str(tmp_path / "usb stick" / "flipper") in _text(page)


def test_a_second_click_leads_to_the_first_backup(browser, store, backups, monkeypatch):
    token = _token(browser.get("/settings/data"))
    first = _back_up(browser, token)
    monkeypatch.setattr(data_page, "_now", lambda: NOW + timedelta(seconds=2))

    second = _back_up(browser, token)

    assert (second.status_code, second.headers["location"]) == (303, first.headers["location"])
    assert _names(backups) == [NAME]


def test_two_clicks_at_the_same_moment_make_one_backup(browser, store, backups, monkeypatch):
    started, create = [], data_page.create_backup

    def slowly(*args, **kwargs):
        started.append(args)
        time.sleep(0.3)  # long enough for the other click to arrive
        return create(*args, **kwargs)

    monkeypatch.setattr(data_page, "create_backup", slowly)
    token = _token(browser.get("/settings/data"))
    with ThreadPoolExecutor(2) as clicks:
        answers = list(clicks.map(lambda _click: _back_up(browser, token), range(2)))

    assert len(started) == 1
    assert [answer.status_code for answer in answers] == [303, 303]
    assert answers[0].headers["location"] == answers[1].headers["location"]
    assert _names(backups) == [NAME]


def test_other_pages_do_not_have_to_wait_for_a_backup(browser, store, monkeypatch):
    create = data_page.create_backup

    def outside_the_event_loop(*args, **kwargs):
        with pytest.raises(RuntimeError, match="no running event loop"):
            asyncio.get_running_loop()
        return create(*args, **kwargs)

    monkeypatch.setattr(data_page, "create_backup", outside_the_event_loop)
    assert _back_up(browser).status_code == 303


@pytest.mark.parametrize(
    ("folder", "reason"),
    [
        ("data/backups", "Backup output must be outside the database directory"),
        ("files/backups", "Backup output must be outside the attachment directory"),
        ("taken", "There is a file where the folder should be."),
        ("taken/backups", "There is a file where the folder should be."),
    ],
)
def test_a_folder_that_cannot_hold_backups_is_explained(
    browser, store, monkeypatch, tmp_path, folder, reason
):
    (tmp_path / "taken").write_bytes(b"not a folder")
    monkeypatch.setenv("FLIPPER_ATTACHMENT_ROOT", str(tmp_path / "files"))
    monkeypatch.setenv("FLIPPER_BACKUP_DIR", str(tmp_path / folder))
    token = _token(browser.get("/settings/data"))

    answer = _back_up(browser, token)

    assert answer.status_code == 503
    assert f"No backup was made. {reason}" in _text(answer)
    assert "To use another folder, set FLIPPER_BACKUP_DIR in .env" in _text(answer)
    assert not (tmp_path / "data" / "backups").exists() and not (tmp_path / "files").exists()
    # Nothing was stored, so the same page may be used again once the folder is right.
    monkeypatch.setenv("FLIPPER_ATTACHMENT_ROOT", "")
    monkeypatch.setenv("FLIPPER_BACKUP_DIR", str(tmp_path / "right"))
    assert _back_up(browser, token).status_code == 303
    assert _names(tmp_path / "right") == [NAME]


def _refuse(error: Exception):
    def refuse(*_args, **_kwargs):
        raise error

    return refuse


@pytest.mark.parametrize(
    ("where", "error"),
    [
        ("os.fsync", OSError(errno.ENOSPC, "No space left on device")),
        ("_snapshot_database", sqlite3.OperationalError("database or disk is full")),
        ("_copy_file", OSError(errno.ENOSPC, "No space left on device")),
    ],
)
def test_a_full_drive_is_explained_and_leaves_nothing_behind(
    browser, store, backups, monkeypatch, where, error
):
    earlier = _put_backup(backups, NOW - timedelta(days=3))
    monkeypatch.setattr(f"backup.service.{where}", _refuse(error))

    answer = _back_up(browser)

    assert answer.status_code == 503
    assert "No backup was made. The drive is full." in _text(answer)
    assert _names(backups) == [earlier.name]
    assert _listed(answer) == [earlier.name]


def test_refused_access_names_the_folder_or_the_file_that_caused_it(
    browser, store, backups, monkeypatch
):
    hidden = backups / f".{NAME}.x1.partial"
    with monkeypatch.context() as patched:
        denied = PermissionError(errno.EACCES, "Permission denied", str(hidden))
        patched.setattr("backup.service.tempfile.mkdtemp", _refuse(denied))
        text = _text(_back_up(browser))
    assert f"No backup was made. Access to {backups} was refused." in text

    [photo] = (store.path.parent / "attachments").iterdir()
    denied = PermissionError(errno.EACCES, "Permission denied", str(photo))
    monkeypatch.setattr(service, "_copy_file", _refuse(denied))
    assert f"No backup was made. Access to {photo} was refused." in _text(_back_up(browser))
    assert _names(backups) == []


def test_any_other_problem_with_the_drive_is_reported_as_the_computer_words_it(
    browser, store, backups, monkeypatch
):
    monkeypatch.setattr(service, "_copy_file", _refuse(OSError(errno.EIO, "Input/output error")))

    answer = _back_up(browser)

    assert answer.status_code == 503
    assert "No backup was made. The computer reported: Input/output error." in _text(answer)
    assert _names(backups) == []


def test_a_backup_that_fails_its_final_check_does_not_stay(browser, store, backups, monkeypatch):
    create = data_page.create_backup

    def damaged(*args, **kwargs):
        made = create(*args, **kwargs)
        (made.path / "flipper_inventory.db").write_bytes(b"overwritten by something else")
        return made

    monkeypatch.setattr(data_page, "create_backup", damaged)

    answer = _back_up(browser)

    assert answer.status_code == 503
    assert "No backup was made. The finished backup failed its check: " in _text(answer)
    assert _names(backups) == []


# The backups that are there


def test_only_backups_are_listed_newest_first_and_no_more_than_ten(browser, backups):
    december = datetime(2026, 12, 1, 9, 30, tzinfo=timezone.utc)
    made = [_put_backup(backups, december + timedelta(days=day)).name for day in range(11)]
    named = _put_backup(backups, december + timedelta(days=20), name="before the update").name

    page = browser.get("/settings/data")

    assert _listed(page) == [named, *reversed(made)][:10]
    text = _text(page)
    assert f"{named} 2026-12-21 09:30 UTC, 1.0 MB" in text
    assert "And 2 older ones." in text
    assert "The newest backup is from 2026-12-21 09:30 UTC, 1 day ago." in text


def test_anything_else_in_the_folder_is_ignored(browser, backups):
    real = _put_backup(backups, NOW - timedelta(days=2))
    (backups / "notes.txt").write_text("bought a new drive", encoding="utf-8")
    (backups / "photos").mkdir()
    shutil.copytree(real, backups / f".{NAME}.x1.partial")
    (_put_backup(backups, NOW, name="copied halfway") / "flipper_inventory.db").unlink()
    halfway = _put_backup(backups, NOW, name="copied almost")
    (halfway / "flipper_inventory.db").write_bytes(bytes(1024))
    _put_backup(backups, NOW, name="another program", format="photo-backup")
    _put_backup(backups, NOW, name="no moment", created_at="yesterday")
    _put_backup(backups, NOW, name="no size", database={})
    for number, content in enumerate(('{"name": "extension"}', "[]", "not json", "")):
        folder = backups / f"other {number}"
        folder.mkdir()
        (folder / "manifest.json").write_text(content, encoding="utf-8")

    page = browser.get("/settings/data")

    assert page.status_code == 200
    assert _listed(page) == [real.name]
    assert "older one" not in _text(page)


# A demo


@pytest.fixture
def demo(browser, tmp_path, monkeypatch):
    """A demo beside the real records, opened with the owner's own settings for everything else."""
    store = InventoryStore(tmp_path / "data" / "demo" / "inventory.db")
    store.initialize()
    with store.transaction() as connection:
        mark_as_demo(connection)
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(store.path))
    monkeypatch.setenv("FLIPPER_BACKUP_DIR", str(tmp_path / "backups"))
    return store.path.parent


def test_a_demo_keeps_its_backups_in_its_own_folder(browser, demo, backups):
    mine = _put_backup(backups, NOW - timedelta(days=3))
    # A backup of real records has no place in a demo.
    assert "Restore a backup" not in _text(browser.get("/settings/data"))

    page = _follow(browser, _back_up(browser))

    assert _names(demo / "backups") == [NAME] and _names(backups) == [mine.name]
    assert _listed(page) == [NAME]
    text = _text(page)
    assert f"Where this demo is {demo / 'inventory.db'} " in text
    assert "Where your records are" not in text
    assert f"{demo / 'backups'} This folder belongs to the demo and is deleted with it." in text
    # Neither of these would do the owner any good, and the second would replace real records.
    assert "FLIPPER_BACKUP_DIR" not in text
    assert "To switch to the restored records" not in text
    assert "The restored records are examples too, so there is nothing to switch to." in text


@pytest.mark.parametrize("said", [True, False])
def test_a_backup_of_a_demo_is_never_taken_for_one_of_the_owners(
    browser, demo, backups, monkeypatch, tmp_path, said
):
    """Somebody can move one there, and an earlier version put them there itself."""
    made = service.create_backup(demo / "inventory.db", backups, name="of the demo").path
    if not said:
        manifest = json.loads((made / "manifest.json").read_text(encoding="utf-8"))
        del manifest["demonstration_data"]
        (made / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "data" / "inventory.db"))

    page = browser.get("/settings/data")
    assert "There is no backup yet." in _text(page) and _listed(page) == []

    mine = _put_backup(backups, NOW - timedelta(days=40))
    page = browser.get("/settings/data")
    assert _listed(page) == [mine.name] and "of the demo" not in page.text
    assert "The newest backup is 40 days old." in _text(page)


@pytest.mark.parametrize(
    ("age", "sentence"),
    [
        (timedelta(0), "The newest backup is from 2026-12-22 15:04 UTC."),
        (timedelta(hours=23), "The newest backup is from 2026-12-21 16:04 UTC."),
        (timedelta(days=1), "The newest backup is from 2026-12-21 15:04 UTC, 1 day ago."),
        (timedelta(days=30), "The newest backup is from 2026-11-22 15:04 UTC, 30 days ago."),
        (timedelta(days=30, minutes=1), "The newest backup is 30 days old. Without a newer one,"),
        (timedelta(days=45), "The newest backup is 45 days old. Without a newer one,"),
        # A clock that was wrong. The page gives the moment and claims no age.
        (timedelta(days=-2), "The newest backup is from 2026-12-24 15:04 UTC."),
    ],
)
def test_the_page_says_how_old_the_newest_backup_is(browser, backups, age, sentence):
    _put_backup(backups, NOW - age)
    page = browser.get("/settings/data")
    assert sentence in _text(page)
    assert ('class="caution"' in page.text) is (age > timedelta(days=30))


def test_a_folder_that_cannot_be_read_does_not_look_like_an_empty_one(
    browser, backups, monkeypatch
):
    backups.write_bytes(b"not a folder")
    text = _text(browser.get("/settings/data"))
    assert "Flipper cannot look into the backup folder." in text
    assert "There is a file where the folder should be." in text
    assert "There is no backup yet" not in text

    denied = PermissionError(errno.EACCES, "Permission denied", str(backups))
    monkeypatch.setattr(Path, "iterdir", _refuse(denied))
    text = _text(browser.get("/settings/data"))
    assert f"Access to {backups} was refused." in text
    assert "There is no backup yet" not in text


@pytest.mark.skipif(os.name != "nt", reason="only Windows has drive letters")
def test_a_drive_that_is_not_connected_is_named_as_the_reason(browser, store, monkeypatch):
    letter = next(name for name in "ZYXWVUTSRQP" if not Path(f"{name}:/").exists())
    monkeypatch.setenv("FLIPPER_BACKUP_DIR", f"{letter}:\\backups")

    text = _text(browser.get("/settings/data"))
    answer = _back_up(browser)

    reason = "The drive it is on cannot be found. Check that it is connected."
    assert f"Flipper cannot look into the backup folder. {reason}" in text
    assert "There is no backup yet" not in text
    assert answer.status_code == 503
    assert f"No backup was made. {reason}" in _text(answer)


def _restore_command(page) -> list[str]:
    """The command that the page shows, without "python main.py" in front."""
    command = html.unescape(re.search(r"<pre[^>]*><code>(.+?)</code>", page.text)[1])
    program, script, *arguments = shlex.split(command)
    assert (program, script) == ("python", "main.py")
    return arguments


def test_the_restore_command_on_the_page_works_as_it_is(browser, store, monkeypatch, tmp_path):
    _put_backup(tmp_path / "backups", NOW - timedelta(days=9))
    page = _follow(browser, _back_up(browser))
    assert "There is no button for this on purpose." in _text(page)

    assert main.main(_restore_command(page)) == 0
    # Then the page asks for exactly this, and Flipper runs on the restored records.
    restored = tmp_path / f"{NAME}-restored"
    monkeypatch.setenv("FLIPPER_DATA_DIR", str(restored))
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", "")
    assert "RTX 4080" in browser.get("/inventory").text
    assert str(tmp_path / "backups") in browser.get("/settings/data").text


def test_a_new_computer_shows_how_to_bring_a_backup_there(browser, store, monkeypatch, tmp_path):
    """Flipper was only just installed, and the backup is still on a USB stick."""
    made = service.create_backup(store.path, tmp_path / "usb stick").path
    here = tmp_path / "new" / "flipper"
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(here / "data" / "flipper_inventory.db"))

    page = browser.get("/settings/data")

    text = _text(page)
    assert "There is no backup yet." in text and "It restores the newest backup" not in text
    assert "copy .env.example and name the copy .env" in text
    command = _restore_command(page)
    assert command.count("path of your backup") == 1
    # Nothing happens as long as nobody has put the path in.
    assert main.main(command) == 1 and _names(here) == ["data"]
    command[command.index("path of your backup")] = str(made)
    assert main.main(command) == 0
    restored = InventoryStore(here / "flipper-backup-restored" / "flipper_inventory.db")
    assert restored.get("Q0001").title == "RTX 4080"
    # The other way that the page offers: with the backup in its folder, the command is complete.
    assert f"Or copy the backup into {here / 'backups'} and open this page again" in text
    shutil.copytree(made, here / "backups" / made.name)
    assert str(here / "backups" / made.name) in _restore_command(browser.get("/settings/data"))


def test_the_guide_for_another_computer_works_as_it_is_written(
    browser, store, backups, monkeypatch, tmp_path
):
    guide = (ROOT / "docs" / "guides" / "data-export.md").read_text(encoding="utf-8")
    [steps] = re.findall(r"^## Move to another computer$(.+?)^## ", guide, re.M | re.S)
    [command] = re.findall(r"^ +python main\.py (.+)$", steps, re.M)
    [setting] = re.findall(r"^ +(FLIPPER_DATA_DIR=.+)$", steps, re.M)
    # The old computer, and the USB stick.
    assert "**Back up now**" in steps
    _back_up(browser)
    copied = shutil.copytree(backups / NAME, tmp_path / "usb stick" / NAME)
    # The new one, on which nothing is set yet.
    here = tmp_path / "new" / "flipper"
    here.mkdir(parents=True)
    monkeypatch.chdir(here)
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", "")
    records = tmp_path / "new" / "my records"
    paths = {f"E:\\{NAME}": str(copied), "C:\\my-records": str(records)}
    for path, real in paths.items():
        assert path in command
        command = command.replace(path, real.replace("\\", "/"))
        setting = setting.replace(path, real)
    assert main.main(shlex.split(command)) == 0
    assert _names(here) == []
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert example.count("\nFLIPPER_DATA_DIR=\n") == 1
    (here / ".env").write_text(
        example.replace("\nFLIPPER_DATA_DIR=\n", f"\n{setting}\n"), encoding="utf-8"
    )
    for variable, value in dotenv_values(here / ".env").items():
        monkeypatch.setenv(variable, value)

    assert "RTX 4080" in browser.get("/inventory").text
    [photo] = AttachmentService(open_store()).list("Q0001")
    copy = browser.get(f"/inventory/Q0001/attachments/{photo.attachment_id}").content
    assert copy == (tmp_path / "photo.jpg").read_bytes()
    text = _text(browser.get("/settings/data"))
    assert f"Where your records are {records / 'flipper_inventory.db'} " in text
    assert "There is no backup yet." in text


def test_a_backup_can_be_restored_while_the_backup_folder_cannot_be_used(browser, backups):
    backups.write_bytes(b"not a folder")
    page = browser.get("/settings/data")
    assert "path of your backup" in _restore_command(page)
    assert "Or copy the backup into" not in _text(page)


def test_the_page_still_helps_when_the_database_is_damaged(browser, store, backups):
    made = _put_backup(backups, NOW - timedelta(days=1))
    browser.get("/settings/data")
    store.path.write_bytes(b"no longer a database")

    page = browser.get("/settings/data")

    assert page.status_code == 200
    assert _listed(page) == [made.name]
    assert "Restore a backup" in _text(page)
    refused = _back_up(browser)
    assert refused.status_code == 503
    assert "No backup was made." in _text(refused)
    assert _names(backups) == [made.name]


# Export


@pytest.mark.parametrize("serials", [False, True])
def test_the_download_is_a_complete_export_of_that_moment(browser, store, tmp_path, serials):
    page = browser.get("/settings/data").text
    form = re.search(
        r'<form[^>]*method="get" action="/settings/data/export.zip".*?</form>', page, re.S
    )
    assert re.search(r'type="checkbox"[^>]* name="serials" value="yes"', form[0])

    answer = browser.get("/settings/data/export.zip", params={"serials": "yes"} if serials else {})

    assert answer.status_code == 200
    assert answer.headers["content-type"] == "application/zip"
    assert answer.headers["cache-control"] == "no-store"
    assert answer.headers["content-disposition"] == (
        'attachment; filename="flipper-export-20261222T150405Z.zip"'
    )
    archive = tmp_path / "export.zip"
    archive.write_bytes(answer.content)
    export = verify_export(archive)
    assert export.created_at == "2026-12-22T15:04:05Z"
    assert (export.row_counts["inventory_items"], export.row_counts["sales"]) == (2, 1)
    assert (export.serials_included, export.attachment_count) == (serials, 0)
    with zipfile.ZipFile(archive) as files:
        everything = b"".join(files.read(name) for name in files.namelist())
    assert (SERIAL.encode() in everything) is serials


def test_an_empty_database_can_be_exported_and_the_page_explains_the_file(browser, tmp_path):
    archive = tmp_path / "export.zip"
    archive.write_bytes(browser.get("/settings/data/export.zip").content)
    assert verify_export(archive).row_counts["inventory_items"] == 0

    page = browser.get("/settings/data")
    text = _text(page)
    assert "Keep it private" in text
    assert "do not use it as a backup: Flipper cannot load it again" in text
    assert "only the command line can add your attached files to it" in text
    assert "stays in the file" in text
    for address in ("/exports/inventory.csv", "/exports/sales.csv"):
        assert f'href="{address}" download' in page.text
        assert browser.get(address).status_code == 200


def test_an_export_that_cannot_be_made_is_explained_on_the_page(browser, store):
    _change(store, "DELETE FROM sales")

    answer = browser.get("/settings/data/export.zip?serials=yes")

    assert answer.status_code == 503
    assert "content-disposition" not in answer.headers
    text = _text(answer)
    assert "No file was made. The database is damaged: some records refer to records" in text
    # The answer is the same page, with the choice as it was made.
    assert re.search(r'name="serials" value="yes"[^>]*checked', answer.text)
    assert "Back up now" in text


# Records check


def test_an_empty_database_has_nothing_to_add_up(browser):
    page = browser.get("/settings/data/check")
    text = _text(page)
    assert page.status_code == 200
    assert "No items and no sales are recorded yet, so there is nothing to add up." in text
    assert "Everything adds up" not in text


def test_records_that_agree_are_reported_with_what_was_checked(browser, store):
    page = browser.get("/settings/data/check")
    text = _text(page)
    assert "Checked 2 items, 1 sale, and 2 selling costs. Everything adds up." in text
    assert "Problems" not in text and "Worth a look" not in text
    assert 'href="/settings/data"' in page.text


def test_a_contradiction_is_explained_and_leads_to_the_item_and_the_sale(browser, store):
    _change(store, "UPDATE inventory_items SET status = 'listed' WHERE inventory_id = 'Q0002'")

    page = browser.get("/settings/data/check")

    text = _text(page)
    assert page.status_code == 200
    assert "Checked 2 items, 1 sale, and 2 selling costs. 1 problem found." in text
    assert "Q0002 is listed, but sale S000001 still counts." in text
    assert "Everything adds up" not in text
    for address in ("/inventory/Q0002", "/sales/S000001"):
        assert f'<a href="{address}">' in page.text
        assert browser.get(address).status_code == 200


def test_something_unusual_is_shown_after_the_problems(browser, store):
    _change(store, "UPDATE inventory_items SET quantity = 3 WHERE inventory_id = 'Q0001'")
    text = _text(browser.get("/settings/data/check"))
    assert "2 selling costs. No problems found, but 1 thing is worth a look." in text
    assert "Q0001 stands for 3 units." in text
    assert "Everything adds up" not in text

    _change(store, "UPDATE inventory_items SET status = 'listed' WHERE inventory_id = 'Q0002'")
    text = _text(browser.get("/settings/data/check"))
    assert text.index("Q0002 is listed") < text.index("Worth a look") < text.index("Q0001 stands")


def test_a_finding_about_no_single_record_reads_as_a_sentence(browser, store):
    _change(store, "UPDATE sale_id_sequence SET last_value = 0")
    page = browser.get("/settings/data/check")
    assert "<li><div>The counter for sale ids is at 0, below the highest number" in page.text


def test_a_record_that_no_report_can_read_is_a_problem_with_a_link(browser, store):
    _change(store, "UPDATE sales SET sold_at = '2026-11-31T00:00:00Z'")

    answer = browser.get("/settings/data/check")

    assert answer.status_code == 200
    assert '<a href="/sales/S000001">S000001</a> has a sale date that does not exist' in answer.text
    assert "Your newest backup may still have it." in _text(answer)
    assert "Everything adds up" not in _text(answer)


def test_a_check_that_could_not_finish_never_looks_like_a_good_result(browser, store, monkeypatch):
    busy = RecordsBusyError("your records kept changing during the check; try again in a moment")
    monkeypatch.setattr(data_page, "check_records", _refuse(busy))

    answer = browser.get("/settings/data/check")

    text = _text(answer)
    assert answer.status_code == 503
    assert "The check did not finish, so it says nothing about your records." in text
    assert "Your records kept changing during the check; try again in a moment." in text
    assert "Checked" not in text and "adds up" not in text


@pytest.mark.parametrize(
    ("damage", "detail"),
    [
        ("UPDATE sales SET gross_amount_minor = 'much'", ""),
        ("UPDATE sales SET gross_amount_scale = 9e99", ""),
        ("DROP TABLE item_expenses", "no such table: item_expenses"),
    ],
)
def test_records_that_cannot_be_read_are_explained(browser, store, damage, detail):
    _change(store, damage)

    answer = browser.get("/settings/data/check")

    text = _text(answer)
    assert answer.status_code == 503
    assert f"Something in the database cannot be read ({detail}" in text
    assert "go back to your newest backup" in text
    assert "Checked" not in text and "adds up" not in text
