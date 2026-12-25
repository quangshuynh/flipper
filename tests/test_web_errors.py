"""What the web app answers when a request cannot be carried out."""

import re
import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

import web.routes.results as results_pages
import web.security as web_security
from ebay.compliance import ACCOUNT_DELETION_PATH
from inventory.store import InventoryStore
from tests.web_client import local_client
from web.app import app
from web.passwords import hash_password

ORIGIN = "https://flipper.example.test"
PASSWORD = "correct horse battery staple"
SECRET = "Zt4vQ9pLr2Xw8Kd3Nf6Hj1Ms5Bc7Ga0Ey-Ui_Oo4Pp2Rr6Tt8"


@pytest.fixture
def browser(monkeypatch, tmp_path):
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "inventory.db"))
    InventoryStore(tmp_path / "inventory.db").add(
        title="Ryzen 7 7700X", source="local", acquired_at="2026-12-01", acquisition_cost="180"
    )
    return local_client(app, follow_redirects=False)


@pytest.fixture(scope="module")
def password_hash():
    return hash_password(PASSWORD)


@pytest.fixture
def hosted(monkeypatch, tmp_path, password_hash):
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "hosted.db"))
    monkeypatch.setenv(web_security.MODE_ENV, "hosted")
    monkeypatch.setenv(web_security.PASSWORD_HASH_ENV, password_hash)
    monkeypatch.setenv(web_security.SESSION_SECRET_ENV, SECRET)
    monkeypatch.setenv(web_security.PUBLIC_ORIGIN_ENV, ORIGIN)
    return TestClient(
        app,
        base_url=ORIGIN,
        headers={"Origin": ORIGIN},
        follow_redirects=False,
        raise_server_exceptions=False,
    )


def _main(page) -> str:
    """The words of a page inside Flipper's own frame."""
    assert 'aria-label="Primary"' in page.text
    content = page.text.split('<main id="content">', 1)[1].split("</main>", 1)[0]
    return " ".join(re.sub(r"<[^>]+>", " ", content).split())


@pytest.mark.parametrize(
    ("method", "address", "status", "words"),
    [
        ("GET", "/nowhere", 404, "There is nothing at this address."),
        ("GET", "/exports/none.csv", 404, "There is nothing at this address."),
        ("POST", "/settings/fees/999/remove", 404, "There is nothing at this address."),
        ("GET", "/inventory/Q0099", 404, "The requested local record does not exist."),
        ("POST", f"/inventory/Q0001/serials/{2**63}/show", 404, "local record does not exist."),
        ("POST", f"/inventory/Q0001/history/{2**63}/undo", 404, "local record does not exist."),
        ("GET", "/deals?page=abc", 422, "Flipper does not understand a part of this address."),
        ("GET", "/inventory/Q0001?edit_notes=maybe", 422, "a part of this address."),
        ("GET", "/inventory/Q0001/expenses", 405, "This address only receives forms."),
        ("GET", "/settings/data/backup", 405, "This address only receives forms."),
    ],
)
def test_an_address_that_leads_nowhere_shows_a_page_with_a_way_on(
    browser, method, address, status, words
):
    page = browser.request(method, address, data={"x": "1"} if method == "POST" else None)
    assert page.status_code == status
    assert words in _main(page)
    assert 'href="/">Return to dashboard</a>' in page.text


def test_programs_get_short_answers_instead_of_pages(browser):
    for address in ("/api/nothing", "/static/none.css"):
        answer = browser.get(address)
        assert answer.status_code == 404
        assert answer.json() == {"detail": "Not Found"}


def test_an_unexpected_error_shows_a_page_without_details_and_keeps_the_headers(
    hosted, monkeypatch, tmp_path
):
    def failing(*_args, **_kwargs):
        raise ValueError(f"internal detail {tmp_path}")

    hosted.post("/login", data={"password": PASSWORD})
    monkeypatch.setattr(results_pages, "load_sales_report", failing)
    page = hosted.get("/")
    assert page.status_code == 500
    assert "Check whether your last change was saved before you repeat it." in _main(page)
    assert "internal detail" not in page.text and str(tmp_path) not in page.text
    assert page.headers["content-security-policy"] == web_security.CONTENT_SECURITY_POLICY
    assert page.headers["strict-transport-security"] == web_security.HSTS_VALUE
    assert page.headers["cache-control"] == "no-store"
    assert page.headers["x-frame-options"] == "DENY"


def test_nobody_sees_flippers_frame_before_signing_in(hosted):
    refused = hosted.post("/login", content=b"password=x", headers={"content-type": "text/plain"})
    assert refused.status_code == 415
    assert 'aria-label="Primary"' not in refused.text


def test_a_form_after_the_session_ended_says_how_to_send_it_again(hosted):
    page = hosted.post("/inventory/Q0001/notes", data={"notes": "a long note"})
    assert page.status_code == 401
    assert "No changes were made." in page.text
    assert 'href="/login" target="_blank"' in page.text
    assert "reload this page" in page.text
    assert "a long note" not in page.text
    assert page.headers["content-security-policy"] == web_security.CONTENT_SECURITY_POLICY


@pytest.mark.parametrize(
    "body",
    [b"[" * 60_000, b'{"a":' + b"1" * 5_000 + b"}", b"\xff\xfe\x00", b"", b"{"],
    ids=["nested deeply", "very long number", "not UTF-8", "empty", "cut off"],
)
def test_an_unreadable_notification_is_refused_as_such(hosted, body):
    answer = hosted.post(ACCOUNT_DELETION_PATH, content=body)
    assert answer.status_code == 400
    assert answer.json() == {"detail": "Request body must be valid JSON"}


def test_a_form_that_cannot_be_stored_says_that_the_database_is_write_protected(browser, tmp_path):
    database = tmp_path / "inventory.db"
    database.chmod(0o444)
    assert browser.get("/inventory/Q0001").status_code == 200
    page = browser.post("/inventory/Q0001/notes", data={"notes": "new"})
    database.chmod(0o644)
    assert page.status_code == 503
    assert (
        f"Nothing was saved The file with your records is write-protected: {database}. "
        "Allow changes to it, then go back and send the form again."
    ) in _main(page)
    assert InventoryStore(database).get("Q0001").notes == ""


def test_a_database_that_another_program_holds_is_not_called_missing(
    browser, tmp_path, monkeypatch
):
    monkeypatch.setattr("inventory.store.BUSY_SECONDS", 0)
    database = tmp_path / "inventory.db"
    with closing(sqlite3.connect(database, isolation_level=None)) as other:
        other.execute("BEGIN EXCLUSIVE")
        refused = browser.post("/inventory/Q0001/notes", data={"notes": "new"})
        page = browser.get("/inventory/Q0001")

    assert (refused.status_code, page.status_code) == (503, 503)
    in_use = f"Another program is using the file with your records: {database}."
    assert f"Nothing was saved {in_use} Go back and send the form again." in _main(refused)
    assert f"Your records are in use {in_use} Open the page again in a moment." in _main(page)
    assert InventoryStore(database).get("Q0001").notes == ""


def test_a_form_that_is_too_long_says_so(browser):
    page = browser.post("/inventory/Q0001/notes", data={"notes": "a" * 300_000})
    assert page.status_code == 413
    assert "Nothing was saved, because this form is too long." in _main(page)
