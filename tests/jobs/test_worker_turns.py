"""The worker running the orchestrator for real: a real agent over the real
SQLite checkpointer, with only the model scripted."""

import sys

import pytest
from langchain.agents import create_agent
from langchain.tools import tool
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from src.api import chat, db
from src.jobs import loop, store, tasks
from src.orchestration import agent as orchestration_agent
from src.orchestration import utils as orchestration_utils
from src.orchestration.state import OrchestratorState
from tests.fakes import calls, scripted

DAILY = {"frequency": "daily", "time": "09:00", "day": None, "timezone": "UTC"}


@pytest.fixture
def app_state(tmp_path, monkeypatch):
    """A web app database with one chat, and a checkpoint database, in tmp_path."""
    monkeypatch.chdir(tmp_path)  # the checkpointer opens ./checkpoints/orchestration.db
    (tmp_path / "checkpoints").mkdir()
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "web_app.db")
    monkeypatch.setattr(db, "INFLUENCERS_DIR", tmp_path / "influencers")
    db.init_db()
    influencer = db.create_influencer("Zoe", "")
    db.link_influencer(influencer["id"], "zoe")
    yield db.create_chat(influencer["id"])
    loop = sys.modules.get("src.jobs.loop")
    if loop is not None:
        loop.shutdown()


def use_orchestrator(monkeypatch, *replies: str) -> None:
    model = scripted(*(AIMessage(content=reply) for reply in replies))

    async def build():
        return create_agent(
            model=model,
            tools=[],
            state_schema=OrchestratorState,
            checkpointer=await orchestration_utils.get_checkpointer(),
        )

    monkeypatch.setattr(orchestration_agent, "build_orchestrator", build)
    monkeypatch.setattr(orchestration_agent, "orchestrator_agent", None)


def finished_job(chat_row: dict, result: str) -> int:
    job_id = store.create_job("video_creator", {"goal": "g"}, chat_row["thread_id"])
    store.finish_job(job_id, "done", result=result)
    return job_id


def shown(chat_row: dict, checkpointed: list | None = None) -> list[tuple[str, str]]:
    items = chat._chat_transcript(checkpointed or [], db.list_turns(chat_row["id"]))
    return [(item["role"], item["content"]) for item in items]


def test_second_delivery_still_works(app_state, monkeypatch):
    use_orchestrator(monkeypatch, "first video is ready", "second video is ready")
    first, second = finished_job(app_state, "url-1"), finished_job(app_state, "url-2")

    tasks._deliver_result_job(first)
    tasks._deliver_result_job(second)

    assert store.get_job(first)["delivered"] == 1
    assert store.get_job(second)["delivered"] == 1


def test_delivered_reply_shows_after_earlier_chat_turns(app_state, monkeypatch):
    use_orchestrator(monkeypatch, "your video is ready")
    # A turn the user already had in the web app.
    turn_id = db.start_turn(app_state["id"], "make me a video")
    db.set_turn_start(turn_id, 0)
    db.record_turn_event(
        turn_id, {"type": "message", "role": "assistant", "content": "started"}
    )
    db.record_turn_event(turn_id, {"type": "done"})

    tasks._deliver_result_job(finished_job(app_state, "url"))

    # The reply is there, and the automated message is not shown as the user's.
    assert shown(app_state) == [
        ("user", "make me a video"),
        ("assistant", "started"),
        ("assistant", "your video is ready"),
    ]


def test_routine_reply_shows_in_the_chat(app_state, monkeypatch):
    use_orchestrator(monkeypatch, "posted today's photo")
    routine_id = store.create_routine(
        app_state["influencer_id"], "post", DAILY, "2999-01-01T00:00:00+00:00"
    )
    job_id = store.create_job(
        "routine_turn",
        {"routine_id": routine_id, "chat_id": app_state["id"], "instruction": "post"},
        app_state["thread_id"],
    )

    tasks._run_routine_turn_job(job_id)

    assert store.get_job(job_id)["status"] == "done"
    assert shown(app_state) == [("assistant", "posted today's photo")]


def test_a_chat_log_failure_does_not_repeat_the_run(app_state, monkeypatch):
    use_orchestrator(monkeypatch, "done")

    def broken(*args):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(db, "record_background_turn", broken)
    job_id = finished_job(app_state, "url")

    tasks._deliver_result_job(job_id)

    assert store.get_job(job_id)["delivered"] == 1


def use_agent(monkeypatch, replies, tools=()):
    """An orchestrator whose model follows `replies`; an exception among them is raised."""
    queue = iter(replies)

    class Model(type(scripted())):
        def _generate(self, *args, **kwargs):
            reply = next(queue)
            if isinstance(reply, Exception):
                raise reply
            return ChatResult(generations=[ChatGeneration(message=reply)])

    async def build():
        return create_agent(
            model=Model(messages=iter(())),
            tools=list(tools),
            state_schema=OrchestratorState,
            checkpointer=await orchestration_utils.get_checkpointer(),
        )

    monkeypatch.setattr(orchestration_agent, "build_orchestrator", build)
    monkeypatch.setattr(orchestration_agent, "orchestrator_agent", None)


def thread_messages(chat_row: dict) -> list:
    async def read():
        agent = await orchestration_agent.get_orchestrator_agent()
        snapshot = await agent.aget_state(
            {"configurable": {"thread_id": chat_row["thread_id"]}}
        )
        return snapshot.values["messages"]

    return loop.run(read())


