"""Dispatching: root thread derivation and job creation + enqueue."""

from types import SimpleNamespace

from src.jobs import dispatch, store, tasks

HEX = "0123456789abcdef0123456789abcdef"


def test_root_thread_id_strips_subagent_suffixes():
    root = f"orchestrator::web::{HEX}"
    assert dispatch.root_thread_id(root) == root
    assert dispatch.root_thread_id(f"{root}:content_manager_agent") == root
    assert (
        dispatch.root_thread_id(f"{root}:content_manager_agent:sm_content_writer_agent")
        == root
    )


def test_root_thread_id_leaves_unknown_formats_alone():
    assert dispatch.root_thread_id("some-other-thread") == "some-other-thread"
    assert dispatch.root_thread_id("") == ""


def test_dispatch_creates_job_and_enqueues(monkeypatch):
    scheduled = []

    class FakeTask:
        def schedule(self, args, delay):
            scheduled.append((args, delay))

    monkeypatch.setitem(tasks.TASK_BY_KIND, "video_creator", FakeTask())

    job_id = dispatch.dispatch(
        "video_creator",
        payload={"goal": "g", "parent_thread": "p"},
        callback_thread=f"orchestrator::web::{HEX}",
    )

    job = store.get_job(job_id)
    assert job["kind"] == "video_creator"
    assert job["status"] == "queued"
    assert job["payload"] == {"goal": "g", "parent_thread": "p"}
    assert scheduled == [((job_id,), 1)]
