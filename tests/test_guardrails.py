"""The checks that send an agent back stop after a few attempts, and say what happened."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from src.agents.content_production.blocked import set_block
from src.agents.content_production.manager.guardrails import make_refuse_blocked_posts
from src.agents.content_production.manager.tools import ManagerTools
from src.agents.content_production.specialists.sm_writer_agent import guardrails
from src.agents.content_production.specialists.sm_writer_agent.state import (
    ContentCreatorState,
)
from src.agents.content_production.specialists.sm_writer_agent.tools import AgentTools
from src.agents.persona_identity.utils import verify_artifact
from src.agents.send_backs import MAX_SEND_BACKS, SendBackState, reset_send_backs


class Judge:
    """Stands in for the OpenRouter client that the safety check asks."""

    def __init__(self, safe=True, answer=None):
        self.answer = answer or SimpleNamespace(
            type="noul", noul=0.03 if safe else 0.97
        )
        self.requests = []
        self.alpha = SimpleNamespace(decisions=SimpleNamespace(create=self.create))

    def __call__(self, **credentials):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def create(self, **request):
        self.requests.append(request)
        usage = SimpleNamespace(input_tokens=120, output_tokens=0, cost=0.00001)
        return SimpleNamespace(answers={"violation": self.answer}, usage=usage)


class BrokenJudge(Judge):
    def create(self, **request):
        raise TimeoutError("judge is down")


def writer(*replies):
    model = GenericFakeChatModel(messages=iter(AIMessage(content=r) for r in replies))
    return create_agent(
        model,
        tools=[],
        state_schema=ContentCreatorState,
        middleware=[
            reset_send_backs,
            guardrails.open_review,
            guardrails.close_review,
            guardrails.safe_output_guardrail,
        ],
    )


def calendar_entry():
    return json.loads(CALENDAR.read_text(encoding="utf-8"))["2026-01-01"][0]


def add_asset(url):
    calendar = json.loads(CALENDAR.read_text(encoding="utf-8"))
    calendar["2026-01-01"][0]["asset_links"] = [url]
    CALENDAR.write_text(json.dumps(calendar), encoding="utf-8")


def publish(args):
    async def buffer(request):
        return "sent"

    request = SimpleNamespace(
        tool_call={"name": "create_post", "args": args, "id": "1"},
        state={"influencer_name": "ada"},
    )
    return asyncio.run(make_refuse_blocked_posts().awrap_tool_call(request, buffer))


CALENDAR = Path("src/influencers/ada/CALENDAR.json")


@pytest.fixture()
def post(tmp_path, monkeypatch):
    """A calendar entry with a generated image, as the writer's state."""
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "src" / "influencers" / "ada"
    folder.mkdir(parents=True)
    (folder / "CALENDAR.json").write_text(
        json.dumps({"2026-01-01": [{"id": "p1", "caption": "hello"}]}), encoding="utf-8"
    )
    return {
        "messages": "make the post",
        "influencer_name": "ada",
        "content_id": "p1",
        "img_url": ["https://example.com/a.jpg"],
    }


def test_content_that_keeps_failing_ends_blocked(post, monkeypatch):
    judge = Judge(safe=False)
    monkeypatch.setattr(guardrails, "OpenRouter", judge)

    result = writer(*["draft"] * (MAX_SEND_BACKS + 1)).invoke(post)

    assert result["messages"][-1].content.startswith("BLOCKED, do not publish")
    assert len(judge.requests) == MAX_SEND_BACKS + 1


def test_safe_content_is_left_alone(post, monkeypatch):
    monkeypatch.setattr(guardrails, "OpenRouter", Judge(safe=True))

    result = writer("done").invoke(post)

    assert result["messages"][-1].content == "done"


def test_the_safety_check_asks_a_noul_question_about_the_caption_and_media(
    post, monkeypatch, usage_log
):
    judge = Judge(safe=True)
    monkeypatch.setattr(guardrails, "OpenRouter", judge)

    writer("done").invoke(post)

    [request] = judge.requests
    assert request["model"] == "heygen/heygen-decision-1-turbo"
    assert request["state"] == [
        "Caption: hello",
        {"type": "image_url", "image_url": {"url": "https://example.com/a.jpg"}},
    ]
    assert request["questions"]["violation"]["type"] == "noul"
    logged = [
        json.loads(line) for line in usage_log.read_text(encoding="utf-8").splitlines()
    ]
    assert [
        (row["input_tokens"], row["cost"])
        for row in logged
        if row["model"] == request["model"]
    ] == [(120, 0.00001)]


