"""Cleaning up after a worker or app that stopped without finishing."""

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.jobs import store, tasks

ROOT = "orchestrator::web::0123456789abcdef0123456789abcdef"


@pytest.fixture
def scheduled(monkeypatch):
    """The job ids queued for delivery."""
    job_ids = []
    fake = SimpleNamespace(schedule=lambda args, delay: job_ids.append(args[0]))
    monkeypatch.setattr(tasks, "deliver_result", fake)
    return job_ids


def job(status: str, kind: str = "video_creator") -> int:
    job_id = store.create_job(kind, {"goal": "g", "routine_id": 1}, ROOT)
    if status == "running":
        store.set_job_running(job_id)
    elif status != "queued":
        store.finish_job(job_id, status)
    return job_id


def test_recovery_frees_worker_leases_only(scheduled):
    store.try_acquire_lease("a", "worker-delivery-1")
    store.try_acquire_lease("b", "api:2")

    tasks.recover_interrupted()

    assert store.lease_holder("a") is None
    assert store.lease_holder("b") == "api:2"


def test_recovery_requeues_what_the_chat_has_not_heard_about(scheduled):
    cut_off = job("running")
    finished = job("done")
    routine = job("running", kind="routine_turn")

    delivered = job("done")
    store.mark_delivered(delivered)
    given_up = job("done")
    store.set_job_attempts(given_up, tasks.MAX_DELIVERY_ATTEMPTS)
    job("queued")  # still in the queue
    job("failed", kind="routine_turn")  # failed on its own, long ago

    tasks.recover_interrupted()

    assert scheduled == [cut_off, finished, routine]


def test_the_same_delivery_queued_twice_is_sent_once(monkeypatch, scheduled):
    job_id = job("done")
    sent = []

    async def invoke(*args):
        sent.append(args)
        if len(sent) == 1:
            tasks._deliver_result_job(job_id)  # the second copy, while this one runs

    monkeypatch.setattr(tasks, "_invoke_orchestrator", invoke)
    monkeypatch.setattr(
        tasks.loop, "run", _drive
    )  # on this thread, so the two can nest

    tasks._deliver_result_job(job_id)

    assert len(sent) == 1
    assert store.get_job(job_id)["delivered"] == 1


def _drive(coroutine):
    try:
        coroutine.send(None)
    except StopIteration as stop:
        return stop.value


def test_only_one_worker_can_hold_the_lock():
    first = store.acquire_worker_lock()
    assert first is not None
    assert store.acquire_worker_lock() is None
    first.close()
    store.acquire_worker_lock().close()


def test_a_killed_process_leaves_no_worker_lock():
    code = (
        "import sys, time; from pathlib import Path; from src.jobs import store;"
        "store.DB_PATH = Path(sys.argv[1]); lock = store.acquire_worker_lock();"
        "print(lock is not None, flush=True); time.sleep(60)"
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", code, str(store.DB_PATH)],
        cwd=Path(__file__).resolve().parents[2],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "True"
        assert store.acquire_worker_lock() is None
    finally:
        holder.kill()
        holder.wait(timeout=10)

    store.acquire_worker_lock().close()
