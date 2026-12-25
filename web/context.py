"""What every page of the web app shares: storage, templates, forms, and redirects.

Pages live in ``web/app.py`` and in the modules under ``web/routes``. They all import from here, so
no route module has to import the application itself.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
from collections import OrderedDict
from collections.abc import Mapping
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qs, urlencode
from uuid import uuid4

from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse
from jinja2 import pass_context
from markupsafe import Markup, escape
from starlette.templating import Jinja2Templates

from inventory.amounts import currency_name, format_exact, format_share
from inventory.attachments import AttachmentService
from inventory.profile import is_demo
from inventory.store import InventoryStore
from sales.bounds import Bound, share_with_limit, with_limit
from storage_config import StorageConfig, resolve_storage
from utils.request_body import read_body
from utils.wording import capital, listed

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "web" / "static"
templates = Jinja2Templates(directory=ROOT / "web" / "templates")

# Notes, listing texts, and pasted spreadsheets hold long texts, and each character outside plain
# ASCII takes up to twelve bytes in this encoding. Each field has its own, smaller limit.
FORM_LIMIT_BYTES = 262_144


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


def local_today() -> date:
    """The day on the owner's calendar, which is what a date field should start with."""
    return date.today()


def local_day(moment: str) -> date:
    """The day of a stored moment on the owner's calendar."""
    return datetime.fromisoformat(moment).astimezone().date()


# How values look


def money(value: Decimal | None, currency: str = "USD") -> str:
    return "Unavailable" if value is None else format_exact(value, currency)


def money_to_cents(value: Decimal | None, currency: str = "USD") -> str:
    """An amount rounded to cents, for results that can have fractions of one."""
    if value is None:
        return "Unavailable"
    rounded = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{currency} {rounded:,.2f}"


def _snapshot_money(value: Mapping[str, str] | None) -> str:
    if not value:
        return "Unknown"
    return money(Decimal(value["amount"]), value["currency"])


def percent(value: Decimal | None) -> str:
    return "Unavailable" if value is None else format_share(value)


def plain(amount: Decimal) -> str:
    """A result in the middle of a sentence. A word says that it is a loss."""
    return f"a loss of {money(-amount)}" if amount < 0 else money(amount)


def sentence(text: str) -> str:
    """Close a text that somebody typed with a full stop, unless it already ends like a sentence."""
    return text if text.endswith((".", "!", "?")) else f"{text}."


def limited(profit: Decimal, bound: Bound) -> str:
    """The same for a result that is not final, with the limit that is certain."""
    text = limited_amount(profit, bound)
    return f"a loss of {text}" if profit < 0 else text


def limited_amount(profit: Decimal, bound: Bound) -> str:
    """Only the amount, for a place that already says whether it is a profit or a loss."""
    return with_limit(money(abs(profit)), bound, loss=profit < 0)


def _cents(value: int | None, currency: str = "USD") -> str:
    return "Unavailable" if value is None else money(Decimal(value).scaleb(-2), currency)


def amount_input(value: Decimal | None) -> str:
    """An amount the way a form field holds it. Unknown is blank, and a known zero is 0.00."""
    return "" if value is None else f"{value:.{max(2, -value.as_tuple().exponent)}f}"


def cents_input(value: int | None) -> str:
    return amount_input(None if value is None else Decimal(value).scaleb(-2))


def _moment(value: str) -> str:
    """A stored moment without its seconds. Every stored moment is in UTC."""
    return f"{value[:10]} {value[11:16]} UTC" if len(value) > 15 else value


# An amount with its currency, or a date, and the punctuation that belongs to it.
_ONE_PIECE = re.compile(r"\(?\b(?:[A-Z]{3} -?\d[\d,]*(?:\.\d+)?|\d{4}-\d{2}-\d{2})\b[.,;:)]*")


def unbroken(sentence: str) -> Markup:
    """Keep every amount and date of a sentence on one line. A browser breaks both at will."""
    text, end = Markup(), 0
    for piece in _ONE_PIECE.finditer(sentence):
        text += escape(sentence[end : piece.start()])
        text += Markup('<span class="nowrap">{}</span>').format(piece[0])
        end = piece.end()
    return text + escape(sentence[end:])


templates.env.filters["money"] = money
templates.env.filters["money2"] = money_to_cents
templates.env.filters["percent"] = percent
templates.env.filters["limited"] = limited
templates.env.filters["limited_amount"] = limited_amount
templates.env.filters["capital"] = capital
templates.env.filters["listed"] = listed
templates.env.filters["sentence"] = sentence
templates.env.filters["limited_share"] = share_with_limit
templates.env.filters["snapshot_money"] = _snapshot_money
templates.env.filters["cents"] = _cents
templates.env.filters["cents_input"] = cents_input
templates.env.filters["moment"] = _moment
templates.env.filters["currency_name"] = currency_name
templates.env.filters["unbroken"] = unbroken


