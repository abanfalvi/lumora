"""An influencer's CALENDAR.json: the posts planned for each date."""

import json
from pathlib import Path

from ...paths import influencer_path


def calendar_path(influencer_name: str) -> Path:
    return influencer_path(influencer_name, "CALENDAR.json")


def load_calendar(influencer_name: str) -> dict:
    return json.loads(calendar_path(influencer_name).read_text(encoding="utf-8"))


def save_calendar(influencer_name: str, calendar: dict) -> None:
    calendar_path(influencer_name).write_text(
        json.dumps(calendar, indent=2), encoding="utf-8"
    )


def entries(calendar: dict) -> list[dict]:
    return [entry for day in calendar.values() for entry in day]


def find_entry(calendar: dict, content_id: str) -> dict | None:
    return next(
        (entry for entry in entries(calendar) if entry["id"] == content_id), None
    )


def read_entry(influencer_name: str, content_id: str) -> dict:
    """The post with this id. Raises LookupError when the calendar has none."""
    entry = find_entry(load_calendar(influencer_name), content_id)
    if entry is None:
        raise LookupError(f"No calendar entry {content_id!r} for {influencer_name!r}")
    return entry
