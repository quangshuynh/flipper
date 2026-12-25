import copy
import hashlib
import json
import os
import re
import shlex
import shutil
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

import backup.service as service
import main as cli
from backup.fingerprint import database_state
from backup.service import (
    BackupError,
    BackupStatus,
    RestoreError,
    create_backup,
    restore_backup,
    verify_backup,
    verify_restored,
)
from inventory.attachments import AttachmentService
from inventory.profile import mark_as_demo
from inventory.store import CURRENT_SCHEMA_VERSION, InventoryStore
from tests.crash import crash_while_writing
from tests.schema_helpers import database_at_version

NOW = datetime(2026, 9, 20, 12, 0, tzinfo=timezone.utc)
JPEG = b"\xff\xd8\xff" + b"synthetic-jpeg-bytes" * 50
PDF = b"%PDF-1.7\nsynthetic receipt\n%%EOF"
SECRET = "refresh-token-DO-NOT-COPY"


@pytest.fixture(autouse=True)
def isolated_storage_environment(monkeypatch):
    for name in (
        "FLIPPER_DATA_DIR",
        "FLIPPER_INVENTORY_DB",
        "FLIPPER_ATTACHMENT_ROOT",
        "FLIPPER_CREDENTIAL_BACKEND",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cli, "load_dotenv", lambda *args, **kwargs: None)


def payload(title="Camera"):
    return {
        "schema_version": 1,
        "opportunity": {"title": title},
        "source_facts": {},
        "assumptions": {},
        "comparables": [],
        "derived": {},
    }


def populate(data_dir: Path) -> InventoryStore:
    """Synthetic authoritative data covering every durable domain table."""
    store = InventoryStore(data_dir / "flipper_inventory.db", clock=lambda: NOW)
    store.add(
        title="Known zero",
        source="curb",
        acquired_at="2026-09-01",
        acquisition_cost="0.00",
        notes="free; cost is a known zero",
    )
    store.add(
        title="Recorder",
        source="thrift",
        acquired_at="2026-09-02",
        acquisition_cost="12.34",
        marketplace="ebay",
        marketplace_item_id="137744631273",
        marketplace_sku="Q0002",
    )
    store.transition_status("Q0002", "listed")
    store.adopt_ebay_listing(
        "Q0005",
        title="Unknown history",
        source=None,
        acquired_at=None,
        acquisition_cost=None,
        marketplace_item_id="item-5",
        marketplace_sku="Q0005",
    )
    sale, _ = store.import_sale(
        inventory_id="Q0002",
        marketplace="ebay",
        external_order_id="12-34567-89012",
        external_line_item_id="line-1",
        marketplace_sku="Q0002",
        quantity=1,
        gross_amount=Decimal("83.07"),
        currency="USD",
        sold_at=datetime(2026, 9, 15, 12, 34, 56, tzinfo=timezone.utc),
        item_revenue=Decimal("75.00"),
        buyer_shipping=Decimal("8.07"),
        marketplace_tax=Decimal("3.98"),
    )
    store.add_sale_cost(
        sale.sale_id, category="marketplace_fee", amount=Decimal("12.24"), note="final value"
    )
    store.import_ebay_finances_cost(
        sale.sale_id,
        category="shipping_cost",
        amount=Decimal("5.100"),
        currency="USD",
        external_transaction_id="txn-1",
        external_component_key="label",
    )
    store.set_reconciliation_confirmation(sale.sale_id, "fees", confirmed=True)
    store.add_valuation_snapshot(
        "Q0001",
        analyzed_at=NOW,
        currency="USD",
        estimated_market_value=Decimal("50"),
        expected_resale_value=Decimal("45.00"),
        asking_price=Decimal("0"),
        ideal_buy_price=Decimal("20"),
        estimated_gross_profit=Decimal("45"),
        estimated_roi=None,
        deal_score=7,
    )
    snapshot = store.save_research_snapshot(
        opportunity_identity="manual:camera",
        source="estate-sale",
        title="Camera",
        category="electronics",
        currency="USD",
        asking_price=Decimal("20.250"),
        expected_resale=Decimal("80"),
        expected_profit=None,
        payload=payload(),
        save_token="a" * 32,
    )
    store.link_research_snapshot(snapshot.snapshot_id, "Q0001")
    store.set_sourcing_travel("Q0001", round_trip_miles="12.5", fuel_cost="0", travel_minutes=30)
    service_ = AttachmentService(store)
    (data_dir.parent / "photo.jpg").write_bytes(JPEG)
    (data_dir.parent / "receipt.pdf").write_bytes(PDF)
    service_.add("Q0002", data_dir.parent / "photo.jpg", category="product_photo")
    service_.add("Q0001", data_dir.parent / "receipt.pdf", category="receipt")
    return store


def tree_digest(root: Path) -> dict[str, tuple[str, int]]:
    """Content hash and mtime of every file below root, for no-mutation assertions."""
    return {
        path.relative_to(root).as_posix(): (
            hashlib.sha256(path.read_bytes()).hexdigest(),
            path.stat().st_mtime_ns,
        )
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


def backup_files(backup: Path) -> set[str]:
    return {path.relative_to(backup).as_posix() for path in backup.rglob("*")}


def table_rows(database: Path) -> dict[str, list]:
    connection = sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)
    try:
        tables = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
            )
        ]
        return {
            table: [
                tuple((type(value).__name__, value) for value in row)
                for row in connection.execute(f'SELECT * FROM "{table}" ORDER BY rowid')
            ]
            for table in tables
        }
    finally:
        connection.close()


def reseal(backup: Path, **overrides) -> None:
    """Rewrite manifest facts from the backup's current contents, as a careful forger would."""
    manifest = json.loads((backup / "manifest.json").read_text())
    database = backup / "flipper_inventory.db"
    state = database_state(database, immutable=True)
    manifest["database"]["sha256"] = hashlib.sha256(database.read_bytes()).hexdigest()
    manifest["database"]["size_bytes"] = database.stat().st_size
    manifest["logical_fingerprint"]["sha256"] = state.fingerprint
    manifest["table_row_counts"] = state.table_row_counts
    manifest["counters"] = state.counters
    manifest["schema_migrations"] = state.schema_versions
    manifest["flipper_schema_version"] = state.schema_version
    manifest.update(overrides)
    write_manifest(backup, manifest, seal=True)


def write_manifest(backup: Path, manifest: dict, *, seal: bool) -> None:
    if seal:
        manifest = service._seal(manifest)
    (backup / "manifest.json").write_text(json.dumps(manifest, indent=2))


@pytest.fixture
def source(tmp_path):
    store = populate(tmp_path / "data")
    return SimpleNamespace(
        store=store,
        database=store.path,
        data_dir=tmp_path / "data",
        attachments=tmp_path / "data" / "attachments",
    )


@pytest.fixture
def made(source, tmp_path):
    result = create_backup(source.database, tmp_path / "backups", name="b1", clock=lambda: NOW)
    return result.path


@pytest.fixture(scope="module")
def recorded(tmp_path_factory):
    """The manifest of a complete backup, which no test may change."""
    folder = tmp_path_factory.mktemp("recorded")
    store = populate(folder / "data")
    return create_backup(store.path, folder / "backups", clock=lambda: NOW).manifest


# Backup creation


