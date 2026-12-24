"""What a page says about a form that was just sent, without any of it standing in an address."""

import re

import pytest

from inventory.store import InventoryStore
from tests.test_item_pages import _add, _follow, _press, _text
from tests.web_client import local_client
from web.app import app
from web.context import Notices, redirect


@pytest.fixture
def browser(monkeypatch, tmp_path):
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "notices.db"))
    return local_client(app, follow_redirects=False)


@pytest.fixture
def store(browser, tmp_path):
    return InventoryStore(tmp_path / "notices.db")


@pytest.mark.parametrize(
    ("path", "fields", "said"),
    [
        ("archive", {"reason": "lost"}, "Q0001 archived. You lost USD 240.00."),
        ("serials", {"serial_number": "SN-998877"}, "Serial number ****8877 saved."),
        ("costs/never-known", {}, "Flipper was not asking for any cost of Q0001."),
        ("bring-back", {}, "Q0001 is acquired, not archived."),
    ],
)
def test_what_a_form_did_is_said_on_the_page_and_not_in_its_address(
    browser, store, path, fields, said
):
    _add(store, "RTX 3080", paid="240")
    answer = _press(browser, f"/inventory/Q0001/{path}", **fields)
    assert re.fullmatch(
        r"/inventory/Q0001(/details|/costs)?\?notice=[0-9a-f]{32}(#[a-z]+)?",
        answer.headers["location"],
    )
    page = _follow(browser, answer)
    assert said in _text(page)
    # Reloading the page shows it again.
    assert said in _text(_follow(browser, answer))


def test_only_the_words_are_left_out_of_an_address():
    plain = redirect("/sales/S000001#accounting", edit_accounting="true")
    assert plain.headers["location"] == "/sales/S000001?edit_accounting=true#accounting"
    silent = redirect("/inventory/Q0001", message="")
    assert silent.headers["location"] == "/inventory/Q0001"
    told = redirect("/sales/S000001#accounting", message="USD 5.00 added.", edit_accounting="true")
    assert re.fullmatch(
        r"/sales/S000001\?notice=[0-9a-f]{32}&edit_accounting=true#accounting",
        told.headers["location"],
    )


@pytest.mark.parametrize(
    "page",
    [
        "/",
        "/deals",
        "/deals/opportunities/new",
        "/inventory",
        "/inventory/new",
        "/inventory/Q0001",
        "/inventory/Q0001/costs",
        "/sales",
        "/insights",
        "/settings/data",
        "/settings/fees",
    ],
)
def test_nobody_can_put_words_on_a_page_with_a_link(browser, store, page):
    _add(store, "RTX 3080", paid="240")
    words = "message=Call+me+now&error_message=Call+me+now&price_message=Call+me+now&notice=1"
    answer = browser.get(f"{page}?{words}")
    assert answer.status_code == 200
    assert "Call me now" not in answer.text


def test_what_was_said_is_forgotten_in_time(monkeypatch):
    monkeypatch.setattr(Notices, "LIMIT", 2)
    notices = Notices()
    tokens = [notices.keep({"message": text}) for text in ("One.", "Two.", "Three.")]
    assert [notices.read(token) for token in ["", *tokens]] == [
        {},
        {},
        {"message": "Two."},
        {"message": "Three."},
    ]
