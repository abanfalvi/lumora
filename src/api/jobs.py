"""API routes for background jobs and scheduled routines."""

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..jobs import store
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

class RoutineIn(BaseModel):
    instruction: str = Field(min_length=1, max_length=2000)
    interval_minutes: int = Field(ge=1, le=60 * 24 * 30)


@router.post("/chats/{chat_id}/routines", status_code=201)
def create_routine(chat_id: int, body: RoutineIn):
    chat = db.get_chat(chat_id)
    if chat is None:
        raise HTTPException(404, "Chat not found")
    next_run = (datetime.now(timezone.utc) + timedelta(minutes=body.interval_minutes)).isoformat()
    routine_id = store.create_routine(
        chat_id, chat["thread_id"], body.instruction.strip(), body.interval_minutes, next_run
    )
    return store.get_routine(routine_id)


@router.get("/chats/{chat_id}/routines")
def list_routines(chat_id: int):
    if db.get_chat(chat_id) is None:
        raise HTTPException(404, "Chat not found")
    return store.list_routines(chat_id)


@router.delete("/routines/{routine_id}", status_code=204)
def delete_routine(routine_id: int):
    if not store.delete_routine(routine_id):
        raise HTTPException(404, "Routine not found")
