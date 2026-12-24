import os
import re
from io import StringIO
from pathlib import Path

import pytest
from dotenv import dotenv_values

from storage_config import StorageConfigurationError, resolve_storage

ROOT = Path(__file__).parents[1]


def test_unconfigured_defaults_preserve_historical_locations(tmp_path):
    cli = resolve_storage({})
    assert cli.inventory_database == Path("data") / "flipper_inventory.db"
    assert cli.attachment_root is None
    assert cli.data_dir is None
    assert cli.credential_backend == "keyring"
    assert cli.credential_file is None

    web = resolve_storage({}, default_root=tmp_path)
    assert web.inventory_database == tmp_path / "data" / "flipper_inventory.db"


def test_blank_values_are_treated_as_unset(tmp_path):
    config = resolve_storage(
        {
            "FLIPPER_DATA_DIR": "  ",
            "FLIPPER_INVENTORY_DB": "",
            "FLIPPER_ATTACHMENT_ROOT": "",
            "FLIPPER_BACKUP_DIR": " ",
            "FLIPPER_CREDENTIAL_BACKEND": "",
        },
        default_root=tmp_path,
    )
    assert config == resolve_storage({}, default_root=tmp_path)


def test_data_directory_supplies_database_and_sibling_attachment_defaults(tmp_path):
    config = resolve_storage({"FLIPPER_DATA_DIR": str(tmp_path / "data")})
    assert config.data_dir == tmp_path / "data"
    assert config.inventory_database == tmp_path / "data" / "flipper_inventory.db"
    # None keeps AttachmentService's established "attachments beside the database" rule.
    assert config.attachment_root is None


def test_explicit_database_and_attachment_paths_take_precedence(tmp_path):
    config = resolve_storage(
        {
            "FLIPPER_DATA_DIR": str(tmp_path / "data"),
            "FLIPPER_INVENTORY_DB": str(tmp_path / "other" / "inventory.db"),
            "FLIPPER_ATTACHMENT_ROOT": str(tmp_path / "files"),
        },
        default_root=tmp_path / "repo",
    )
    assert config.inventory_database == tmp_path / "other" / "inventory.db"
    assert config.attachment_root == tmp_path / "files"


def test_existing_relative_database_path_remains_supported():
    config = resolve_storage({"FLIPPER_INVENTORY_DB": "local/test.db"})
    assert config.inventory_database == Path("local/test.db")


def test_relative_data_directory_is_rejected():
    with pytest.raises(StorageConfigurationError) as refused:
        resolve_storage({"FLIPPER_DATA_DIR": "relative/data"})
    assert str(refused.value) == (
        'FLIPPER_DATA_DIR must be an absolute directory path; it was read as "relative/data"'
    )


def _read_settings(text):
    """What a file ``.env`` with this text sets."""
    return dotenv_values(stream=StringIO(text))


@pytest.mark.parametrize(
    "name",
    [
        "FLIPPER_DATA_DIR",
        "FLIPPER_INVENTORY_DB",
        "FLIPPER_ATTACHMENT_ROOT",
        "FLIPPER_BACKUP_DIR",
    ],
)
def test_a_windows_path_in_quotation_marks_is_refused_as_it_was_read(name):
    """Between them, the beginnings of these two folder names stand for special characters."""
    with pytest.raises(StorageConfigurationError) as refused:
        resolve_storage(_read_settings(f'{name}="D:\\flipper\\new"\n'))
    assert str(refused.value) == (
        f'{name} is not a possible path: it was read as "D:?lipper?ew". Between double quotation '
        "marks, a backslash begins a special character. Leave the quotation marks out, or write / "
        "instead."
    )


def test_the_example_shows_how_to_write_a_windows_path():
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    [line] = re.findall(r"^# (FLIPPER_DATA_DIR=.+)$", example, re.M)
    settings = _read_settings(line)
    assert line == f"FLIPPER_DATA_DIR={settings['FLIPPER_DATA_DIR']}"
    assert re.search(r"^FLIPPER_DATA_DIR=[A-Z]:\\.* .*\\f", line)  # with all that can go wrong
    if os.name == "nt":
        assert resolve_storage(settings).data_dir == Path(settings["FLIPPER_DATA_DIR"])


