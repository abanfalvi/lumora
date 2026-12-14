import json
from pathlib import Path
from typing import Any


def _calendar_path(influencer_name: str) -> Path:
    return Path(f"src/influencers/{influencer_name}/CALENDAR.json")


def _entries(calendar: dict) -> list[dict]:
    return [entry for day in calendar.values() for entry in day]


def set_block(influencer_name: str, content_id: str, check: str, reason: str | None) -> None:
    """Block the entry on behalf of `check`, or lift that check's block with `reason=None`."""
    path = _calendar_path(influencer_name)
    calendar = json.loads(path.read_text(encoding="utf-8"))
    entry = next((e for e in _entries(calendar) if e["id"] == content_id), None)
    if entry is None:
        return
    blocked_by = entry.get("blocked_by", {})
    if reason is None:
        if check not in blocked_by:
            return
        del blocked_by[check]
    else:
        blocked_by[check] = reason
    if blocked_by:
        entry["blocked_by"] = blocked_by
    else:
        entry.pop("blocked_by", None)
    path.write_text(json.dumps(calendar, indent=2), encoding="utf-8")


def blocked_entries(influencer_name: str) -> list[dict]:
    path = _calendar_path(influencer_name)
    if not path.exists():
        return []
    return [e for e in _entries(json.loads(path.read_text(encoding="utf-8"))) if e.get("blocked_by")]


def _strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def blocked_entry_in(influencer_name: str, tool_args: Any) -> dict | None:
    """The blocked entry whose media link or caption these tool arguments carry, if any."""
    texts = list(_strings(tool_args))
    for entry in blocked_entries(influencer_name):
        needles = [*entry.get("asset_links", []), entry.get("caption", "").strip()]
        if any(needle and needle in text for needle in needles for text in texts):
            return entry
    return None
