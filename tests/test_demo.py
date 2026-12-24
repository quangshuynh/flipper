"""The demonstration shows everything, invents everything, and touches nothing that is real."""

import json
import os
import re
import shlex
import shutil
import socket
import sqlite3
import struct
import subprocess
import zlib
from collections import Counter
from datetime import date
from functools import partial
from itertools import count, pairwise
from pathlib import Path

import pytest

import main
from backup.fingerprint import database_state
from backup.service import create_backup
from deals.outcomes import build_decision_outcome
from demo import cli, pictures, server, service
from demo.builder import build_records
from demo.records import STORIES
from demo.service import Demo, DemoError, create_demo, open_demo
from inventory.archive import ARCHIVE_REASONS
from inventory.attachments import AttachmentService
from inventory.costs import CostLedger
from inventory.details import ItemDetailsRepository, warranty_state
from inventory.events import ItemHistory
from inventory.profile import is_demo
from inventory.store import InventoryStore
from marketplace.listing_texts import ListingTexts
from marketplace.listings import MarketplaceListings
from marketplace.offers import Offers
from marketplace.pricing import ItemPricing
from reports.portfolio import load_portfolio
from reports.records_check import Finding, RecordsCheck, Severity, check_records
from reports.estimates import EstimateSource, valuation_accuracy_report
from reports.service import ProfitState, load_sales_report
from research.buying_plan import BuyingPlans
from research.estimate import Confidence
from research.evidence import Comparables
from research.prospects import Prospects
from research.values import FROM_COMPARABLES, OWN_JUDGEMENT, ItemValues
from sales.corrections import SaleCorrections
from tests.crash import crash_while_writing
from tests.test_item_pages import _text
from tests.web_client import local_client
from web.app import app
from web.security import LOGIN_PATH

TODAY = date(2026, 12, 22)
GUIDE = Path(service.REPOSITORY_ROOT / "docs" / "guides" / "demo.md").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def no_settings(tmp_path, monkeypatch):
    """Keep a developer's own storage settings and .env file out of these tests."""
    for name in [name for name in os.environ if name.startswith("FLIPPER_")]:
        monkeypatch.delenv(name)
    monkeypatch.setattr(server, "REPOSITORY_ROOT", tmp_path)


@pytest.fixture(scope="module")
def demo(tmp_path_factory) -> Demo:
    return create_demo(tmp_path_factory.mktemp("parent") / "demo", today=TODAY)


@pytest.fixture(scope="module")
def store(demo) -> InventoryStore:
    return InventoryStore(demo.database)


@pytest.fixture(scope="module")
def items(store):
    return store.list()


def _rows(database, sql):
    connection = sqlite3.connect(database)
    try:
        return connection.execute(sql).fetchall()
    finally:
        connection.close()


# What it shows


def test_it_says_that_it_is_a_demo_and_its_records_agree_with_each_other(store):
    assert is_demo(store)
    check = check_records(store)
    assert check.findings == ()
    assert (check.items, check.sales) == (18, 10)


def test_every_state_of_an_item_a_prospect_a_listing_and_an_offer_occurs(store, items):
    assert {item.status for item in items} == {"acquired", "listed", "sold", "archived"}
    assert Counter(prospect.status for prospect in Prospects(store).list()) == {
        "bought": 2,
        "watching": 2,
        "passed": 1,
    }
    listings = MarketplaceListings(store).list()
    assert {listing.end_reason for listing in listings} == {None, "sold", "ended", "expired"}
    active = Counter(listing.inventory_id for listing in listings if listing.ended_on is None)
    assert sorted(active.values()) == [1, 1, 2]
    offers = {offer.status for offer in Offers(store).list()}
    assert offers == {"open", "countered", "accepted", "declined", "expired"}


def test_every_kind_of_result_occurs(store):
    report = load_sales_report(store)
    results = {
        (row.profit_state, row.economics.recorded_profit > 0, row.sale.returned)
        for row in report.rows
    }
    assert (ProfitState.REALIZED, True, False) in results
    assert (ProfitState.REALIZED, False, False) in results
    assert (ProfitState.REALIZED, False, True) in results
    provisional = [row for row in report.rows if row.profit_state is ProfitState.PROVISIONAL]
    fees_open, tax_open = sorted(provisional, key=lambda row: not row.missing_categories)
    assert "fees" in fees_open.missing_categories and fees_open.cost_basis.complete
    assert not tax_open.missing_categories and tax_open.cost_basis.missing == ("purchase tax",)
    [voided] = [sale for sale in store.list_sales(include_voided=True) if sale.voided]
    assert voided.void_reason
    [returned] = SaleCorrections(store).list_returns()
    assert store.get(returned.inventory_id).status == "listed"


def test_sales_can_be_compared_with_every_kind_of_estimate(store):
    rows = {row.sale.sale_id: row for row in valuation_accuracy_report(store).rows if row.sale}
    sources = {number: row.estimate.source for number, row in rows.items()}
    assert set(sources.values()) == set(EstimateSource)
    assert (sources["S000004"], sources["S000006"]) == ("plan", "analysis")
    assert rows["S000004"].comparison.resale_error == -25
    assert rows["S000006"].comparison.resale_error == -37


