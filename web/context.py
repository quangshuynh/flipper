"""What every page of the web app shares: storage, templates, forms, and redirects.

Pages import from here, so that a module with pages never has to import the application itself.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Mapping
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlencode

from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse
from jinja2 import pass_context
from starlette.templating import Jinja2Templates

from inventory.attachments import AttachmentService
from inventory.store import InventoryStore
from storage_config import StorageConfig, resolve_storage

ROOT = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=ROOT / "web" / "templates")

FORM_LIMIT_BYTES = 16_384


# Storage

_schema_lock = threading.Lock()
_initialized_databases: set[str] = set()


def storage() -> StorageConfig:
    return resolve_storage(default_root=ROOT)


def initialize_storage() -> Path:
    """Validate storage configuration and migrate the selected database once per process.

    Application startup calls this before serving. Request handlers call it too, but after the
    first success for a path it is only a set lookup, so ordinary requests never repeat the
    migration transaction. A failure is never cached and raises to the caller.
    """
    path = storage().inventory_database
    key = os.path.abspath(path)
    if key not in _initialized_databases:
        with _schema_lock:
            if key not in _initialized_databases:
                InventoryStore(path).initialize()
                _initialized_databases.add(key)
    return path


def open_store() -> InventoryStore:
    return InventoryStore(initialize_storage(), reuse_schema_check=True, schema_verified=True)


def open_attachments(store: InventoryStore) -> AttachmentService:
    return AttachmentService(store, storage().attachment_root)


# Dates


def today() -> date:
    """The day reports use. Like every stored moment, it is a day in UTC."""
    return datetime.now(timezone.utc).date()


# How values look


def money(value: Decimal | None, currency: str = "USD") -> str:
    if value is None:
        return "Unavailable"
    places = max(2, -value.as_tuple().exponent)
    return f"{currency} {value:,.{places}f}"


def _money_two_places(value: Decimal | None, currency: str = "USD") -> str:
    if value is None:
        return "Unavailable"
    rounded = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{currency} {rounded:,.2f}"


def _snapshot_money(value: Mapping[str, str] | None) -> str:
    if not value:
        return "Unknown"
    return money(Decimal(value["amount"]), value["currency"])


def _percent(value: Decimal | None) -> str:
    return "Unavailable" if value is None else f"{value * 100:,.1f}%"


def _cents(value: int | None) -> str:
    return "Unavailable" if value is None else money(Decimal(value).scaleb(-2))


def cents_input(value: int | None) -> str:
    """An amount the way a form field holds it. Unknown is blank, and a known zero is 0.00."""
    return "" if value is None else f"{Decimal(value).scaleb(-2):.2f}"


templates.env.filters["money"] = money
templates.env.filters["money2"] = _money_two_places
templates.env.filters["percent"] = _percent
templates.env.filters["snapshot_money"] = _snapshot_money
templates.env.filters["cents"] = _cents


@pass_context
def _nav_class(context, name: str) -> str:
    return "active" if context.get("section") == name else ""


templates.env.globals["nav_class"] = _nav_class


# Requests and answers


def render(request: Request, template: str, **context):
    status_code = context.pop("status_code", 200)
    return templates.TemplateResponse(request, template, context, status_code=status_code)


async def post_fields(
    request: Request, *, strip: bool = True, limit: int = FORM_LIMIT_BYTES
) -> dict[str, str]:
    """Parse small URL-encoded local forms without introducing multipart handling.

    Same-origin and authentication checks have already run in the security middleware before
    any route is reached, so this only validates encoding and size.
    """
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/x-www-form-urlencoded":
        raise HTTPException(status_code=415, detail="Unsupported form encoding")
    raw = await request.body()
    if len(raw) > limit:
        raise HTTPException(status_code=413, detail="Form is too large")
    try:
        values = parse_qs(raw.decode("utf-8", errors="strict"), keep_blank_values=True)
    except (UnicodeDecodeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Form could not be read") from exc
    return {
        key: entries[-1].strip() if strip else entries[-1]
        for key, entries in values.items()
        if entries
    }


def redirect(path: str, **params: str) -> RedirectResponse:
    """Answer a form with a page to look at, so that reloading never sends the form again."""
    path, _, anchor = path.partition("#")
    target = f"{path}?{urlencode(params)}" if params else path
    return RedirectResponse(f"{target}#{anchor}" if anchor else target, status_code=303)