def test_populated_backup_is_valid_complete_and_exact(source, tmp_path):
    result = create_backup(source.database, tmp_path / "backups", clock=lambda: NOW)

    assert result.path == tmp_path / "backups" / "flipper-backup-20260920-120000"
    assert verify_backup(result.path).status is BackupStatus.VALID
    manifest = result.manifest
    assert manifest["format"] == "flipper-backup"
    assert manifest["format_version"] == 1
    assert manifest["created_at"] == "2026-09-20T12:00:00Z"
    assert manifest["flipper_schema_version"] == CURRENT_SCHEMA_VERSION
    assert manifest["schema_migrations"] == list(range(1, CURRENT_SCHEMA_VERSION + 1))
    assert manifest["counters"] == {"q_number": 5, "s_number": 1, "c_number": 2}
    assert manifest["credentials_included"] is False
    counts = manifest["table_row_counts"]
    assert counts["inventory_items"] == 3
    assert counts["sales"] == 1
    assert counts["sale_costs"] == 2
    assert counts["sale_reconciliation_confirmations"] == 1
    assert counts["valuation_snapshots"] == 1
    assert counts["research_snapshots"] == 1
    assert counts["sourcing_travel"] == 1
    assert counts["inventory_attachments"] == 2
    assert manifest["logical_fingerprint"]["sha256"] == database_state(source.database).fingerprint
    # Every stored value, including NULL-vs-zero, scaled money, timestamps, JSON text, external
    # identities, and confirmations, is carried over exactly.
    assert table_rows(result.path / "flipper_inventory.db") == table_rows(source.database)
    attachments = manifest["attachments"]
    assert attachments["count"] == 2
    assert attachments["total_bytes"] == len(JPEG) + len(PDF)
    for entry in attachments["files"]:
        copied = (result.path / entry["path"]).read_bytes()
        assert copied == (source.attachments / Path(entry["path"]).name).read_bytes()
        assert entry["sha256"] == hashlib.sha256(copied).hexdigest()
    # No absolute or source-location path leaks into the manifest.
    assert not any(tmp_path.name in value or ":\\" in value for value in strings(manifest))


def test_backup_preserves_unknown_known_zero_and_exact_money(made):
    rows = table_rows(made / "flipper_inventory.db")
    columns = [
        row[1]
        for row in sqlite3.connect(made / "flipper_inventory.db").execute(
            "PRAGMA table_info(inventory_items)"
        )
    ]
    items = {row[columns.index("inventory_id")][1]: row for row in rows["inventory_items"]}
    cost = columns.index("acquisition_cost_cents")
    assert items["Q0001"][cost] == ("int", 0)
    assert items["Q0005"][cost] == ("NoneType", None)
    with sqlite3.connect(made / "flipper_inventory.db") as connection:
        assert connection.execute(
            "SELECT gross_amount_minor, gross_amount_scale, checkout_total_minor FROM sales"
        ).fetchone() == (8307, 2, None)
        assert connection.execute(
            "SELECT amount_minor, amount_scale FROM sale_costs WHERE source = 'ebay_finances'"
        ).fetchone() == (51, 1)


def test_empty_database_backup_has_no_attachments(tmp_path):
    database = tmp_path / "data" / "flipper_inventory.db"
    InventoryStore(database).initialize()

    result = create_backup(database, tmp_path / "out", name="empty")

    assert verify_backup(result.path).ok
    assert result.manifest["counters"] == {"q_number": 0, "s_number": 0, "c_number": 0}
    assert result.manifest["attachments"]["count"] == 0
    assert backup_files(result.path) == {"manifest.json", "flipper_inventory.db", "attachments"}
    assert set(result.manifest["table_row_counts"].values()) <= {0, CURRENT_SCHEMA_VERSION, 1}


def test_backup_leaves_source_database_and_attachments_unchanged(source, tmp_path):
    before = tree_digest(source.data_dir)

    create_backup(source.database, tmp_path / "out")

    assert tree_digest(source.data_dir) == before
    assert not list(source.data_dir.glob("*-journal"))
    # The source remains usable afterwards.
    assert source.store.get("Q0001").title == "Known zero"


def test_backup_excludes_uncommitted_concurrent_write(source, tmp_path):
    writer = sqlite3.connect(source.database, timeout=30)
    writer.execute("BEGIN IMMEDIATE")
    writer.execute("UPDATE inventory_id_sequence SET last_value = 99")
    writer.execute("UPDATE inventory_items SET notes = 'uncommitted' WHERE inventory_id = 'Q0001'")
    # This journal belongs to a program that is still running, so it is left alone.
    assert source.database.with_name(f"{source.database.name}-journal").exists()
    try:
        result = create_backup(source.database, tmp_path / "out", name="during")
    finally:
        writer.commit()
        writer.close()

    assert verify_backup(result.path).ok
    assert result.manifest["counters"]["q_number"] == 5
    with sqlite3.connect(result.path / "flipper_inventory.db") as connection:
        notes = connection.execute(
            "SELECT notes FROM inventory_items WHERE inventory_id = 'Q0001'"
        ).fetchone()[0]
    assert notes == "free; cost is a known zero"
    assert source.store.get("Q0001").notes == "uncommitted"


def test_backup_during_continuous_writes_is_one_consistent_state(source, tmp_path):
    stop = threading.Event()
    errors = []

    def write():
        store = InventoryStore(source.database, reuse_schema_check=True)
        count = 0
        try:
            while not stop.is_set() and count < 400:
                store.add(
                    title=f"Concurrent {count}",
                    source="load",
                    acquired_at="2026-09-03",
                    acquisition_cost="1.00",
                )
                count += 1
        except Exception as exc:  # pragma: no cover - surfaced by the assertion below
            errors.append(exc)

    thread = threading.Thread(target=write)
    thread.start()
    try:
        results = [
            create_backup(source.database, tmp_path / "out", name=f"b{index}") for index in range(3)
        ]
    finally:
        stop.set()
        thread.join()

    assert errors == []
    for result in results:
        assert verify_backup(result.path).ok
        with sqlite3.connect(result.path / "flipper_inventory.db") as connection:
            last = connection.execute("SELECT last_value FROM inventory_id_sequence").fetchone()[0]
            highest = connection.execute(
                "SELECT MAX(CAST(substr(inventory_id, 2) AS INTEGER)) FROM inventory_items"
            ).fetchone()[0]
            count = connection.execute("SELECT COUNT(*) FROM inventory_items").fetchone()[0]
        # The allocator and the rows it allocated were captured from the same commit.
        assert last == highest
        assert result.manifest["table_row_counts"]["inventory_items"] == count


def test_a_backup_works_right_after_a_crash(source, tmp_path):
    before = database_state(source.database)
    journal = crash_while_writing(source.database)

    result = create_backup(source.database, tmp_path / "out")

    assert verify_backup(result.path).ok
    assert result.manifest["logical_fingerprint"]["sha256"] == before.fingerprint
    # The records themselves are as they were before the change that was never finished.
    assert not journal.exists()
    assert database_state(source.database) == before


def test_the_check_of_restored_records_works_right_after_a_crash(made, tmp_path):
    restored = restore_backup(made, tmp_path / "restored").destination
    journal = crash_while_writing(restored / "flipper_inventory.db")
    assert verify_restored(made, restored).ok
    assert not journal.exists()


def test_several_programs_can_ask_right_after_a_crash(source):
    before = database_state(source.database)
    crash_while_writing(source.database)
    with ThreadPoolExecutor(4) as programs:
        states = list(programs.map(database_state, [source.database] * 4))
    assert states == [before] * 4


def test_existing_backup_destination_is_never_overwritten(made, source, tmp_path):
    before = tree_digest(made)

    with pytest.raises(BackupError, match="already exists"):
        create_backup(source.database, tmp_path / "backups", name="b1")

    assert tree_digest(made) == before
    assert [path.name for path in (tmp_path / "backups").iterdir()] == ["b1"]


def test_failed_backup_leaves_no_artifact(source, tmp_path, monkeypatch):
    calls = []
    original = service._copy_file

    def failing_copy(src, dst):
        calls.append(src)
        if len(calls) == 2:
            raise OSError("disk full")
        return original(src, dst)

    monkeypatch.setattr(service, "_copy_file", failing_copy)
    with pytest.raises(OSError, match="disk full"):
        create_backup(source.database, tmp_path / "out", name="broken")

    assert list((tmp_path / "out").iterdir()) == []


