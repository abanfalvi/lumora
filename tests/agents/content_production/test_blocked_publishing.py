"""The real manager and writer graphs, with a fake model and a fake Buffer."""

import asyncio
import json

from langchain.tools import tool
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from src.agents.content_production.manager import agent as manager
from src.agents.content_production.specialists.sm_writer_agent.agent import (
    sm_content_writer_agent,
)


class FakeModel(GenericFakeChatModel):
    def bind_tools(self, *args, **kwargs):
        return self


def test_the_manager_refuses_to_send_a_blocked_post_to_buffer(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "src" / "influencers" / "ada"
    folder.mkdir(parents=True)
    entry = {
        "id": "p1",
        "status": "PLANNED",
        "caption": "hello",
        "asset_links": ["https://example.com/a.jpg"],
        "blocked_by": {"safety": "The safety check could not run."},
    }
    (folder / "CALENDAR.json").write_text(
        json.dumps({"2026-01-01": [entry]}), encoding="utf-8"
    )
    sent = []

    @tool
    def create_post(text: str) -> str:
        "Publish a post."
        sent.append(text)
        return "published"

    async def buffer(provider, credentials, current_credentials=None):
        return [create_post]

    call = AIMessage(
        content="",
        tool_calls=[{"name": "create_post", "args": {"text": "hello"}, "id": "1"}],
    )
    monkeypatch.setattr(manager, "_load_publishing_tools", buffer)
    monkeypatch.setattr(
        manager,
        "content_manager_model",
        FakeModel(messages=iter([call] + [AIMessage("done")] * 5)),
    )
    monkeypatch.setattr(manager, "checkpointer", InMemorySaver())

    async def run():
        agent = await manager.build_content_manager_agent()
        return await agent.ainvoke(
            {"messages": "publish p1", "influencer_name": "ada"},
            config={"configurable": {"thread_id": "t"}},
        )

    result = asyncio.run(run())

    [reply] = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert reply.status == "error" and "BLOCKED" in reply.content
    assert sent == []


def test_the_manager_cannot_publish_to_another_influencers_channel(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    sent = []

    @tool
    def create_post(channelId: str, text: str) -> str:
        "Publish a post."
        sent.append(channelId)
        return "published"

    async def buffer(provider, credentials, current_credentials=None):
        return [create_post]

    calls = [
        AIMessage(
            content="",
            tool_calls=[
                {"name": "create_post", "args": {"channelId": c, "text": "hi"}, "id": c}
            ],
        )
        for c in ("theirs", "mine")
    ]
    monkeypatch.setattr(manager, "_load_publishing_tools", buffer)
    monkeypatch.setattr(
        manager,
        "content_manager_model",
        FakeModel(messages=iter(calls + [AIMessage("done")] * 5)),
    )
    monkeypatch.setattr(manager, "checkpointer", InMemorySaver())
    resolved = manager.ResolvedConnection("buffer", 1, "mine", "Ada", {}, "t")

    async def run():
        agent = await manager.build_content_manager_agent("ada", resolved)
        return await agent.ainvoke(
            {"messages": "publish", "influencer_name": "ada"},
            config={"configurable": {"thread_id": "t"}},
        )

    result = asyncio.run(run())
    replies = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert [r.status for r in replies] == ["error", "success"]
    assert sent == ["mine"]


def test_the_writer_closes_its_review_only_after_every_check():
    edges = {(e.source, e.target) for e in sm_content_writer_agent.get_graph().edges}
    closing = "close_review.after_agent"

    assert (closing, "__end__") in edges
    assert ("safe_output_guardrail.after_agent", closing) in edges
