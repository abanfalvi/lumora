"""The task impls: running a video creator job, delivering results, routines.

Agent invocation is faked; these tests cover the job/lease/delivery logic.
"""

from datetime import UTC, datetime, timedelta

from src.api import db
from src.jobs import schedule, store, tasks

HEX = "0123456789abcdef0123456789abcdef"
ROOT = f"orchestrator::web::{HEX}"


DAILY = {"frequency": "daily", "time": "09:00", "day": None, "timezone": "UTC"}


class FakeSchedule:
    """Stands in for a Huey task wrapper: records schedule() calls."""

    def __init__(self):
        self.calls = []

    def schedule(self, args, delay):
        self.calls.append((args, delay))


class FakeInvoke:
    """Stands in for tasks._invoke_orchestrator."""

    def __init__(self):
        self.calls = []

    async def __call__(self, thread_id, text, message_id):
        self.calls.append((thread_id, text))


def make_job(kind="video_creator", payload=None, callback_thread=ROOT):
    return store.create_job(
        kind, payload or {"goal": "g", "influencer_name": "zoe"}, callback_thread
    )


def test_video_creator_job_success(monkeypatch):
    async def fake_run(job):
        return {"text": "done", "video_url": "the video URL"}

    monkeypatch.setattr(tasks, "_run_video_creator", fake_run)
    monkeypatch.setattr(
        tasks, "_attach_video", lambda job, outcome: outcome["video_url"]
    )
    delivery = FakeSchedule()
    monkeypatch.setattr(tasks, "deliver_result", delivery)

    job_id = make_job(payload={"goal": "g", "parent_thread": "p"})
    tasks._run_video_creator_job(job_id)

    job = store.get_job(job_id)
    assert job["status"] == "done"
    assert job["result"] == "the video URL"
    assert delivery.calls == [((job_id,), 1)]


def test_video_creator_job_failure_still_delivers(monkeypatch):
    async def fake_run(job):
        raise RuntimeError("sandbox exploded")

    monkeypatch.setattr(tasks, "_run_video_creator", fake_run)
    delivery = FakeSchedule()
    monkeypatch.setattr(tasks, "deliver_result", delivery)

    job_id = make_job()
    tasks._run_video_creator_job(job_id)

    job = store.get_job(job_id)
    assert job["status"] == "failed"
    assert "sandbox exploded" in job["error"]
    assert delivery.calls == [((job_id,), 1)]  # the failure is delivered too


def test_video_creator_job_skips_non_queued(monkeypatch):
    async def fake_run(job):  # pragma: no cover - must not be called
        raise AssertionError("should not run")

    monkeypatch.setattr(tasks, "_run_video_creator", fake_run)
    job_id = make_job()
    store.set_job_running(job_id)
    tasks._run_video_creator_job(job_id)  # already running: no-op
    assert store.get_job(job_id)["status"] == "running"


def test_delivery_invokes_orchestrator_and_marks_delivered(monkeypatch):
    invoke = FakeInvoke()
    monkeypatch.setattr(tasks, "_invoke_orchestrator", invoke)

    job_id = make_job()
    store.finish_job(job_id, "done", result="the video URL")
    tasks._deliver_result_job(job_id)

    job = store.get_job(job_id)
    assert job["delivered"] == 1
    assert len(invoke.calls) == 1
    thread_id, text = invoke.calls[0]
    assert thread_id == ROOT
    assert text.startswith(f"[Background job #{job_id} — video creation finished]")
    assert "the video URL" in text
    assert store.lease_holder(ROOT) is None  # lease released


def test_delivery_failure_message(monkeypatch):
    invoke = FakeInvoke()
    monkeypatch.setattr(tasks, "_invoke_orchestrator", invoke)

    job_id = make_job()
    store.finish_job(job_id, "failed", error="RuntimeError('boom')")
    tasks._deliver_result_job(job_id)

    _, text = invoke.calls[0]
    assert "video creation failed" in text
    assert "RuntimeError('boom')" in text


def test_delivery_retries_while_thread_busy(monkeypatch):
    invoke = FakeInvoke()
    monkeypatch.setattr(tasks, "_invoke_orchestrator", invoke)
    redelivery = FakeSchedule()
    monkeypatch.setattr(tasks, "deliver_result", redelivery)

    job_id = make_job()
    store.finish_job(job_id, "done", result="r")
    assert store.try_acquire_lease(ROOT, "api:1") is True  # a turn is running

    tasks._deliver_result_job(job_id)
    job = store.get_job(job_id)
    assert job["delivered"] == 0
    assert job["attempts"] == 1
    assert redelivery.calls == [((job_id,), tasks.DELIVERY_RETRY_SECONDS)]
    assert invoke.calls == []

    # Once the turn releases the thread, the redelivery goes through.
    store.release_lease(ROOT, "api:1")
    tasks._deliver_result_job(job_id)
    assert store.get_job(job_id)["delivered"] == 1
    assert len(invoke.calls) == 1


