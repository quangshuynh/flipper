import base64
import csv
import hashlib
import io
import json
import os
import shutil
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

import backup.portable as portable
from backup.portable import (
    ExportError,
    PortableExport,
    export_filename,
    export_portable,
    portable_bytes,
    verify_export,
)
from inventory.attachments import AttachmentService
from inventory.costs import CostLedger, PurchaseCosts
from inventory.store import CURRENT_SCHEMA_VERSION, InventoryStore
from reports.csv_export import escape_text, export_inventory_csv, export_sales_csv
from tests.crash import crash_while_writing
from tests.schema_helpers import database_at_version

NOW = datetime(2026, 9, 20, 12, 0, tzinfo=timezone.utc)
STAMP = "2026-09-20T12:00:00Z"
FILENAME = "flipper-export-20260920T120000Z.zip"
TITLE = 'Grafikkarte Überkühl 显卡 🎮 "OC", boxed'
FORMULA = '=HYPERLINK("http://example.invalid";"Invoice")'
SERIALS = ("SN-7F3K-99021", "PSU/4471-ZX")
LOAN_SERIAL = "LOAN-55-ABCD"
JPEG = b"\xff\xd8\xff" + bytes(range(256)) * 20
PDF = b"%PDF-1.7\nsynthetic receipt\n%%EOF"
BEYOND_FLOAT = 2**53 + 1


# A database with something in most tables


def _run(database, statements):
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        for statement, values in statements:
            connection.execute(statement, values)
        connection.commit()


def _populate(data_dir):
    store = InventoryStore(data_dir / "flipper_inventory.db", clock=lambda: NOW)
    store.add(
        title=TITLE,
        source="Local pickup",
        acquired_at="2026-08-01",
        acquisition_cost="249.99",
        notes="+1 fan was replaced\nsecond line",
        marketplace="ebay",
        marketplace_item_id="137744631273",
        marketplace_sku="Q0001",
    )
    store.add(title=FORMULA, source="Gift", acquired_at="2026-08-02", acquisition_cost="0")
    store.adopt_ebay_listing(
        "Q0005",
        title="Unknown history",
        source=None,
        acquired_at=None,
        acquisition_cost=None,
        marketplace_item_id="item-5",
        marketplace_sku="Q0005",
    )
    ledger = CostLedger(store)
    ledger.set_purchase_costs("Q0001", PurchaseCosts(24999, True, None, 0))
    ledger.add_expense("Q0001", category="repair", amount="12.25", incurred_on="2026-08-05")
    store.transition_status("Q0001", "listed")
    sale, _created = store.import_sale(
        inventory_id="Q0001",
        marketplace="ebay",
        external_order_id="12-34567-89012",
        external_line_item_id="line-1",
        marketplace_sku="Q0001",
        quantity=1,
        gross_amount=Decimal("383.07"),
        currency="USD",
        sold_at=datetime(2026, 9, 15, 12, 34, 56, tzinfo=timezone.utc),
        item_revenue=Decimal("375.00"),
        buyer_shipping=Decimal("8.07"),
    )
    store.add_sale_cost(
        sale.sale_id, category="marketplace_fee", amount=Decimal("50.120"), note="final value"
    )
    store.set_reconciliation_confirmation(sale.sale_id, "fees", confirmed=True)

    attachments = AttachmentService(store)
    for name, content, category in (
        ("Überblick.jpg", JPEG, "product_photo"),
        ("receipt Jane Doe.pdf", PDF, "receipt"),
    ):
        source = data_dir.parent / name
        source.write_bytes(content)
        attachments.add("Q0001", source, category=category)

    _run(
        store.path,
        [
            # The rest is written the way it is stored, so that these tests stand on their own.
            (
                "INSERT INTO item_events (inventory_internal_id, occurred_at, kind, summary, "
                "changes_json) VALUES (1, ?, 'edited', 'Notes changed', ?)",
                (STAMP, '{"notes": [null, "+1 fan"]}'),
            ),
            (
                "INSERT INTO item_details (inventory_internal_id, category, brand, "
                "attributes_json, included_json, warranty_transferable, updated_at) "
                "VALUES (1, 'gpu', 'Überkühl', ?, '[]', 0, ?)",
                ('{"vram_gb": 12, "clock_ghz": 2.50, "notes": null}', STAMP),
            ),
            (
                "INSERT INTO item_serials (inventory_internal_id, label, serial_number, "
                "created_at) VALUES (1, 'Card', ?, ?), (1, 'Power supply', ?, ?)",
                (SERIALS[0], STAMP, SERIALS[1], STAMP),
            ),
            (
                "INSERT INTO listing_offers (offer_id, inventory_internal_id, platform, "
                "amount_cents, status, received_on, created_at, updated_at) "
                "VALUES ('O0001', 1, 'eBay', 30000, 'declined', '2026-09-01', ?, ?)",
                (STAMP, STAMP),
            ),
            (
                "INSERT INTO sales (sale_id, inventory_internal_id, marketplace, "
                "external_order_id, external_line_item_id, marketplace_sku, quantity, "
                "gross_amount_minor, gross_amount_scale, currency, sold_at, imported_at) "
                "VALUES ('S000002', 2, 'cash', 'typo', '1', 'Q0002', 1, 5000, 2, 'USD', ?, ?)",
                (STAMP, STAMP),
            ),
            (
                "INSERT INTO sale_voids (sale_internal_id, voided_at, reason) "
                "VALUES (2, ?, 'Wrong item')",
                (STAMP,),
            ),
            # A table that this version of the export has never heard of.
            (
                "CREATE TABLE loans (borrower TEXT PRIMARY KEY, device_serial_no TEXT, "
                "lent_cents INTEGER, rate REAL, photo BLOB, terms_json TEXT, "
                '"odd ""name" TEXT) WITHOUT ROWID',
                (),
            ),
            (
                "INSERT INTO loans VALUES (?, ?, ?, ?, ?, ?, ?), (?, ?, ?, ?, ?, ?, ?)",
                (
                    *("Zoë", LOAN_SERIAL, BEYOND_FLOAT, 0.1, b"\x00\xff", '{"fee": 1.10}', "-5"),
                    *("Adam", None, 0, -2.5, None, "not {json", ""),
                ),
            ),
        ],
    )
    return store.path


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    data_dir = tmp_path_factory.mktemp("template") / "data"
    _populate(data_dir)
    return data_dir


@pytest.fixture
def database(template, tmp_path):
    """A private copy of the populated data directory for each test."""
    shutil.copytree(template, tmp_path / "data")
    return tmp_path / "data" / "flipper_inventory.db"


