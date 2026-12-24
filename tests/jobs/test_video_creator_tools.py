import json
from types import SimpleNamespace

from langchain.agents import create_agent
from langchain_core.messages import AIMessage

from src.agents.content_production.specialists.sm_writer_agent.video_creator_agent import (
    tools as video_tools,
)
from src.agents.content_production.specialists.sm_writer_agent.video_creator_agent.state import (
    CreatorAgentState,
)
from tests.fakes import scripted


def test_two_sandbox_tools_in_one_step_do_not_crash_the_run(monkeypatch):
    sandbox = SimpleNamespace(
        sandbox_id="s", files=SimpleNamespace(read=lambda path, format: path.encode())
    )
    monkeypatch.setattr(video_tools, "_open_sandbox", lambda runtime: sandbox)
    both = AIMessage(
        content="",
        tool_calls=[
            {"name": "read_file", "args": {"path": "a"}, "id": "1"},
            {"name": "read_file", "args": {"path": "b"}, "id": "2"},
        ],
    )
    agent = create_agent(
        scripted(both, AIMessage(content="done")),
        tools=[video_tools.VideoCreatorTools.read_file],
        state_schema=CreatorAgentState,
    )

    result = agent.invoke(
        {"messages": "go", "influencer_name": "zoe", "sandbox_id": "s"}
    )

    assert [m.content for m in result["messages"] if m.type == "tool"] == ["a", "b"]


def test_read_file_does_not_return_media_as_text(monkeypatch):
    sandbox = SimpleNamespace(
        sandbox_id="s",
        files=SimpleNamespace(read=lambda path, format: b"\xff\xd8\xff\xe1\x00\x10"),
    )
    monkeypatch.setattr(video_tools, "_open_sandbox", lambda runtime: sandbox)
    runtime = SimpleNamespace(state={"sandbox_id": "s"}, tool_call_id="1")

    command = video_tools.VideoCreatorTools.read_file.func("media/photo.jpg", runtime)

    assert "binary file" in command.update["messages"][0].content


def test_a_failed_check_tells_the_model_why():
    missing = {
        "severity": "error",
        "code": "missing_local_asset",
        "message": "media/a.jpg not found",
        "fixHint": "Add it.",
    }
    output = {
        "ok": False,
        "lint": {"findings": [missing]},
        "runtime": {
            "findings": [
                missing,
                {
                    "severity": "error",
                    "code": "page_error",
                    "message": "boom",
                    "line": 3,
                },
            ]
        },
        "layout": {
            "findings": [
                {
                    "severity": "warning",
                    "code": "sweep_static",
                    "message": "nothing moved",
                }
            ]
        },
    }

    text = video_tools._stage_error(
        "check", SimpleNamespace(stdout=json.dumps(output), stderr="", exit_code=1)
    )

    assert text.count("missing_local_asset: media/a.jpg not found Fix: Add it.") == 1
    assert "page_error (line 3): boom" in text
    assert "sweep_static" not in text
