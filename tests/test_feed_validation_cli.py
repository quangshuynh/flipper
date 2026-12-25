"""Malformed JSON feeds and settings fail with actionable errors and leave databases untouched."""

import io
import json

import pytest

import collectors.json_feed_collector as json_feed_collector
import main
import utils.dedupe as dedupe
from inventory.store import InventoryStore

MALFORMED_FEEDS = {
    "missing_listings_key": json.dumps({"items": []}),
    "empty_object": "{}",
    "listings_not_a_list": json.dumps({"listings": {"id": "1"}}),
    "scalar_top_level": json.dumps("listings"),
    "invalid_json": '{"listings": [',
}


@pytest.fixture
def isolated_scan(monkeypatch, tmp_path):
    """Point the default scan at temporary feed and dedupe paths."""
    feed = tmp_path / "listings.json"
    seen_db = tmp_path / "seen.db"
    monkeypatch.setattr(dedupe, "DB_PATH", seen_db)
    monkeypatch.setattr(main, "fetch_listings", lambda: json_feed_collector.fetch_listings(feed))
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)
    return feed, seen_db


@pytest.mark.parametrize("name", sorted(MALFORMED_FEEDS))
def test_default_scan_reports_malformed_feed_without_traceback(isolated_scan, capsys, name):
    feed, seen_db = isolated_scan
    feed.write_text(MALFORMED_FEEDS[name], encoding="utf-8")

    assert main.main([]) == 1

    captured = capsys.readouterr()
    assert captured.err.startswith("Error: JSON feed ")
    assert str(feed) in captured.err
    assert "Traceback" not in captured.err
    assert not seen_db.exists(), "a rejected feed must not create or write the dedupe database"


def test_default_scan_reports_missing_feed(isolated_scan, capsys):
    feed, seen_db = isolated_scan

    assert main.main([]) == 1

    assert "JSON feed not found" in capsys.readouterr().err
    assert not seen_db.exists()


def test_default_scan_accepts_valid_empty_object_feed(isolated_scan, capsys):
    feed, _seen_db = isolated_scan
    feed.write_text(json.dumps({"listings": []}), encoding="utf-8")

    assert main.main([]) == 0

    assert "Fetched 0 listings." in capsys.readouterr().out


NUMBER_SETTINGS = {
    "HOME_LAT": "43.0831",
    "HOME_LON": "-77.6743",
    "MAX_RADIUS_MILES": "100",
    "MIN_PROFIT": "100",
    "MIN_DEAL_SCORE": "55",
}
LISTING = {
    "id": "export-123",
    "source": "synthetic-market",
    "title": "Synthetic RTX computer",
    "description": "RTX 3060 computer",
    "price": 1300,
}


@pytest.mark.parametrize("name", NUMBER_SETTINGS)
def test_a_blank_setting_counts_as_not_set(isolated_scan, monkeypatch, capsys, name):
    feed, _seen_db = isolated_scan
    feed.write_text(json.dumps([LISTING]), encoding="utf-8")
    monkeypatch.setenv(name, " ")

    assert main.main([]) == 0

    captured = capsys.readouterr()
    assert captured.err == ""
    assert "Fetched 1 listing.\n" in captured.out
    assert "listing_price=USD 1,300.00, estimated_value=USD " in captured.out
    # The listing says nothing about where it is.
    assert "Distance: unknown\n" in captured.out


@pytest.mark.parametrize(("name", "default"), NUMBER_SETTINGS.items())
def test_a_setting_that_is_no_number_is_named(isolated_scan, monkeypatch, capsys, name, default):
    feed, seen_db = isolated_scan
    feed.write_text("[]", encoding="utf-8")
    monkeypatch.setenv(name, "north")

    assert main.main([]) == 1

    error = f"Error: the setting {name} must be a number such as {default}\n"
    assert capsys.readouterr().err == error
    assert not seen_db.exists()


def test_a_listing_can_be_bought_without_a_home(monkeypatch, tmp_path, capsys):
    feed = tmp_path / "feed.json"
    feed.write_text(json.dumps([LISTING]), encoding="utf-8")
    monkeypatch.setenv("HOME_LAT", "")
    database = tmp_path / "inventory.db"
    bought = ["--listing-id", "export-123", "--cost", "1,241.37", "--acquired-at", "2026-11-01"]

    assert main.main(["acquire", "--feed", str(feed), *bought, "--database", str(database)]) == 0

    assert "Actual acquisition cost: USD 1,241.37\n" in capsys.readouterr().out
    assert InventoryStore(database).get("Q0001").acquisition_cost_cents == 124137


def test_a_title_the_console_cannot_show_does_not_hide_that_it_was_bought(monkeypatch, tmp_path):
    feed = tmp_path / "feed.json"
    feed.write_text(json.dumps([{**LISTING, "title": "Fan \N{BLACK STAR}"}]), encoding="utf-8")
    database = tmp_path / "inventory.db"
    bought = ["--listing-id", "export-123", "--cost", "20", "--acquired-at", "2026-11-01"]
    # An encoding that the owner chose for output that goes to a file. The default has every sign.
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")
    redirected = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict")
    monkeypatch.setattr("sys.stdout", redirected)

    assert main.main(["acquire", "--feed", str(feed), *bought, "--database", str(database)]) == 0

    redirected.flush()
    assert rb"Acquired Q0001: Fan \u2605" in redirected.buffer.getvalue()
    assert InventoryStore(database).get("Q0001").title == "Fan \N{BLACK STAR}"


@pytest.mark.parametrize("name", sorted(MALFORMED_FEEDS))
def test_acquire_rejects_malformed_feed_without_inventory_writes(tmp_path, capsys, name):
    feed = tmp_path / "feed.json"
    feed.write_text(MALFORMED_FEEDS[name], encoding="utf-8")
    database = tmp_path / "inventory.db"

    result = main.main(
        [
            "acquire",
            "--feed",
            str(feed),
            "--listing-id",
            "export-123",
            "--cost",
            "10.00",
            "--acquired-at",
            "2026-11-01",
            "--database",
            str(database),
        ]
    )

    assert result == 1
    assert str(feed) in capsys.readouterr().err
    if database.exists():
        assert InventoryStore(database).list() == []