@pytest.fixture(autouse=True)
def scratch(tmp_path, monkeypatch):
    """Send temporary files to a folder that a test can look into."""
    folder = tmp_path / "scratch"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


# Reading and changing archives


def _members(archive):
    """Path and content of every file in an archive, given as a path or as bytes."""
    source = io.BytesIO(archive) if isinstance(archive, bytes) else archive
    with zipfile.ZipFile(source) as opened:
        return {name: opened.read(name) for name in opened.namelist()}


def _tables(members):
    return json.loads(members["flipper.json"])["tables"]


def _csv_rows(content):
    return list(csv.DictReader(io.StringIO(content.decode("utf-8-sig"), newline="")))


def _stored(database):
    """Every row of every table as SQLite returns it."""
    with closing(sqlite3.connect(database)) as connection:
        connection.row_factory = sqlite3.Row
        names = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT GLOB 'sqlite_*'"
        ).fetchall()
        return {
            name: [dict(row) for row in connection.execute(f'SELECT * FROM "{name}"')]
            for (name,) in names
        }


def _rewrite(path, members):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return path


def _seal(manifest):
    """The checksum that a manifest needs to pass as untouched."""
    body = {key: value for key, value in manifest.items() if key != "manifest_sha256"}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    return {**body, "manifest_sha256": hashlib.sha256(canonical).hexdigest()}