def test_costs_are_complete_partly_unknown_or_unknown(store, items):
    unknown = Counter(name for item in items for name in item.cost_basis.missing)
    assert unknown["purchase price"] == 1
    assert unknown["purchase tax"] > 1
    assert any(item.cost_basis.itemized and item.cost_basis.complete for item in items)
    assert any(item.cost_basis.travel for item in items)
    expenses = CostLedger(store).list_expenses()
    assert {"parts", "supplies", "testing", "seller_refund"} <= {row.category for row in expenses}
    assert [row.void_reason for row in expenses if row.voided_at] == ["Entered twice"]


def test_archived_items_were_kept_and_written_off(items):
    reasons = {item.archive_reason for item in items if item.status == "archived"}
    assert reasons == {"kept", "disposed"} <= set(ARCHIVE_REASONS)


def test_values_are_strong_weak_old_and_the_owners_own(store, items):
    in_stock = {item.internal_id for item in items if item.status in {"acquired", "listed"}}
    values = [
        value for key, value in ItemValues(store).current_by_item().items() if key in in_stock
    ]
    assert len(values) < len(in_stock)
    assert {value.confidence for value in values if value.basis == FROM_COMPARABLES} == {
        Confidence.HIGH,
        Confidence.MEDIUM,
        Confidence.LOW,
    }
    assert [value.basis for value in values].count(OWN_JUDGEMENT) == 1
    assert [value.valued_on for value in values if (TODAY - value.valued_on).days > 90]


def test_research_has_both_kinds_of_prices_adjustments_and_one_left_out(store, items):
    comparables = Comparables(store)
    found = [row for item in items for row in comparables.list(item.inventory_id)]
    assert {row.evidence_type.value for row in found} == {"sold", "active_asking"}
    assert {row.origin for row in found} == {"manual", "import"}
    assert all(row.event_date for row in found)
    assert [row for row in found if row.adjustment_bps and row.adjustment_note]
    assert len([row for row in found if row.excluded]) == 1


def test_two_price_plans_are_complete_and_one_lacks_something(store, items):
    pricing = ItemPricing(store)
    planned = [
        pricing.plan(item.inventory_id)
        for item in items
        if pricing.inputs(item.inventory_id).asking_price_cents is not None
    ]
    assert sorted(plan.missing for plan in planned) == [(), (), ("your shipping cost",)]
    assert all(plan.asking.profit_cents > 0 for plan in planned if not plan.missing)


def test_the_most_to_pay_was_worked_out_before_buying(store):
    """The owner paid less than the seller asked, because the plan said so."""
    plans = BuyingPlans(store)
    for number in ("P0001", "P0003"):
        plan = plans.get(number)
        assert plan.is_saved and not plan.missing
        bought = store.get(Prospects(store).get(number).inventory_id)
        assert bought.acquisition_cost_cents <= plan.limit.price_cents < plan.asking_cents
    too_expensive = plans.get("P0004")
    assert too_expensive.is_saved and too_expensive.at_asking.profit_cents < 0
    assert 0 < too_expensive.limit.price_cents < too_expensive.asking_cents
    not_started = plans.get("P0005")
    assert not not_started.is_saved and "expected selling price" in not_started.missing


def test_the_research_of_one_purchase_can_be_compared_with_its_sale(store):
    [saved] = store.list_research_snapshots()
    assert saved.inventory_id == "Q0004"
    research = store.get_research_snapshot(saved.snapshot_id)
    outcome = build_decision_outcome(store, research, today=TODAY)
    for metric in (outcome.acquisition_cost, outcome.resale, outcome.profit, outcome.travel_total):
        assert None not in (metric.expected, metric.actual) and metric.expected != metric.actual
    assert outcome.actual_holding_days > outcome.expected_maximum_days


def test_details_warranties_and_texts_are_filled_in(store, items):
    details = ItemDetailsRepository(store).by_item()
    assert {row.category for row in details.values()} == {
        "cpu",
        "motherboard",
        "ram",
        "ssd",
        "hdd",
        "gpu",
        "cooling",
        "psu",
        "computer",
        "peripheral",
    }
    warranties = {warranty_state(row, today=TODAY)[0] for row in details.values()}
    assert warranties == {"active", "expired", "unknown"}
    assert [row for row in details.values() if row.missing and row.condition_notes]
    texts = ListingTexts(store)
    saved = [texts.by_platform(item.inventory_id) for item in items]
    assert [set(by_platform) for by_platform in saved if by_platform] == [{"ebay"}]
    assert {texts.flaws(item.inventory_id) for item in items} == {
        "",
        "None",
        "The seal of the box is cut.",
    }


def test_the_history_has_edits_and_one_that_was_undone(store):
    events = ItemHistory(store).recent(1000)
    undone = [event for event in events if event.reverted_by_event_id]
    assert len(undone) == 1
    assert store.get(undone[0].inventory_id).acquisition_cost == 405
    assert {"edited", "costs_edited", "details_edited"} <= {event.kind for event in events}


