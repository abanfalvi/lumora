"""The content calendar: every linked influencer's CALENDAR.json, read-only."""

import json
from datetime import date

from fastapi import APIRouter
from pydantic import BaseModel, ValidationError

from . import db

router = APIRouter(prefix="/api/calendar")


class CalendarPost(BaseModel):
    id: str
    date: str
    influencer_id: int
    influencer_name: str
    theme: str
    content_type: str = ""
    platforms: list[str] = []
    status: str = "PLANNED"
    caption: str = ""
    asset_links: list[str] = []
    notes: str = ""


class CalendarResponse(BaseModel):
    posts: list[CalendarPost]
    warnings: list[str]


def _is_date_key(key: str) -> bool:
    try:
        return len(key) == 10 and date.fromisoformat(key).isoformat() == key
    except ValueError:
        return False


def _influencer_posts(influencer: dict, warnings: list[str]) -> list[CalendarPost]:
    slug = influencer["slug"]
    path = db.INFLUENCERS_DIR / slug / "CALENDAR.json"
    if not path.exists():
        return []
    try:
        calendar = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        warnings.append(f"{slug}: CALENDAR.json is not valid JSON")
        return []
    if not isinstance(calendar, dict):
        warnings.append(f"{slug}: CALENDAR.json is not an object of dates")
        return []

    posts = []
    for day, entries in calendar.items():
        if not _is_date_key(day) or not isinstance(entries, list):
            warnings.append(
                f"{slug}: skipped {day!r}, not a YYYY-MM-DD date with a list of posts"
            )
            continue
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                warnings.append(
                    f"{slug}: skipped post {index + 1} on {day}, it is not an object"
                )
                continue
            try:
                posts.append(
                    CalendarPost(
                        **{
                            **entry,
                            "date": day,
                            "influencer_id": influencer["id"],
                            "influencer_name": influencer["name"],
                        }
                    )
                )
            except ValidationError:
                warnings.append(
                    f"{slug}: skipped post {index + 1} on {day}, it has missing or invalid fields"
                )
    return posts


@router.get("", response_model=CalendarResponse)
def get_calendar():
    posts: list[CalendarPost] = []
    warnings: list[str] = []
    for influencer in db.list_influencers():
        if influencer["slug"]:
            posts.extend(_influencer_posts(influencer, warnings))
    posts.sort(key=lambda post: (post.date, post.influencer_name))
    return CalendarResponse(posts=posts, warnings=warnings)