def _tree(root):
    """Content and modification time of every file, to prove that nothing was touched."""
    return {
        path.relative_to(root).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


# What is in an export


def test_every_table_is_exported_with_its_exact_values(database, tmp_path):
    result = export_portable(database, tmp_path / "out", include_serials=True, now=NOW)

    stored = _stored(database)
    members = _members(result.path)
    exported = _tables(members)
    assert "loans" in stored and "sale_voids" in stored
    assert list(exported) == sorted(stored)
    assert result.row_counts == {name: len(rows) for name, rows in stored.items()}

    def in_json(column, value):
        if isinstance(value, bytes):
            return {"base64": base64.b64encode(value).decode()}
        if column.endswith("_json") and value is not None and value != "not {json":
            return json.loads(value)
        return value

    def in_csv(value):
        if isinstance(value, bytes):
            return "base64:" + base64.b64encode(value).decode()
        if isinstance(value, str):
            return escape_text(value)
        return "" if value is None else str(value)

    def comparable(rows):
        # Through JSON text, because in Python 1, 1.0 and True are all equal.
        return sorted(json.dumps(row, sort_keys=True) for row in rows)

    for name, rows in stored.items():
        assert comparable(exported[name]) == comparable(
            {column: in_json(column, value) for column, value in row.items()} for row in rows
        ), name
        assert comparable(_csv_rows(members[f"tables/{name}.csv"])) == comparable(
            {column: in_csv(value) for column, value in row.items()} for row in rows
        ), name


def test_a_table_from_a_later_migration_appears_by_itself(database, tmp_path):
    members = _members(export_portable(database, tmp_path / "out", now=NOW).path)

    adam, zoe = _tables(members)["loans"]
    assert (adam["borrower"], zoe["borrower"]) == ("Adam", "Zoë")
    assert (adam["lent_cents"], zoe["lent_cents"]) == (0, BEYOND_FLOAT)
    assert (adam["rate"], zoe["rate"]) == (-2.5, 0.1)
    assert (adam["photo"], zoe["photo"]) == (None, {"base64": "AP8="})
    # What is not valid JSON stays the text it is, and a number keeps every digit it was given.
    assert (adam["terms_json"], zoe["terms_json"]) == ("not {json", {"fee": 1.1})
    assert b'"terms_json": {"fee": 1.10}' in members["flipper.json"]
    assert (adam['odd "name'], zoe['odd "name']) == ("", "-5")
    assert _csv_rows(members["tables/loans.csv"])[1]["lent_cents"] == str(BEYOND_FLOAT)
    assert json.loads(members["manifest.json"])["row_counts"]["loans"] == 2
    assert "loans" in members["README.txt"].decode()


def test_rows_are_in_the_order_of_their_key(database):
    _run(
        database,
        [
            ("CREATE TABLE steps (place INTEGER, step INTEGER, PRIMARY KEY (step, place))", ()),
            ("INSERT INTO steps VALUES (1, 3), (2, 1), (1, 1), (10, 2)", ()),
        ],
    )

    rows = _tables(_members(portable_bytes(database, now=NOW)))["steps"]

    assert [(row["step"], row["place"]) for row in rows] == [(1, 1), (1, 2), (2, 10), (3, 1)]


def test_unusual_values_and_table_names_survive(tmp_path):
    path = tmp_path / "data" / "flipper_inventory.db"
    InventoryStore(path).initialize()
    names = ["aux", "a/b", "A:B", 'say "hi"', "Sqlite", "sqlitex", "名前"]
    _run(
        path,
        [
            ("CREATE TABLE odd (kind TEXT, value, details_json TEXT)", ()),
            ("INSERT INTO odd VALUES ('infinite', 9e999, 'NaN')", ()),
            ("INSERT INTO odd VALUES ('whole real', 2.0, '[1e400, 1.0]')", ()),
            ("INSERT INTO odd VALUES ('empty bytes', x'', '')", ()),
            (
                "INSERT INTO odd VALUES ('not utf-8', CAST(x'FF41' AS TEXT), CAST(x'FF' AS TEXT))",
                (),
            ),
            ("INSERT INTO odd VALUES ('control', ?, NULL)", ("a\0b\x1f\u2028\r\n;\"'",)),
            *((f'CREATE TABLE "{name.replace(chr(34), chr(34) * 2)}" (x)', ()) for name in names),
        ],
    )

    result = export_portable(path, tmp_path / "out", now=NOW)

    members = _members(result.path)
    # A strict reader must accept the file: NaN and Infinity are not JSON.
    data = json.loads(members["flipper.json"], parse_constant=lambda name: pytest.fail(name))
    assert [(row["kind"], row["value"], row["details_json"]) for row in data["tables"]["odd"]] == [
        ("infinite", "inf", "NaN"),
        ("whole real", 2.0, [float("inf"), 1.0]),
        ("empty bytes", {"base64": ""}, ""),
        ("not utf-8", {"base64": "/0E="}, {"base64": "/w=="}),
        ("control", "a\0b\x1f\u2028\r\n;\"'", None),
    ]
    assert b'"value": 2.0, "details_json": [1e400, 1.0]' in members["flipper.json"]
    cells = [row["value"] for row in _csv_rows(members["tables/odd.csv"])]
    assert cells == ["inf", "2.0", "base64:", "base64:/0E=", "a\0b\x1f\u2028\r\n;\"'"]
    assert set(names) <= set(data["tables"]) and set(names) <= set(result.row_counts)
    files = {path for path in members if path.startswith("tables/")}
    assert len(files) == len(data["tables"])
    assert {"tables/_aux.csv", "tables/A_B.csv", "tables/a_b (2).csv"} <= files


def test_unknown_is_never_written_as_zero(database, tmp_path):
    members = _members(export_portable(database, tmp_path / "out", now=NOW).path)

    items = {row["inventory_id"]: row for row in _tables(members)["inventory_items"]}
    cells = {row["inventory_id"]: row for row in _csv_rows(members["tables/inventory_items.csv"])}
    assert [items[number]["acquisition_cost_cents"] for number in ("Q0001", "Q0002", "Q0005")] == [
        24999,
        0,
        None,
    ]
    assert [cells[number]["acquisition_cost_cents"] for number in ("Q0001", "Q0002", "Q0005")] == [
        "24999",
        "0",
        "",
    ]
    costs = _tables(members)["purchase_costs"][0]
    assert (costs["purchase_tax_cents"], costs["inbound_shipping_cents"]) == (None, 0)

    readme = members["README.txt"].decode()
    assert "Unknown is not zero" in readme
    assert "null in flipper.json and an empty cell in a CSV file mean unknown" in readme


def test_formulas_are_harmless_in_csv_and_exact_in_json(database, tmp_path):
    members = _members(export_portable(database, tmp_path / "out", now=NOW).path)

    items = _tables(members)["inventory_items"]
    cells = _csv_rows(members["tables/inventory_items.csv"])
    assert [row["title"] for row in items] == [TITLE, FORMULA, "Unknown history"]
    assert [row["title"] for row in cells] == [TITLE, "'" + FORMULA, "Unknown history"]
    assert items[0]["notes"] == "+1 fan was replaced\nsecond line"
    assert cells[0]["notes"] == "'+1 fan was replaced\nsecond line"
    # Only text is escaped: a negative number must stay a number.
    assert _csv_rows(members["tables/loans.csv"])[0]["rate"] == "-2.5"


def test_the_spreadsheets_are_flippers_own_csv_exports(database, tmp_path):
    members = _members(export_portable(database, tmp_path / "out", now=NOW).path)

    store = InventoryStore(database)
    assert members["inventory.csv"] == export_inventory_csv(store)
    assert members["sales.csv"] == export_sales_csv(store)
    # As the README says: an undone sale is only in the tables.
    assert [row["sale_id"] for row in _csv_rows(members["sales.csv"])] == ["S000001"]
    assert [row["sale_id"] for row in _tables(members)["sales"]] == ["S000001", "S000002"]
    assert _tables(members)["sale_voids"][0]["reason"] == "Wrong item"


def test_a_trip_with_a_fraction_of_a_cent_is_only_exact_in_its_table(database, tmp_path):
    InventoryStore(database).set_sourcing_travel("Q0001", fuel_cost="7", additional_expense="0")
    # Earlier versions took such an amount.
    _run(database, [("UPDATE sourcing_travel SET fuel_cost_minor = 7125, fuel_cost_scale = 3", ())])

    members = _members(export_portable(database, tmp_path / "out", now=NOW).path)

    assert _csv_rows(members["inventory.csv"])[0]["sourcing_fuel_cost_usd"] == "7.13"
    assert _csv_rows(members["sales.csv"])[0]["sourcing_travel_expense_usd"] == "7.13"
    trip = _tables(members)["sourcing_travel"][0]
    assert (trip["fuel_cost_minor"], trip["fuel_cost_scale"]) == (7125, 3)
    readme = " ".join(members["README.txt"].decode().split())
    assert "Nothing was rounded, except a trip with a fraction of a cent" in readme
    assert "The table sourcing_travel has it exactly" in readme


@pytest.mark.parametrize("include_attachments", [False, True])
def test_the_readme_explains_every_file_and_table(database, tmp_path, include_attachments):
    _run(database, [("CREATE TABLE a_later_table_with_a_longer_name_than_all_others (id)", ())])
    result = export_portable(
        database, tmp_path / "out", include_attachments=include_attachments, now=NOW
    )

    members = _members(result.path)
    readme = members["README.txt"].decode("ascii")
    explained = {line.split()[0] for line in readme.splitlines() if line and line[0] != " "}
    for path in members:
        name, slash, _rest = path.partition("/")
        assert name + slash in explained | {"README.txt"}
    for name, count in result.row_counts.items():
        assert any(line.split()[:2] == [name, str(count)] for line in readme.splitlines()), name
    assert max(map(len, readme.splitlines())) <= 100
    assert "2026-09-20 at 12:00:00 UTC" in readme
    assert "It is not a backup" in readme
    assert "tables/sale_voids.csv says when you undid it." in readme
    # What it promises has to fit this archive, which leaves out the serial numbers.
    assert "It also contains serial numbers" not in readme
    assert ("It also contains your photos and documents (2)" in readme) == include_attachments
    assert ("other attachments: 2" in readme) != include_attachments
    assert ("The files stay in Flipper's attachment folder." in readme) != include_attachments
    assert "Nothing that Flipper has recorded was left out." not in readme


def test_every_table_of_the_current_schema_has_a_description(tmp_path):
    """The next migration that adds a table has to say in the export what it holds."""
    database = tmp_path / "empty.db"
    InventoryStore(database).initialize()
    readme = _members(export_portable(database, tmp_path / "out", now=NOW).path)["README.txt"]
    assert "Not described in this text yet" not in readme.decode()


def test_demonstration_data_is_marked(database, tmp_path):
    real = _members(export_portable(database, tmp_path / "real", now=NOW).path)
    _run(database, [("UPDATE app_profile SET mode = 'demo'", ())])
    demo = _members(export_portable(database, tmp_path / "demo", now=NOW).path)

    assert json.loads(real["manifest.json"])["demonstration_data"] is False
    assert json.loads(demo["manifest.json"])["demonstration_data"] is True
    assert json.loads(demo["flipper.json"])["demonstration_data"] is True
    assert b"DEMONSTRATION DATA" in demo["README.txt"]
    assert b"DEMONSTRATION DATA" not in real["README.txt"]


def test_an_empty_database_can_be_exported(tmp_path):
    path = tmp_path / "data" / "flipper_inventory.db"
    InventoryStore(path).initialize()

    result = export_portable(path, tmp_path / "out", include_attachments=True, now=NOW)

    assert result.row_counts["inventory_items"] == 0
    assert (result.schema_version, result.attachment_count) == (CURRENT_SCHEMA_VERSION, 0)
    members = _members(result.path)
    assert _tables(members)["inventory_items"] == []
    assert _csv_rows(members["tables/inventory_items.csv"]) == []
    assert "Serial numbers: none recorded" in members["README.txt"].decode()

    # Neither what was asked for nor what was left out counts while there is none of it.
    readme = _members(portable_bytes(path, include_serials=True, now=NOW))["README.txt"].decode()
    assert "It also contains serial numbers" not in readme
    assert "Photos, receipts and other attachments: none recorded" in readme
    assert "attachment folder" not in readme
    assert "Nothing that Flipper has recorded was left out." not in readme


# What is left out


def _every_byte(archive):
    """The archive itself, and the unpacked name and content of every file in it."""
    raw = archive if isinstance(archive, bytes) else archive.read_bytes()
    unpacked = [name.encode() + b"\0" + content for name, content in _members(raw).items()]
    return b"\0".join([raw, *unpacked])


def test_no_byte_of_a_default_export_holds_a_serial_number(database, tmp_path):
    plain = export_portable(database, tmp_path / "plain", now=NOW)
    with_files = export_portable(
        database, tmp_path / "with-files", include_attachments=True, now=NOW
    )
    with_serials = export_portable(database, tmp_path / "all", include_serials=True, now=NOW)

    # Finding them when they were asked for proves that the search below can find them.
    everything = _every_byte(with_serials.path)
    assert with_serials.serials_included
    for serial in (*SERIALS, LOAN_SERIAL):
        assert serial.encode() in everything

    assert not plain.serials_included and not with_files.serials_included
    for archive in (plain.path, with_files.path, portable_bytes(database, now=NOW)):
        content = _every_byte(archive).lower()
        for serial in (*SERIALS, LOAN_SERIAL):
            assert serial.lower().encode() not in content


def test_serial_numbers_are_recognized_by_column_name_in_any_table(tmp_path):
    path = tmp_path / "data" / "flipper_inventory.db"
    InventoryStore(path).initialize()
    meant = ["serial", "serial_2", "gpu_serial", "SerialNumber", "psu_serial_no", "serials_json"]
    other = ["serialized_at", "serialization", "label", "cereal"]
    values = {column: f"value of {column}" for column in [*meant, *other]}
    _run(
        path,
        [
            (f"CREATE TABLE parts ({', '.join(values)})", ()),
            (f"INSERT INTO parts VALUES ({', '.join('?' * len(values))})", tuple(values.values())),
        ],
    )

    members = _members(portable_bytes(path, now=NOW))
    (row,) = _tables(members)["parts"]
    assert row == values | dict.fromkeys(meant)
    withheld = json.loads(members["manifest.json"])["left_out"][0]["columns"]
    assert withheld == ["item_serials.serial_number", *(f"parts.{column}" for column in meant)]


def test_rows_with_a_serial_number_stay_and_the_gap_is_explained(database, tmp_path):
    members = _members(export_portable(database, tmp_path / "out", now=NOW).path)

    rows = _tables(members)["item_serials"]
    assert [(row["label"], row["serial_number"]) for row in rows] == [
        ("Card", None),
        ("Power supply", None),
    ]
    assert [row["serial_number"] for row in _csv_rows(members["tables/item_serials.csv"])] == [
        "",
        "",
    ]
    manifest = json.loads(members["manifest.json"])
    assert manifest["serials_included"] is False
    assert manifest["attachments_included"] is False
    # An empty cell normally means unknown, so every file that shows one says why it is empty.
    assert manifest["left_out"] == json.loads(members["flipper.json"])["left_out"]
    serials, attachments = manifest["left_out"]
    assert (serials["what"], serials["count"]) == ("serial numbers", 3)
    assert serials["columns"] == ["item_serials.serial_number", "loans.device_serial_no"]
    assert serials["still_in_text"] == []
    assert (attachments["what"], attachments["count"]) == ("attachments", 2)
    readme = members["README.txt"].decode()
    assert "Serial numbers: 3" in readme
    assert "item_serials.serial_number, loans.device_serial_no" in readme
    assert "Photos, receipts and other attachments: 2" in readme


def test_a_complete_export_says_that_nothing_was_left_out(database, tmp_path):
    result = export_portable(
        database, tmp_path / "out", include_attachments=True, include_serials=True, now=NOW
    )

    members = _members(result.path)
    manifest = json.loads(members["manifest.json"])
    assert manifest["left_out"] == []
    assert manifest["serials_included"] and manifest["attachments_included"]
    assert [row["serial_number"] for row in _tables(members)["item_serials"]] == list(SERIALS)
    readme = members["README.txt"].decode()
    assert "Nothing that Flipper has recorded was left out." in readme
    assert "It also contains serial numbers (3)." in readme


@pytest.mark.parametrize("typed", [SERIALS[0], SERIALS[0].lower(), f"x{SERIALS[0]}y"])
def test_a_serial_number_repeated_in_typed_text_is_pointed_out(database, tmp_path, typed):
    InventoryStore(database).update("Q0002", notes=f"Swapped with {typed}, 2 fans")

    members = _members(export_portable(database, tmp_path / "out", now=NOW).path)

    # The text is the owner's and stays exact, so the owner has to know where to look.
    assert typed in _tables(members)["inventory_items"][1]["notes"]
    found = json.loads(members["manifest.json"])["left_out"][0]["still_in_text"]
    assert "inventory_items.notes" in found and "inventory_items.title" not in found
    assert "inventory_items.notes" in members["README.txt"].decode()


def test_only_a_whole_and_long_enough_serial_number_is_pointed_out(database):
    """A part of a number, or a number as short as a year, is all over the data."""
    _run(database, [("UPDATE item_serials SET serial_number = '2023' WHERE label = 'Card'", ())])
    store = InventoryStore(database)

    def pointed_out(notes):
        store.update("Q0002", notes=notes)
        manifest = json.loads(_members(portable_bytes(database, now=NOW))["manifest.json"])
        return "inventory_items.notes" in manifest["left_out"][0]["still_in_text"]

    assert not pointed_out("Built in 2023 with part 4471 and a PSU")
    assert pointed_out("The new one is PSU/4471-ZX.")
    _run(database, [("UPDATE item_serials SET serial_number = 'A2023' WHERE label = 'Card'", ())])
    assert pointed_out("The card says A2023")


# Attachments


def test_attachments_are_exported_unchanged_when_asked_for(database, tmp_path):
    result = export_portable(database, tmp_path / "out", include_attachments=True, now=NOW)

    members = _members(result.path)
    assert result.attachment_count == 2
    assert members["attachments/Q0001/Überblick.jpg"] == JPEG
    assert members["attachments/Q0001/receipt Jane Doe.pdf"] == PDF
    entries = [e for e in json.loads(members["manifest.json"])["files"] if "attachment_id" in e]
    recorded = {row["attachment_id"] for row in _tables(members)["inventory_attachments"]}
    assert {entry["attachment_id"] for entry in entries} == recorded
    assert "names, addresses and serial numbers" in members["README.txt"].decode()


def test_attachments_can_live_in_another_folder(database, tmp_path):
    moved = tmp_path / "elsewhere"
    shutil.move(database.parent / "attachments", moved)

    result = export_portable(
        database, tmp_path / "out", attachment_root=moved, include_attachments=True, now=NOW
    )

    assert result.attachment_count == 2


def test_missing_and_altered_attachments_stop_the_export_before_it_writes(database, tmp_path):
    with closing(sqlite3.connect(database)) as connection:
        photo, receipt = connection.execute(
            "SELECT attachment_id, stored_filename FROM inventory_attachments ORDER BY media_type"
        ).fetchall()[::-1]
    (database.parent / "attachments" / photo[1]).unlink()
    (database.parent / "attachments" / receipt[1]).write_bytes(PDF + b"!")

    with pytest.raises(ExportError) as caught:
        export_portable(database, tmp_path / "out", include_attachments=True, now=NOW)

    assert len(caught.value.problems) == 2
    message = str(caught.value)
    assert f"attachment {photo[0]} of Q0001 is missing" in message
    assert f"attachment {receipt[0]} of Q0001 was altered" in message
    for attachment_id, stored_filename in (photo, receipt):
        assert str(database.parent / "attachments" / stored_filename) in message
        assert f"python main.py inventory remove-attachment Q0001 {attachment_id} " in message
    # A file name can hold a person's name, so messages use the attachment ID.
    assert "Jane Doe" not in message
    assert not (tmp_path / "out").exists()
    # The records themselves can still be exported.
    assert export_portable(database, tmp_path / "out", now=NOW).attachment_count == 0


def test_attachment_names_are_safe_to_extract_anywhere(database, tmp_path):
    names = [
        "../../../evil.jpg",
        "..\\..\\evil.jpg",
        "C:\\Windows\\system32\\evil.jpg",
        "/etc/passwd",
        "photo.jpg",
        "PHOTO.JPG",
        "photo (2).jpg",
        "CON.jpg",
        "nul",
        "com1.tar.gz",
        "line\r\nbreak\x07.jpg",
        "ends with dots...",
        " . ",
        "..",
        "ファイル" * 60 + ".jpg",
        "long " * 60 + ".jpeg",
        "no.extensionbutaverylongendingafteradot",
        "e\u0301clair.jpg",
        "\u00e9clair.jpg",
    ]
    root = database.parent / "attachments"
    _run(
        database,
        [
            ("DELETE FROM inventory_attachments", ()),
            *(
                (
                    "INSERT INTO inventory_attachments VALUES (?, 1, ?, ?, 'image/jpeg', ?, "
                    "'product_photo', ?)",
                    (f"id-{number:02}", name, f"stored-{number:02}", len(str(number)), STAMP),
                )
                for number, name in enumerate(names)
            ),
        ],
    )
    for number in range(len(names)):
        (root / f"stored-{number:02}").write_text(str(number))

    result = export_portable(database, tmp_path / "out", include_attachments=True, now=NOW)

    files = [
        entry
        for entry in json.loads(_members(result.path)["manifest.json"])["files"]
        if "attachment_id" in entry
    ]
    assert result.attachment_count == len(files) == len(names)
    for entry in files:
        folder, item, name = entry["path"].split("/")
        assert (folder, item) == ("attachments", "Q0001")
        assert name.strip(" .") == name != ""
        assert not set(name) & set('<>:"\\|?*\r\n\x07')
        assert name.split(".")[0].upper() not in {"CON", "NUL", "COM1"}
        assert len(name.encode()) <= 120
    # Extracting on a real file system proves that no file escapes or replaces another one.
    with zipfile.ZipFile(result.path) as archive:
        archive.extractall(tmp_path / "extracted")
    extracted = tmp_path / "extracted" / "attachments" / "Q0001"
    assert len(list(extracted.iterdir())) == len(names)
    for number, entry in enumerate(files):
        assert (tmp_path / "extracted" / entry["path"]).read_text() == str(number)


# Safety of the source and of the target


def test_the_same_data_and_time_give_the_same_bytes(database, tmp_path):
    def export(folder):
        return export_portable(
            database, tmp_path / folder, include_attachments=True, include_serials=True, now=NOW
        ).path.read_bytes()

    first = export("first")
    for path in database.parent.rglob("*"):
        os.utime(path, (1_000_000_000, 1_000_000_000))
    assert export("second") == first
    # Two exports in a row could hide a clock time, because ZIP files only keep every other second.
    with zipfile.ZipFile(tmp_path / "first" / FILENAME) as archive:
        members = archive.infolist()
    assert {member.date_time for member in members} == {(2026, 9, 20, 12, 0, 0)}
    # Linux and macOS give an unpacked file these rights, whichever system packed it.
    assert {(member.create_system, member.external_attr >> 16) for member in members} == {
        (3, 0o644)
    }

    later = export_portable(database, tmp_path / "later", now=NOW + timedelta(seconds=1))
    assert later.path.name == "flipper-export-20260920T120001Z.zip"
    assert later.created_at == "2026-09-20T12:00:01Z"


def test_the_download_is_the_same_archive_as_the_file(database, tmp_path):
    result = export_portable(database, tmp_path / "out", now=NOW)

    assert result.path == tmp_path / "out" / FILENAME == tmp_path / "out" / export_filename(NOW)
    assert portable_bytes(database, now=NOW) == result.path.read_bytes()
    assert portable_bytes(database, include_serials=True, now=NOW) != result.path.read_bytes()


def test_a_download_that_was_put_together_wrongly_is_not_handed_out(database, monkeypatch):
    entry = portable._file_entry
    monkeypatch.setattr(
        portable, "_file_entry", lambda path, size, _sha256: entry(path, size, "0" * 64)
    )
    with pytest.raises(ExportError, match="README.txt was changed after the export"):
        portable_bytes(database, now=NOW)


def test_the_time_is_written_in_utc_and_must_be_unambiguous(database, tmp_path):
    local = datetime(2026, 9, 20, 7, 0, 0, 999, tzinfo=timezone(timedelta(hours=-5)))

    assert export_portable(database, tmp_path / "out", now=local).path.name == FILENAME
    with pytest.raises(ValueError, match="timezone"):
        export_portable(database, tmp_path / "out", now=datetime(2026, 9, 20, 12, 0))
    before = datetime.now(timezone.utc).replace(microsecond=0)
    created = datetime.fromisoformat(export_portable(database, tmp_path / "out").created_at)
    assert before <= created <= datetime.now(timezone.utc)


def test_an_export_never_changes_the_source(database, tmp_path, scratch):
    before = _tree(database.parent)

    export_portable(database, tmp_path / "out", include_attachments=True, now=NOW)
    portable_bytes(database, include_serials=True, now=NOW)

    assert _tree(database.parent) == before
    # The working copy holds serial numbers, so it must not stay behind either.
    assert list(scratch.iterdir()) == []


def test_flipper_can_write_while_an_export_is_being_built(database, tmp_path, monkeypatch):
    original = portable.export_inventory_csv

    def write_meanwhile(store):
        with closing(sqlite3.connect(database, timeout=0)) as connection:
            connection.execute("UPDATE inventory_items SET title = 'Changed meanwhile'")
            connection.commit()
        return original(store)

    monkeypatch.setattr(portable, "export_inventory_csv", write_meanwhile)
    members = _members(export_portable(database, tmp_path / "out", now=NOW).path)

    # Every file shows the same moment, the one before the change.
    assert _tables(members)["inventory_items"][0]["title"] == TITLE
    assert _csv_rows(members["inventory.csv"])[0]["title"] == TITLE
    assert InventoryStore(database).get("Q0001").title == "Changed meanwhile"


def test_a_change_that_is_not_committed_is_not_exported(database, tmp_path):
    with closing(sqlite3.connect(database, isolation_level=None)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE inventory_items SET title = 'Not committed'")
        members = _members(export_portable(database, tmp_path / "out", now=NOW).path)
        writer.execute("ROLLBACK")

    assert _tables(members)["inventory_items"][0]["title"] == TITLE


def test_an_export_works_right_after_a_crash(database, tmp_path):
    before = portable_bytes(database, now=NOW)
    journal = crash_while_writing(database)
    assert portable_bytes(database, now=NOW) == before
    assert not journal.exists()


def test_a_database_from_an_older_flipper_is_exported_but_not_upgraded(tmp_path, monkeypatch):
    path = database_at_version(tmp_path / "data" / "flipper_inventory.db", 15, monkeypatch)
    _run(
        path,
        [
            (
                "INSERT INTO inventory_items (inventory_id, title, quantity, notes, status) "
                "VALUES ('Q0001', 'Old item', 1, '', 'acquired')",
                (),
            )
        ],
    )
    before = _tree(path.parent)

    result = export_portable(path, tmp_path / "out", include_attachments=True, now=NOW)

    assert _tree(path.parent) == before
    assert result.schema_version == 15
    assert "item_serials" not in result.row_counts
    members = _members(result.path)
    # It has no table that would say whether it is a demo or which sales were undone.
    assert json.loads(members["manifest.json"])["demonstration_data"] is False
    assert "sale_voids" not in members["README.txt"].decode()
    assert "tables/item_serials.csv" not in members
    assert _tables(members)["inventory_items"][0]["title"] == "Old item"
    assert _csv_rows(members["inventory.csv"])[0]["title"] == "Old item"


def test_an_existing_file_is_never_overwritten(database, tmp_path, monkeypatch):
    out = tmp_path / "out"
    out.mkdir()
    (out / FILENAME).write_bytes(b"older export")
    # Refused at once, before the database is even opened.
    for source in (database, tmp_path / "no database"):
        with pytest.raises(ExportError, match="already exists"):
            export_portable(source, out, now=NOW)
    assert (out / FILENAME).read_bytes() == b"older export"

    # Also when the file appears while the export is being written.
    (out / FILENAME).unlink()
    original = portable.verify_export

    def appear(path):
        (out / FILENAME).write_bytes(b"other export")
        return original(path)

    monkeypatch.setattr(portable, "verify_export", appear)
    with pytest.raises(ExportError, match="already exists"):
        export_portable(database, out, now=NOW)
    assert (out / FILENAME).read_bytes() == b"other export"
    assert [path.name for path in out.iterdir()] == [FILENAME]


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (OSError(28, "No space left on device"), ExportError),
        (KeyboardInterrupt(), KeyboardInterrupt),
    ],
)
def test_a_failure_while_writing_leaves_no_partial_file(
    database, tmp_path, scratch, monkeypatch, failure, expected
):
    def fail(_descriptor):
        # The archive is complete at this point, but it is not safely on the disk.
        assert len(list((tmp_path / "out").glob(".*partial"))) == 1
        raise failure

    monkeypatch.setattr(portable.os, "fsync", fail)
    with pytest.raises(expected) as caught:
        export_portable(database, tmp_path / "out", now=NOW)

    if expected is ExportError:
        assert "No space left on device" in str(caught.value)
    assert list((tmp_path / "out").iterdir()) == []
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (OSError(28, "No space left on device"), "No space left on device"),
        (OSError("the disk is gone"), "the disk is gone"),
    ],
)
def test_a_failure_of_the_disk_is_said_in_one_sentence(
    database, tmp_path, scratch, monkeypatch, failure, reason
):
    def fail(*_arguments):
        raise failure

    export = export_portable(database, tmp_path / "earlier", now=NOW)
    monkeypatch.setattr(portable, "_check_archive", fail)
    with pytest.raises(ExportError) as caught:
        verify_export(export.path)
    assert str(caught.value) == f"the export could not be read: {reason}"

    monkeypatch.setattr(portable, "_write_archive", fail)
    for export in (
        lambda: export_portable(database, tmp_path / "out" / "deeper", now=NOW),
        lambda: portable_bytes(database, now=NOW),
    ):
        with pytest.raises(ExportError) as caught:
            export()
        assert str(caught.value) == f"the export could not be completed: {reason}"
    assert list((tmp_path / "out" / "deeper").iterdir()) == []
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda path: path.write_bytes(path.read_bytes() + b"more"), "changed while it was"),
        (lambda path: path.unlink(), "could not be opened"),
    ],
)
def test_an_attachment_that_changes_during_the_export_is_noticed(
    database, tmp_path, monkeypatch, change, message
):
    original = portable.os.fdopen

    def change_first(*args, **kwargs):
        for path in (database.parent / "attachments").iterdir():
            change(path)
        return original(*args, **kwargs)

    monkeypatch.setattr(portable.os, "fdopen", change_first)
    with pytest.raises(ExportError, match=rf"attachment \S+ of Q0001 {message}"):
        export_portable(database, tmp_path / "out", include_attachments=True, now=NOW)

    assert list((tmp_path / "out").iterdir()) == []


