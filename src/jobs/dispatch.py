"""Dispatching background jobs from agent tools."""

import re

from . import store, tasks

# Chat threads are created as `orchestrator::web::{32 hex chars}`; every
# sub-agent thread appends `:name` suffixes down the delegation chain. The root
# thread is the orchestrator's — the agent that owns the user relationship and
# decides what a finished job's result means.
_ROOT_THREAD = re.compile(r"^(orchestrator::web::[0-9a-f]{32})")


def root_thread_id(thread_id: str) -> str:
    """The orchestrator chat thread a sub-agent thread belongs to."""
    match = _ROOT_THREAD.match(thread_id or "")
    return match.group(1) if match else thread_id


def dispatch(kind: str, payload: dict, callback_thread: str) -> int:
    """Create a job row and enqueue its task. Returns the job id."""
    job_id = store.create_job(kind, payload, callback_thread)
    tasks.TASK_BY_KIND[kind].schedule(args=(job_id,), delay=1)
    return job_id
