"""When a routine runs: daily, weekly or monthly at a wall-clock time in the user's time zone."""

import calendar
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo


def _on_day(frequency: str, day: int | None, candidate: date) -> bool:
    if frequency == "weekly":
        return candidate.weekday() == day  # Monday is 0
    if frequency == "monthly":
        # A day the month doesn't have (e.g. the 31st) means its last day.
        return candidate.day == min(
            day, calendar.monthrange(candidate.year, candidate.month)[1]
        )
    return True


def next_run(routine: dict, after: datetime) -> str:
    """The first run strictly later than `after`, as a UTC ISO timestamp."""
    zone = ZoneInfo(routine["timezone"])
    hour, minute = map(int, routine["time"].split(":"))
    candidate = after.astimezone(zone).date()
    while True:
        if _on_day(routine["frequency"], routine["day"], candidate):
            run = datetime(
                candidate.year,
                candidate.month,
                candidate.day,
                hour,
                minute,
                tzinfo=zone,
            )
            run = run.astimezone(UTC)
            if run > after:
                return run.isoformat()
        candidate += timedelta(days=1)
