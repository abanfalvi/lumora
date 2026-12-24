"""The jobs store: job lifecycle, thread leases, and routines."""

import threading
import time
from datetime import UTC

from src.jobs import store

DAILY = {"frequency": "daily", "time": "09:00", "day": None, "timezone": "UTC"}


def test_job_lifecycle():
    job_id = store.create_job("video_creator", {"goal": "g"}, "orchestrator::web::abc")
    job = store.get_job(job_id)
    assert job["kind"] == "video_creator"
    assert job["status"] == "queued"
    assert job["payload"] == {"goal": "g"}
    assert job["callback_thread"] == "orchestrator::web::abc"
    assert job["delivered"] == 0

    store.set_job_running(job_id)
    assert store.get_job(job_id)["status"] == "running"

    store.finish_job(job_id, "done", result="https://example.com/v.mp4")
    job = store.get_job(job_id)
    assert job["status"] == "done"
    assert job["result"] == "https://example.com/v.mp4"
    assert job["finished_at"] is not None

    store.mark_delivered(job_id)
    assert store.get_job(job_id)["delivered"] == 1

    assert [j["id"] for j in store.list_jobs()] == [job_id]
    assert store.list_jobs(status="done")[0]["id"] == job_id
    assert store.list_jobs(status="failed") == []


def test_fail_running_jobs():
    running = store.create_job("video_creator", {}, "t")
    queued = store.create_job("video_creator", {}, "t")
    store.set_job_running(running)

    ids = store.fail_running_jobs("worker restarted")
    assert ids == [running]
    assert store.get_job(running)["status"] == "failed"
    assert store.get_job(running)["error"] == "worker restarted"
    assert store.get_job(queued)["status"] == "queued"  # untouched


def test_lease_single_holder():
    assert store.try_acquire_lease("thread", "api:1") is True
    assert store.try_acquire_lease("thread", "api:1") is True  # same holder re-enters
    assert store.try_acquire_lease("thread", "worker-delivery-7") is False
    assert store.lease_holder("thread") == "api:1"

    store.release_lease("thread", "worker-delivery-7")  # wrong holder: no-op
    assert store.lease_holder("thread") == "api:1"

    store.release_lease("thread", "api:1")
    assert store.lease_holder("thread") is None
    assert store.try_acquire_lease("thread", "worker-delivery-7") is True


def test_lease_ttl_break():
    store.try_acquire_lease("thread", "dead-holder")
    with store.connect() as conn:
        conn.execute(
            "UPDATE leases SET acquired_at = ? WHERE thread_id = 'thread'",
            (time.time() - store.LEASE_TTL_SECONDS - 1,),
        )
    # The old holder never released (it died); a new holder may break the lease.
    assert store.try_acquire_lease("thread", "new-holder") is True
    assert store.lease_holder("thread") == "new-holder"


def test_routines():
    from datetime import datetime, timedelta

    now = datetime.now(UTC)
    past = (now - timedelta(minutes=1)).isoformat()
    future = (now + timedelta(hours=1)).isoformat()

    due_id = store.create_routine(1, "produce today's post", DAILY, past)
    store.create_routine(1, "not yet", DAILY, future)
    other_id = store.create_routine(2, "other influencer", DAILY, past)

    due = store.due_routines(now.isoformat())
    assert [r["id"] for r in due] == [due_id, other_id]
    assert all(r["next_run_at"] <= now.isoformat() for r in due)

    store.advance_routine(due_id, future)
    assert [r["id"] for r in store.due_routines(now.isoformat())] == [other_id]

    routines = store.list_routines()
    assert len(routines) == 3
    assert store.get_routine(due_id)["instruction"] == "produce today's post"

    assert store.delete_routine(due_id) is True
    assert store.delete_routine(due_id) is False
    assert len(store.list_routines()) == 2

    store.delete_influencer_routines(1)
    assert [r["id"] for r in store.list_routines()] == [other_id]


def test_simultaneous_acquires_give_exactly_one_winner():
    """The loser must get False, not an error from the lease already existing."""
    store.init_db()
    for round_number in range(100):
        start = threading.Barrier(2)
        results = []

        def take(holder):
            start.wait()
            try:
                results.append(
                    store.try_acquire_lease(f"thread-{round_number}", holder)
                )
            except Exception as error:
                results.append(error)

        threads = [
            threading.Thread(target=take, args=(holder,))
            for holder in ("api:1", "worker-1")
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert sorted(results, key=repr) == [False, True]
