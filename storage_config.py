"""Resolve where Flipper keeps writable authoritative data and server-side credentials.

Resolution is pure: it reads a mapping of environment values and never creates, moves, or
copies files. Callers create directories only when they actually write.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

DATA_DIR_ENV = "FLIPPER_DATA_DIR"
INVENTORY_DB_ENV = "FLIPPER_INVENTORY_DB"
ATTACHMENT_ROOT_ENV = "FLIPPER_ATTACHMENT_ROOT"
BACKUP_DIR_ENV = "FLIPPER_BACKUP_DIR"
CREDENTIAL_BACKEND_ENV = "FLIPPER_CREDENTIAL_BACKEND"

INVENTORY_DB_FILENAME = "flipper_inventory.db"
BACKUPS_DIRNAME = "backups"
CREDENTIALS_DIRNAME = "credentials"
SELLER_CREDENTIAL_FILENAME = "ebay-seller.json"

KEYRING_BACKEND = "keyring"
FILE_BACKEND = "file"
CREDENTIAL_BACKENDS = (KEYRING_BACKEND, FILE_BACKEND)

_CONTROL_CHARACTER = re.compile(r"[\x00-\x1f\x7f]")
_IMPOSSIBLE_ON_WINDOWS = re.compile(r'[<>:"|?*]')


class StorageConfigurationError(ValueError):
    """Storage configuration is invalid; the message names settings and paths, never secrets."""


@dataclass(frozen=True)
class StorageConfig:
    """Resolved writable locations.

    ``attachment_root`` is None when attachments use their established default: an
    ``attachments`` directory beside the selected inventory database.
    """

    inventory_database: Path
    attachment_root: Path | None
    backup_dir: Path
    data_dir: Path | None
    credential_backend: str
    credential_file: Path | None


def _value(environ: Mapping[str, str], name: str) -> str | None:
    """Treat unset and blank values alike, matching `.env.example` guidance."""
    value = environ.get(name, "").strip()
    return value or None


def _path(environ: Mapping[str, str], name: str) -> Path | None:
    """Read a path, and refuse one that nobody can have meant before anything is stored there."""
    value = _value(environ, name)
    if value is None:
        return None
    if _CONTROL_CHARACTER.search(value):
        # A file named .env turns "D:\flipper" into this, because \f stands for a form feed there.
        raise StorageConfigurationError(
            f'{name} is not a possible path: it was read as "{_CONTROL_CHARACTER.sub("?", value)}".'
            " Between double quotation marks, a backslash begins a special character. Leave the "
            "quotation marks out, or write / instead."
        )
    if os.name == "nt" and _IMPOSSIBLE_ON_WINDOWS.search(os.path.splitdrive(value)[1]):
        raise StorageConfigurationError(
            f'{name} is not a possible path: it was read as "{value}", and Windows allows none of '
            'the characters < > : " | ? * in a name'
        )
    return Path(value)


def _absolute_path(environ: Mapping[str, str], name: str) -> Path | None:
    path = _path(environ, name)
    if path is not None and not path.is_absolute():
        raise StorageConfigurationError(
            f'{name} must be an absolute directory path; it was read as "{_value(environ, name)}"'
        )
    return path


def resolve_storage(
    environ: Mapping[str, str] | None = None, *, default_root: str | Path = ""
) -> StorageConfig:
    """Resolve storage locations with explicit, documented precedence.

    Inventory database: ``FLIPPER_INVENTORY_DB``, else ``FLIPPER_DATA_DIR/flipper_inventory.db``,
    else ``<default_root>/data/flipper_inventory.db``. The web app passes the repository root;
    the CLI passes an empty root so its historical working-directory-relative default is
    unchanged. Command-line ``--database`` / ``--attachment-root`` flags override these values
    in the CLI.

    Attachments: ``FLIPPER_ATTACHMENT_ROOT``, else beside the selected inventory database.

    Backups made in the web app: ``FLIPPER_BACKUP_DIR``, else a ``backups`` directory beside the
    directory that holds the database. It cannot be inside that directory, because a backup must
    never become part of what it copies.

    Credentials: ``FLIPPER_CREDENTIAL_BACKEND`` selects ``keyring`` (default) or ``file``. The file
    backend stores ``FLIPPER_DATA_DIR/credentials/ebay-seller.json`` and requires the data
    directory so a secret is never written to an implicit repository-relative location.
    """
    environ = os.environ if environ is None else environ
    data_dir = _absolute_path(environ, DATA_DIR_ENV)

    default_dir = data_dir or Path(default_root) / "data"
    inventory_database = _path(environ, INVENTORY_DB_ENV) or default_dir / INVENTORY_DB_FILENAME
    attachment_root = _path(environ, ATTACHMENT_ROOT_ENV)

    backup_dir = _absolute_path(environ, BACKUP_DIR_ENV)
    if backup_dir is None:
        backup_dir = Path(os.path.abspath(inventory_database)).parent.parent / BACKUPS_DIRNAME

    backend = (_value(environ, CREDENTIAL_BACKEND_ENV) or KEYRING_BACKEND).lower()
    if backend not in CREDENTIAL_BACKENDS:
        raise StorageConfigurationError(
            f"{CREDENTIAL_BACKEND_ENV} must be one of: {', '.join(CREDENTIAL_BACKENDS)}"
        )
    credential_file = None
    if backend == FILE_BACKEND:
        if data_dir is None:
            raise StorageConfigurationError(
                f"{CREDENTIAL_BACKEND_ENV}=file requires {DATA_DIR_ENV} to be set"
            )
        credential_file = data_dir / CREDENTIALS_DIRNAME / SELLER_CREDENTIAL_FILENAME

    return StorageConfig(
        inventory_database=inventory_database,
        attachment_root=attachment_root,
        backup_dir=backup_dir,
        data_dir=data_dir,
        credential_backend=backend,
        credential_file=credential_file,
    )
