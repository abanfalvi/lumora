"""The calendar API: every linked influencer's CALENDAR.json, merged by date."""

import json

import pytest
from fastapi.testclient import TestClient

import src.api.db as db
from src.api.main import app


def _entry(post_id, theme, status="PLANNED"):
    return {
        "id": post_id,
        "theme": theme,
        "content_type": "image",
        "platforms": ["instagram"],
        "status": status,
        "caption": "",
        "asset_links": [],
        "notes": "",
    }


@pytest.fixture
def influencers_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "web_app.db")
    monkeypatch.setattr(db, "INFLUENCERS_DIR", tmp_path / "influencers")
    return tmp_path / "influencers"


def _write_calendar(influencers_dir, slug, content):
    folder = influencers_dir / slug
    folder.mkdir(parents=True)
    path = folder / "CALENDAR.json"
    path.write_text(
        content if isinstance(content, str) else json.dumps(content), encoding="utf-8"
    )
    return path


def _get_calendar():
    # Starting the app imports every persona folder as an influencer.
    with TestClient(app) as client:
        response = client.get("/api/calendar")
    assert response.status_code == 200
    return response.json()


def test_calendars_are_merged_and_sorted_by_date(influencers_dir):
    _write_calendar(
        influencers_dir,
        "ada_lane",
        {
            "2026-09-07": [_entry("a2", "Ada later")],
            "2026-09-05": [_entry("a1", "Ada first", status="POSTED")],
        },
    )
    _write_calendar(
        influencers_dir, "bo_park", {"2026-09-06": [_entry("b1", "Bo middle")]}
    )

    body = _get_calendar()

    assert body["warnings"] == []
    assert [(p["date"], p["theme"]) for p in body["posts"]] == [
        ("2026-09-05", "Ada first"),
        ("2026-09-06", "Bo middle"),
        ("2026-09-07", "Ada later"),
    ]
    first = body["posts"][0]
    assert first["influencer_name"] == "Ada Lane"
    assert isinstance(first["influencer_id"], int)
    assert first["status"] == "POSTED"
    assert first["platforms"] == ["instagram"]


def test_no_slug_or_no_calendar_means_no_posts(influencers_dir):
    (influencers_dir / "no_calendar").mkdir(parents=True)
    db.init_db()
    db.create_influencer("Unlinked", "no persona folder yet")

    assert _get_calendar() == {"posts": [], "warnings": []}


def test_bad_items_are_skipped_with_warnings(influencers_dir):
    _write_calendar(influencers_dir, "broken", "{not json")
    _write_calendar(
        influencers_dir,
        "mixed",
        {
            "2026-09-05": [_entry("ok", "Good post"), "not a post"],
            "next tuesday": [_entry("bad", "Bad date")],
        },
    )

    body = _get_calendar()

    assert [p["id"] for p in body["posts"]] == ["ok"]
    warnings = " | ".join(body["warnings"])
    assert len(body["warnings"]) == 3
    assert "broken: CALENDAR.json is not valid JSON" in warnings
    assert "next tuesday" in warnings
    assert "not an object" in warnings


def test_reading_does_not_modify_the_file(influencers_dir):
    path = _write_calendar(
        influencers_dir, "ada_lane", {"2026-09-05": [_entry("a1", "Ada first")]}
    )
    before = path.read_bytes()
    mtime = path.stat().st_mtime_ns

    _get_calendar()

    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == mtime