@pytest.mark.parametrize("stored", ["..", "C:evil.jpg"])
def test_a_stored_file_name_cannot_lead_out_of_the_attachment_folder(database, tmp_path, stored):
    # The database refuses slashes itself. On Windows a drive letter leads to another folder too,
    # everywhere else it is part of an ordinary name.
    message = "unsafe file name" if os.name == "nt" and ":" in stored else "is missing"
    _run(
        database,
        [
            ("DELETE FROM inventory_attachments WHERE media_type != 'image/jpeg'", ()),
            ("UPDATE inventory_attachments SET stored_filename = ?", (stored,)),
        ],
    )

    with pytest.raises(ExportError, match=message):
        export_portable(database, tmp_path / "out", include_attachments=True, now=NOW)
    assert not (tmp_path / "out").exists()


def _refuse(monkeypatch, operation, times):
    """Imitate Windows refusing a file operation while a virus scanner has the file open."""
    real = getattr(os, operation)
    waits = []
    refused = 0

    def refuse(*args, **kwargs):
        nonlocal refused
        if refused < times:
            refused += 1
            raise PermissionError(13, "Access is denied")
        return real(*args, **kwargs)

    monkeypatch.setattr(portable.os, operation, refuse)
    monkeypatch.setattr(portable.time, "sleep", waits.append)
    return waits