def test_histories_run_forward_and_end_before_today(store, items):
    history = ItemHistory(store)
    for item in items:
        times = [event.occurred_at for event in reversed(history.list(item.inventory_id))]
        assert times == sorted(times)
        assert item.acquired_at <= times[0][:10] <= times[-1][:10] < TODAY.isoformat()


def test_numbers_are_given_out_in_the_order_in_which_things_happened(items):
    in_order = sorted(items, key=lambda item: item.inventory_id)
    assert [item.inventory_id for item in in_order] == [f"Q{n:04d}" for n in range(1, 19)]
    bought = [item.acquired_at for item in in_order]
    assert bought == sorted(bought)


def test_no_month_is_without_a_sale_whatever_the_day_is():
    """Sales at most four weeks apart leave no whole month out, and the last one is recent."""
    days = sorted(
        step.days_ago for steps in STORIES.values() for step in steps if step.action == "sell"
    )
    assert days[0] <= 28 and max(later - earlier for earlier, later in pairwise(days)) <= 28


def test_every_month_can_be_added_up(store):
    values = ItemValues(store).current_by_item()
    result = load_portfolio(store, values, today=TODAY)
    assert len(result.months) == 8
    assert result.total.realized_count and result.total.provisional_count
    assert result.stock.without_price == 1 and result.stock.stale_count == 1


# Nothing in it is real


def test_people_links_notes_and_serial_numbers_are_plainly_invented(demo, store, items):
    assert all(item.source.startswith("Example seller") for item in items)
    assert all(item.notes.startswith("Example record.") for item in items)
    for prospect in Prospects(store).list():
        assert prospect.fields["notes"].startswith("Example record.")
    links = [
        link
        for (link,) in _rows(
            demo.database,
            """SELECT url FROM marketplace_listings UNION ALL SELECT url FROM market_comparables
            UNION ALL SELECT json_extract(fields_json, '$.source_url') FROM prospects""",
        )
    ]
    assert len(links) == len(set(links)) > 50
    assert all(link.startswith("https://example.com/") for link in links)
    details = ItemDetailsRepository(store)
    serials = [
        details.reveal_serial(item.inventory_id, serial.key)
        for item in items
        for serial in details.serials(item.inventory_id)
    ]
    assert len(serials) > 10 and all(serial.startswith("EXAMPLE-") for serial in serials)


def test_serial_numbers_are_kept_in_their_own_table_only(demo):
    tables = [
        name
        for (name,) in _rows(demo.database, "SELECT name FROM sqlite_master WHERE type = 'table'")
        if name != "item_serials"
    ]
    for table in tables:
        for row in _rows(demo.database, f"SELECT * FROM {table}"):
            assert "EXAMPLE-" not in json.dumps(row, default=str), table


def test_pictures_are_drawn_and_say_that_they_are_examples(demo, store, items):
    service_ = AttachmentService(store, demo.attachments)
    records = [record for item in items for record in service_.list(item.inventory_id)]
    assert len({record.inventory_id for record in records}) == 5 and len(records) == 7
    assert {record.category for record in records} == {"product_photo"}
    for record in records:
        width, height, pixels = _read_png(service_.path_for(record).read_bytes())
        assert (width, height) == (pictures.WIDTH, pictures.HEIGHT)
        assert len(set(pixels)) > 3
    assert set(pictures.DRAWINGS) == {
        step.facts["drawing"]
        for steps in STORIES.values()
        for step in steps
        if step.action == "add_picture"
    }


def _read_png(data: bytes) -> tuple[int, int, bytes]:
    """Check every part of a PNG with a palette. Returns its size and the color of each pixel."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    parts, position = {}, 8
    while position < len(data):
        (length,) = struct.unpack_from(">I", data, position)
        kind, body = data[position + 4 : position + 8], data[position + 8 : position + 8 + length]
        (checksum,) = struct.unpack_from(">I", data, position + 8 + length)
        assert checksum == zlib.crc32(kind + body)
        parts[kind] = body
        position += length + 12
    assert list(parts) == [b"IHDR", b"PLTE", b"IDAT", b"IEND"]
    width, height, depth, color_type, *_ = struct.unpack(">IIBBBBB", parts[b"IHDR"])
    assert (depth, color_type) == (8, 3)
    pixels = zlib.decompress(parts[b"IDAT"])
    assert len(pixels) == height * (width + 1)
    assert set(pixels[:: width + 1]) == {0}  # each row starts by saying that it is not filtered
    assert max(pixels) < len(parts[b"PLTE"]) // 3
    return width, height, pixels


# The same day always gives the same records


def test_the_same_day_gives_the_same_records(demo, tmp_path):
    """Only names that are drawn at random and SQLite's own time stamps differ."""
    again = create_demo(tmp_path / "again", today=TODAY)
    assert _records(again.database) == _records(demo.database)