def test_failed_final_verification_leaves_no_artifact(source, tmp_path, monkeypatch):
    monkeypatch.setattr(
        service,
        "verify_backup",
        lambda path: service.VerificationResult(BackupStatus.INVALID, ("simulated",)),
    )
    with pytest.raises(BackupError, match="simulated"):
        create_backup(source.database, tmp_path / "out", name="unverified")
    assert list((tmp_path / "out").iterdir()) == []


def test_missing_referenced_attachment_fails_instead_of_claiming_completeness(
    source, tmp_path, monkeypatch
):
    monkeypatch.setattr(service, "time", SimpleNamespace(sleep=lambda seconds: None))
    victim = sorted(source.attachments.iterdir())[0]
    victim.unlink()

    with pytest.raises(BackupError, match="is missing: there is no file"):
        create_backup(source.database, tmp_path / "out", name="incomplete")

    assert list((tmp_path / "out").iterdir()) == []


def suggested_command(message: str) -> list[str]:
    """The arguments of the command that a refused backup or export proposes."""
    [command] = re.findall(r"python main\.py (inventory remove-attachment \S+ \S+)", message)
    return shlex.split(command)


def test_a_missing_file_stops_backups_only_until_its_entry_is_removed(
    source, tmp_path, monkeypatch
):
    monkeypatch.setattr(service, "time", SimpleNamespace(sleep=lambda seconds: None))
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(source.database))
    [photo] = AttachmentService(source.store).list("Q0002")
    file = source.attachments / photo.stored_filename
    file.unlink()

    with pytest.raises(BackupError) as refused:
        create_backup(source.database, tmp_path / "out")

    message = str(refused.value)
    assert f"attachment {photo.attachment_id} of Q0002 is missing" in message
    assert str(file) in message
    # A file name can hold a person's name, so messages use the attachment ID.
    assert photo.original_filename not in message
    assert cli.main(suggested_command(message)) == 0
    result = create_backup(source.database, tmp_path / "out")
    assert result.manifest["attachments"]["count"] == 1


def test_a_removal_that_was_interrupted_does_not_stop_backups_for_good(
    source, tmp_path, monkeypatch
):
    monkeypatch.setattr(service, "time", SimpleNamespace(sleep=lambda seconds: None))
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(source.database))
    [photo] = AttachmentService(source.store).list("Q0002")
    file = source.attachments / photo.stored_filename
    file.replace(source.attachments / f".{photo.attachment_id}.removing")

    with pytest.raises(BackupError) as refused:
        create_backup(source.database, tmp_path / "out")
    assert cli.main(suggested_command(str(refused.value))) == 0

    result = create_backup(source.database, tmp_path / "out")
    assert result.manifest["attachments"]["count"] == 1
    assert result.unreferenced_files == ()


def test_many_missing_files_are_counted_instead_of_all_being_named(source, tmp_path, monkeypatch):
    monkeypatch.setattr(service, "time", SimpleNamespace(sleep=lambda seconds: None))
    for _copy in range(5):
        AttachmentService(source.store).add("Q0001", tmp_path / "photo.jpg")
    for file in source.attachments.iterdir():
        file.unlink()

    with pytest.raises(BackupError) as refused:
        create_backup(source.database, tmp_path / "out")

    message = str(refused.value)
    assert message.count("is missing: there is no file") == 3
    assert message.endswith("; and 4 more files are missing")


@pytest.mark.parametrize(
    ("missing", "ending"), [(3, " removes its entry"), (4, "; and one more file is missing")]
)
def test_only_files_that_are_not_named_are_counted(source, tmp_path, monkeypatch, missing, ending):
    monkeypatch.setattr(service, "time", SimpleNamespace(sleep=lambda seconds: None))
    for _copy in range(missing - 2):
        AttachmentService(source.store).add("Q0001", tmp_path / "photo.jpg")
    for file in source.attachments.iterdir():
        file.unlink()

    with pytest.raises(BackupError) as refused:
        create_backup(source.database, tmp_path / "out")

    assert str(refused.value).count("is missing: there is no file") == 3
    assert str(refused.value).endswith(ending)


def test_attachment_removal_in_flight_is_retried(source, tmp_path, monkeypatch):
    victim = sorted(source.attachments.iterdir())[0]
    parked = victim.with_name(".parked")
    victim.replace(parked)

    def put_back(_seconds):
        # A real refusal of the final rename waits here too, when the file is already back.
        if parked.exists():
            parked.replace(victim)

    monkeypatch.setattr(service, "time", SimpleNamespace(sleep=put_back))

    result = create_backup(source.database, tmp_path / "out", name="retried")

    assert result.manifest["source"]["capture_attempts"] == 2
    assert result.manifest["attachments"]["count"] == 2
    assert verify_backup(result.path).ok


@pytest.mark.parametrize("for_good", [False, True])
def test_a_file_that_vanishes_while_it_is_copied(source, tmp_path, monkeypatch, for_good):
    copy_file, refusals = service._copy_file, []

    def vanished(file, target):
        if for_good or not refusals:
            refusals.append(file)
            raise FileNotFoundError(2, "No such file or directory", str(file))
        return copy_file(file, target)

    monkeypatch.setattr(service, "time", SimpleNamespace(sleep=lambda seconds: None))
    monkeypatch.setattr(service, "_copy_file", vanished)

    if for_good:
        with pytest.raises(BackupError, match="is missing: there is no file"):
            create_backup(source.database, tmp_path / "out", name="vanished")
        assert list((tmp_path / "out").iterdir()) == []
    else:
        result = create_backup(source.database, tmp_path / "out", name="vanished")
        assert result.manifest["source"]["capture_attempts"] == 2
        assert result.manifest["attachments"]["count"] == 2


def test_a_folder_that_appears_during_the_backup_is_left_alone(source, tmp_path, monkeypatch):
    out = tmp_path / "out"

    def appear(staging):
        (out / "b1").mkdir()
        (out / "b1" / "mine.txt").write_text("not a backup")
        return verify_backup(staging)

    monkeypatch.setattr(service, "verify_backup", appear)
    with pytest.raises(BackupError, match="appeared during capture; refusing to overwrite"):
        create_backup(source.database, out, name="b1")

    assert [path.name for path in out.rglob("*")] == ["b1", "mine.txt"]


def test_a_stored_file_name_cannot_lead_out_of_the_attachment_folder(source, tmp_path):
    [photo] = AttachmentService(source.store).list("Q0002")
    (source.data_dir / "outside.jpg").write_bytes(JPEG)
    with closing(sqlite3.connect(source.database)) as connection:
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute(
            "UPDATE inventory_attachments SET stored_filename = '../outside.jpg' "
            "WHERE attachment_id = ?",
            (photo.attachment_id,),
        )
        connection.commit()

    with pytest.raises(BackupError) as refused:
        create_backup(source.database, tmp_path / "out")

    assert str(refused.value) == (f"attachment {photo.attachment_id} has an unsafe stored filename")
    assert list((tmp_path / "out").iterdir()) == []


def test_attachment_size_disagreeing_with_metadata_is_refused(source, tmp_path):
    [photo] = AttachmentService(source.store).list("Q0002")
    victim = source.attachments / photo.stored_filename
    victim.write_bytes(victim.read_bytes()[:-1])

    with pytest.raises(BackupError) as refused:
        create_backup(source.database, tmp_path / "out", name="mismatch")

    message = str(refused.value)
    assert f"attachment {photo.attachment_id} of Q0002 was altered: {victim} has" in message
    assert f"has {len(JPEG) - 1} bytes instead of {len(JPEG)}" in message
    assert suggested_command(message)[-2:] == ["Q0002", photo.attachment_id]
    assert list((tmp_path / "out").iterdir()) == []


