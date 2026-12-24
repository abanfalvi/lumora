"""When daily, weekly and monthly routines fall due."""

from datetime import UTC, datetime

import pytest

from src.jobs.schedule import next_run


def run_after(
    after: str, frequency: str, day=None, time="09:00", zone="Europe/Budapest"
) -> str:
    routine = {"frequency": frequency, "time": time, "day": day, "timezone": zone}
    return next_run(routine, datetime.fromisoformat(after).replace(tzinfo=UTC))


@pytest.mark.parametrize(
    "after, frequency, day, expected",
    [
        # Budapest is UTC+1 in winter, so 09:00 there is 08:00 UTC.
        ("2026-01-10T07:00", "daily", None, "2026-01-10T08:00:00+00:00"),
        (
            "2026-01-10T08:00",
            "daily",
            None,
            "2026-01-11T08:00:00+00:00",
        ),  # strictly later
        # The clocks go forward on 29 March: the same wall time is an hour earlier in UTC.
        ("2026-03-28T12:00", "daily", None, "2026-03-29T07:00:00+00:00"),
        (
            "2026-01-10T07:00",
            "weekly",
            0,
            "2026-01-12T08:00:00+00:00",
        ),  # Saturday to Monday
        ("2026-01-12T08:00", "weekly", 0, "2026-01-19T08:00:00+00:00"),
        ("2026-01-10T07:00", "monthly", 15, "2026-01-15T08:00:00+00:00"),
        (
            "2026-01-31T08:00",
            "monthly",
            31,
            "2026-02-28T08:00:00+00:00",
        ),  # February has no 31st
        ("2026-02-28T08:00", "monthly", 31, "2026-03-31T07:00:00+00:00"),
    ],
)
def test_next_run(after, frequency, day, expected):
    assert run_after(after, frequency, day) == expected
