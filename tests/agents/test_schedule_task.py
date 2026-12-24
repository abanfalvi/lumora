"""The orchestrator's tool for creating scheduled tasks, run through a real agent loop."""

import pytest
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, ToolMessage

import src.api.db as db
from src.jobs import store
from src.orchestration.state import OrchestratorState
from src.orchestration.tools import AgentTools
from tests.fakes import calls, scripted


@pytest.fixture
def chat(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "web_app.db")
    monkeypatch.setattr(db, "INFLUENCERS_DIR", tmp_path / "influencers")
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "jobs.db")
    store._initialized = False
    db.init_db()
    influencer = db.create_influencer("Zoe", "")
    db.link_influencer(influencer["id"], "zoe")
    yield db.create_chat(influencer["id"])
    store._initialized = False


def schedule(chat, message="post every Monday", **overrides) -> str:
    args = {
        "instruction": "write the post",
        "frequency": "weekly",
        "time": "09:00",
        "weekday": "Monday",
        **overrides,
    }
    return run_tool(chat, AgentTools.schedule_task, args, message)


def run_tool(chat, tool, args, message="do it") -> str:
    agent = create_agent(
        model=scripted(calls(tool.name, args), AIMessage(content="ok")),
        tools=[tool],
        state_schema=OrchestratorState,
    )
    state = agent.invoke(
        {"messages": message, "timezone": "Europe/Budapest"},
        config={"configurable": {"thread_id": chat["thread_id"]}},
    )
    return next(m.content for m in state["messages"] if isinstance(m, ToolMessage))


def test_it_creates_the_task_once(chat):
    assert schedule(chat).startswith("Scheduled. Task #")
    assert schedule(chat).startswith("Already scheduled")

    (routine,) = store.list_routines()
    assert (routine["frequency"], routine["day"], routine["timezone"]) == (
        "weekly",
        0,
        "Europe/Budapest",
    )
    assert routine["influencer_id"] == chat["influencer_id"]


@pytest.mark.parametrize(
    "overrides", [{"weekday": None}, {"time": "9am"}, {"frequency": "monthly"}]
)
def test_an_incomplete_schedule_creates_nothing(chat, overrides):
    assert schedule(chat, **overrides).startswith("Not scheduled")
    assert store.list_routines() == []


def test_a_scheduled_run_cannot_schedule_more(chat):
    message = "[Active influencer: zoe]\n\n[Scheduled routine #1] post every Monday"
    assert schedule(chat, message).startswith("Not scheduled")
    assert store.list_routines() == []


def test_it_lists_edits_and_deletes_a_task(chat):
    schedule(chat)
    (routine,) = store.list_routines()
    task = {"task_id": routine["id"]}
    assert "every Monday at 09:00" in run_tool(
        chat, AgentTools.list_scheduled_tasks, {}
    )

    edit = AgentTools.edit_scheduled_task
    assert "every Friday at 09:00" in run_tool(
        chat, edit, {**task, "weekday": "Friday"}
    )
    assert "paused" in run_tool(chat, edit, {**task, "paused": True})
    assert "daily at 18:30" in run_tool(
        chat, edit, {**task, "frequency": "daily", "time": "18:30", "paused": False}
    )
    assert run_tool(chat, edit, {**task, "frequency": "monthly"}).startswith(
        "Not changed"
    )

    run_tool(chat, edit, {**task, "instruction": "write two posts"})
    assert store.get_routine(routine["id"])["instruction"] == "write two posts"

    assert (
        run_tool(chat, AgentTools.delete_scheduled_task, task)
        == f"Deleted task #{routine['id']}."
    )
    assert store.list_routines() == []


@pytest.mark.parametrize("name", ["edit_scheduled_task", "delete_scheduled_task"])
def test_another_influencers_task_or_a_scheduled_run_changes_nothing(chat, name):
    schedule(chat)
    (before,) = store.list_routines()
    tool, args = getattr(AgentTools, name), {"task_id": before["id"]}

    run = "[Active influencer: zoe]\n\n[Scheduled routine #1] tidy up"
    assert run_tool(chat, tool, args, run).startswith("Not ")
    other = db.create_influencer("Mia", "")
    db.link_influencer(other["id"], "mia")
    assert run_tool(db.create_chat(other["id"]), tool, args).startswith("Not ")
    assert store.list_routines() == [before]