def test_unreferenced_attachment_files_are_reported_excluded_and_untouched(source, tmp_path):
    (source.attachments / "stray.jpg").write_bytes(JPEG)
    (source.attachments / ".abc.tmp").write_bytes(b"partial")

    result = create_backup(source.database, tmp_path / "out", name="orphans")

    assert result.unreferenced_files == (".abc.tmp", "stray.jpg")
    assert result.manifest["source"]["unreferenced_attachment_files_excluded"] == 2
    assert not (result.path / "attachments" / "stray.jpg").exists()
    assert (source.attachments / "stray.jpg").exists()
    assert verify_backup(result.path).ok


@pytest.mark.parametrize("inside", ["data", "data/attachments", "data/attachments/deeper"])
def test_backup_output_inside_source_tree_is_refused(source, tmp_path, inside):
    with pytest.raises(BackupError, match="must be outside"):
        create_backup(source.database, tmp_path / inside)
    assert not (tmp_path / "data" / "attachments" / "deeper").exists()


# A demo keeps its backups to itself


@pytest.fixture
def demo(tmp_path):
    """An empty demo, in a folder of its own like every demo."""
    store = InventoryStore(tmp_path / "demo" / "inventory.db")
    store.initialize()
    with store.transaction() as connection:
        mark_as_demo(connection)
    return store.path


def test_a_backup_says_whether_its_records_are_examples(source, demo, tmp_path):
    real = create_backup(source.database, tmp_path / "backups", name="real")
    example = create_backup(demo, tmp_path / "backups", name="demo")

    assert real.manifest["demonstration_data"] is False
    assert example.manifest["demonstration_data"] is True
    assert not service.is_demo_backup(real.path, real.manifest)
    assert service.is_demo_backup(example.path, example.manifest)
    assert verify_backup(real.path).ok and verify_backup(example.path).ok


@pytest.mark.parametrize("said", [False, "yes", None])
def test_a_backup_that_says_the_wrong_thing_about_its_records_is_invalid(demo, tmp_path, said):
    made = create_backup(demo, tmp_path / "backups").path
    reseal(made, demonstration_data=said)
    assert "demonstration_data" in "; ".join(verify_backup(made).problems)
    with pytest.raises(RestoreError, match="demonstration_data"):
        restore_backup(made, tmp_path / "restored")


def test_a_backup_from_before_manifests_said_so_is_asked_itself(source, demo, tmp_path):
    for database, expected in ((source.database, False), (demo, True)):
        made = create_backup(database, tmp_path / "backups", name=database.parent.name).path
        manifest = json.loads((made / "manifest.json").read_text())
        del manifest["demonstration_data"]
        write_manifest(made, manifest, seal=True)
        assert verify_backup(made).ok
        assert service.is_demo_backup(made, manifest) is expected


def test_only_a_demo_keeps_backups_in_its_own_folder(source, demo, tmp_path):
    folder = service.demo_backup_dir(demo)
    assert folder == tmp_path / "demo" / "backups"
    assert verify_backup(create_backup(demo, folder).path).ok
    for elsewhere in ("demo", "demo/more", "demo/backups/deeper", "demo/attachments"):
        with pytest.raises(BackupError, match="must be outside"):
            create_backup(demo, tmp_path / elsewhere)

    assert service.demo_backup_dir(source.database) is None
    with pytest.raises(BackupError, match="must be outside"):
        create_backup(source.database, source.data_dir / "backups")


def test_a_demo_is_recognized_right_after_a_crash(demo):
    """Otherwise its backup would go among the owner's own."""
    crash_while_writing(demo)
    assert service.demo_backup_dir(demo) == demo.parent / "backups"


def test_asking_whether_a_database_is_a_demo_changes_nothing(tmp_path, monkeypatch):
    """The page about backups asks, and it still has to help when the database is damaged."""
    old = database_at_version(tmp_path / "old" / "inventory.db", 15, monkeypatch)
    damaged = tmp_path / "damaged.db"
    damaged.write_bytes(b"not a database, but as long as the header of one would be" * 20)
    before = tree_digest(tmp_path)
    for database in (old, damaged, tmp_path / "missing" / "inventory.db"):
        assert service.demo_backup_dir(database) is None
    assert tree_digest(tmp_path) == before


def test_restoring_a_demo_says_that_the_records_are_examples(source, demo, tmp_path, capsys):
    said = {}
    for database in (source.database, demo):
        made = create_backup(database, tmp_path / "backups", name=database.parent.name).path
        target = tmp_path / f"{database.parent.name} restored"
        assert cli.main(["backup", "restore", str(made), "--destination", str(target)]) == 0
        said[database] = capsys.readouterr().out

    assert "example" not in said[source.database]
    assert "point FLIPPER_DATA_DIR at this directory" in said[source.database]
    # Nobody is told to run Flipper on invented records.
    assert "These are the example records of a demo, not your own." in said[demo]
    assert "FLIPPER_DATA_DIR" not in said[demo]


def test_the_manual_names_every_table_that_a_backup_preserves(source):
    page = Path(__file__).parents[1] / "docs" / "operations" / "backup-boundary.md"
    [preserved] = re.findall(
        r"preserves exactly:$(.+)^## What a backup never contains$",
        page.read_text(encoding="utf-8"),
        re.M | re.S,
    )
    with closing(sqlite3.connect(source.database)) as connection:
        tables = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        unnamed = {name for (name,) in tables if f"`{name}`" not in preserved}
    assert {name for name in unnamed if not name.endswith("_sequence")} == set()


def test_missing_source_is_not_created(tmp_path):
    absent = tmp_path / "data" / "absent.db"
    with pytest.raises(BackupError) as refused:
        create_backup(absent, tmp_path / "out")
    assert str(refused.value) == f"there is no database at {absent}"
    assert not (tmp_path / "data").exists()


def test_a_source_that_is_no_database_is_named(tmp_path):
    text = tmp_path / "data" / "text.db"
    text.parent.mkdir()
    text.write_text("This is a text file, and not a database at all. " * 20)
    with pytest.raises(BackupError) as refused:
        create_backup(text, tmp_path / "out")
    assert str(refused.value) == f"the database {text} could not be read: file is not a database"
    assert list((tmp_path / "out").iterdir()) == []


def test_non_flipper_database_is_refused(tmp_path):
    database = tmp_path / "data" / "other.db"
    database.parent.mkdir()
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE unrelated (value TEXT)")
    with pytest.raises(BackupError, match="not a Flipper database"):
        create_backup(database, tmp_path / "out")
    assert list((tmp_path / "out").iterdir()) == []


def test_newer_schema_source_is_refused_and_not_modified(source, tmp_path):
    with sqlite3.connect(source.database) as connection:
        connection.execute("INSERT INTO schema_migrations (version) VALUES (?)", (99,))
    before = tree_digest(source.data_dir)

    with pytest.raises(BackupError, match="^source database schema is newer than this Flipper"):
        create_backup(source.database, tmp_path / "out")

    assert tree_digest(source.data_dir) == before


# An index that SQLite lost track of, which reading the tables would not show, and a confirmation
# of a sale that does not exist.
DAMAGE = {
    "SQLite integrity_check reported 1 problem(s)": (
        "PRAGMA writable_schema = ON",
        "DELETE FROM sqlite_master WHERE name = 'extra'",
    ),
    "SQLite foreign_key_check reported 1 violation(s)": (
        "INSERT INTO sale_reconciliation_confirmations VALUES (999, 'fees', '2026')",
    ),
}


def damage(database: Path, problem: str) -> None:
    with closing(sqlite3.connect(database)) as connection:
        for statement in ("CREATE INDEX extra ON sales (currency)", *DAMAGE[problem]):
            connection.execute(statement)
        connection.commit()


@pytest.mark.parametrize("problem", DAMAGE)
def test_damaged_records_are_not_backed_up_as_if_they_were_whole(source, tmp_path, problem):
    damage(source.database, problem)

    with pytest.raises(BackupError) as refused:
        create_backup(source.database, tmp_path / "out")

    assert str(refused.value) == f"source database is not consistent: {problem}"
    assert list((tmp_path / "out").iterdir()) == []


