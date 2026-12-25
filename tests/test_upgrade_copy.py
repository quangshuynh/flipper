"""Before an upgrade changes anything, a complete copy of the old database is kept beside it."""

import logging
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

import pytest

import web.context as web_context
from backup.portable import export_portable
from inventory import migrations, upgrade_copy
from inventory.migrations import CURRENT_SCHEMA_VERSION
from inventory.profile import mark_as_demo
from inventory.store import InventoryStore
from inventory.upgrade_copy import UpgradeStoppedError
from tests.schema_helpers import database_at_version
from tests.test_schema_upgrade import FIXTURE, contents
from tests.web_client import local_client
from web.app import app

COPY = "inventory.before-upgrade-v15.db"
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def folder(tmp_path):
    return tmp_path / "data"


@pytest.fixture
def database(folder):
    """The records of somebody who used the previous release, alone in their folder."""
    folder.mkdir()
    path = folder / "inventory.db"
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript(FIXTURE.read_text(encoding="utf-8"))
    return path


def _names(folder):
    return sorted(path.name for path in folder.iterdir())


def _version(path):
    return len(contents(path)["schema_migrations"])


def _said(caplog):
    return [record.getMessage() for record in caplog.records if record.name == "inventory.store"]


# The copy


def test_the_records_are_kept_as_they_were_before_the_upgrade(database, folder, caplog):
    before = contents(database)

    store = InventoryStore(database)
    assert len(store.list()) == len(before["inventory_items"])
    store.list_sales()

    assert _names(folder) == [COPY, "inventory.db"]
    assert contents(folder / COPY) == before
    assert _version(database) == CURRENT_SCHEMA_VERSION
    # Once, although every operation looks whether there is something to upgrade.
    [said] = _said(caplog)
    assert said == (
        "Your records were upgraded for this version of Flipper. "
        f"A copy from before the upgrade is kept in {folder / COPY}"
    )
    assert caplog.records[-1].levelno == logging.WARNING, "shown without any setting"


def test_the_message_has_the_whole_path_of_a_database_that_was_named_by_a_part_of_it(
    database, folder, caplog, monkeypatch
):
    monkeypatch.chdir(folder)
    InventoryStore("inventory.db").initialize()
    assert _said(caplog)[0].endswith(f"is kept in {folder / COPY}")


@pytest.mark.parametrize("version", [16, 20, 23])
def test_the_copy_is_named_after_the_version_it_can_be_used_with(tmp_path, monkeypatch, version):
    path = database_at_version(tmp_path / "records.sqlite", version, monkeypatch)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "INSERT INTO inventory_items (inventory_id, title, source, acquired_at, "
            "acquisition_cost_cents, quantity, status) "
            "VALUES ('Q0001', 'Old item', 'Local', '2026-01-01', 100, 1, 'acquired')"
        )
    InventoryStore(path).initialize()
    assert _names(tmp_path) == [f"records.before-upgrade-v{version}.sqlite", "records.sqlite"]
    assert _version(tmp_path / f"records.before-upgrade-v{version}.sqlite") == version


def test_the_copy_also_has_what_is_not_in_the_file_of_the_database_yet(database, folder):
    """SQLite can keep the latest records in a second file, which a plain copy would miss."""
    with closing(sqlite3.connect(database)) as other_program:
        other_program.execute("PRAGMA journal_mode = WAL")
        with other_program:
            other_program.execute("UPDATE inventory_items SET notes = 'Written last'")
        assert b"Written last" not in database.read_bytes()

        InventoryStore(database).initialize()

        notes = {item["notes"] for item in contents(folder / COPY)["inventory_items"]}
        assert notes == {"Written last"}


def test_an_earlier_copy_is_never_overwritten(database, folder):
    (folder / COPY).write_bytes(b"the copy of another year")
    (folder / "inventory.before-upgrade-v15-2.db").mkdir()
    before = contents(database)

    InventoryStore(database).initialize()

    assert (folder / COPY).read_bytes() == b"the copy of another year"
    assert contents(folder / "inventory.before-upgrade-v15-3.db") == before


