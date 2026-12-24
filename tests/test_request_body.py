"""How much of a request Flipper reads, whoever sends it."""

import asyncio

import httpx
import pytest

import web.security as web_security
from ebay.compliance import ACCOUNT_DELETION_PATH
from inventory.store import InventoryStore
from tests.web_client import local_client
from web.app import app
from web.passwords import hash_password

ORIGIN = "https://flipper.example.test"
SECRET = "Zt4vQ9pLr2Xw8Kd3Nf6Hj1Ms5Bc7Ga0Ey-Ui_Oo4Pp2Rr6Tt8"


@pytest.fixture(scope="module")
def password_hash():
    return hash_password("correct horse battery staple")


@pytest.fixture
def hosted(monkeypatch, tmp_path, password_hash):
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "hosted.db"))
    monkeypatch.setenv(web_security.MODE_ENV, "hosted")
    monkeypatch.setenv(web_security.PASSWORD_HASH_ENV, password_hash)
    monkeypatch.setenv(web_security.SESSION_SECRET_ENV, SECRET)
    monkeypatch.setenv(web_security.PUBLIC_ORIGIN_ENV, ORIGIN)


@pytest.mark.parametrize("address", ["/login", ACCOUNT_DELETION_PATH])
@pytest.mark.parametrize("declared", [True, False], ids=["with its length", "without a length"])
def test_an_oversized_request_is_refused_before_it_is_read(hosted, address, declared):
    sent = 0

    async def fifty_megabytes():
        nonlocal sent
        while sent < 50 * 2**20:
            sent += 2**16
            yield b"a" * 2**16

    async def send():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as visitor:
            headers = {"Origin": ORIGIN, "Content-Type": "application/x-www-form-urlencoded"}
            if declared:
                headers["Content-Length"] = str(50 * 2**20)
            return await visitor.post(address, content=fifty_megabytes(), headers=headers)

    assert asyncio.run(send()).status_code == 413
    assert sent == 0 if declared else sent < 2**20


@pytest.mark.parametrize("letter", ["a", "ж", "漢", "😀"])
def test_a_note_as_long_as_the_field_allows_is_saved_in_any_writing(monkeypatch, tmp_path, letter):
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "inventory.db"))
    store = InventoryStore(tmp_path / "inventory.db")
    store.add(title="CPU", source="local", acquired_at="2026-12-01", acquisition_cost="180")
    browser = local_client(app, follow_redirects=False)
    saved = browser.post("/inventory/Q0001/notes", data={"notes": letter * 5_000})
    assert saved.status_code == 303 and "error" not in saved.headers["location"]
    assert store.get("Q0001").notes == letter * 5_000