def test_unsafe_backup_names_are_refused(source, tmp_path):
    for name in ("../escape", ".hidden", "a/b", ""):
        with pytest.raises(BackupError):
            create_backup(source.database, tmp_path / "out", name=name or "..")


# Credentials boundary


def test_credentials_env_and_unrelated_data_dir_files_are_never_captured(tmp_path, monkeypatch):
    data_dir = tmp_path / "srv" / "data"
    populate(data_dir)
    credentials = data_dir / "credentials"
    credentials.mkdir()
    (credentials / "ebay-seller.json").write_text(json.dumps({"refresh_token": SECRET}))
    (data_dir / ".env").write_text(f"EBAY_SELLER_CLIENT_SECRET={SECRET}\n")
    (data_dir / "notes.txt").write_text(SECRET)
    (data_dir / "flipper_seen.db").write_bytes(b"cache")
    monkeypatch.setenv("FLIPPER_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FLIPPER_CREDENTIAL_BACKEND", "file")

    assert cli.main(["backup", "create", "--output-dir", str(tmp_path / "out"), "--name", "b"]) == 0

    backup = tmp_path / "out" / "b"
    files = backup_files(backup)
    assert files - {"manifest.json", "flipper_inventory.db", "attachments"} == {
        entry["path"]
        for entry in json.loads((backup / "manifest.json").read_text())["attachments"]["files"]
    }
    for path in backup.rglob("*"):
        if path.is_file():
            assert SECRET.encode() not in path.read_bytes()
    manifest_text = (backup / "manifest.json").read_text()
    assert "ebay-seller.json" not in manifest_text
    assert '.env"' not in manifest_text


def test_attachment_root_misconfigured_as_data_dir_still_excludes_credentials(tmp_path):
    data_dir = tmp_path / "data"
    store = InventoryStore(data_dir / "flipper_inventory.db")
    store.add(title="Item", source="s", acquired_at="2026-09-01", acquisition_cost="1.00")
    (tmp_path / "photo.jpg").write_bytes(JPEG)
    AttachmentService(store, data_dir).add("Q0001", tmp_path / "photo.jpg")
    (data_dir / "credentials").mkdir()
    (data_dir / "credentials" / "ebay-seller.json").write_text(SECRET)
    (data_dir / ".env").write_text(SECRET)

    result = create_backup(store.path, tmp_path / "out", attachment_root=data_dir, name="b")

    assert len(list((result.path / "attachments").iterdir())) == 1
    assert {"credentials", ".env", "flipper_inventory.db"} <= set(result.unreferenced_files)
    for path in result.path.rglob("*"):
        if path.is_file():
            assert SECRET.encode() not in path.read_bytes()


# Verification


def test_verification_does_not_modify_backup(made):
    before = tree_digest(made)
    assert verify_backup(made).ok
    assert tree_digest(made) == before
    assert backup_files(made) == set(tree_digest(made)) | {"attachments"}


def test_modified_database_fails_hash_verification(made):
    database = made / "flipper_inventory.db"
    data = bytearray(database.read_bytes())
    data[-10] ^= 0xFF
    database.write_bytes(bytes(data))

    result = verify_backup(made)

    assert result.status is BackupStatus.INVALID
    assert "database sha256 does not match the manifest" in result.problems


def test_truncated_database_fails(made):
    database = made / "flipper_inventory.db"
    database.write_bytes(database.read_bytes()[:4096])

    result = verify_backup(made)

    assert result.status is BackupStatus.INVALID
    assert "database size does not match the manifest" in result.problems


def test_invalid_sqlite_fails_even_with_resealed_hash(made):
    database = made / "flipper_inventory.db"
    database.write_bytes(b"not a database" * 100)
    manifest = json.loads((made / "manifest.json").read_text())
    manifest["database"]["sha256"] = hashlib.sha256(database.read_bytes()).hexdigest()
    manifest["database"]["size_bytes"] = database.stat().st_size
    write_manifest(made, manifest, seal=True)

    result = verify_backup(made)

    assert result.status is BackupStatus.INVALID
    assert any("SQLite" in problem or "open" in problem for problem in result.problems)


def test_another_database_fails_even_with_resealed_hash(made):
    database = made / "flipper_inventory.db"
    database.unlink()
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE notes (text TEXT)")
    manifest = json.loads((made / "manifest.json").read_text())
    manifest["database"]["sha256"] = hashlib.sha256(database.read_bytes()).hexdigest()
    manifest["database"]["size_bytes"] = database.stat().st_size
    write_manifest(made, manifest, seal=True)

    result = verify_backup(made)

    assert result.status is BackupStatus.INVALID
    assert result.problems == (
        "database has no schema_migrations table; it is not a Flipper database",
    )


@pytest.mark.parametrize("problem", DAMAGE)
def test_a_damaged_database_fails_even_with_resealed_facts(made, problem):
    damage(made / "flipper_inventory.db", problem)
    reseal(made)

    result = verify_backup(made)

    assert result.status is BackupStatus.INVALID
    assert result.problems == (problem,)


def test_modified_manifest_fails_checksum(made):
    manifest = json.loads((made / "manifest.json").read_text())
    manifest["created_at"] = "2020-01-01T00:00:00Z"
    write_manifest(made, manifest, seal=False)

    result = verify_backup(made)

    assert result.status is BackupStatus.INVALID
    assert "manifest checksum mismatch" in result.problems[0]


def test_wrong_row_count_fails(made):
    manifest = json.loads((made / "manifest.json").read_text())
    manifest["table_row_counts"]["inventory_items"] = 99
    write_manifest(made, manifest, seal=True)

    result = verify_backup(made)

    assert result.status is BackupStatus.INVALID
    assert "table inventory_items has 3 rows; manifest records 99" in result.problems


def test_wrong_counter_fails(made):
    manifest = json.loads((made / "manifest.json").read_text())
    manifest["counters"]["q_number"] = 4
    write_manifest(made, manifest, seal=True)

    assert "Q/S/C counter values do not match the manifest" in verify_backup(made).problems


def test_substituted_logical_state_fails_fingerprint(made):
    with sqlite3.connect(made / "flipper_inventory.db") as connection:
        connection.execute("UPDATE inventory_items SET title = 'Changed' WHERE internal_id = 1")
    manifest = json.loads((made / "manifest.json").read_text())
    database = made / "flipper_inventory.db"
    manifest["database"]["sha256"] = hashlib.sha256(database.read_bytes()).hexdigest()
    manifest["database"]["size_bytes"] = database.stat().st_size
    write_manifest(made, manifest, seal=True)

    result = verify_backup(made)

    assert result.problems == ("logical fingerprint does not match the manifest",)


@pytest.mark.parametrize("seal", [True, False])
def test_unsupported_future_format_fails_safely(made, seal):
    manifest = json.loads((made / "manifest.json").read_text())
    manifest["format_version"] = 2
    write_manifest(made, manifest, seal=seal)

    result = verify_backup(made)

    assert result.status is BackupStatus.UNSUPPORTED_FORMAT
    assert "format version 2 is not supported" in result.problems[0]


def test_newer_schema_backup_fails_safely(made):
    with sqlite3.connect(made / "flipper_inventory.db") as connection:
        connection.execute("INSERT INTO schema_migrations (version) VALUES (?)", (99,))
    reseal(made)

    result = verify_backup(made)

    assert result.status is BackupStatus.NEWER_SCHEMA
    assert "v99" in result.problems[0]


def test_database_schema_disagreeing_with_manifest_is_invalid(made):
    with sqlite3.connect(made / "flipper_inventory.db") as connection:
        connection.execute("INSERT INTO schema_migrations (version) VALUES (?)", (99,))
    reseal(made, flipper_schema_version=CURRENT_SCHEMA_VERSION)
    manifest = json.loads((made / "manifest.json").read_text())
    manifest["schema_migrations"] = list(range(1, CURRENT_SCHEMA_VERSION + 1))
    write_manifest(made, manifest, seal=True)

    result = verify_backup(made)

    assert result.status is BackupStatus.INVALID
    assert any("does not match manifest" in problem for problem in result.problems)