def test_a_refusal_to_decide_blocks_the_post(post, monkeypatch):
    monkeypatch.setattr(
        guardrails, "OpenRouter", Judge(answer=SimpleNamespace(type="refusal"))
    )

    writer("done").invoke(post)

    assert list(calendar_entry()["blocked_by"]) == ["safety"]


def test_a_judge_that_cannot_answer_blocks_the_post_without_a_revision(
    post, monkeypatch, caplog
):
    monkeypatch.setattr(guardrails, "OpenRouter", BrokenJudge())

    result = writer("done").invoke(post)  # a single reply: no revision is asked for

    assert result["messages"][-1].content.startswith(
        "BLOCKED, do not publish. The safety check could not run"
    )
    assert list(calendar_entry()["blocked_by"]) == ["safety"]
    assert "did not run" in caplog.text


def test_the_block_is_lifted_once_the_check_passes(post, monkeypatch):
    monkeypatch.setattr(guardrails, "OpenRouter", BrokenJudge())
    writer("done").invoke(post)
    monkeypatch.setattr(guardrails, "OpenRouter", Judge(safe=True))

    writer("done").invoke(post)

    assert "blocked_by" not in calendar_entry()


def test_a_run_without_media_keeps_the_media_block(post, monkeypatch):
    monkeypatch.setattr(guardrails, "OpenRouter", BrokenJudge())
    writer("done").invoke(post)

    writer("done").invoke({k: v for k, v in post.items() if k != "img_url"})

    assert list(calendar_entry()["blocked_by"]) == ["safety"]


def test_a_crashed_run_leaves_the_post_blocked(post, monkeypatch):
    monkeypatch.setattr(guardrails, "OpenRouter", Judge(safe=True))

    with pytest.raises(Exception):
        writer().invoke(post)  # the model has nothing to say and raises

    assert list(calendar_entry()["blocked_by"]) == ["review"]


@pytest.mark.parametrize(
    "args",
    [
        {"input": {"media": [{"url": "https://example.com/a.jpg"}]}},
        {"text": "hello"},
    ],
)
def test_the_manager_cannot_publish_a_blocked_post(post, args):
    set_block("ada", "p1", "safety", "The check could not run.")
    add_asset("https://example.com/a.jpg")

    result = publish(args)

    assert result.status == "error" and "BLOCKED" in result.content


def test_the_manager_can_publish_a_post_that_passed(post):
    add_asset("https://example.com/a.jpg")

    assert publish({"text": "hello"}) == "sent"


def test_a_blocked_post_cannot_be_marked_posted(post):
    set_block("ada", "p1", "safety", "The check could not run.")
    runtime = SimpleNamespace(state={"influencer_name": "ada"}, tool_call_id="1")

    result = ManagerTools.mark_posted.func(
        content_id="p1", date="2026-01-01", runtime=runtime
    )

    assert "not marked POSTED" in result.update["messages"][0].content
    assert calendar_entry().get("status") != "POSTED"


def test_a_specialist_that_never_writes_its_file_fails_clearly(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    model = GenericFakeChatModel(
        messages=iter(AIMessage(content="done") for _ in range(MAX_SEND_BACKS + 1))
    )
    agent = create_agent(
        model, tools=[], state_schema=SendBackState, middleware=[verify_artifact]
    )

    with pytest.raises(RuntimeError, match="still not written"):
        agent.invoke({"messages": [HumanMessage("go")]})


def test_compaction_refuses_to_run_beside_other_tool_calls():
    calls = [
        {"name": "compress_context", "args": {}, "id": "1"},
        {"name": "read_captions", "args": {}, "id": "2"},
    ]
    history = [HumanMessage("x")] * 20 + [AIMessage(content="", tool_calls=calls)]
    runtime = type(
        "Runtime", (), {"state": {"messages": history}, "tool_call_id": "1"}
    )()

    result = AgentTools.compress_context.func(runtime=runtime)

    [message] = result.update["messages"]
    assert isinstance(message, ToolMessage) and "on its own" in message.content
