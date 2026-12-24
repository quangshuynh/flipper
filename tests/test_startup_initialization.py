import sqlite3

import pytest

import main as cli
import web.context as web_context
from inventory.store import CURRENT_SCHEMA_VERSION, InventoryStore
from sales.recording import ManualSales, parse_sale_facts, parse_selling_costs
from storage_config import StorageConfigurationError
from web.app import app
from tests.web_client import local_client


@pytest.fixture(autouse=True)
def isolated_storage_environment(monkeypatch):
    for name in (
        "FLIPPER_DATA_DIR",
        "FLIPPER_INVENTORY_DB",
        "FLIPPER_ATTACHMENT_ROOT",
        "FLIPPER_CREDENTIAL_BACKEND",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(web_context, "_initialized_databases", set())
    monkeypatch.setattr(cli, "load_dotenv", lambda *args, **kwargs: None)


def _versions(path):
    with sqlite3.connect(path) as connection:
        return [row[0] for row in connection.execute("SELECT version FROM schema_migrations")]


@pytest.fixture
def traced(monkeypatch):
    statements = []
    initializations = []
    original_connect = InventoryStore._connect
    original_initialize = InventoryStore.initialize

    def traced_connect(self):
        connection = original_connect(self)
        connection.set_trace_callback(statements.append)
        return connection

    def counted_initialize(self):
        initializations.append(self.path)
        return original_initialize(self)

    monkeypatch.setattr(InventoryStore, "_connect", traced_connect)
    monkeypatch.setattr(InventoryStore, "initialize", counted_initialize)
    return statements, initializations


def test_startup_migrates_before_any_request(monkeypatch, tmp_path):
    database = tmp_path / "startup.db"
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(database))

    with local_client(app):
        assert _versions(database) == list(range(1, CURRENT_SCHEMA_VERSION + 1))


def test_data_directory_selects_startup_database(monkeypatch, tmp_path):
    monkeypatch.setenv("FLIPPER_DATA_DIR", str(tmp_path / "data"))

    with local_client(app) as client:
        assert client.get("/inventory").status_code == 200

    assert _versions(tmp_path / "data" / "flipper_inventory.db")[-1] == CURRENT_SCHEMA_VERSION


def test_requests_after_startup_never_repeat_schema_initialization(monkeypatch, tmp_path, traced):
    statements, initializations = traced
    database = tmp_path / "requests.db"
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(database))
    InventoryStore(database).add(
        title="Laptop",
        source="Local seller",
        acquired_at="2026-09-01",
        acquisition_cost="25.00",
    )
    initializations.clear()

    with local_client(app) as client:
        assert len(initializations) == 1
        statements.clear()
        for path in ("/", "/inventory", "/inventory/Q0001", "/sales", "/insights", "/"):
            assert client.get(path).status_code == 200

    assert len(initializations) == 1
    assert statements, "requests should still read the database"
    assert not any("schema_migrations" in sql for sql in statements)
    assert not any(sql.strip().upper().startswith("BEGIN IMMEDIATE") for sql in statements)


def test_mutations_keep_their_own_transactions_after_startup(monkeypatch, tmp_path, traced):
    statements, initializations = traced
    database = tmp_path / "mutation.db"
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(database))
    InventoryStore(database).add(
        title="Laptop",
        source="Local seller",
        acquired_at="2026-09-01",
        acquisition_cost="25.00",
    )
    initializations.clear()

    with local_client(app) as client:
        statements.clear()
        response = client.post(
            "/inventory/Q0001/notes",
            data={"notes": "Tested"},
            follow_redirects=False,
        )

    assert response.status_code == 303
    assert len(initializations) == 1
    assert not any("schema_migrations" in sql for sql in statements)
    assert any(sql.strip().upper().startswith("BEGIN IMMEDIATE") for sql in statements)
    assert InventoryStore(database).get("Q0001").notes == "Tested"


def test_first_request_without_lifespan_initializes_once(monkeypatch, tmp_path, traced):
    _, initializations = traced
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "lazy.db"))
    client = local_client(app)

    for _ in range(3):
        assert client.get("/inventory").status_code == 200

    assert len(initializations) == 1


def test_invalid_storage_configuration_prevents_startup(monkeypatch):
    monkeypatch.setenv("FLIPPER_DATA_DIR", "relative/data")

    with pytest.raises(StorageConfigurationError):
        with local_client(app):
            pass


def test_invalid_credential_backend_prevents_startup(monkeypatch, tmp_path):
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "web.db"))
    monkeypatch.setenv("FLIPPER_CREDENTIAL_BACKEND", "vault")

    with pytest.raises(StorageConfigurationError):
        with local_client(app):
            pass