def test_a_history_of_upgrades_with_a_gap_is_invalid(made):
    with closing(sqlite3.connect(made / "flipper_inventory.db")) as connection:
        connection.execute("DELETE FROM schema_migrations WHERE version = 5")
        connection.commit()
    reseal(made)

    assert verify_backup(made).problems == ("schema_migrations history is not contiguous",)


def test_a_manifest_with_another_history_of_upgrades_is_invalid(made):
    manifest = json.loads((made / "manifest.json").read_text())
    manifest["schema_migrations"].remove(5)
    write_manifest(made, manifest, seal=True)

    assert verify_backup(made).problems == (
        "schema_migrations history does not match the manifest",
    )


def test_missing_attachment_fails(made):
    victim = sorted((made / "attachments").iterdir())[0]
    victim.unlink()

    result = verify_backup(made)

    assert result.status is BackupStatus.INVALID
    assert any(problem.endswith("file is missing") for problem in result.problems)


def test_modified_attachment_fails(made):
    victim = sorted((made / "attachments").iterdir())[0]
    data = bytearray(victim.read_bytes())
    data[-1] ^= 0xFF
    victim.write_bytes(bytes(data))

    result = verify_backup(made)

    assert result.status is BackupStatus.INVALID
    assert any(problem.endswith("sha256 does not match") for problem in result.problems)


def test_an_attachment_that_differs_from_its_record_fails_even_when_resealed(made):
    manifest = json.loads((made / "manifest.json").read_text())
    [entry, _other] = manifest["attachments"]["files"]
    file = made / entry["path"]
    file.write_bytes(file.read_bytes() + b"more")
    entry["sha256"] = hashlib.sha256(file.read_bytes()).hexdigest()
    entry["size_bytes"] += len(b"more")
    manifest["attachments"]["total_bytes"] += len(b"more")
    write_manifest(made, manifest, seal=True)

    assert verify_backup(made).problems == (
        "attachment inventory does not match the database attachment records",
    )


def test_a_missing_part_of_a_backup_is_named(made, tmp_path):
    without_files = shutil.copytree(made, tmp_path / "without-files")
    shutil.rmtree(without_files / "attachments")
    without_database = shutil.copytree(made, tmp_path / "without-database")
    (without_database / "flipper_inventory.db").unlink()

    assert "attachments directory is missing" in verify_backup(without_files).problems
    assert verify_backup(without_database).problems == ("database file is missing",)


@pytest.mark.parametrize("location", ["notes.txt", "attachments/extra.jpg"])
def test_unexpected_files_make_backup_invalid(made, location):
    (made / location).write_bytes(b"extra")

    result = verify_backup(made)

    assert result.status is BackupStatus.INVALID
    assert any(Path(location).name in problem for problem in result.problems)


def test_missing_manifest_or_directory_is_not_a_backup(made, tmp_path):
    (made / "manifest.json").unlink()
    assert "manifest.json is missing" in verify_backup(made).problems[0]
    nowhere = verify_backup(tmp_path / "nowhere")
    assert nowhere.status is BackupStatus.INVALID
    assert nowhere.problems == (f"there is no backup folder {tmp_path / 'nowhere'}",)


@pytest.mark.parametrize(
    ("where", "value", "problem"),
    [
        ("created_at", 2026, "created_at is missing"),
        ("flipper_schema_version", "29", "schema version is missing"),
        ("flipper_schema_version", True, "schema version is missing"),
        ("schema_migrations", 29, "schema_migrations is missing"),
        ("schema_migrations", [1, "2"], "schema_migrations is missing"),
        ("demonstration_data", "no", "demonstration_data is malformed"),
        ("database", [], "database section is missing"),
        ("database.filename", "other.db", "database filename is unexpected"),
        ("database.sha256", 5, "database sha256 is malformed"),
        ("database.sha256", "a" * 63, "database sha256 is malformed"),
        ("database.size_bytes", "9", "database size is malformed"),
        ("database.size_bytes", -1, "database size is malformed"),
        ("logical_fingerprint", None, "logical fingerprint is missing"),
        ("logical_fingerprint.algorithm", "v2", "logical fingerprint algorithm is not supported"),
        ("logical_fingerprint.sha256", None, "logical fingerprint is malformed"),
        ("logical_fingerprint.sha256", "none", "logical fingerprint is malformed"),
        ("table_row_counts", [], "table_row_counts is malformed"),
        ("table_row_counts.sales", "1", "table_row_counts is malformed"),
        ("table_row_counts.sales", -1, "table_row_counts is malformed"),
        ("counters", None, "counters are malformed"),
        ("counters", {"q_number": 5}, "counters are malformed"),
        ("counters.q_number", "5", "counters are malformed"),
        ("credentials_included", None, "credentials_included must be false"),
        ("credentials_included", True, "credentials_included must be false"),
        ("attachments", None, "attachments section is missing"),
        ("attachments.directory", "files", "attachment directory differs"),
        ("attachments.files", None, "attachment file list is missing"),
        ("attachments.files.0", "photo.jpg", "attachment entry is malformed"),
        ("attachments.files.0.path", 5, "attachment path is unsafe"),
        ("attachments.files.0.path", "photo.jpg", "attachment path is unsafe"),
        ("attachments.files.0.path", "attachments/", "attachment path is unsafe"),
        ("attachments.files.0.path", "attachments/..", "attachment path is unsafe"),
        ("attachments.files.0.path", "attachments/.hidden.jpg", "attachment path is unsafe"),
        ("attachments.files.0.path", "attachments/a/b.jpg", "attachment path is unsafe"),
        ("attachments.files.0.path", "attachments/a\\b.jpg", "attachment path is unsafe"),
        ("attachments.files.0.path", "attachments/../../x.jpg", "attachment path is unsafe"),
        ("attachments.files.0.attachment_id", None, "attachment ID is missing"),
        ("attachments.files.0.size_bytes", "9", "attachment size is malformed"),
        ("attachments.files.0.size_bytes", -1, "attachment size is malformed"),
        ("attachments.files.0.sha256", None, "attachment sha256 is malformed"),
        ("attachments.files.0.sha256", "none", "attachment sha256 is malformed"),
        ("attachments.count", 3, "attachment count disagrees with files"),
        ("attachments.total_bytes", 3, "attachment total bytes disagree with files"),
    ],
)
def test_a_manifest_that_says_something_impossible_is_refused(
    recorded, tmp_path, where, value, problem
):
    """Everything a manifest says is checked before anything else, so no other file is needed."""
    manifest = copy.deepcopy(recorded)
    *parents, last = (int(part) if part.isdigit() else part for part in where.split("."))
    section = manifest
    for part in parents:
        section = section[part]
    section[last] = value
    write_manifest(tmp_path, manifest, seal=True)

    result = verify_backup(tmp_path)

    assert result.status is BackupStatus.INVALID
    assert result.problems == (f"manifest is malformed: {problem}",)


@pytest.mark.parametrize(
    ("field", "problem"),
    [
        ("attachment_id", "attachment ID is duplicated"),
        ("path", "attachment path is duplicated"),
    ],
)
def test_a_manifest_that_lists_a_file_twice_is_refused(recorded, tmp_path, field, problem):
    manifest = copy.deepcopy(recorded)
    [first, second] = manifest["attachments"]["files"]
    second[field] = first[field]
    write_manifest(tmp_path, manifest, seal=True)

    assert verify_backup(tmp_path).problems == (f"manifest is malformed: {problem}",)