def _records(database):
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    try:
        tables = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        records = {
            name: [dict(row) for row in connection.execute(f"SELECT * FROM {name}")]
            for (name,) in tables
        }
    finally:
        connection.close()
    for row in records["schema_migrations"]:
        del row["applied_at"]
    for row in records["inventory_items"]:
        del row["created_at"]
    for row in records["inventory_attachments"]:
        del row["attachment_id"], row["stored_filename"]
    for row in records["research_snapshots"]:
        del row["snapshot_id"]
    for row in records["item_events"]:
        if row["kind"] == "attachment_added":
            del row["subject_id"]
    return records


def test_every_date_is_counted_back_from_the_day_it_ends_on():
    """The data itself names no year, so a new demonstration never looks old."""
    assert not re.search(r"\b20[2-9]\d\b", repr(STORIES))


# It never touches real records


@pytest.fixture
def quick(monkeypatch):
    """Build two items instead of the whole year where only the folder matters."""
    two = {name: STORIES[name] for name in ("ryzen-7-7700x-second", "h150i-elite")}
    monkeypatch.setattr(service, "build_records", partial(build_records, stories=two))


@pytest.fixture
def no_build(monkeypatch):
    """Prove that a refusal comes before anything is built."""
    monkeypatch.setattr(service, "build_records", lambda *a, **k: pytest.fail("it was built"))


def _contents(folder: Path) -> dict[str, bytes | None]:
    return {
        str(path.relative_to(folder)): path.read_bytes() if path.is_file() else None
        for path in sorted(folder.rglob("*"))
    }


def _real_database(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    InventoryStore(path).add(
        title="Mine", source="Shop", acquired_at="2026-01-02", acquisition_cost="1.00"
    )


@pytest.mark.parametrize("replace", [False, True])
def test_a_real_database_is_never_replaced(tmp_path, no_build, replace):
    _real_database(tmp_path / "mine" / "inventory.db")
    before = _contents(tmp_path)
    with pytest.raises(DemoError, match="is not a demo database"):
        create_demo(tmp_path / "mine", today=TODAY, replace=replace)
    assert _contents(tmp_path) == before


def _empty_real_database(path):
    InventoryStore(path).initialize()


def _database_of_an_older_version(path):
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE inventory_items (title TEXT)")
    connection.commit()
    connection.close()


def _something_else(path):
    path.write_text("not a database", encoding="utf-8")


@pytest.mark.parametrize(
    "make", [_empty_real_database, _database_of_an_older_version, _something_else]
)
def test_whatever_does_not_say_that_it_is_a_demo_is_refused_unread(tmp_path, no_build, make):
    folder = tmp_path / "folder"
    folder.mkdir()
    make(folder / "inventory.db")
    before = _contents(tmp_path)
    for replace in (False, True):
        with pytest.raises(DemoError, match="is not a demo database, so it was not touched"):
            create_demo(folder, today=TODAY, replace=replace)
    with pytest.raises(DemoError, match="is not a demo database"):
        open_demo(folder, today=TODAY)
    assert _contents(tmp_path) == before


def test_a_folder_with_other_files_is_refused(tmp_path, no_build):
    (tmp_path / "folder").mkdir()
    (tmp_path / "folder" / "letter.txt").write_text("mine", encoding="utf-8")
    before = _contents(tmp_path)
    for path, problem in ((tmp_path / "folder", "do not belong"), ("letter.txt", "is a file")):
        with pytest.raises(DemoError, match=problem):
            create_demo(tmp_path / "folder" / path, today=TODAY, replace=True)
    assert _contents(tmp_path) == before


@pytest.mark.parametrize(
    "stranger",
    ["notes.txt", "attachments/mine.png", "attachments/more/mine.png", "copy/inventory.db"],
)
def test_a_demo_with_a_file_of_somebody_else_is_not_replaced(tmp_path, quick, stranger):
    demo = create_demo(tmp_path / "demo", today=TODAY)
    path = demo.folder / stranger
    path.parent.mkdir(exist_ok=True)
    path.write_text("mine", encoding="utf-8")
    before = _contents(tmp_path)
    with pytest.raises(DemoError, match="does not belong to the demo, so nothing was changed"):
        create_demo(demo.folder, today=TODAY, replace=True)
    assert _contents(tmp_path) == before


def test_a_link_to_real_attachments_is_not_followed(tmp_path, quick):
    demo = create_demo(tmp_path / "demo", today=TODAY)
    real = tmp_path / "real"
    real.mkdir()
    for path in demo.attachments.iterdir():
        path.rename(real / path.name)  # even names that the demo knows
    demo.attachments.rmdir()
    _link_folder(demo.attachments, real)
    before = _contents(real)
    with pytest.raises(DemoError, match="does not belong to the demo"):
        create_demo(demo.folder, today=TODAY, replace=True)
    assert _contents(real) == before


def _link_folder(link: Path, target: Path) -> None:
    """Create a link to a folder. On Windows a junction, because everybody may create those."""
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True
        )
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("FLIPPER_INVENTORY_DB", "folder/inventory.db"),
        ("FLIPPER_INVENTORY_DB", "folder/other.db"),
        ("FLIPPER_INVENTORY_DB", "folder/deeper/inventory.db"),
        ("FLIPPER_DATA_DIR", "folder"),
        ("FLIPPER_ATTACHMENT_ROOT", "folder"),
        ("FLIPPER_ATTACHMENT_ROOT", "folder/files"),
        ("FLIPPER_ATTACHMENT_ROOT", "."),
        ("FLIPPER_BACKUP_DIR", "folder"),
        ("FLIPPER_BACKUP_DIR", "folder/backups"),
        ("FLIPPER_BACKUP_DIR", "."),
    ],
)
def test_the_place_for_real_records_is_refused_even_while_it_is_empty(
    tmp_path, monkeypatch, no_build, setting, value
):
    monkeypatch.setenv(setting, str(tmp_path / value))
    with pytest.raises(DemoError, match="is where Flipper keeps your real records"):
        create_demo(tmp_path / "folder", today=TODAY, replace=True)
    assert _contents(tmp_path) == {}


