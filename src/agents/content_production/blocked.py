from typing import Any

from .content_calendar import (
    calendar_path,
    entries,
    find_entry,
    load_calendar,
    save_calendar,
)


def set_block(
    influencer_name: str, content_id: str, check: str, reason: str | None
) -> None:
    """Block the entry on behalf of `check`, or lift that check's block with `reason=None`."""
    calendar = load_calendar(influencer_name)
    entry = find_entry(calendar, content_id)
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
    save_calendar(influencer_name, calendar)


def blocked_entries(influencer_name: str) -> list[dict]:
    if not calendar_path(influencer_name).exists():
        return []
    return [e for e in entries(load_calendar(influencer_name)) if e.get("blocked_by")]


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