def test_a_briefly_refused_rename_is_tried_again(database, tmp_path, monkeypatch):
    waits = _refuse(monkeypatch, "rename", 3)

    result = export_portable(database, tmp_path / "out", now=NOW)

    assert waits[:3] == list(portable.RENAME_RETRY_DELAYS[:3])
    assert verify_export(result.path) == result


def test_a_rename_that_stays_refused_fails_without_leaving_a_file(database, tmp_path, monkeypatch):
    waits = _refuse(monkeypatch, "rename", 1000)

    with pytest.raises(ExportError, match="another program is using it"):
        export_portable(database, tmp_path / "out", now=NOW)

    assert waits == list(portable.RENAME_RETRY_DELAYS)
    assert list((tmp_path / "out").iterdir()) == []


def test_a_database_that_cannot_be_exported_is_refused(database, tmp_path):
    other = tmp_path / "other.db"
    with closing(sqlite3.connect(other)) as connection:
        connection.execute("CREATE TABLE notes (text TEXT)")
    text = tmp_path / "text.db"
    text.write_text("This is not a database. " * 100)
    _run(database, [("INSERT INTO schema_migrations (version) VALUES (999)", ())])

    for path, message in (
        (tmp_path / "missing.db", "^there is no database at .*missing.db$"),
        (other, "not a Flipper database"),
        (text, "^the database .*text.db could not be read: file is not a database$"),
        (database, "version 999"),
    ):
        before = path.read_bytes() if path.exists() else None
        with pytest.raises(ExportError, match=message):
            export_portable(path, tmp_path / "out", now=NOW)
        with pytest.raises(ExportError, match=message):
            portable_bytes(path, now=NOW)
        assert (path.read_bytes() if path.exists() else None) == before
    assert not (tmp_path / "out").exists()