@pytest.mark.parametrize(
    ("said", "problem"),
    [
        ([], "manifest does not describe a Flipper backup"),
        ({"format": "flipper-portable-export"}, "manifest does not describe a Flipper backup"),
        ({"format": "flipper-backup"}, "manifest format version is missing"),
        ({"format": "flipper-backup", "format_version": "1"}, "manifest format version is missing"),
    ],
)
def test_a_manifest_of_something_else_is_refused(tmp_path, said, problem):
    (tmp_path / "manifest.json").write_text(json.dumps(said))

    result = verify_backup(tmp_path)

    assert result.status is BackupStatus.INVALID
    assert result.problems == (problem,)


def test_verification_works_after_backup_is_moved(made, tmp_path):
    moved = tmp_path / "elsewhere" / "copy"
    shutil.copytree(made, moved)
    assert verify_backup(moved).ok


# Restore


def test_restore_creates_equivalent_new_destination(made, source, tmp_path):
    backup_before = tree_digest(made)
    destination = tmp_path / "restored" / "data"

    result = restore_backup(made, destination, active_database=source.database)

    assert result.destination == destination
    assert sorted(path.name for path in destination.iterdir()) == [
        "attachments",
        "flipper_inventory.db",
    ]
    restored_state = database_state(destination / "flipper_inventory.db")
    assert restored_state.fingerprint == database_state(source.database).fingerprint
    assert restored_state.fingerprint == result.manifest["logical_fingerprint"]["sha256"]
    for original in source.attachments.iterdir():
        assert (destination / "attachments" / original.name).read_bytes() == original.read_bytes()
    assert verify_restored(made, destination).ok
    assert tree_digest(made) == backup_before
    assert not list(destination.parent.glob(".*partial"))


def test_restored_instance_opened_by_flipper_stays_equivalent(made, tmp_path):
    destination = tmp_path / "restored"
    restore_backup(made, destination)

    store = InventoryStore(destination / "flipper_inventory.db")
    assert [record.inventory_id for record in store.list()] == ["Q0001", "Q0002", "Q0005"]
    assert store.get("Q0005").acquisition_cost is None
    attachments = AttachmentService(store).list("Q0002")
    assert AttachmentService(store).path_for(attachments[0]).read_bytes() == JPEG

    assert verify_restored(made, destination).ok


@pytest.mark.parametrize("existing", ["empty-dir", "file", "populated"])
def test_existing_destination_is_refused(made, tmp_path, existing):
    destination = tmp_path / "dest"
    if existing == "file":
        destination.write_text("keep")
    else:
        destination.mkdir()
        if existing == "populated":
            (destination / "flipper_inventory.db").write_bytes(b"keep")
    before = tree_digest(tmp_path / "dest") if destination.is_dir() else destination.read_bytes()

    with pytest.raises(RestoreError, match="already exists"):
        restore_backup(made, destination)

    after = tree_digest(tmp_path / "dest") if destination.is_dir() else destination.read_bytes()
    assert after == before


def test_corrupt_backup_cannot_restore(made, tmp_path):
    victim = sorted((made / "attachments").iterdir())[0]
    victim.write_bytes(b"\xff\xd8\xfftampered")

    with pytest.raises(RestoreError, match="backup is invalid"):
        restore_backup(made, tmp_path / "dest")

    assert not (tmp_path / "dest").exists()
    assert [path.name for path in tmp_path.iterdir() if "partial" in path.name] == []


def test_newer_schema_backup_cannot_restore(made, tmp_path):
    with sqlite3.connect(made / "flipper_inventory.db") as connection:
        connection.execute("INSERT INTO schema_migrations (version) VALUES (?)", (99,))
    reseal(made)

    with pytest.raises(RestoreError, match="newer_schema"):
        restore_backup(made, tmp_path / "dest")
    assert not (tmp_path / "dest").exists()


def test_partial_restore_cannot_masquerade_as_success(made, tmp_path, monkeypatch):
    original = service._copy_file
    calls = []

    def failing_copy(src, dst):
        calls.append(src)
        if len(calls) == 3:
            raise OSError("interrupted")
        return original(src, dst)

    monkeypatch.setattr(service, "_copy_file", failing_copy)
    with pytest.raises(OSError, match="interrupted"):
        restore_backup(made, tmp_path / "parent" / "dest")

    assert list((tmp_path / "parent").iterdir()) == []


def test_restore_that_fails_equivalence_is_discarded(made, tmp_path, monkeypatch):
    monkeypatch.setattr(
        service,
        "verify_restored",
        lambda backup, restored: service.VerificationResult(BackupStatus.INVALID, ("differs",)),
    )
    with pytest.raises(RestoreError, match="not equivalent"):
        restore_backup(made, tmp_path / "parent" / "dest")
    assert list((tmp_path / "parent").iterdir()) == []


@pytest.mark.parametrize("changed", ["the database", "an attachment"])
def test_a_backup_that_changes_while_it_is_restored_is_refused(
    made, tmp_path, monkeypatch, changed
):
    copy_file = service._copy_file

    def changed_meanwhile(file, target):
        size, sha256 = copy_file(file, target)
        is_database = file.name == "flipper_inventory.db"
        return size, "0" * 64 if is_database == (changed == "the database") else sha256

    monkeypatch.setattr(service, "_copy_file", changed_meanwhile)
    message = "^(backup database|attachment [0-9a-f-]+) changed while restoring$"
    with pytest.raises(RestoreError, match=message) as refused:
        restore_backup(made, tmp_path / "parent" / "dest")

    assert str(refused.value).startswith("backup database") == (changed == "the database")
    assert list((tmp_path / "parent").iterdir()) == []


def test_a_folder_that_appears_during_the_restore_is_left_alone(made, tmp_path, monkeypatch):
    destination = tmp_path / "parent" / "dest"

    def appear(backup, restored):
        destination.mkdir()
        (destination / "mine.txt").write_text("not a restore")
        return verify_restored(backup, restored)

    monkeypatch.setattr(service, "verify_restored", appear)
    with pytest.raises(RestoreError, match="appeared during restore; refusing to overwrite"):
        restore_backup(made, destination)

    assert [path.name for path in (tmp_path / "parent").rglob("*")] == ["dest", "mine.txt"]


def test_restore_refuses_active_and_ambiguous_locations(made, source, tmp_path):
    with pytest.raises(RestoreError, match="active database"):
        restore_backup(
            made,
            tmp_path / "new-data",
            active_database=tmp_path / "new-data" / "flipper_inventory.db",
        )
    with pytest.raises(RestoreError, match="active attachment"):
        restore_backup(made, source.attachments / "nested", active_database=source.database)
    with pytest.raises(RestoreError, match="active attachment"):
        restore_backup(
            made,
            tmp_path / "new-data",
            active_database=source.database,
            active_attachment_root=tmp_path / "new-data" / "attachments",
        )
    with pytest.raises(RestoreError, match="inside the backup"):
        restore_backup(made, made / "attachments" / "restored")
    before = tree_digest(source.data_dir)
    with pytest.raises(RestoreError, match="already exists"):
        restore_backup(made, source.data_dir, active_database=source.database)
    assert tree_digest(source.data_dir) == before


def test_restore_does_not_change_active_configuration(made, source, tmp_path, monkeypatch):
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(source.database))
    environment = dict(os.environ)
    before = tree_digest(source.data_dir)

    assert cli.main(["backup", "restore", str(made), "--destination", str(tmp_path / "r")]) == 0

    assert dict(os.environ) == environment
    assert tree_digest(source.data_dir) == before


def test_verify_restored_detects_divergence(made, tmp_path):
    destination = tmp_path / "restored"
    restore_backup(made, destination)
    (destination / "attachments" / "extra.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    assert (
        "unexpected file in attachments: extra.png" in verify_restored(made, destination).problems
    )
    (destination / "attachments" / "extra.png").unlink()

    InventoryStore(destination / "flipper_inventory.db").add(
        title="Added after restore", source="s", acquired_at="2026-09-21", acquisition_cost="1.00"
    )
    problems = verify_restored(made, destination).problems
    assert "logical fingerprint does not match the manifest" in problems
    assert "table inventory_items has 4 rows; manifest records 3" in problems