@pytest.mark.parametrize("place", ["working directory", "repository"])
def test_the_places_used_without_any_setting_are_refused(tmp_path, monkeypatch, no_build, place):
    if place == "repository":
        monkeypatch.setattr(service, "REPOSITORY_ROOT", tmp_path)
    else:
        monkeypatch.chdir(tmp_path)
    for place_of_records in (".", "data", "data/attachments", "backups"):
        folder = tmp_path / place_of_records
        with pytest.raises(DemoError, match="is where Flipper keeps your real records"):
            create_demo(folder, today=TODAY)
    assert _contents(tmp_path) == {}


def test_settings_that_cannot_be_understood_stop_everything(tmp_path, monkeypatch, no_build):
    monkeypatch.setenv("FLIPPER_DATA_DIR", "relative/folder")
    with pytest.raises(DemoError, match="not clear where your real records are"):
        create_demo(tmp_path / "demo", today=TODAY)
    assert _contents(tmp_path) == {}


def test_the_usual_folder_lies_beside_real_records_and_leaves_them_alone(
    tmp_path, monkeypatch, quick
):
    monkeypatch.setattr(service, "REPOSITORY_ROOT", tmp_path)
    real = tmp_path / "data" / "flipper_inventory.db"
    _real_database(real)
    (tmp_path / "data" / "attachments").mkdir()
    (tmp_path / "data" / "attachments" / "mine.png").write_bytes(b"mine")
    before = _contents(tmp_path / "data")
    state = database_state(real)
    folder = service.DEFAULT_FOLDER.relative_to(Path(service.__file__).parent.parent)
    demo = create_demo(tmp_path / folder, today=TODAY)
    demo = create_demo(demo.folder, today=TODAY, replace=True)
    assert demo.folder == tmp_path / "data" / "demo"
    after = _contents(tmp_path / "data")
    assert {name: after.pop(name) for name in before} == before
    assert after and all(Path(name).parts[0] == "demo" for name in after)
    assert database_state(real) == state


# Replacing a demo, and what an interruption leaves behind


def test_an_existing_demo_is_replaced_only_on_request(tmp_path, quick):
    demo = create_demo(tmp_path / "demo", today=TODAY)
    before = _contents(tmp_path)
    with pytest.raises(DemoError, match="add --replace"):
        create_demo(demo.folder, today=TODAY)
    assert _contents(tmp_path) == before
    # What somebody adds while trying the demo belongs to it.
    picture = tmp_path / "mine.png"
    picture.write_bytes(pictures.draw("chip", "9950X"))
    store = InventoryStore(demo.database)
    added = store.add(
        title="Added later", source="Me", acquired_at="2026-01-02", acquisition_cost="1.00"
    )
    AttachmentService(store).add(added.inventory_id, picture)
    again = create_demo(demo.folder, today=TODAY, replace=True)
    assert again == demo and again.leftover is None
    assert len(InventoryStore(demo.database).list()) == 2
    assert len(list(demo.attachments.iterdir())) == 1
    assert {path.name for path in tmp_path.iterdir()} == {"demo", "mine.png"}


def test_a_demo_can_be_opened_and_replaced_right_after_a_crash(tmp_path, quick):
    demo = create_demo(tmp_path / "demo", today=TODAY)
    before = database_state(demo.database)
    crash_while_writing(demo.database)
    assert open_demo(demo.folder, today=TODAY) == demo
    assert database_state(demo.database) == before

    crash_while_writing(demo.database)
    create_demo(demo.folder, today=TODAY, replace=True)
    assert {path.name for path in demo.folder.iterdir()} == {"inventory.db", "attachments"}


def test_the_backups_of_a_demo_are_deleted_together_with_it(tmp_path, quick):
    demo = create_demo(tmp_path / "demo", today=TODAY)
    for number in ("first", "second"):
        made = create_backup(demo.database, demo.backups, name=number)
        assert made.manifest["attachments"]["count"] == 1
    before = _contents(tmp_path)
    with pytest.raises(DemoError, match="add --replace"):
        create_demo(demo.folder, today=TODAY)
    assert _contents(tmp_path) == before

    again = create_demo(demo.folder, today=TODAY, replace=True)

    assert again.leftover is None
    assert {path.name for path in tmp_path.iterdir()} == {"demo"}
    assert {path.name for path in demo.folder.iterdir()} == {"inventory.db", "attachments"}


