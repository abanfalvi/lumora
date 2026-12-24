"""The auditor's scheduled runs: real specialist threads in a real SQLite
checkpointer, with only the models scripted."""

import asyncio
from datetime import UTC, datetime, timedelta

import aiosqlite
import pytest
from langchain.agents import create_agent
from langchain.tools import tool
from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.store.memory import InMemoryStore

from src.api import db
from src.jobs import audits, loop, store, tasks
from tests.fakes import calls, scripted

FRIDAY_NIGHT = datetime(2026, 1, 9, 22, 0)
CONTENT = "content_manager_agent:content_strategist_agent"
WRITER = "content_manager_agent:sm_content_writer_agent"


@pytest.fixture
def chat(tmp_path, monkeypatch):
    """A registered chat of an influencer with a persona, idle, on a Friday night."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "web_app.db")
    monkeypatch.setattr(db, "INFLUENCERS_DIR", tmp_path / "influencers")
    monkeypatch.delenv("LUMORA_WORK_HOURS", raising=False)
    monkeypatch.setattr(audits, "_local_now", lambda: FRIDAY_NIGHT)
    db.init_db()
    return new_chat("zoe")


def new_chat(slug: str | None) -> dict:
    influencer = db.create_influencer("Zoe", "")
    if slug:
        db.link_influencer(influencer["id"], slug)
    chat = db.create_chat(influencer["id"])
    store.register_audit(chat["thread_id"], chat["id"])
    used(chat, minutes_ago=60)
    return chat


def used(chat: dict, minutes_ago: int) -> None:
    at = (datetime.now(UTC) - timedelta(minutes=minutes_ago)).isoformat()
    with db.connect() as conn:
        conn.execute("UPDATE chats SET updated_at = ? WHERE id = ?", (at, chat["id"]))


def set_last_run(chat: dict, minutes_ago: int) -> None:
    store.set_audit_run(
        chat["thread_id"],
        (datetime.now(UTC) - timedelta(minutes=minutes_ago)).isoformat(),
    )


# ---------- when an audit may run ----------


@pytest.mark.parametrize(
    "now, allowed",
    [
        (datetime(2026, 1, 9, 8, 59), True),
        (datetime(2026, 1, 9, 9, 0), False),
        (datetime(2026, 1, 9, 17, 59), False),
        (datetime(2026, 1, 9, 18, 0), True),
        (datetime(2026, 1, 10, 12, 0), True),  # Saturday
    ],
)
def test_no_audit_during_working_hours(chat, monkeypatch, now, allowed):
    monkeypatch.setattr(audits, "_local_now", lambda: now)
    assert audits.may_audit(chat["thread_id"]) is allowed


@pytest.mark.parametrize(
    "hours, allowed_at_eight_am",
    [
        ("07:30-16:00", False),
        ("10:00-16:00", True),
        ("nonsense", True),  # the default, 09:00-18:00
        ("18:00-09:00", True),  # the default too
    ],
)
def test_working_hours_are_configurable(chat, monkeypatch, hours, allowed_at_eight_am):
    monkeypatch.setenv("LUMORA_WORK_HOURS", hours)
    monkeypatch.setattr(audits, "_local_now", lambda: datetime(2026, 1, 9, 8, 0))
    assert audits.may_audit(chat["thread_id"]) is allowed_at_eight_am
    monkeypatch.setattr(audits, "_local_now", lambda: datetime(2026, 1, 9, 12, 0))
    assert audits.may_audit(chat["thread_id"]) is False


def test_no_audit_while_the_user_is_chatting_anywhere(chat):
    other = new_chat("mira")
    assert audits.may_audit(chat["thread_id"])

    used(other, minutes_ago=5)
    assert not audits.may_audit(chat["thread_id"])

    used(other, minutes_ago=20)
    store.try_acquire_lease(other["thread_id"], f"api:{other['id']}")
    assert not audits.may_audit(chat["thread_id"])


def test_a_background_run_only_holds_up_its_own_chat(chat):
    other = new_chat("mira")
    store.try_acquire_lease(other["thread_id"], "worker-routine-1")

    assert audits.may_audit(chat["thread_id"])
    assert not audits.may_audit(other["thread_id"])


# ---------- the audit ----------


@tool
def look_up(topic: str) -> str:
    """Look a topic up."""
    return f"facts about {topic}"


class Specialists:
    """The specialists' threads, written the way another process would: through
    checkpointers the audit doesn't share."""

    def __init__(self, folder):
        self.folder = folder

    def content_saver(self):
        from src.agents.content_production.utils import LazyLoopSqliteSaver

        return LazyLoopSqliteSaver(aiosqlite.connect(self.folder / "content.db"))

    @staticmethod
    def agent(saver, *replies):
        return create_agent(
            model=scripted(*replies), tools=[look_up], checkpointer=saver
        )

    def work(self, chat: dict, path: str, topic: str, forget: bool = False) -> None:
        """One run of the specialist: it looks the topic up and answers.
        `forget` drops its earlier messages first, as compacting does."""
        replies = [
            calls("look_up", {"topic": topic}),
            AIMessage(content=f"done with {topic}"),
        ]
        config = {"configurable": {"thread_id": f"{chat['thread_id']}:{path}"}}

        async def run():
            saver = self.content_saver()
            agent = self.agent(saver, *replies)
            if forget:
                messages = (await agent.aget_state(config)).values["messages"]
                await agent.aupdate_state(
                    config, {"messages": [RemoveMessage(id=m.id) for m in messages]}
                )
            await agent.ainvoke({"messages": [HumanMessage(content="go")]}, config)
            await saver.conn.close()

        asyncio.run(run())


