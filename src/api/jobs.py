"""API routes for background jobs and scheduled routines."""

from datetime import UTC, datetime
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator, model_validator

from ..jobs import schedule, store, tasks
from . import db

router = APIRouter(prefix="/api")


# ---------- jobs ----------


@router.get("/jobs")
def list_jobs(limit: int = 50, status: str | None = None):
    limit = max(1, min(limit, 200))
    if status is not None and status not in ("queued", "running", "done", "failed"):
        raise HTTPException(400, "Unknown status")
    return store.list_jobs(limit=limit, status=status)


@router.get("/jobs/{job_id}")
def get_job(job_id: int):
    job = store.get_job(job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    return job


# ---------- routines ----------


class RoutineSpec(BaseModel):
    """What a task does and when: everything about it that can be edited."""

    instruction: str = Field(min_length=1, max_length=2000)
    frequency: Literal["daily", "weekly", "monthly"]
    time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    day: int | None = None
    timezone: str

    @field_validator("instruction")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value.strip()

    @field_validator("timezone")
    @classmethod
    def _known_zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (KeyError, ValueError):
            raise ValueError("unknown time zone")
        return value

    @model_validator(mode="after")
    def _day_fits_frequency(self):
        days = {"daily": None, "weekly": range(0, 7), "monthly": range(1, 32)}[
            self.frequency
        ]
        if days is None:
            self.day = None
        elif self.day not in days:
            raise ValueError(
                f"a {self.frequency} schedule needs a day from {days.start} to {days.stop - 1}"
            )
        return self


class RoutineIn(RoutineSpec):
    influencer_id: int


class RoutinePatch(BaseModel):
    active: bool


def save_routine(routine: dict, body: RoutineSpec, active: bool) -> dict:
    """Store an edited task. Returns it as it now is."""
    spec = body.model_dump(include={"frequency", "time", "day", "timezone"})
    next_run_at = routine["next_run_at"]
    # Recounted from now only when needed, so rewording a task cannot skip a run that is due.
    if not spec.items() <= routine.items() or (active and not routine["active"]):
        next_run_at = schedule.next_run(spec, datetime.now(UTC))
    store.update_routine(routine["id"], body.instruction, spec, active, next_run_at)
    return store.get_routine(routine["id"])


def remove_routine(routine_id: int) -> bool:
    """Delete a task, keeping the chats of its past runs. False if there was none."""
    if not store.delete_routine(routine_id):
        return False
    db.unlink_routine_chats(routine_id)
    return True


def _get_routine(routine_id: int) -> dict:
    routine = store.get_routine(routine_id)
    if routine is None:
        raise HTTPException(404, "Routine not found")
    return routine


@router.post("/routines", status_code=201)
def create_routine(body: RoutineIn):
    """Schedule an instruction under an influencer. Each run shows in a new chat of its own."""
    if db.get_influencer(body.influencer_id) is None:
        raise HTTPException(404, "Influencer not found")
    spec = body.model_dump(include={"frequency", "time", "day", "timezone"})
    routine_id = store.create_routine(
        body.influencer_id,
        body.instruction,
        spec,
        schedule.next_run(spec, datetime.now(UTC)),
    )
    return store.get_routine(routine_id)


@router.get("/routines")
def list_routines():
    return store.list_routines()


@router.get("/routines/{routine_id}/runs")
def list_runs(routine_id: int):
    """The chats of the task's runs, newest first."""
    _get_routine(routine_id)
    return db.list_routine_chats(routine_id)


@router.patch("/routines/{routine_id}")
def update_routine(routine_id: int, body: RoutinePatch):
    routine = _get_routine(routine_id)
    # Counted from now, so resuming doesn't fire a run that fell due while paused.
    store.set_routine_active(
        routine_id, body.active, schedule.next_run(routine, datetime.now(UTC))
    )
    return store.get_routine(routine_id)


@router.put("/routines/{routine_id}")
def edit_routine(routine_id: int, body: RoutineSpec):
    routine = _get_routine(routine_id)
    return save_routine(routine, body, bool(routine["active"]))


@router.post("/routines/{routine_id}/run", status_code=202)
def run_routine(routine_id: int):
    return {"job_id": tasks.fire_routine(_get_routine(routine_id))}


@router.delete("/routines/{routine_id}", status_code=204)
def delete_routine(routine_id: int):
    if not remove_routine(routine_id):
        raise HTTPException(404, "Routine not found")