def test_an_amount_that_is_not_a_number_is_refused(database, scratch):
    damage = "UPDATE sale_costs SET amount_scale = 'x'"
    _run(database, [("PRAGMA ignore_check_constraints = ON", ()), (damage, ())])
    with pytest.raises(ExportError, match="a recorded amount is not a number"):
        portable_bytes(database, now=NOW)
    assert list(scratch.iterdir()) == []


def test_a_damaged_database_is_refused_and_no_copy_of_it_stays(database, tmp_path, scratch):
    _run(database, [("CREATE INDEX by_rate ON loans (rate)", ())])
    intact = database.read_bytes()
    with closing(sqlite3.connect(database)) as connection:
        page_size = connection.execute("PRAGMA page_size").fetchone()[0]
        page = connection.execute(
            "SELECT rootpage FROM sqlite_master WHERE name = 'loans'"
        ).fetchone()[0]
    rows = (page - 1) * page_size

    def after(*statements):
        with closing(sqlite3.connect(database)) as connection:
            for statement in statements:
                connection.execute(statement)
            connection.commit()
        return database.read_bytes()

    for damaged, message in (
        # Bytes that are not text in the name of a table, in the name of a column, and in what
        # SQLite quotes in its error message.
        (intact.replace(b"tableloans", b"tablel\xc9\xffns"), "could not be read"),
        (intact.replace(b"loans (borrower", b"loans (b\xc9\xffrower"), "could not be read"),
        (intact.replace(b"loans (borrower", b"loans \xc9\xff\xc9rrower"), "could not be read"),
        (intact[:rows] + bytes(300) + intact[rows + 300 :], "damaged|could not be read"),
        (
            after(f"INSERT INTO manual_sales VALUES (77, '', '{STAMP}')"),
            "refer to records that are missing",
        ),
        # An index that SQLite lost track of. Reading the tables would not show it.
        (
            after(
                "DELETE FROM manual_sales",
                "PRAGMA writable_schema = ON",
                "DELETE FROM sqlite_master WHERE name = 'by_rate'",
            ),
            "integrity check found problems",
        ),
    ):
        assert len(damaged) == len(intact) and damaged != intact
        database.write_bytes(damaged)
        with pytest.raises(ExportError, match=message):
            export_portable(database, tmp_path / "out", now=NOW)

    assert not (tmp_path / "out").exists()
    assert list(scratch.iterdir()) == []