class Auditor(type(scripted())):
    """Saves one lesson per audit. Keeps what it was asked; an exception that
    `before` raises is a model failure."""

    asked: list = []
    before: object = None
    memory: object = None

    def _generate(self, messages, *args, **kwargs):
        if isinstance(messages[-1], HumanMessage):
            self.asked.append(messages[-1].content)
            if self.before:
                self.before(messages[-1].content)
            reply = calls(
                "save_learnable_traces",
                {
                    "active_agent": "a",
                    "success_trace": True,
                    "title": f"lesson {len(self.asked)}",
                    "description": "d",
                    "content": "c",
                    "avoid": None,
                    "prefer": None,
                },
            )
        else:
            reply = AIMessage(content="saved a lesson")
        return ChatResult(generations=[ChatGeneration(message=reply)])


@pytest.fixture
def specialists(tmp_path, monkeypatch):
    from src.agents.content_production import utils as content_utils
    from src.agents.content_production.specialists.content_strategist_agent import (
        agent as strategist,
    )
    from src.agents.content_production.specialists.sm_writer_agent import (
        agent as writer,
    )

    made = Specialists(tmp_path)
    content = made.content_saver()
    monkeypatch.setattr(content_utils, "checkpointer", content)
    monkeypatch.setattr(strategist, "content_strategist_agent", made.agent(content))
    monkeypatch.setattr(writer, "sm_content_writer_agent", made.agent(content))
    yield made
    if content.is_setup:
        loop.run(content.conn.close())
    loop.shutdown()


@pytest.fixture
def auditor(monkeypatch):
    from src.auditor import agent as auditor_module
    from src.auditor.state import AuditorState

    model = Auditor(messages=iter(()), asked=[])
    memory = InMemoryStore()
    monkeypatch.setattr(
        auditor_module,
        "auditor_agent",
        create_agent(
            model=model,
            tools=auditor_module.all_tools,
            state_schema=AuditorState,
            store=memory,
        ),
    )
    model.memory = memory
    return model


def audit_jobs() -> list[dict]:
    return [job for job in reversed(store.list_jobs()) if job["kind"] == "audit"]


@pytest.mark.parametrize("path", [CONTENT, WRITER])
def test_each_piece_of_work_is_audited_once(chat, specialists, auditor, path):
    specialists.work(chat, path, "tides")

    audits.sweep()
    used(chat, minutes_ago=30)  # used again, but the specialist did nothing new
    set_last_run(chat, minutes_ago=40)
    audits.sweep()

    (asked,) = auditor.asked
    assert (
        "'args': {'topic': 'tides'}" in asked
        and "facts about tides" in asked
        and "done with tides" in asked
    )
    assert len(auditor.memory.search(("content_production", "zoe", "auditing"))) == 1
    (job,) = audit_jobs()
    assert (job["status"], job["error"]) == ("done", None)
    assert "saved a lesson" in job["result"]

    # New work is audited without the old, even after the old messages were dropped.
    specialists.work(chat, path, "whales", forget=True)
    set_last_run(chat, minutes_ago=40)
    audits.sweep()

    assert len(auditor.asked) == 2
    assert "facts about whales" in auditor.asked[1]
    assert "tides" not in auditor.asked[1]


