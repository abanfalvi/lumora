"""Stopping a turn: its worker threads give up, and its chat can go on."""

import asyncio
import threading

import pytest
from langchain.agents import create_agent
from langchain.tools import tool
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from src.agents.turn_guard import TurnGuard
from src.api import turns
from src.cancellation import TurnStopped, listen_to, raise_if_stopped
from src.usage import tracked_call


class RecordingModel(GenericFakeChatModel):
    seen: list = []

    def bind_tools(self, *args, **kwargs):
        return self

    def _generate(self, messages, *args, **kwargs):
        self.seen.append(list(messages))
        return super()._generate(messages, *args, **kwargs)


def _call(name, id):
    return AIMessage("", tool_calls=[{"name": name, "args": {}, "id": id}])


def _agent(replies, tools, saver=None):
    model = RecordingModel(messages=iter(replies), seen=[])
    return create_agent(
        model, tools, middleware=[TurnGuard()], checkpointer=saver
    ), model


def test_stop_reaches_nested_work_and_the_chat_goes_on():
    started, release = threading.Event(), threading.Event()
    outcome, ended = [], threading.Event()

    @tool
    def generate_image() -> str:
        "Slow, like the real one."
        started.set()
        release.wait(5)
        return "image"

    specialist, specialist_model = _agent(
        [_call("generate_image", "s1"), AIMessage("never asked for")], [generate_image]
    )

    @tool
    def call_specialist() -> str:
        "Synchronous, so it runs in a worker thread."
        try:
            return specialist.invoke({"messages": "go"})["messages"][-1].content
        except BaseException as error:
            outcome.append(type(error))
            raise
        finally:
            ended.set()

    agent, model = _agent(
        [_call("call_specialist", "a1"), AIMessage("Sure.")],
        [call_specialist],
        InMemorySaver(),
    )
    config = {"configurable": {"thread_id": "t"}}

    async def events():
        async for _ in agent.astream({"messages": "make a post"}, config):
            yield {"type": "step", "name": "x"}

    async def scenario():
        recorded = []
        turns.start(1, events(), recorded.append)
        await asyncio.to_thread(started.wait, 5)
        await turns.stop(1)
        assert [e["type"] for e in recorded[-2:]] == ["error", "done"]
        release.set()
        await asyncio.to_thread(ended.wait, 5)
        return await agent.ainvoke({"messages": "try again"}, config)

    result = asyncio.run(scenario())
    assert outcome == [TurnStopped]
    assert len(specialist_model.seen) == 1  # no model call after the stop
    assert [type(m) for m in model.seen[-1]] == [
        HumanMessage,
        AIMessage,
        ToolMessage,
        HumanMessage,
    ]
    assert model.seen[-1][2].tool_call_id == "a1"
    assert result["messages"][-1].content == "Sure."


def test_only_unanswered_calls_are_repaired():
    both = AIMessage(
        "", tool_calls=[{"name": "t", "args": {}, "id": i} for i in ("1", "2")]
    )
    messages = [
        HumanMessage("a"),
        both,
        ToolMessage("done", tool_call_id="2"),
        HumanMessage("b"),
    ]
    update = TurnGuard().before_agent({"messages": messages}, None)
    assert [
        m.tool_call_id for m in update["messages"] if isinstance(m, ToolMessage)
    ] == ["1", "2"]
    assert TurnGuard().before_agent({"messages": update["messages"][1:]}, None) is None


def test_no_paid_call_starts_after_a_stop():
    stopped = threading.Event()
    paid = []

    def work():
        listen_to(stopped)
        raise_if_stopped()  # nothing yet
        stopped.set()
        tracked_call("image.generate", "model", lambda: paid.append(1))

    async def in_a_context_of_its_own():
        work()

    with pytest.raises(TurnStopped):
        asyncio.run(in_a_context_of_its_own())
    assert paid == []
    raise_if_stopped()  # outside a turn nothing is stopped


def test_an_unexpected_failure_is_logged(caplog):
    async def events():
        yield {"type": "step", "name": "x"}

    def record(event):
        if event["type"] == "step":
            raise RuntimeError("database is locked")

    async def scenario():
        turn = turns.start(1, events(), record)
        return [event async for event in turn.follow()]

    assert asyncio.run(scenario())[-2] == {
        "type": "error",
        "message": turns.FAILED_MESSAGE,
    }
    assert "RuntimeError: database is locked" in caplog.text


def test_a_stopped_persona_run_is_not_taken_for_a_pending_review(monkeypatch):
    """Same shape as the persona workflow: parallel specialists, then a review."""
    from langgraph.graph import END, START, StateGraph
    from langgraph.types import interrupt
    from typing_extensions import TypedDict

    from src.agents.persona_identity import persona_workflow
    from src.orchestration.tools import AgentTools, persona_workflow_config

    class State(TypedDict, total=False):
        prompt: str
        influencer_name: str

    stopped = threading.Event()

    def specialist(state):
        raise_if_stopped()

    builder = StateGraph(State)
    builder.add_node("design", lambda state: {"influencer_name": "mira"})
    builder.add_node("personality", specialist)
    builder.add_node("backstory", specialist)
    builder.add_node("review", lambda state: interrupt("ok?"))
    builder.add_edge(START, "design")
    for name in ("personality", "backstory"):
        builder.add_edge("design", name)
        builder.add_edge(name, "review")
    builder.add_edge("review", END)
    graph = builder.compile(InMemorySaver())
    monkeypatch.setattr(persona_workflow, "persona_gen_workflow", graph)
    config = persona_workflow_config("t")

    async def stopped_run():
        listen_to(stopped)
        stopped.set()
        await asyncio.to_thread(graph.invoke, {"prompt": "x"}, config)

    with pytest.raises(TurnStopped):
        asyncio.run(stopped_run())
    assert graph.get_state(config).next  # what used to read as "a review is pending"

    class Runtime:
        config = {"configurable": {"thread_id": "t"}}
        tool_call_id = "1"
        stream_writer = staticmethod(lambda data: None)

    create = AgentTools.run_persona_creation_workflow.func
    review = AgentTools.submit_persona_review.func
    reply = lambda command: command.update["messages"][0].content
    assert "nothing to resume" in reply(review(approved=True, runtime=Runtime()))
    assert "ready for human review" in reply(create("again", runtime=Runtime()))
    assert "already pending" in reply(create("again", runtime=Runtime()))