def test_a_run_that_already_acted_is_not_repeated(app_state, monkeypatch):
    published = []

    @tool
    def publish() -> str:
        """Publish the post."""
        published.append(1)
        return "published"

    use_agent(
        monkeypatch,
        [calls("publish", {}), RuntimeError("model down"), calls("publish", {})],
        [publish],
    )
    rescheduled = []
    monkeypatch.setattr(
        tasks.deliver_result, "schedule", lambda *a, **k: rescheduled.append(a)
    )
    job_id = finished_job(app_state, "url")

    tasks._deliver_result_job(job_id)
    tasks._deliver_result_job(job_id)

    assert published == [1]
    assert rescheduled == []
    assert store.get_job(job_id)["delivered"] == 1
    assert "not retried" in store.get_job(job_id)["error"]
    items = chat._chat_transcript([], db.list_turns(app_state["id"]))
    assert [item["type"] for item in items] == ["tool_call", "error"]


def test_a_run_that_did_nothing_is_retried_without_repeating_the_message(
    app_state, monkeypatch
):
    use_agent(monkeypatch, [RuntimeError("model down"), AIMessage(content="ready")])
    monkeypatch.setattr(tasks.deliver_result, "schedule", lambda *a, **k: None)
    job_id = finished_job(app_state, "url")

    tasks._deliver_result_job(job_id)
    assert store.get_job(job_id)["delivered"] == 0
    tasks._deliver_result_job(job_id)

    assert store.get_job(job_id)["delivered"] == 1
    assert sum(isinstance(m, HumanMessage) for m in thread_messages(app_state)) == 1
    assert shown(app_state) == [("assistant", "ready")]


def test_an_interrupted_routine_is_reported_not_sent_again(app_state, monkeypatch):
    use_agent(monkeypatch, [AssertionError("the orchestrator must not be called")])
    monkeypatch.setattr(tasks.deliver_result, "schedule", lambda *a, **k: None)
    job_id = store.create_job("routine_turn", {"routine_id": 1}, app_state["thread_id"])
    store.set_job_running(job_id)

    tasks.recover_interrupted()
    tasks._deliver_result_job(job_id)

    assert store.get_job(job_id)["delivered"] == 1
    items = chat._chat_transcript([], db.list_turns(app_state["id"]))
    assert items == [{"type": "error", "message": tasks.ROUTINE_INTERRUPTED_MESSAGE}]


def test_replaying_a_logged_run_does_not_show_it_twice(app_state, monkeypatch):
    use_orchestrator(monkeypatch, "ready")
    job_id = finished_job(app_state, "url")
    tasks._deliver_result_job(job_id)
    with store.connect() as conn:  # as if the worker stopped before marking it
        conn.execute("UPDATE jobs SET delivered = 0 WHERE id = ?", (job_id,))

    tasks._deliver_result_job(job_id)

    assert shown(app_state) == [("assistant", "ready")]


def routine_job(chat_row: dict) -> int:
    routine_id = store.create_routine(
        chat_row["influencer_id"], "post", DAILY, "2999-01-01T00:00:00+00:00"
    )
    payload = {
        "routine_id": routine_id,
        "chat_id": chat_row["id"],
        "instruction": "post",
    }
    return store.create_job("routine_turn", payload, chat_row["thread_id"])


@pytest.mark.parametrize(
    "written, voice",
    [
        ("- **Selected voice:** Leda", "Leda"),
        ("- Selected voice: kore (warm and unhurried)", "Kore"),
        ("- Selected voice: {one of VOICE_NAMES}", None),
        ("- Selected voice: a warm one", None),
    ],
)
def test_the_voice_is_read_from_the_persona_file(app_state, written, voice):
    (db.INFLUENCERS_DIR / "zoe").mkdir(parents=True)
    (db.INFLUENCERS_DIR / "zoe" / "PERSONALITY.md").write_text(
        f"## 6. Voice Profile\n{written}\n", encoding="utf-8"
    )

    assert db.persona_voice("zoe") == voice


def test_a_routine_on_a_chat_without_messages_knows_the_influencer(
    app_state, monkeypatch
):
    use_orchestrator(monkeypatch, "posted")
    # The persona was made in another chat, so only her files say which voice is hers.
    (db.INFLUENCERS_DIR / "zoe").mkdir(parents=True)
    (db.INFLUENCERS_DIR / "zoe" / "PERSONALITY.md").write_text(
        "- **Selected voice:** Leda\n", encoding="utf-8"
    )

    tasks._run_routine_turn_job(routine_job(app_state))

    async def read():
        agent = await orchestration_agent.get_orchestrator_agent()
        return (
            await agent.aget_state(
                {"configurable": {"thread_id": app_state["thread_id"]}}
            )
        ).values

    values = loop.run(read())
    assert (values["influencer_name"], values["voice_name"]) == ("zoe", "Leda")
    assert values["messages"][0].content.startswith(
        "[Active influencer: zoe]\n\n[Scheduled routine #"
    )
    assert shown(app_state) == [("assistant", "posted")]


def test_a_failed_routine_run_says_so_in_its_chat(app_state, monkeypatch):
    use_agent(monkeypatch, [RuntimeError("model down")])
    job_id = routine_job(app_state)

    tasks._run_routine_turn_job(job_id)

    assert store.get_job(job_id)["status"] == "failed"
    items = chat._chat_transcript([], db.list_turns(app_state["id"]))
    assert items == [{"type": "error", "message": tasks.ROUTINE_FAILED_MESSAGE}]


def test_a_routine_without_a_persona_is_skipped(app_state, monkeypatch):
    use_agent(monkeypatch, [AssertionError("the orchestrator must not be called")])
    chat_row = db.create_chat(db.create_influencer("New", "")["id"])
    job_id = routine_job(chat_row)

    tasks._run_routine_turn_job(job_id)

    assert store.get_job(job_id)["result"] == "skipped: no influencer persona"
    items = chat._chat_transcript([], db.list_turns(chat_row["id"]))
    assert items == [{"type": "error", "message": tasks.ROUTINE_NO_PERSONA_MESSAGE}]