def test_verify_restored_names_a_missing_attachment_folder(made, tmp_path):
    destination = tmp_path / "restored"
    restore_backup(made, destination)
    shutil.rmtree(destination / "attachments")

    assert "attachments directory is missing" in verify_restored(made, destination).problems


def test_verify_restored_reports_missing_database(made, tmp_path):
    result = verify_restored(made, tmp_path / "nothing")
    assert result.problems == ("database is missing or cannot be opened",)


# CLI


def test_cli_backup_verify_restore_and_fingerprint_round_trip(source, tmp_path, capsys):
    database = str(source.database)
    out = tmp_path / "out"

    assert cli.main(["backup", "--database", database, "create", "--output-dir", str(out)]) == 0
    created = capsys.readouterr().out
    assert "Created verified backup" in created
    assert "Credentials and secrets: excluded" in created
    backup = next(out.iterdir())

    assert cli.main(["backup", "verify", str(backup)]) == 0
    assert "Backup: valid" in capsys.readouterr().out

    restored = tmp_path / "restored"
    assert (
        cli.main(
            [
                "backup",
                "--database",
                database,
                "restore",
                str(backup),
                "--destination",
                str(restored),
            ]
        )
        == 0
    )
    assert "Flipper configuration was not changed" in capsys.readouterr().out

    assert cli.main(["backup", "verify-restore", str(backup), str(restored)]) == 0
    assert "logically equivalent" in capsys.readouterr().out

    assert cli.main(["backup", "fingerprint", database]) == 0
    source_output = capsys.readouterr().out
    assert cli.main(["backup", "fingerprint", str(restored / "flipper_inventory.db")]) == 0
    assert capsys.readouterr().out == source_output
    assert "Counters: Q 5 | S 1 | C 2" in source_output


def test_cli_verify_exit_codes_distinguish_failures(made, capsys):
    manifest = json.loads((made / "manifest.json").read_text())
    manifest["format_version"] = 7
    write_manifest(made, manifest, seal=True)
    assert cli.main(["backup", "verify", str(made)]) == 3
    assert "unsupported_format" in capsys.readouterr().out

    manifest["format_version"] = 1
    manifest["flipper_schema_version"] = 99
    write_manifest(made, manifest, seal=True)
    assert cli.main(["backup", "verify", str(made)]) == 4

    manifest["flipper_schema_version"] = CURRENT_SCHEMA_VERSION
    manifest["created_at"] = "tampered"
    write_manifest(made, manifest, seal=False)
    assert cli.main(["backup", "verify", str(made)]) == 1


def test_cli_errors_are_clean(source, tmp_path, capsys):
    assert (
        cli.main(
            [
                "backup",
                "--database",
                str(source.database),
                "create",
                "--output-dir",
                str(source.data_dir / "backups"),
            ]
        )
        == 1
    )
    assert "must be outside" in capsys.readouterr().err
    absent, text = tmp_path / "absent.db", tmp_path / "text.db"
    text.write_text("This is a text file, and not a database at all. " * 20)
    assert cli.main(["backup", "fingerprint", str(absent)]) == 1
    assert capsys.readouterr().err == f"Error: there is no database at {absent}\n"
    assert not absent.exists()
    assert cli.main(["backup", "fingerprint", str(text)]) == 1
    assert capsys.readouterr().err == f"Error: file is not a database: {text}\n"


def test_a_drive_that_is_not_there_is_not_taken_for_a_missing_database(source, monkeypatch, capsys):
    def refused(*_args, **_options):
        raise FileNotFoundError(2, "The system cannot find the path specified", "Q:/backups")

    monkeypatch.setattr(cli, "create_backup", refused)
    command = ["backup", "--database", str(source.database), "create", "--output-dir", "Q:/backups"]
    assert cli.main(command) == 1
    error = capsys.readouterr().err
    assert "'Q:/backups'" in error and "database" not in error


def test_cli_backup_uses_configured_storage_without_migrating(tmp_path, monkeypatch):
    database = database_at_version(tmp_path / "data" / "flipper_inventory.db", 15, monkeypatch)
    before = database.read_bytes()
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(database))

    assert cli.main(["backup", "create", "--output-dir", str(tmp_path / "out"), "--name", "b"]) == 0

    # An older-schema source is captured as-is; the backup never migrates it.
    assert database.read_bytes() == before
    manifest = json.loads((tmp_path / "out" / "b" / "manifest.json").read_text())
    assert manifest["flipper_schema_version"] == 15


def test_web_security_settings_never_enter_a_backup(tmp_path, monkeypatch):
    from web.passwords import hash_password

    password_hash = hash_password("correct horse battery staple", n=2**14)
    session_secret = "Zt4vQ9pLr2Xw8Kd3Nf6Hj1Ms5Bc7Ga0Ey-Ui_Oo4Pp2Rr6Tt8"
    public_origin = "https://flipper-private-origin.example.test"
    data_dir = tmp_path / "srv" / "data"
    populate(data_dir)
    settings = {
        "FLIPPER_WEB_SECURITY_MODE": "hosted",
        "FLIPPER_PASSWORD_HASH": password_hash,
        "FLIPPER_SESSION_SECRET": session_secret,
        "FLIPPER_PUBLIC_ORIGIN": public_origin,
    }
    (data_dir / ".env").write_text("".join(f"{k}={v}\n" for k, v in settings.items()))
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("FLIPPER_DATA_DIR", str(data_dir))

    assert cli.main(["backup", "create", "--output-dir", str(tmp_path / "out"), "--name", "b"]) == 0

    backup = tmp_path / "out" / "b"
    for path in backup.rglob("*"):
        if path.is_file():
            content = path.read_bytes()
            for value in (password_hash, session_secret, public_origin, *settings):
                assert value.encode() not in content, (path.name, value[:12])
    assert verify_backup(backup).ok


def _refuse_renames(monkeypatch, times, *, sleep=time.sleep):
    """Imitate Windows refusing to rename a directory whose files are still being scanned.

    Retries really wait by default, because the machine running the tests can refuse as well.
    """
    real_rename = os.rename
    waits = []
    refused = 0

    def wait(seconds):
        waits.append(seconds)
        sleep(seconds)

    def rename(source_path, target_path):
        nonlocal refused
        if refused < times:
            refused += 1
            raise PermissionError(13, "Access is denied")
        real_rename(source_path, target_path)

    monkeypatch.setattr(service.os, "rename", rename)
    monkeypatch.setattr(service.time, "sleep", wait)
    return waits


def test_backup_and_restore_survive_a_briefly_refused_rename(source, tmp_path, monkeypatch):
    waits = _refuse_renames(monkeypatch, 2)
    made = create_backup(source.database, tmp_path / "out", name="b1").path
    assert verify_backup(made).ok
    assert waits[:2] == list(service.RENAME_RETRY_DELAYS[:2])

    _refuse_renames(monkeypatch, 1)
    restored = restore_backup(made, tmp_path / "restored").destination
    assert verify_restored(made, restored).ok


def test_a_rename_that_stays_refused_fails_cleanly(source, tmp_path, monkeypatch):
    made = create_backup(source.database, tmp_path / "out", name="b1").path
    _refuse_renames(monkeypatch, 1000, sleep=lambda _seconds: None)

    with pytest.raises(BackupError, match="another program is using its files"):
        create_backup(source.database, tmp_path / "out", name="b2")
    with pytest.raises(RestoreError, match="another program is using its files"):
        restore_backup(made, tmp_path / "restored")

    # Nothing that looks like a backup or a restore is left behind.
    assert [path.name for path in (tmp_path / "out").iterdir()] == ["b1"]
    assert not (tmp_path / "restored").exists()
    assert not list(tmp_path.glob(".*partial"))