def _a_real_backup(demo, tmp_path):
    _real_database(tmp_path / "mine" / "inventory.db")
    create_backup(tmp_path / "mine" / "inventory.db", tmp_path / "moved", name="mine")
    shutil.move(tmp_path / "moved" / "mine", demo.backups)
    return demo.backups / "mine"


def _a_file_beside_the_backups(demo, tmp_path):
    (demo.backups / "letter.txt").write_text("mine", encoding="utf-8")
    return demo.backups / "letter.txt"


def _a_file_in_a_backup(demo, tmp_path):
    (demo.backups / "made" / "attachments" / "mine.png").write_bytes(b"mine")
    return demo.backups / "made"


def _a_changed_file_in_a_backup(demo, tmp_path):
    [picture] = (demo.backups / "made" / "attachments").iterdir()
    picture.write_bytes(b"mine")
    return demo.backups / "made"


def _a_link_to_backups_elsewhere(demo, tmp_path):
    shutil.move(demo.backups, tmp_path / "elsewhere")
    _link_folder(demo.backups, tmp_path / "elsewhere")
    return demo.backups


def _a_link_to_files_elsewhere(demo, tmp_path):
    shutil.move(demo.backups / "made" / "attachments", tmp_path / "elsewhere")
    _link_folder(demo.backups / "made" / "attachments", tmp_path / "elsewhere")
    return demo.backups / "made"


@pytest.mark.parametrize(
    "put",
    [
        _a_real_backup,
        _a_file_beside_the_backups,
        _a_file_in_a_backup,
        _a_changed_file_in_a_backup,
        _a_link_to_backups_elsewhere,
        _a_link_to_files_elsewhere,
    ],
)
def test_only_the_backups_of_a_demo_are_deleted_with_it(tmp_path, quick, put):
    demo = create_demo(tmp_path / "demo", today=TODAY)
    create_backup(demo.database, demo.backups, name="made")
    stranger = put(demo, tmp_path)
    before = _contents(tmp_path)
    with pytest.raises(DemoError, match="does not belong to the demo, so nothing was") as refused:
        create_demo(demo.folder, today=TODAY, replace=True)
    assert str(stranger) in str(refused.value)
    assert _contents(tmp_path) == before