@pytest.mark.skipif(os.name != "nt", reason="other systems allow nearly every name")
def test_a_path_that_windows_cannot_have_is_refused():
    for path in ('D:\\records"', "D:\\mine|yours", "D:\\records?\\new", "D:\\a:b", "D:/<records>"):
        with pytest.raises(StorageConfigurationError) as refused:
            resolve_storage({"FLIPPER_DATA_DIR": path})
        assert str(refused.value) == (
            f'FLIPPER_DATA_DIR is not a possible path: it was read as "{path}", and Windows allows '
            'none of the characters < > : " | ? * in a name'
        )
    for path in (
        "D:\\flipper\\records\\",
        "D:/flipper/records",
        "\\\\server\\share\\records",
        "\\\\?\\D:\\records",
        "D:\\K\u00fchler & Co. (alt)\\Teile #1",
    ):
        assert resolve_storage({"FLIPPER_DATA_DIR": path}).data_dir == Path(path)


def test_backups_go_beside_the_directory_that_holds_the_database(tmp_path):
    """A backup inside the database directory is refused, so the default has to be outside it."""
    assert resolve_storage({}, default_root=tmp_path).backup_dir == tmp_path / "backups"
    hosted = resolve_storage({"FLIPPER_DATA_DIR": str(tmp_path / "disk" / "flipper")})
    assert hosted.backup_dir == tmp_path / "disk" / "backups"
    explicit = resolve_storage({"FLIPPER_INVENTORY_DB": str(tmp_path / "other" / "inventory.db")})
    assert explicit.backup_dir == tmp_path / "backups"


def test_the_default_backup_directory_of_a_relative_database_follows_the_working_directory(
    monkeypatch, tmp_path
):
    working = tmp_path / "work"
    working.mkdir()
    monkeypatch.chdir(working)
    assert resolve_storage({}).backup_dir == working / "backups"
    # The database is in the working directory itself here, so its backups go beside that one.
    assert resolve_storage({"FLIPPER_INVENTORY_DB": "test.db"}).backup_dir == tmp_path / "backups"


def test_an_explicit_backup_directory_takes_precedence(tmp_path):
    config = resolve_storage(
        {"FLIPPER_DATA_DIR": str(tmp_path / "data"), "FLIPPER_BACKUP_DIR": str(tmp_path / "usb")}
    )
    assert config.backup_dir == tmp_path / "usb"
    assert config.inventory_database == tmp_path / "data" / "flipper_inventory.db"


def test_relative_backup_directory_is_rejected():
    with pytest.raises(StorageConfigurationError) as refused:
        resolve_storage({"FLIPPER_BACKUP_DIR": "backups"})
    assert str(refused.value) == (
        'FLIPPER_BACKUP_DIR must be an absolute directory path; it was read as "backups"'
    )


def test_file_credential_backend_uses_the_data_directory(tmp_path):
    config = resolve_storage(
        {"FLIPPER_DATA_DIR": str(tmp_path), "FLIPPER_CREDENTIAL_BACKEND": " File "}
    )
    assert config.credential_backend == "file"
    assert config.credential_file == tmp_path / "credentials" / "ebay-seller.json"


def test_file_credential_backend_requires_the_data_directory(tmp_path):
    with pytest.raises(StorageConfigurationError, match="requires FLIPPER_DATA_DIR"):
        resolve_storage(
            {
                "FLIPPER_CREDENTIAL_BACKEND": "file",
                "FLIPPER_INVENTORY_DB": str(tmp_path / "inventory.db"),
            }
        )


def test_invalid_credential_backend_fails_clearly():
    with pytest.raises(StorageConfigurationError, match="keyring, file"):
        resolve_storage({"FLIPPER_CREDENTIAL_BACKEND": "vault"})


def test_resolution_never_touches_the_filesystem(tmp_path):
    data_dir = tmp_path / "not-created"
    resolve_storage({"FLIPPER_DATA_DIR": str(data_dir), "FLIPPER_CREDENTIAL_BACKEND": "file"})
    resolve_storage({"FLIPPER_BACKUP_DIR": str(tmp_path / "backups")})
    assert not data_dir.exists()
    assert list(tmp_path.iterdir()) == []