# Checking an export


@pytest.fixture
def exported(database, tmp_path):
    return export_portable(database, tmp_path / "out", include_attachments=True, now=NOW)


def test_verify_returns_what_the_export_reported(exported):
    assert isinstance(exported, PortableExport)
    assert verify_export(exported.path) == exported
    assert exported.created_at == STAMP
    assert exported.schema_version == CURRENT_SCHEMA_VERSION


def test_verify_accepts_the_same_files_packed_again(exported, tmp_path):
    members = {"attachments/": b"", **_members(exported.path)}

    assert verify_export(_rewrite(tmp_path / "again.zip", members)).row_counts == (
        exported.row_counts
    )


def test_verify_notices_a_change_to_every_single_file(exported, tmp_path):
    original = _members(exported.path)
    labels = {
        entry["path"]: f"attachment {entry['attachment_id']} in attachments/Q0001"
        for entry in json.loads(original["manifest.json"])["files"]
        if "attachment_id" in entry
    }
    assert len(labels) == 2
    for path, content in original.items():
        label = labels.get(path, path)
        changed = _rewrite(tmp_path / "changed.zip", {**original, path: content + b" "})
        if path == "manifest.json":
            # Space after the manifest is not a change to it, an edit is.
            edited = content.replace(b'"attachment_count": 2', b'"attachment_count": 3')
            changed = _rewrite(tmp_path / "changed.zip", {**original, path: edited})
        with pytest.raises(ExportError) as caught:
            verify_export(changed)
        assert caught.value.problems == (f"{label} was changed after the export",)

        rest = {name: data for name, data in original.items() if name != path}
        with pytest.raises(ExportError) as caught:
            verify_export(_rewrite(tmp_path / "missing.zip", rest))
        assert f"{label} is missing" in str(caught.value)


