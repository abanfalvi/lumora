"""A queued webhook event handled by the real engagement agent: its middleware and
checkpointing run as in the worker. Only the model and Meta's API are faked."""

import httpx
import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.sqlite import SqliteSaver

from src.agents.engagement_community.comments_management import guardrails
from src.agents.engagement_community.comments_management.specialist_agent import (
    response_engagement_agent,
)
from src.jobs import store, tasks
from src.models import GroupChatModel
from tests.fakes import calls, scripted


@pytest.fixture
def agent_env(tmp_path, monkeypatch):
    monkeypatch.setenv("LUMORA_INFLUENCERS_DIR", str(tmp_path / "influencers"))
    monkeypatch.setenv("ZOE_INSTAGRAM_ACCESS_TOKEN", "token")
    monkeypatch.setenv("ZOE_INSTAGRAM_USER_ID", "1")
    monkeypatch.setattr(guardrails, "_passes_moderation", lambda text: True)
    monkeypatch.setattr(
        tasks, "process_engagement_event", None
    )  # each test drives its own retries
    with SqliteSaver.from_conn_string(str(tmp_path / "engagement.db")) as saver:
        monkeypatch.setattr(response_engagement_agent, "checkpointer", saver)
        yield


@pytest.fixture
def posted(monkeypatch):
    replies = []

    def post(url, data):
        replies.append(data["message"])
        return httpx.Response(200, json={"id": "r1"})

    monkeypatch.setattr(httpx, "post", post)
    return replies


def use_model(monkeypatch, *messages: AIMessage) -> None:
    model = scripted(*messages)
    monkeypatch.setattr(
        GroupChatModel, "bind_tools", lambda self, tools, **kwargs: self
    )
    monkeypatch.setattr(
        GroupChatModel,
        "_generate",
        lambda self, *args, **kwargs: model._generate(*args, **kwargs),
    )


def make_job() -> int:
    payload = {
        "influencer_name": "zoe",
        "platform": "instagram",
        "field": "comments",
        "change": {"field": "comments", "value": {"id": "c1", "text": "hi"}},
        "event_key": "instagram:c1",
        "thread_id": "webhook:zoe:comments:instagram:c1",
    }
    return store.create_job("engagement_event", payload, payload["thread_id"])


REPLY = calls(
    "reply_to_comment",
    {"comment_id": "c1", "message": "hello!", "platform": "instagram"},
)


def test_an_event_is_answered_by_the_real_agent(agent_env, posted, monkeypatch):
    use_model(monkeypatch, REPLY, AIMessage(content="Replied."))
    job_id = make_job()

    tasks._run_engagement_event_job(job_id)

    assert store.get_job(job_id)["status"] == "done"
    assert posted == ["hello!"]


def test_a_failed_read_does_not_lose_the_event(agent_env, posted, monkeypatch):
    class Retries:
        def schedule(self, args, delay):
            pass

    monkeypatch.setattr(tasks, "process_engagement_event", Retries())
    responses = iter(
        [
            httpx.Response(500, json={"error": "down"}),
            httpx.Response(200, json={"data": []}),
        ]
    )
    monkeypatch.setattr(httpx, "get", lambda url, params: next(responses))
    read = calls("get_comments", {"media_id": "m1", "platform": "instagram"})
    use_model(monkeypatch, read, REPLY, AIMessage(content="Replied."))
    job_id = make_job()

    tasks._run_engagement_event_job(job_id)
    assert store.get_job(job_id)["status"] == "failed"
    tasks._run_engagement_event_job(job_id)

    assert store.get_job(job_id)["status"] == "done"
    assert posted == ["hello!"]
