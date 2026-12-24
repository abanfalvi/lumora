"""The delegation tools run when an agent calls them.

These go through a real agent loop, the way production invokes each tool: a
tool that is wrapped wrongly hands the model a coroutine object instead of
running, which calling its function directly would not show.
"""

import asyncio
import json

import pytest
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, ToolMessage

from src.agents.content_production import manager
from src.agents.content_production.specialists.sm_writer_agent.state import (
    ContentCreatorState,
)
from src.agents.content_production.specialists.sm_writer_agent.tools import (
    AgentTools as WriterTools,
)
from src.jobs import dispatch
from src.orchestration.state import OrchestratorState
from src.orchestration.tools import AgentTools as OrchestratorTools
from tests.fakes import calls, scripted

ROOT = "orchestrator::web::0123456789abcdef0123456789abcdef"
WRITER_THREAD = f"{ROOT}:content_manager_agent:sm_content_writer_agent"


def tool_result(state: dict) -> str:
    return next(m.content for m in state["messages"] if isinstance(m, ToolMessage))


def run_video_tool(brief: dict, content_id: str = "post-1") -> str:
    tool = WriterTools.call_video_creator_subagent
    agent = create_agent(
        model=scripted(calls(tool.name, {"brief": brief}), AIMessage(content="ok")),
        tools=[tool],
        state_schema=ContentCreatorState,
    )
    # .invoke, not .ainvoke: the content manager calls the writer synchronously.
    state = agent.invoke(
        {
            "messages": "make a video",
            "influencer_name": "zoe",
            "content_id": content_id,
        },
        config={"configurable": {"thread_id": WRITER_THREAD}},
    )
    return tool_result(state)


@pytest.fixture
def calendar(tmp_path, monkeypatch):
    """A persona folder with one post, in tmp_path."""
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "src/influencers/zoe"
    folder.mkdir(parents=True)
    path = folder / "CALENDAR.json"
    path.write_text(
        json.dumps(
            {"2026-01-01": [{"id": "post-1", "caption": "hi", "asset_links": []}]}
        )
    )
    return path


def entry(calendar) -> dict:
    return json.loads(calendar.read_text())["2026-01-01"][0]


def test_video_tool_dispatches_a_job(monkeypatch, calendar):
    dispatched = []

    def fake_dispatch(kind, payload, callback_thread):
        dispatched.append((kind, payload, callback_thread))
        return 7

    monkeypatch.setattr(dispatch, "dispatch", fake_dispatch)

    result = run_video_tool({"goal": "show her morning"})

    assert result.startswith("Video creation started as background job #7")
    kind, payload, callback_thread = dispatched[0]
    assert kind == "video_creator"
    assert payload["goal"] == "show her morning"
    assert payload["parent_thread"] == WRITER_THREAD
    assert callback_thread == ROOT
    assert payload["content_id"] == "post-1"
    assert (
        "video" in entry(calendar)["blocked_by"]
    )  # not publishable until it is in and checked


def test_video_tool_needs_a_calendar_entry(monkeypatch, calendar):
    monkeypatch.setattr(
        dispatch, "dispatch", lambda *a, **k: pytest.fail("no job should start")
    )

    assert "No calendar entry" in run_video_tool({"goal": "g"}, content_id="nope")


def test_video_tool_refuses_a_missing_file(monkeypatch, calendar):
    monkeypatch.setattr(
        dispatch, "dispatch", lambda *a, **k: pytest.fail("no job should start")
    )

    result = run_video_tool(
        {"goal": "g", "media": [{"filename": "gone.jpg", "context": "her"}]}
    )

    assert "Not found" in result


def test_content_production_tool_runs_the_manager(monkeypatch):
    class FakeManager:
        async def astream(self, inputs, config, stream_mode):
            self.thread_id = config["configurable"]["thread_id"]
            yield (
                "values",
                {"messages": [AIMessage(content=f"did: {inputs['messages']}")]},
            )

    fake = FakeManager()

    async def get_manager(influencer_name):
        return fake

    monkeypatch.setattr(manager, "get_content_manager_agent", get_manager)
    tool = OrchestratorTools.call_content_production_manager
    agent = create_agent(
        model=scripted(
            calls(tool.name, {"instruction": "plan the week"}), AIMessage(content="ok")
        ),
        tools=[tool],
        state_schema=OrchestratorState,
    )

    state = asyncio.run(
        agent.ainvoke(
            {"messages": "plan", "influencer_name": "zoe"},
            config={"configurable": {"thread_id": ROOT}},
        )
    )

    assert tool_result(state) == "did: plan the week"
    assert fake.thread_id == f"{ROOT}:content_manager_agent"
