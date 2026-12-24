"""Scheduled runs of the auditor, over chats nobody is using.

An audit only reads the specialists' checkpoints. It never takes the chat's
lease, so it can't make the API turn a message away.
"""

import logging
import os
import threading
from datetime import UTC, datetime, time, timedelta
from functools import cache

from dotenv import load_dotenv

from ..api import db
from . import loop, store

load_dotenv()

logger = logging.getLogger(__name__)

DEFAULT_WORK_HOURS = "09:00-18:00"
QUIET_PERIOD = timedelta(minutes=15)
RETRY_AFTER = timedelta(
    hours=12
)  # so a chat whose audit keeps failing costs one attempt a night

_sweeping = threading.Lock()


# ---------- when an audit may run ----------


def parse_work_hours(text: str) -> tuple[time, time]:
    start, end = (
        datetime.strptime(part.strip(), "%H:%M").time() for part in text.split("-")
    )
    if start >= end:
        raise ValueError("the start must be before the end")
    return start, end


@cache
def _work_hours(text: str) -> tuple[time, time]:
    try:
        return parse_work_hours(text)
    except ValueError as error:
        logger.error(
            "LUMORA_WORK_HOURS=%r is not HH:MM-HH:MM (%s); using %s",
            text,
            error,
            DEFAULT_WORK_HOURS,
        )
        return parse_work_hours(DEFAULT_WORK_HOURS)


def _local_now() -> datetime:
    return datetime.now()


def _in_working_hours() -> bool:
    now = _local_now()
    start, end = _work_hours(os.environ.get("LUMORA_WORK_HOURS", DEFAULT_WORK_HOURS))
    return now.weekday() < 5 and start <= now.time() < end


def may_audit(thread_id: str) -> bool:
    """Whether the chat can be audited now: outside working hours, while the
    user isn't chatting anywhere and nothing is running on this chat."""
    if _in_working_hours():
        return False
    leases = store.live_leases()
    if thread_id in leases or any(
        holder.startswith("api:") for holder in leases.values()
    ):
        return False
    last_activity = db.last_chat_activity()
    return (
        last_activity is None
        or last_activity <= (datetime.now(UTC) - QUIET_PERIOD).isoformat()
    )


# ---------- the audit ----------


async def _load_specialists(root: str) -> list[tuple]:
    """Each content specialist's (name, agent, thread id) in this chat.

    Runs on the job loop: the content production checkpointer reads through
    the loop it was set up on."""
    from ..agents.content_production.specialists.content_strategist_agent.agent import (
        content_strategist_agent,
    )
    from ..agents.content_production.specialists.sm_writer_agent.agent import (
        sm_content_writer_agent,
    )
    from ..agents.content_production.utils import checkpointer

    await checkpointer.setup()
    manager = f"{root}:content_manager_agent"
    return [
        (
            "content_strategist_agent",
            content_strategist_agent,
            f"{manager}:content_strategist_agent",
        ),
        (
            "sm_content_writer_agent",
            sm_content_writer_agent,
            f"{manager}:sm_content_writer_agent",
        ),
    ]


def _audit_chat(root: str, chat_id: int, influencer_name: str) -> None:
    """Audit what each specialist did since its last audit. The chat stays due
    if that was cut short or failed; what was audited by then isn't repeated."""
    started_at = datetime.now(UTC).isoformat()
    specialists = loop.run(_load_specialists(root))
    from ..auditor.agent import audit_traces
    from ..auditor.tools import AgentTools

    job_id = None
    results, errors, finished = [], [], True
    for name, agent, thread_id in specialists:
        if not may_audit(root):
            finished = False
            break
        try:
            traces, step = AgentTools.extract_learnable_traces(
                thread_id, agent, name, store.audited_step(thread_id)
            )
            if not traces:
                continue
            if job_id is None:
                job_id = store.create_job(
                    "audit",
                    {"chat_id": chat_id, "influencer_name": influencer_name},
                    root,
                )
                store.set_job_running(job_id)
            results.append(
                f"{name}: {audit_traces(name, 'content_production', influencer_name, traces)}"
            )
            store.set_audited_step(thread_id, step)
        except Exception as error:
            logger.exception("Auditing %s failed", thread_id)
            errors.append(f"{name}: {error!r}")
    if errors and job_id is None:
        job_id = store.create_job(
            "audit", {"chat_id": chat_id, "influencer_name": influencer_name}, root
        )
    if job_id is not None:
        store.finish_job(
            job_id,
            "failed" if errors else "done",
            result="\n".join(results),
            error="\n".join(errors) or None,
        )
    if finished and not errors:
        store.set_audit_run(root, started_at)


def _is_due(audit: dict, chat: dict) -> bool:
    if audit["last_run_at"] and chat["updated_at"] <= audit["last_run_at"]:
        return False
    return not store.job_failed_since(
        "audit", audit["thread_id"], (datetime.now(UTC) - RETRY_AFTER).isoformat()
    )


def _evolve_skills() -> None:
    """For every influencer with a registered chat. Findings can be left over from
    an earlier sweep that was paused or failed, so this isn't limited to the
    chats just audited."""
    from . import evolution

    done = set()
    for audit in store.list_audits():
        chat = db.get_chat(audit["chat_id"])
        influencer = db.get_influencer(chat["influencer_id"]) if chat else None
        slug = influencer and influencer["slug"]
        if not slug or slug in done or not may_audit(audit["thread_id"]):
            continue
        done.add(slug)
        try:
            evolution.evolve(
                slug, chat["id"], lambda root=audit["thread_id"]: may_audit(root)
            )
        except Exception:
            logger.exception("Could not evolve the skills for %s", slug)


def sweep() -> None:
    """Audit every chat used since its last audit, one after another, then turn
    what the audits found into skills. Returns at once if the previous sweep is
    still running."""
    if not _sweeping.acquire(blocking=False):
        return
    try:
        for audit in store.list_audits():
            chat = db.get_chat(audit["chat_id"])
            if (
                chat is None
                or not _is_due(audit, chat)
                or not may_audit(audit["thread_id"])
            ):
                continue
            influencer = db.get_influencer(chat["influencer_id"])
            if influencer is None or not influencer["slug"]:
                continue  # no persona yet; stays due
            try:
                _audit_chat(audit["thread_id"], chat["id"], influencer["slug"])
            except Exception:
                logger.exception("Could not audit chat %s", chat["id"])
        _evolve_skills()
    finally:
        _sweeping.release()