def test_the_rest_of_an_interrupted_copy_does_not_stand_in_the_way(database, folder):
    rest = folder / "inventory.before-upgrade-v15.partial.db"
    rest.write_bytes(b"SQLite format 3\x00 and nothing that makes sense")
    before = contents(database)

    InventoryStore(database).initialize()

    assert contents(folder / COPY) == before
    assert not rest.exists()


# When there is nothing to keep


def test_a_new_database_has_no_copy(folder, caplog):
    InventoryStore(folder / "inventory.db").initialize()
    assert _names(folder) == ["inventory.db"]
    assert _said(caplog) == []


def test_an_empty_database_has_no_copy(tmp_path, monkeypatch, caplog):
    database_at_version(tmp_path / "inventory.db", 20, monkeypatch)
    InventoryStore(tmp_path / "inventory.db").initialize()
    assert _names(tmp_path) == ["inventory.db"]
    assert _said(caplog) == []


def test_a_number_that_was_given_out_is_a_record_too(tmp_path, monkeypatch):
    """It must never be given out again, even if nothing with it is left."""
    path = database_at_version(tmp_path / "inventory.db", 20, monkeypatch)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("UPDATE inventory_id_sequence SET last_value = 7")
    InventoryStore(path).initialize()
    assert "inventory.before-upgrade-v20.db" in _names(tmp_path)


def test_nothing_is_kept_when_nothing_is_upgraded(database, folder, caplog):
    InventoryStore(database).initialize()
    (folder / COPY).unlink()
    caplog.clear()
    InventoryStore(database).list()
    assert _names(folder) == ["inventory.db"]
    assert _said(caplog) == []


def test_the_invented_records_of_a_demo_are_not_kept(tmp_path, monkeypatch):
    """Such a file would stop the demo from being replaced, and there is nothing to lose in it."""
    path = tmp_path / "inventory.db"
    with monkeypatch.context() as patched:
        patched.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS[:-1])
        store = InventoryStore(path)
        store.initialize()
        with store.transaction() as connection:
            mark_as_demo(connection)
            connection.execute("UPDATE inventory_id_sequence SET last_value = 7")
    InventoryStore(path).initialize()
    assert _version(path) == CURRENT_SCHEMA_VERSION
    assert _names(tmp_path) == ["inventory.db"]


def test_an_export_of_old_records_upgrades_only_its_own_copy_and_says_nothing(
    database, folder, tmp_path, caplog
):
    before = contents(database)
    export_portable(database, tmp_path / "exports")
    assert contents(database) == before
    assert _names(folder) == ["inventory.db"]
    assert _said(caplog) == []


# When the copy cannot be made


def _no_room(monkeypatch, pages):
    """Let SQLite itself find that the drive is full, after it has written ``pages`` pages."""
    connect = sqlite3.connect

    def small(path, **options):
        connection = connect(path, **options)
        if ".partial" in str(path):
            connection.execute(f"PRAGMA max_page_count = {pages}")
        return connection

    monkeypatch.setattr(upgrade_copy.sqlite3, "connect", small)


@pytest.mark.parametrize("pages", [1, 30])
def test_without_room_for_the_copy_nothing_is_changed(database, folder, monkeypatch, caplog, pages):
    before = database.read_bytes()
    with monkeypatch.context() as patched:
        _no_room(patched, pages)
        for _again in range(2):
            with pytest.raises(UpgradeStoppedError) as stopped:
                InventoryStore(database).list()
            assert str(stopped.value) == (
                "your records were not upgraded, and nothing was changed: there is no room in "
                f"{folder} for the copy that Flipper keeps before an upgrade"
            )
    assert _names(folder) == ["inventory.db"]
    assert database.read_bytes() == before
    assert _said(caplog) == []

    InventoryStore(database).initialize()
    assert _names(folder) == [COPY, "inventory.db"]


def test_a_copy_that_cannot_get_its_name_stops_the_upgrade(database, folder, monkeypatch):
    before = database.read_bytes()

    def refuse(source, target):
        raise PermissionError(13, "Permission denied", str(target))

    with monkeypatch.context() as patched:
        patched.setattr(upgrade_copy.os, "rename", refuse)
        patched.setattr(upgrade_copy, "_RENAME_DELAYS", (0.01, 0.01))
        with pytest.raises(UpgradeStoppedError, match="nothing was changed: the copy .* could not"):
            InventoryStore(database).initialize()
    assert _names(folder) == ["inventory.db"]
    assert database.read_bytes() == before