def test_delivery_gives_up_after_max_attempts(monkeypatch):
    monkeypatch.setattr(tasks, "_invoke_orchestrator", FakeInvoke())
    redelivery = FakeSchedule()
    monkeypatch.setattr(tasks, "deliver_result", redelivery)
    monkeypatch.setattr(tasks, "MAX_DELIVERY_ATTEMPTS", 3)

    job_id = make_job()
    store.finish_job(job_id, "done", result="r")
    store.try_acquire_lease(ROOT, "api:1")

    for _ in range(3):
        tasks._deliver_result_job(job_id)

    job = store.get_job(job_id)
    assert job["delivered"] == 0
    assert "gave up" in job["error"]
    assert (
        len(redelivery.calls) == 2
    )  # the third attempt gives up instead of rescheduling


def test_delivery_retries_when_invoke_fails(monkeypatch):
    class FailingInvoke:
        async def __call__(self, thread_id, text, message_id):
            raise RuntimeError("model API down")

    monkeypatch.setattr(tasks, "_invoke_orchestrator", FailingInvoke())
    redelivery = FakeSchedule()
    monkeypatch.setattr(tasks, "deliver_result", redelivery)

    job_id = make_job()
    store.finish_job(job_id, "done", result="r")
    tasks._deliver_result_job(job_id)

    job = store.get_job(job_id)
    assert job["delivered"] == 0
    assert job["attempts"] == 1
    assert redelivery.calls == [((job_id,), tasks.DELIVERY_RETRY_SECONDS)]
    assert store.lease_holder(ROOT) is None  # lease released despite the failure


def test_reconcile_fires_due_routines_and_advances(monkeypatch):
    runner = FakeSchedule()
    monkeypatch.setattr(tasks, "run_routine_turn", runner)

    now = datetime.now(UTC)
    past = (now - timedelta(minutes=5)).isoformat()
    future = (now + timedelta(hours=1)).isoformat()
    influencer = db.create_influencer("Zoe", "")
    due_id = store.create_routine(influencer["id"], "produce today's post", DAILY, past)
    store.create_routine(influencer["id"], "not yet", DAILY, future)

    job_ids = tasks._reconcile_routines_impl(now)

    assert len(job_ids) == 1
    job = store.get_job(job_ids[0])
    assert job["kind"] == "routine_turn"
    assert job["status"] == "queued"
    assert job["payload"]["routine_id"] == due_id
    assert job["payload"]["instruction"] == "produce today's post"
    (run,) = db.list_routine_chats(due_id)
    assert job["callback_thread"] == run["thread_id"]
    assert (job["payload"]["chat_id"], run["title"]) == (
        run["id"],
        "produce today's post",
    )
    assert [audit["chat_id"] for audit in store.list_audits()] == [run["id"]]
    assert runner.calls == [((job_ids[0],), 1)]

    # next_run_at advanced to the next 09:00, so it is no longer due
    assert store.due_routines(now.isoformat()) == []
    routine = store.get_routine(due_id)
    assert routine["next_run_at"] == schedule.next_run(DAILY, now)


def new_routine() -> tuple[dict, dict]:
    influencer = db.create_influencer("Zoe", "")
    routine_id = store.create_routine(
        influencer["id"], "post", DAILY, "2999-01-01T00:00:00+00:00"
    )
    return influencer, store.get_routine(routine_id)


def test_every_run_gets_a_chat_and_thread_of_its_own(monkeypatch):
    monkeypatch.setattr(tasks, "run_routine_turn", FakeSchedule())
    _, routine = new_routine()

    first, second = (store.get_job(tasks.fire_routine(routine)) for _ in range(2))

    assert first["callback_thread"] != second["callback_thread"]
    assert [chat["id"] for chat in db.list_routine_chats(routine["id"])] == [
        second["payload"]["chat_id"],
        first["payload"]["chat_id"],
    ]


def test_a_run_of_a_deleted_task_leaves_no_empty_chat(monkeypatch):
    monkeypatch.setattr(tasks, "run_routine_turn", FakeSchedule())
    influencer, routine = new_routine()
    job_id = tasks.fire_routine(routine)
    store.delete_routine(routine["id"])

    tasks._run_routine_turn_job(job_id)

    assert store.get_job(job_id)["result"] == "skipped: the routine was deleted"
    assert db.list_chats(influencer["id"]) == []
    assert store.list_audits() == []


def test_routine_turn_invokes_orchestrator(monkeypatch):
    invoke = FakeInvoke()
    monkeypatch.setattr(tasks, "_invoke_orchestrator", invoke)
    monkeypatch.setattr(tasks, "_chat_influencer", lambda thread_id: {"slug": "zoe"})

    routine_id = store.create_routine(
        1, "produce today's post", DAILY, "2999-01-01T00:00:00+00:00"
    )
    job_id = store.create_job(
        "routine_turn",
        {"routine_id": routine_id, "chat_id": 1, "instruction": "produce today's post"},
        ROOT,
    )
    tasks._run_routine_turn_job(job_id)

    job = store.get_job(job_id)
    assert job["status"] == "done"
    assert job["delivered"] == 1
    thread_id, text = invoke.calls[0]
    assert thread_id == ROOT
    assert text.startswith(f"[Scheduled routine #{routine_id}] produce today's post")
    assert store.lease_holder(ROOT) is None