@pytest.mark.parametrize("existing", [False, True])
def test_an_interrupted_run_leaves_nothing_half_made(tmp_path, monkeypatch, quick, existing):
    if existing:
        create_demo(tmp_path / "demo", today=TODAY)
    before = _contents(tmp_path)

    def stop(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr("demo.builder.draw", stop)
    with pytest.raises(KeyboardInterrupt):
        create_demo(tmp_path / "demo", today=TODAY, replace=True)
    assert _contents(tmp_path) == before


@pytest.mark.parametrize("number", [1, 5, 9])
def test_a_database_that_fails_halfway_leaves_nothing_half_made(
    tmp_path, monkeypatch, quick, number
):
    """The function that fails still holds its connection, so the file is open at that moment."""
    connect, numbers = InventoryStore._connect, count(1)

    def connect_until_it_fails(store):
        connection = connect(store)
        if next(numbers) == number:
            connection.set_progress_handler(lambda: 1, 1)
        return connection

    monkeypatch.setattr(InventoryStore, "_connect", connect_until_it_fails)
    with pytest.raises(sqlite3.OperationalError, match="interrupted"):
        create_demo(tmp_path / "demo", today=TODAY)
    assert _contents(tmp_path) == {}


def test_the_old_demo_comes_back_if_the_new_one_cannot_be_put_in_place(
    tmp_path, monkeypatch, quick
):
    demo = create_demo(tmp_path / "demo", today=TODAY)
    before = _contents(tmp_path)
    rename = os.rename

    def refuse_the_new_one(source, target):
        if Path(source).suffix == ".partial":
            raise PermissionError("in use")
        rename(source, target)

    monkeypatch.setattr(service.os, "rename", refuse_the_new_one)
    monkeypatch.setattr(service, "_RENAME_DELAYS", (0.05, 0.1, 0.2))  # waiting does not help here
    with pytest.raises(DemoError, match="is in use; stop the program"):
        create_demo(demo.folder, today=TODAY, replace=True)
    assert _contents(tmp_path) == before


def test_a_rename_that_is_refused_for_a_moment_is_tried_again(tmp_path, monkeypatch, quick):
    """Windows refuses it now and then, while something such as a virus scanner reads a new file."""
    rename, refusals = os.rename, iter(["first", "second"])

    def refuse_twice(source, target):
        if next(refusals, None):
            raise PermissionError("in use")
        rename(source, target)

    monkeypatch.setattr(service.os, "rename", refuse_twice)
    demo = create_demo(tmp_path / "demo", today=TODAY)
    assert next(refusals, None) is None and is_demo(InventoryStore(demo.database))


def test_a_file_that_appears_while_the_new_demo_is_built_is_kept(tmp_path, monkeypatch, quick):
    demo = create_demo(tmp_path / "demo", today=TODAY)
    build = service.build_records

    def build_while_somebody_saves_a_file(*args, **kwargs):
        (demo.folder / "letter.txt").write_text("mine", encoding="utf-8")
        build(*args, **kwargs)

    monkeypatch.setattr(service, "build_records", build_while_somebody_saves_a_file)
    again = create_demo(demo.folder, today=TODAY, replace=True)
    assert (again.leftover / "letter.txt").read_text(encoding="utf-8") == "mine"
    assert is_demo(InventoryStore(again.database))


def test_a_demo_that_contradicts_itself_is_not_published(tmp_path, monkeypatch, quick):
    wrong = RecordsCheck((Finding(Severity.PROBLEM, "Q0001", "is wrong."),), 1, 0, 0)
    monkeypatch.setattr(service, "check_records", lambda store: wrong)
    with pytest.raises(DemoError, match="contradicts itself: Q0001 is wrong."):
        create_demo(tmp_path / "demo", today=TODAY)
    assert _contents(tmp_path) == {}


# The commands


def test_create_says_where_it_is_and_what_comes_next(tmp_path, capsys, quick):
    folder = tmp_path / "demo"
    assert main.main(["demo", "create", "--folder", str(folder), "--today", "2026-12-22"]) == 0
    said = capsys.readouterr().out
    assert str(folder / "inventory.db") in said
    assert "2 items, 0 possible purchases and 0 sales. Everything in it is invented." in said
    assert f'python main.py demo serve --folder "{folder}"' in said
    assert main.main(["demo", "create", "--folder", str(folder)]) == 1
    captured = capsys.readouterr()
    assert captured.err.startswith("Error: there is already a demo") and not captured.out
    assert main.main(["demo", "create", "--folder", str(folder), "--replace"]) == 0


@pytest.mark.parametrize("day", ["2026-02-30", "20261222", "tomorrow", "1999-12-31", "2100-01-01"])
def test_create_refuses_a_day_it_cannot_use(day, capsys, no_build):
    with pytest.raises(SystemExit) as stop:
        main.main(["demo", "create", "--today", day])
    assert stop.value.code == 2
    assert "--today" in capsys.readouterr().err


@pytest.fixture
def own_environment(monkeypatch):
    """Let ``serve`` change the settings of a copy. Returns the copy, full of real settings."""
    copy = dict(os.environ) | {
        "EBAY_SELLER_CLIENT_ID": "real",
        "EBAY_SELLER_CLIENT_SECRET": "real",
        "EBAY_SELLER_RUNAME": "real",
        "EBAY_DISCOVERY_CLIENT_ID": "real",
        "EBAY_DISCOVERY_CLIENT_SECRET": "real",
        "DISCORD_WEBHOOK_URL": "https://example.com/real",
        "GROQ_API_KEY": "real",
        "FLIPPER_WEB_SECURITY_MODE": "hosted",
        "FLIPPER_PASSWORD_HASH": "real",
        "FLIPPER_PUBLIC_ORIGIN": "https://example.com",
    }
    monkeypatch.setattr(os, "environ", copy)
    return copy


def _free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_serve_opens_every_page_without_the_owners_settings(demo, store, own_environment):
    calls, said = [], []
    [research] = store.list_research_snapshots()

    def runner(application, **options):
        calls.append(options)
        client = local_client(application)
        for page in (
            "/",
            "/deals",
            "/deals/opportunities/P0004",
            "/deals/history",
            f"/deals/history/{research.snapshot_id}",
            "/inventory",
            *(f"/inventory/Q0014{tab}" for tab in ("", "/research", "/pricing", "/selling")),
            "/inventory/Q0014/listing",
            "/sales",
            "/sales/S000010",
            "/insights",
            "/settings",
            "/settings/data",
            "/settings/fees",
        ):
            answer = client.get(page)
            assert answer.status_code == 200 and answer.url.path != LOGIN_PATH, page

    port = _free_port()
    server.serve_demo(demo, port, runner=runner, output=said.append)
    [options] = calls
    assert (options["host"], options["port"]) == ("127.0.0.1", port)
    assert options["proxy_headers"] is options["server_header"] is False
    assert f"http://127.0.0.1:{port}" in said[0]
    assert "real" not in own_environment.values()
    assert own_environment["FLIPPER_INVENTORY_DB"] == str(demo.database)
    assert own_environment["FLIPPER_ATTACHMENT_ROOT"] == str(demo.attachments)


def test_settings_that_only_the_env_file_has_are_blank_too(demo, tmp_path):
    """The web app reads the file later, and takes from it only what is not there yet."""
    (tmp_path / ".env").write_text("EBAY_SELLER_RUNAME=real\nMIN_PROFIT=5\n", encoding="utf-8")
    settings = server.demo_environment(demo, {"PATH": "/bin", "FLIPPER_INVENTORY_DB": "mine.db"})
    assert settings == {
        "EBAY_SELLER_RUNAME": "",
        "MIN_PROFIT": "",
        "FLIPPER_INVENTORY_DB": str(demo.database),
        "FLIPPER_ATTACHMENT_ROOT": str(demo.attachments),
    }


def test_every_documented_secret_is_switched_off(demo):
    example = (service.REPOSITORY_ROOT / ".env.example").read_text(encoding="utf-8")
    documented = {line.split("=")[0].lstrip("# ") for line in example.splitlines() if "=" in line}
    settings = server.demo_environment(demo, dict.fromkeys(documented, "real"))
    left = documented - set(settings)
    assert left <= {"HOME_LAT", "HOME_LON", "MAX_RADIUS_MILES", "MIN_PROFIT", "MIN_DEAL_SCORE"}
    assert "real" not in settings.values()


def test_serve_creates_a_missing_demo_and_leaves_an_existing_one_alone(
    tmp_path, monkeypatch, quick, own_environment
):
    served = []
    monkeypatch.setattr("uvicorn.run", lambda app, **options: served.append(options["port"]))
    port = str(_free_port())
    command = ["demo", "serve", "--folder", str(tmp_path / "demo"), "--port", port]
    assert main.main(command) == 0
    before = _contents(tmp_path)
    assert main.main(command) == 0
    assert served == [int(port)] * 2 and _contents(tmp_path) == before


def test_serve_never_opens_a_real_database(tmp_path, monkeypatch, capsys, own_environment):
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: pytest.fail("it was served"))
    _real_database(tmp_path / "inventory.db")
    settings = dict(own_environment)
    assert main.main(["demo", "serve", "--folder", str(tmp_path)]) == 1
    assert "is not a demo database" in capsys.readouterr().err
    assert own_environment == settings