def test_a_chat_not_used_since_its_last_audit_is_left_alone(chat, specialists, auditor):
    set_last_run(chat, minutes_ago=40)  # last used an hour ago
    specialists.work(chat, CONTENT, "tides")

    audits.sweep()
    assert auditor.asked == []

    used(chat, minutes_ago=30)
    audits.sweep()
    assert len(auditor.asked) == 1


def test_a_chat_without_specialist_work_costs_nothing_and_is_not_checked_again(
    chat, specialists, auditor
):
    audits.sweep()

    assert auditor.asked == []
    assert audit_jobs() == []
    assert store.list_audits()[0]["last_run_at"] is not None


def test_a_chat_without_a_persona_stays_due(chat):
    waiting = new_chat(None)

    audits.sweep()

    assert {a["chat_id"]: a["last_run_at"] for a in store.list_audits()}[
        waiting["id"]
    ] is None


def test_a_message_during_an_audit_is_accepted_and_stops_it(chat, specialists, auditor):
    specialists.work(chat, CONTENT, "tides")
    specialists.work(chat, WRITER, "whales")
    accepted = []

    def user_writes(_):
        accepted.append(store.try_acquire_lease(chat["thread_id"], f"api:{chat['id']}"))

    auditor.before = user_writes
    audits.sweep()

    assert accepted == [True]
    assert (
        len(auditor.asked) == 1
    )  # the one in progress finished, the other did not start
    assert "tides" in auditor.asked[0]

    store.release_lease(chat["thread_id"], f"api:{chat['id']}")
    auditor.before = None
    audits.sweep()

    assert len(auditor.asked) == 2
    assert "whales" in auditor.asked[1]


def test_a_failed_audit_does_not_stop_the_others_and_is_retried_later(
    chat, specialists, auditor
):
    specialists.work(chat, CONTENT, "tides")
    specialists.work(chat, WRITER, "whales")

    def fail_on_tides(asked):
        if "tides" in asked:
            raise RuntimeError("model down")

    auditor.before = fail_on_tides
    audits.sweep()
    audits.sweep()  # too early for a retry

    assert len(auditor.asked) == 2
    (job,) = audit_jobs()
    assert job["status"] == "failed" and "model down" in job["error"]

    auditor.before = None
    with store.connect() as conn:
        conn.execute(
            "UPDATE jobs SET created_at = ?",
            ((datetime.now(UTC) - timedelta(hours=13)).isoformat(),),
        )
    audits.sweep()

    assert len(auditor.asked) == 3
    assert "tides" in auditor.asked[2]


def test_only_one_sweep_runs_at_a_time(chat, specialists, auditor):
    specialists.work(chat, CONTENT, "tides")
    auditor.before = lambda _: (
        audits.sweep()
    )  # the next one starts while this one works

    audits.sweep()

    assert len(auditor.asked) == 1


def test_an_interrupted_audit_is_not_delivered_to_the_chat(chat, monkeypatch):
    job_id = store.create_job("audit", {"chat_id": chat["id"]}, chat["thread_id"])
    store.set_job_running(job_id)
    delivered = []
    monkeypatch.setattr(
        tasks.deliver_result, "schedule", lambda args, delay: delivered.append(args[0])
    )
    video = store.create_job("video_creator", {}, chat["thread_id"])
    store.set_job_running(video)

    tasks.recover_interrupted()

    assert store.get_job(job_id)["status"] == "failed"
    assert delivered == [video]


def test_the_auditor_can_list_the_skills_of_a_specialist(tmp_path, monkeypatch):
    from src.auditor import agent as auditor_module
    from src.auditor.state import AuditorState

    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "src/agents/persona_identity/specialists/backstory_agent/skills"
    folder.mkdir(parents=True)
    (folder / "HOOKS.md").write_text(
        "---\nname: HOOKS\ndescription: d\n---\nVary the hook.", encoding="utf-8"
    )
    monkeypatch.setattr(
        auditor_module,
        "auditor_agent",
        create_agent(
            model=scripted(
                calls("read_existing_skills", {"agent_name": "backstory_agent"}),
                calls(
                    "read_existing_skills",
                    {"agent_name": "backstory_agent", "skill_name": "HOOKS"},
                ),
                AIMessage(content="nothing new"),
            ),
            tools=auditor_module.all_tools,
            state_schema=AuditorState,
            store=InMemoryStore(),
        ),
    )

    assert (
        auditor_module.audit_traces(
            "backstory_agent", "persona_identity", "zoe", [{"step": 1}]
        )
        == "nothing new"
    )
