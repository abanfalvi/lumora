"""What gets written to the usage log, and by whom."""

import json
from types import SimpleNamespace

from langchain.agents import create_agent
from langchain.tools import tool
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from src import usage


class FakeModel(GenericFakeChatModel):
    def bind_tools(self, *args, **kwargs):
        return self


def model(*messages):
    return FakeModel(messages=iter(messages))


def priced(cost, content="ok", **kwargs):
    return AIMessage(
        content=content,
        response_metadata={"cost": cost, "model_name": "some/model"},
        usage_metadata={"input_tokens": 10, "output_tokens": 2, "total_tokens": 12},
        **kwargs,
    )


def records(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_a_call_outside_any_agent_is_recorded(usage_log):
    model(priced(0.25)).invoke("hi")

    [record] = records(usage_log)
    assert (
        record["model"],
        record["cost"],
        record["input_tokens"],
        record["output_tokens"],
    ) == ("some/model", 0.25, 10, 2)
    assert record["agent"] is None


def test_nested_agents_are_attributed_to_themselves_and_the_conversation(usage_log):
    writer = create_agent(model(priced(0.5)), tools=[], name="sm_content_writer_agent")

    @tool
    def delegate() -> str:
        "Delegate."
        return writer.invoke(
            {"messages": "go"}, config={"configurable": {"thread_id": "chat:writer"}}
        )["messages"][-1].content

    call = AIMessage(
        content="", tool_calls=[{"name": "delegate", "args": {}, "id": "1"}]
    )
    manager = create_agent(
        model(call, priced(0.1)), tools=[delegate], name="content_manager"
    )
    manager.invoke({"messages": "go"}, config={"configurable": {"thread_id": "chat"}})

    assert [
        (r["agent"], r["department"], r["thread_id"]) for r in records(usage_log)
    ] == [
        ("content_manager", "content_production", "chat"),
        ("sm_content_writer_agent", "content_production", "chat"),
        ("content_manager", "content_production", "chat"),
    ]


def test_an_sdk_call_is_recorded_with_its_price(usage_log):
    response = SimpleNamespace(
        usage=SimpleNamespace(cost=0.04, prompt_tokens=7, completion_tokens=0)
    )

    assert (
        usage.tracked_call("image.generate", "img/model", lambda: response) is response
    )

    [record] = records(usage_log)
    assert (record["model"], record["cost"], record["input_tokens"]) == (
        "img/model",
        0.04,
        7,
    )


def test_speech_is_priced_by_looking_its_generation_up(usage_log, monkeypatch):
    submitted = []
    monkeypatch.setattr(
        usage, "_lookups", SimpleNamespace(submit=lambda *args: submitted.append(args))
    )

    usage.record_response(
        "tts/model", SimpleNamespace(headers={"x-generation-id": "gen-1"})
    )

    [(job, _metadata, model_name, generation_id)] = submitted
    assert (job, model_name, generation_id) == (
        usage._look_up_cost,
        "tts/model",
        "gen-1",
    )