@pass_context
def _nav_class(context, name: str) -> str:
    return "active" if context.get("section") == name else ""


templates.env.globals["nav_class"] = _nav_class


@lru_cache(maxsize=32)
def _content_hash(path: Path, _modified: int) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


@pass_context
def _asset(context, name: str) -> str:
    """The address of a style sheet or script. It changes with the file, so after an update no
    browser goes on using the copy that it has kept."""
    path = STATIC / name
    version = _content_hash(path, path.stat().st_mtime_ns)
    return f"{context['request'].url_for('static', path=name).path}?v={version}"


templates.env.globals["asset"] = _asset


def _shows_demo() -> bool:
    """Whether the records on the page are invented. Asked by the frame around every page.

    The page about a database that cannot be read has that frame too, so a failure is no answer
    here and not another error.
    """
    try:
        return is_demo(open_store())
    except (OSError, RuntimeError, ValueError, sqlite3.Error):
        return False


templates.env.globals["shows_demo"] = _shows_demo


# Requests and answers


class Notices:
    """What the next page says about the form that led to it.

    It can name amounts, and an address ends up in logs and in the history of a browser. So the
    address only has a token, and the words stay here, in memory only. After a restart they are
    gone, and the page appears without them.
    """

    LIMIT = 500

    def __init__(self) -> None:
        self._said: OrderedDict[str, dict[str, str]] = OrderedDict()

    def keep(self, words: Mapping[str, str]) -> str:
        token = uuid4().hex
        self._said[token] = dict(words)
        while len(self._said) > self.LIMIT:
            self._said.popitem(last=False)
        return token

    def read(self, token: str) -> Mapping[str, str]:
        return self._said.get(token, {})


notices = Notices()


def render(request: Request, template: str, **context):
    """Show a page. What the last form had to say is on it, unless the caller says something."""
    status_code = context.pop("status_code", 200)
    said = notices.read(request.query_params.get("notice", ""))
    context = {"message": "", "error_message": "", **said, **context}
    return templates.TemplateResponse(request, template, context, status_code=status_code)


async def post_fields(request: Request, *, strip: bool = True) -> dict[str, str]:
    """Parse small URL-encoded local forms without introducing multipart handling.

    Same-origin and authentication checks have already run in the security middleware before
    any route is reached, so this only validates encoding and size.
    """
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/x-www-form-urlencoded":
        raise HTTPException(status_code=415, detail="Unsupported form encoding")
    raw = await read_body(request, FORM_LIMIT_BYTES)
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
    """Answer a form with a page to look at, so that reloading never sends the form again.

    ``message``, ``error_message``, and others of that name are words for the page to show. They
    are kept as :class:`Notices`. Everything else becomes part of the address.
    """
    path, _, anchor = path.partition("#")
    words = {name: params.pop(name) for name in list(params) if name.endswith("message")}
    if any(words.values()):
        params = {"notice": notices.keep(words), **params}
    target = f"{path}?{urlencode(params)}" if params else path
    return RedirectResponse(f"{target}#{anchor}" if anchor else target, status_code=303)


class SubmittedForms:
    """Where each recently submitted form led, so that a double click records something once.

    Forms that create a record carry a random token. The same form with the same values goes to the
    page it led to before. With other values it is a new entry, because a browser can bring back a
    page with its form filled in, ready to be changed and sent once more. All of this is kept in
    memory only: after a restart an old form simply works again.
    """

    LIMIT = 500

    def __init__(self) -> None:
        self._targets: OrderedDict[str, str] = OrderedDict()

    def new_token(self) -> str:
        return uuid4().hex

    def remember(self, fields: Mapping[str, str], response: RedirectResponse) -> RedirectResponse:
        """Keep where a form led. Call this only once the record is stored."""
        if fields.get("form_token"):
            self._targets[self._fingerprint(fields)] = response.headers["location"]
            while len(self._targets) > self.LIMIT:
                self._targets.popitem(last=False)
        return response

    def earlier(self, fields: Mapping[str, str]) -> RedirectResponse | None:
        """The answer the same form got before, or ``None`` when it is new."""
        target = self._targets.get(self._fingerprint(fields)) if fields.get("form_token") else None
        return None if target is None else RedirectResponse(target, status_code=303)

    @staticmethod
    def _fingerprint(fields: Mapping[str, str]) -> str:
        """Stand for everything that was sent, without keeping any of it."""
        return hashlib.sha256(json.dumps(sorted(fields.items())).encode()).hexdigest()


submitted_forms = SubmittedForms()
templates.env.globals["form_token"] = submitted_forms.new_token