def test_a_rename_that_is_refused_for_a_moment_is_tried_again(database, folder, monkeypatch):
    rename, refusals = os.rename, iter(["first", "second"])

    def refuse_twice(source, target):
        if next(refusals, None):
            raise PermissionError(13, "Permission denied", str(target))
        rename(source, target)

    monkeypatch.setattr(upgrade_copy.os, "rename", refuse_twice)
    InventoryStore(database).initialize()
    assert _names(folder) == [COPY, "inventory.db"]


# Interruptions


def test_an_upgrade_that_fails_again_and_again_keeps_one_copy(
    database, folder, monkeypatch, caplog
):
    before = contents(database)

    def fails(connection):
        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as patched:
        patched.setattr(migrations, "MIGRATIONS", (*migrations.MIGRATIONS[:-1], (24, fails)))
        for _again in range(3):
            with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
                InventoryStore(database).initialize()
    assert contents(database) == before
    assert _said(caplog) == [], "nothing was upgraded"

    InventoryStore(database).initialize()
    assert _names(folder) == [COPY, "inventory.db"]
    assert contents(folder / COPY) == before
    assert len(_said(caplog)) == 1


_KILLED = """
import os, sys
from inventory import migrations, upgrade_copy
from inventory.store import InventoryStore

def killed(*args):
    os._exit(9)

if sys.argv[2] == "while the copy is written":
    upgrade_copy._give_name = killed
else:
    first, *others = migrations.MIGRATIONS
    migrations.MIGRATIONS = (first, (17, killed), *others[1:])
InventoryStore(sys.argv[1]).initialize()
"""


@pytest.mark.parametrize("moment", ["while the copy is written", "between two migrations"])
def test_an_upgrade_that_is_killed_is_made_up_for_at_the_next_start(database, folder, moment):
    before = contents(database)
    killed = subprocess.run([sys.executable, "-c", _KILLED, str(database), moment], cwd=ROOT)
    assert killed.returncode == 9
    left = _names(folder)
    assert (COPY in left) is (moment == "between two migrations"), left

    InventoryStore(database).initialize()

    assert _names(folder) == [COPY, "inventory.db"], "one copy, and nothing unfinished"
    assert contents(folder / COPY) == before
    after = contents(database)
    assert {name: after[name] for name in before if name != "schema_migrations"} == {
        name: rows for name, rows in before.items() if name != "schema_migrations"
    }


def test_several_programs_that_start_at_once_keep_one_copy(database, folder, caplog):
    before, start = contents(database), Barrier(4)

    def initialize(_number):
        start.wait()
        InventoryStore(database).initialize()

    with ThreadPoolExecutor(4) as programs:
        list(programs.map(initialize, range(4)))

    assert _names(folder) == [COPY, "inventory.db"]
    assert contents(folder / COPY) == before
    assert _version(database) == CURRENT_SCHEMA_VERSION
    assert len(_said(caplog)) == 1


# Where it is said


def test_a_command_says_it_once_and_only_on_the_error_stream(database, folder):
    command = [sys.executable, "main.py", "inventory", "--database", str(database), "list"]
    first, second = (
        subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
        for _run in range(2)
    )
    assert (first.returncode, second.returncode) == (0, 0)
    assert first.stderr.strip().endswith(f"is kept in {folder / COPY}")
    assert first.stderr.count("before-upgrade") == 1
    assert "Q0001" in first.stdout and first.stdout == second.stdout
    assert second.stderr == ""


def test_the_web_app_says_it_in_its_log(database, folder, monkeypatch, caplog):
    monkeypatch.setattr(web_context, "_initialized_databases", set())
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(database))
    with local_client(app) as browser:
        assert browser.get("/inventory").status_code == 200
        assert browser.get("/sales").status_code == 200
    assert _names(folder) == [COPY, "inventory.db"]
    assert len(_said(caplog)) == 1
