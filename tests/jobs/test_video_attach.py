"""A finished background video is checked and attached to its calendar entry."""

import json
from types import SimpleNamespace

import pytest

from src.agents.content_production.specialists.sm_writer_agent import guardrails
from src.agents.content_production.specialists.sm_writer_agent.video_creator_agent import (
    tools as video_tools,
)
from src.jobs import store, tasks

ROOT = "orchestrator::web::0123456789abcdef0123456789abcdef"


@pytest.fixture
def calendar(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "src/influencers/zoe"
    folder.mkdir(parents=True)
    (folder / "CHARACTER.md").write_text("Zoe")
    path = folder / "CALENDAR.json"
    post = {
        "id": "post-1",
        "caption": "hi",
        "asset_links": [],
        "blocked_by": {"video": "pending"},
    }
    path.write_text(json.dumps({"2026-01-01": [post]}))
    monkeypatch.setattr(
        tasks, "deliver_result", SimpleNamespace(schedule=lambda *a, **k: None)
    )
    return path


def entry(calendar) -> dict:
    return json.loads(calendar.read_text())["2026-01-01"][0]


def run_job(monkeypatch, video_url="https://media/v.mp4") -> dict:
    async def fake_run(job):
        return {"text": "made it", "video_url": video_url}

    monkeypatch.setattr(tasks, "_run_video_creator", fake_run)
    job_id = store.create_job(
        "video_creator",
        {"goal": "g", "influencer_name": "zoe", "content_id": "post-1"},
        ROOT,
    )
    tasks._run_video_creator_job(job_id)
    return store.get_job(job_id)


def judges(monkeypatch, violation: float, consistent: bool = True) -> None:
    verdict = SimpleNamespace(consistent=consistent, reasoning="different face")
    monkeypatch.setattr(guardrails, "_violation_probability", lambda *a: violation)
    monkeypatch.setattr(
        guardrails,
        "structured_consistency_model",
        SimpleNamespace(invoke=lambda m: verdict),
    )


def test_a_video_that_passes_is_recorded_and_unblocked(monkeypatch, calendar):
    judges(monkeypatch, violation=0.1)

    job = run_job(monkeypatch)

    assert job["status"] == "done"
    assert "https://media/v.mp4" in job["result"]
    assert entry(calendar)["asset_links"] == ["https://media/v.mp4"]
    assert "blocked_by" not in entry(calendar)


@pytest.mark.parametrize(
    "violation, consistent, block",
    [
        (0.9, True, "video safety"),
        (0.1, False, "video character consistency"),
    ],
)
def test_a_flagged_video_is_blocked_and_not_linked(
    monkeypatch, calendar, violation, consistent, block
):
    judges(monkeypatch, violation, consistent)

    job = run_job(monkeypatch)

    assert "BLOCKED" in job["result"]
    assert "https://media/v.mp4" not in job["result"]
    assert entry(calendar)["asset_links"] == []
    assert list(entry(calendar)["blocked_by"]) == [block]


def test_a_job_without_a_video_fails_and_frees_the_entry(monkeypatch, calendar):
    job = run_job(monkeypatch, video_url=None)
    assert job["status"] == "failed"

    async def fake_invoke(*args):
        pass

    monkeypatch.setattr(tasks, "_invoke_orchestrator", fake_invoke)
    tasks._deliver_result_job(job["id"])

    assert "blocked_by" not in entry(calendar)


def test_download_file_reports_the_url_in_state(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    sandbox = SimpleNamespace(
        sandbox_id="s", files=SimpleNamespace(read=lambda *a, **k: b"mp4")
    )
    monkeypatch.setattr(video_tools, "_open_sandbox", lambda runtime: sandbox)
    monkeypatch.setattr(
        video_tools.fal_client, "upload_file", lambda path: "https://media/v.mp4"
    )
    runtime = SimpleNamespace(
        state={"influencer_name": "zoe", "sandbox_id": "s"}, tool_call_id="1"
    )

    command = video_tools.VideoCreatorTools.download_file.func("out.mp4", runtime)

    assert command.update["video_url"] == "https://media/v.mp4"