def test_verify_names_every_problem_at_once(exported, tmp_path):
    members = _members(exported.path)
    del members["sales.csv"]
    members["inventory.csv"] = members["inventory.csv"].replace(b"249.99", b"149.99")
    members["tables/notes.csv"] = b"added"
    path = _rewrite(tmp_path / "tampered.zip", members)
    with zipfile.ZipFile(path, "a") as archive, pytest.warns(UserWarning, match="Duplicate"):
        archive.writestr("README.txt", members["README.txt"])

    with pytest.raises(ExportError) as caught:
        verify_export(path)

    assert set(caught.value.problems) == {
        "sales.csv is missing",
        "inventory.csv was changed after the export",
        "tables/notes.csv does not belong to this export",
        "README.txt is in the archive more than once",
    }


def test_verify_holds_the_data_to_what_the_manifest_promises(exported, tmp_path):
    """Checksums alone would accept an archive that was put together wrongly."""

    def with_data(change):
        members = _members(exported.path)
        data = json.loads(members["flipper.json"])
        change(data["tables"])
        members["flipper.json"] = json.dumps(data).encode()
        manifest = json.loads(members["manifest.json"])
        for entry in manifest["files"]:
            if entry["path"] == "flipper.json":
                entry["size_bytes"] = len(members["flipper.json"])
                entry["sha256"] = hashlib.sha256(members["flipper.json"]).hexdigest()
        members["manifest.json"] = json.dumps(_seal(manifest)).encode()
        return _rewrite(tmp_path / "resealed.zip", members)

    assert verify_export(with_data(lambda tables: None)).row_counts == exported.row_counts
    with pytest.raises(ExportError, match="does not have the rows"):
        verify_export(with_data(lambda tables: tables["sales"].pop()))
    with pytest.raises(ExportError, match="does not have the rows"):
        verify_export(with_data(lambda tables: tables.pop("loans")))
    with pytest.raises(ExportError, match="shows item_serials.serial_number") as caught:
        verify_export(
            with_data(lambda tables: tables["item_serials"][0].update(serial_number=SERIALS[0]))
        )
    assert SERIALS[0] not in str(caught.value)


def test_verify_refuses_what_is_not_an_export(exported, tmp_path):
    members = _members(exported.path)
    manifest = json.loads(members["manifest.json"])
    files = manifest["files"]

    def with_manifest(value):
        return _rewrite(tmp_path / "other.zip", {**members, "manifest.json": json.dumps(value)})

    text = tmp_path / "text.zip"
    text.write_text("not a zip")
    for path, message in (
        (tmp_path / "missing.zip", "^there is no file at .*missing.zip$"),
        (tmp_path, " is a folder; name the export file in it$"),
        (text, "not a readable ZIP"),
        (_rewrite(tmp_path / "photos.zip", {"photo.jpg": JPEG}), "manifest.json is missing"),
    ):
        with pytest.raises(ExportError, match=message):
            verify_export(path)
    for value, message in (
        ([], "not a portable export"),
        ({**manifest, "format": "flipper-backup"}, "not a portable export"),
        ({**manifest, "format_version": 2}, "format version 2"),
        ({**manifest, "serials_included": True}, "manifest.json was changed"),
        (_seal({**manifest, "row_counts": None}), "manifest.json was changed"),
        (_seal({**manifest, "files": []}), "manifest.json was changed"),
        (_seal({**manifest, "files": [*files, {**files[0], "path": []}]}), "manifest.json was"),
        (_seal({**manifest, "files": [*files, "sales.csv"]}), "manifest.json was changed"),
        (_seal({**manifest, "files": [*files, {"path": "a.csv"}]}), "manifest.json was changed"),
        (_seal({**manifest, "files": files[:1]}), "manifest.json was changed"),
        (_seal({**manifest, "left_out": ["serial numbers"]}), "manifest.json was changed"),
    ):
        with pytest.raises(ExportError, match=message):
            verify_export(with_manifest(value))


def test_verify_notices_one_damaged_byte_in_every_file(exported, tmp_path):
    content = exported.path.read_bytes()
    damaged = tmp_path / "damaged.zip"
    with zipfile.ZipFile(exported.path) as archive:
        members = archive.infolist()
    for member in members:
        name = member.header_offset + 30
        middle = name + len(member.filename.encode()) + member.compress_size // 2
        for position in (name, middle):
            broken = bytearray(content)
            broken[position] ^= 0xFF
            damaged.write_bytes(broken)
            with pytest.raises(ExportError, match="is damaged"):
                verify_export(damaged)


def test_verify_reports_an_incomplete_or_scrambled_archive_without_crashing(exported, tmp_path):
    content = exported.path.read_bytes()
    damaged = tmp_path / "damaged.zip"
    for length in range(0, len(content), len(content) // 40):
        damaged.write_bytes(content[:length])
        with pytest.raises(ExportError):
            verify_export(damaged)

    # Every byte of one entry in the directory of the archive, and of the record that ends it. Some
    # say nothing about the files, so a change there may pass, but none of them may crash.
    entry = content.rindex(b"PK\x01\x02", 0, content.rindex("Überblick".encode()))
    next_entry = content.index(b"PK\x01\x02", entry + 4)
    end_record = content.rindex(b"PK\x05\x06")
    for position in (*range(entry, next_entry), *range(end_record, len(content))):
        broken = bytearray(content)
        broken[position] ^= 0xFF
        damaged.write_bytes(broken)
        try:
            verify_export(damaged)
        except ExportError:
            pass