def test_serve_says_when_the_port_is_taken(demo, monkeypatch, capsys, own_environment):
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: pytest.fail("it was served"))
    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen()
        port = holder.getsockname()[1]
        assert main.main(["demo", "serve", "--folder", str(demo.folder), "--port", str(port)]) == 1
    assert f"Port {port} is not available" in capsys.readouterr().err


# The guide


def test_the_guide_names_the_right_possible_purchases(store):
    named = dict(re.findall(r"^\| (P\d{4}) \| ([^|]+) \|", GUIDE, flags=re.MULTILINE))
    assert named == {each.prospect_id: each.title for each in Prospects(store).list()}


def test_the_guide_names_the_right_items(items):
    named = re.findall(r"^\| (Q\d{4}) \| (.+?) \|", GUIDE, re.MULTILINE)
    titles = {item.inventory_id: item.title for item in items}
    assert len(named) > 10 and dict(named).items() <= titles.items()


def test_every_command_in_the_guide_works_and_says_what_the_guide_says(
    demo, tmp_path, monkeypatch, capsys, own_environment
):
    """One after the other, in an empty folder. The records are copied instead of built."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "DEFAULT_FOLDER", tmp_path / "data" / "demo")
    monkeypatch.setattr(
        service,
        "build_records",
        lambda database, *a, **k: shutil.copytree(demo.folder, database.parent, dirs_exist_ok=True),
    )
    monkeypatch.setattr(server, "check_port_available", lambda *a: None)
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: None)
    settings, said = dict(own_environment), ""
    commands = re.findall(r"^python main\.py (.+)$", GUIDE, re.MULTILINE)
    assert len(commands) > 10
    for command in commands:
        assert main.main(shlex.split(command)) == 0, command
        said += capsys.readouterr().out
        own_environment.clear()  # every command is a program of its own
        own_environment.update(settings)
    shown = re.findall(r"^```text\n(.+?)^```", GUIDE, re.MULTILINE | re.DOTALL)
    assert shown and [block for block in shown if block not in said] == []


def test_the_pages_in_the_guide_show_what_the_guide_says(demo, tmp_path, monkeypatch):
    """The page of the offer before the walk, and the pages of the item and its sale after it."""
    shutil.copytree(demo.folder, tmp_path / "data" / "demo")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "data" / "demo" / "inventory.db"))
    browser = local_client(app)
    offer = _text(browser.get("/deals/opportunities/P0004"))
    assert "Asking price USD 295.00" in offer and "Loss USD 16.11" in offer
    assert "Pay at most USD 261.56 That leaves you at least USD 20.00" in offer
    assert all(f"USD {figure}" in GUIDE for figure in ("295.00", "16.11", "261.56", "20.00"))

    for command in re.findall(r"^python main\.py (?!demo)(.+)$", GUIDE, re.MULTILINE):
        assert main.main(shlex.split(command)) == 0, command
    paths = re.findall(r"<http://127\.0\.0\.1:8001(/[^>]+)>", GUIDE)
    pages = {path: _text(browser.get(path)) for path in paths}
    assert len(pages) == 4
    assert "Break even USD 326.92" in pages["/inventory/Q0019/pricing"]
    assert "Realized profit USD 19.04" in pages["/sales/S000011"]
    assert "Realized 8 USD 2,385.92" in pages["/insights"]