def test_migration_failure_prevents_startup_and_is_not_cached(monkeypatch, tmp_path):
    database = tmp_path / "future.db"
    InventoryStore(database).initialize()
    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO schema_migrations (version) VALUES (?)", (CURRENT_SCHEMA_VERSION + 1,)
        )
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(database))

    with pytest.raises(RuntimeError, match="newer than this Flipper version"):
        with local_client(app):
            pass

    assert web_context._initialized_databases == set()
    assert local_client(app).get("/inventory").status_code == 503


def test_web_attachment_root_follows_shared_configuration(monkeypatch, tmp_path):
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "web.db"))
    store = web_context.open_store()
    assert web_context.open_attachments(store).root == tmp_path / "attachments"

    monkeypatch.setenv("FLIPPER_ATTACHMENT_ROOT", str(tmp_path / "files"))
    assert web_context.open_attachments(store).root == tmp_path / "files"


def test_cli_initializes_an_independent_database_without_the_web_app(tmp_path, capsys):
    database = tmp_path / "cli.db"

    assert cli.main(["inventory", "--database", str(database), "list"]) == 0

    assert _versions(database) == list(range(1, CURRENT_SCHEMA_VERSION + 1))
    assert str(database) not in web_context._initialized_databases


def test_cli_default_database_is_unchanged_working_directory_path(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    assert cli.main(["reports", "summary"]) == 0

    assert _versions(tmp_path / "data" / "flipper_inventory.db")[-1] == CURRENT_SCHEMA_VERSION


_HINT = "If you already have records, run your commands in the Flipper folder to see them.\n"


@pytest.mark.parametrize(
    ("command", "status", "before"),
    [
        (["reports", "check"], 0, ""),
        (["inventory", "add", "--title", "Fan"], 0, ""),
        # The owner looks for an item that is in the other database.
        (["inventory", "show", "Q0001"], 1, "Error: inventory item Q0001 was not found\n"),
        (["sales", "show", "S000001"], 1, "Error: sale S000001 was not found\n"),
    ],
)
def test_a_command_that_creates_a_database_says_where(
    monkeypatch, tmp_path, capsys, command, status, before
):
    """In another folder than usual, that is the only sign of a second, empty database."""
    monkeypatch.chdir(tmp_path)

    assert cli.main(command) == status
    created = tmp_path / "data" / "flipper_inventory.db"
    assert created.exists()
    assert capsys.readouterr().err == f"{before}Created a new database: {created}\n{_HINT}"

    # The next command finds it there.
    assert cli.main(command) == status
    assert capsys.readouterr().err == before


def test_a_new_database_in_the_configured_place_is_named_too(monkeypatch, tmp_path, capsys):
    """A mistake in the path is easier to see than an inventory that is empty for no reason."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FLIPPER_DATA_DIR", str(tmp_path / "recrods"))
    assert cli.main(["inventory", "list"]) == 0
    created = tmp_path / "recrods" / "flipper_inventory.db"
    assert capsys.readouterr().err == f"Created a new database: {created}\n"
    # Neither is the folder to blame for a mistake in the option.
    assert cli.main(["inventory", "--database", "trail.db", "list"]) == 0
    assert capsys.readouterr().err == f"Created a new database: {tmp_path / 'trail.db'}\n"


def test_nothing_is_announced_that_was_not_created(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    # Published fees come with Flipper, and a backup needs records that are there.
    assert cli.main(["fees", "presets"]) == 0
    assert cli.main(["backup", "create", "--output-dir", str(tmp_path / "backups")]) == 1
    assert list(tmp_path.iterdir()) == []
    (tmp_path / "data").write_bytes(b"not a folder")
    assert cli.main(["reports", "check"]) == 1
    assert "Created" not in capsys.readouterr().err


def test_cli_uses_shared_configuration_and_explicit_flag_wins(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FLIPPER_DATA_DIR", str(tmp_path / "volume"))
    assert cli.main(["inventory", "list"]) == 0
    assert (tmp_path / "volume" / "flipper_inventory.db").exists()

    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "configured.db"))
    assert cli.main(["sales", "list"]) == 0
    assert (tmp_path / "configured.db").exists()

    assert cli.main(["reports", "--database", str(tmp_path / "flag.db"), "summary"]) == 0
    assert (tmp_path / "flag.db").exists()
    assert not (tmp_path / "data").exists()


def test_cli_attachment_root_uses_configuration_unless_flag_given(monkeypatch, tmp_path, capsys):
    database = tmp_path / "cli.db"
    InventoryStore(database).add(
        title="Laptop",
        source="Local seller",
        acquired_at="2026-09-01",
        acquisition_cost="25.00",
    )
    image = tmp_path / "photo.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 16)
    monkeypatch.setenv("FLIPPER_ATTACHMENT_ROOT", str(tmp_path / "configured-files"))

    base = ["inventory", "--database", str(database)]
    assert cli.main([*base, "attach", "Q0001", str(image)]) == 0
    assert len(list((tmp_path / "configured-files").iterdir())) == 1

    flag = [*base, "--attachment-root", str(tmp_path / "flag-files")]
    assert cli.main([*flag, "attach", "Q0001", str(image)]) == 0
    assert len(list((tmp_path / "flag-files").iterdir())) == 1


@pytest.mark.parametrize(
    ("setting", "reason"),
    [
        ("relative", 'must be an absolute directory path; it was read as "relative"\n'),
        ("{}\x0clipper", 'is not a possible path: it was read as "{}?lipper".'),
    ],
)
def test_cli_invalid_storage_configuration_fails_clearly(
    monkeypatch, tmp_path, capsys, setting, reason
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FLIPPER_DATA_DIR", setting.format(tmp_path))

    assert cli.main(["inventory", "list"]) == 1

    error = capsys.readouterr().err
    assert error.startswith(f"Error: FLIPPER_DATA_DIR {reason.format(tmp_path)}")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "command",
    [
        "inventory list",
        "inventory show Q0001",
        "inventory update Q0001 --title Laptop",
        "inventory attachments Q0001",
        "inventory details Q0001",
        "prospects list",
        "sales list",
        "fees list",
        "reports check",
    ],
)
def test_a_database_that_cannot_be_opened_is_named_as_the_reason(command, tmp_path, capsys):
    """Such as one on a drive that is not connected."""
    folder = tmp_path / "file"
    folder.write_bytes(b"not a folder")
    group, *rest = command.split()
    assert cli.main([group, "--database", str(folder / "inventory.db"), *rest]) == 1
    printed = capsys.readouterr()
    assert printed.out == ""
    assert printed.err.startswith("Error: ")
    assert repr(str(folder)) in printed.err


def test_schema_verified_store_requires_opt_in_reuse(tmp_path):
    with pytest.raises(ValueError, match="requires reuse_schema_check"):
        InventoryStore(tmp_path / "inventory.db", schema_verified=True)
    assert not (tmp_path / "inventory.db").exists()


_READS = {
    "item": lambda store: store.get("Q0001"),
    "unknown item": lambda store: store.get("Q0009"),
    "items": lambda store: store.list(),
    "sale": lambda store: store.get_sale("S000001"),
    "sales": lambda store: store.list_sales(),
    "reconciliation": lambda store: store.reconciliation_status("S000001"),
    "sale cost": lambda store: store.get_sale_cost("C000001"),
    "costs of a sale": lambda store: store.list_sale_costs("S000001"),
    "sale costs": lambda store: store.list_all_sale_costs(),
    "confirmations": lambda store: store.list_reconciliation_confirmations(),
    "valuation": lambda store: store.get_valuation_snapshot(1),
    "valuations": lambda store: store.list_valuation_snapshots(),
    "attachment": lambda store: store.get_attachment("0" * 32),
    "attachments": lambda store: store.list_attachments("Q0001"),
    "attachment counts": lambda store: store.attachment_counts(),
    "research snapshot": lambda store: store.get_research_snapshot("0" * 32),
    "research snapshots": lambda store: store.list_research_snapshots(),
    "latest snapshots": lambda store: store.latest_research_snapshots_by_opportunity(("ebay:1",)),
    "trip": lambda store: store.get_sourcing_travel("Q0001"),
    "trips": lambda store: store.list_sourcing_travel(),
}


@pytest.mark.parametrize("name", _READS)
def test_a_read_closes_its_connection(name, monkeypatch, tmp_path):
    """Windows does not let a restore replace a database file that something still has open."""
    store = InventoryStore(tmp_path / "reads.db")
    ManualSales(store).record(
        store.add(
            title="Laptop",
            source="Local seller",
            acquired_at="2026-09-01",
            acquisition_cost="25.00",
        ).inventory_id,
        parse_sale_facts(
            {"marketplace": "ebay", "sold_on": "2026-10-01", "price": "80", "buyer_shipping": "0"}
        ),
        parse_selling_costs({"fees": "5"}),
    )
    opened = []
    original_connect = InventoryStore._connect

    def remembered_connect(self):
        opened.append(original_connect(self))
        return opened[-1]

    monkeypatch.setattr(InventoryStore, "_connect", remembered_connect)
    try:
        _READS[name](store)
    except (LookupError, ValueError):
        pass  # one that does not exist, which must not leave a connection open either

    assert opened
    for connection in opened:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            connection.execute("SELECT 1")
