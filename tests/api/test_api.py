"""The web app's API: influencer projects, chats, avatars, skills, and a chat
turn streamed against a stand-in orchestrator (no models or databases)."""

import asyncio
import json
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage

import src.api.chat as chat_module
import src.api.db as db
import src.api.skills as skills_module
from src.api.main import app

SKILL = """---
name: Hook Variety
description: Vary the opening hook. Use when writing captions.
---

# Hook variety

Check the last three captions before writing a new one.
"""


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "web_app.db")
    monkeypatch.setattr(db, "INFLUENCERS_DIR", tmp_path / "influencers")
    monkeypatch.setattr(skills_module, "SKILLS_ROOT", tmp_path / "agents")
    (tmp_path / "influencers" / "zoe_wanderlyst" / "img").mkdir(parents=True)
    (tmp_path / "influencers" / "zoe_wanderlyst" / "CHARACTER.md").write_text(
        "- Archetype / vibe: sunlit, curious\n", encoding="utf-8"
    )
    with TestClient(app) as test_client:
        yield test_client


class FakeOrchestrator:
    """Replays one turn: a tool call, a progress step, then the reply, and
    reports the persona it 'created' the way the real state does."""

    def __init__(self):
        self.messages = []
        self.state_updates = []

    async def aget_state(self, config):
        return SimpleNamespace(values={"messages": list(self.messages)})

    async def aupdate_state(self, config, values):
        self.state_updates.append(values)

    async def astream(self, payload, config, stream_mode):
        ((_, text),) = payload["messages"]
        self.messages.append(HumanMessage(text))
        self.messages.append(
            AIMessage(
                "",
                tool_calls=[
                    {
                        "name": "run_persona_creation_workflow",
                        "args": {"instruction": "x"},
                        "id": "1",
                    }
                ],
            )
        )
        yield "values", {"messages": list(self.messages)}
        yield "custom", {"step": "call_character_design_agent"}
        self.messages.append(AIMessage("Here is the draft."))
        yield "values", {"messages": list(self.messages), "influencer_name": "mira_sol"}


def _events(response) -> list[dict]:
    return [
        json.loads(line[6:])
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]


def test_existing_persona_folders_become_projects(client):
    (influencer,) = client.get("/api/influencers").json()
    assert influencer["slug"] == "zoe_wanderlyst"
    assert influencer["name"] == "Zoe Wanderlyst"
    assert influencer["blurb"] == "sunlit, curious"
    assert influencer["avatar_url"] is None


def test_avatar_appears_once_a_sample_image_exists(client, tmp_path):
    (tmp_path / "influencers" / "zoe_wanderlyst" / "img" / "sample_1.jpg").write_bytes(
        b"jpeg"
    )
    (influencer,) = client.get("/api/influencers").json()
    assert influencer["avatar_url"].startswith(
        f"/api/influencers/{influencer['id']}/avatar?v="
    )
    assert client.get(influencer["avatar_url"]).content == b"jpeg"


def test_chats_belong_to_an_influencer_and_can_be_deleted(client):
    influencer = client.post(
        "/api/influencers", json={"name": "Mira", "description": "yoga"}
    ).json()
    chat = client.post(f"/api/influencers/{influencer['id']}/chats").json()
    assert [
        c["id"] for c in client.get(f"/api/influencers/{influencer['id']}/chats").json()
    ] == [chat["id"]]
    assert client.delete(f"/api/chats/{chat['id']}").status_code == 204
    assert client.get(f"/api/chats/{chat['id']}").status_code == 404


def test_turn_streams_events_names_the_chat_and_links_the_new_persona(
    client, monkeypatch
):
    fake = FakeOrchestrator()

    async def get_fake():
        return fake

    monkeypatch.setattr(chat_module, "get_orchestrator", get_fake)
    influencer = client.post(
        "/api/influencers", json={"name": "Mira", "description": "yoga [Lisbon]"}
    ).json()
    chat = client.post(f"/api/influencers/{influencer['id']}/chats").json()

    response = client.post(
        f"/api/chats/{chat['id']}/messages",
        json={"content": "Design a yoga influencer"},
    )

    assert [e["type"] for e in _events(response)] == [
        "tool_call",
        "step",
        "influencer_linked",
        "message",
        "done",
    ]
    assert (
        client.get(f"/api/influencers/{influencer['id']}").json()["slug"] == "mira_sol"
    )
    assert (
        client.get(f"/api/chats/{chat['id']}").json()["title"]
        == "Design a yoga influencer"
    )
    # The context prefix reaches the orchestrator but not the transcript.
    assert fake.messages[0].content.startswith(
        "[New influencer project: Mira (no persona exists yet); brief: yoga (Lisbon)]"
    )
    history = client.get(f"/api/chats/{chat['id']}/messages").json()
    assert history[0] == {
        "type": "message",
        "role": "user",
        "content": "Design a yoga influencer",
    }
    assert history[-1] == {
        "type": "message",
        "role": "assistant",
        "content": "Here is the draft.",
    }


def test_linked_influencer_is_set_as_the_active_one(client, monkeypatch):
    fake = FakeOrchestrator()

    async def get_fake():
        return fake

    monkeypatch.setattr(chat_module, "get_orchestrator", get_fake)
    (zoe,) = client.get("/api/influencers").json()
    chat = client.post(f"/api/influencers/{zoe['id']}/chats").json()
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "Plan next week"})
    assert fake.state_updates == [{"influencer_name": "zoe_wanderlyst"}]
    assert fake.messages[0].content.startswith("[Active influencer: zoe_wanderlyst]")


def test_orchestrator_failure_is_reported_in_the_stream(client, monkeypatch):
    async def broken():
        raise RuntimeError("Postgres is down")

    monkeypatch.setattr(chat_module, "get_orchestrator", broken)
    (zoe,) = client.get("/api/influencers").json()
    chat = client.post(f"/api/influencers/{zoe['id']}/chats").json()
    events = _events(
        client.post(f"/api/chats/{chat['id']}/messages", json={"content": "hi"})
    )
    assert events[0]["type"] == "error" and "Postgres is down" in events[0]["message"]
    assert events[-1] == {"type": "done"}


class SlowOrchestrator(FakeOrchestrator):
    """Stops halfway through the turn until it is released."""

    def __init__(self):
        super().__init__()
        self.release = threading.Event()

    async def astream(self, payload, config, stream_mode):
        turn = super().astream(payload, config, stream_mode)
        yield await anext(turn)
        while not self.release.is_set():
            await asyncio.sleep(0.01)
        async for part in turn:
            yield part


@pytest.fixture
def live(client, monkeypatch):
    """A real server, because only a real connection can be dropped halfway."""
    fake = SlowOrchestrator()

    async def get_fake():
        return fake

    monkeypatch.setattr(chat_module, "get_orchestrator", get_fake)
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "the server did not start"
        time.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    (zoe,) = client.get("/api/influencers").json()
    chat = client.post(f"/api/influencers/{zoe['id']}/chats").json()
    with httpx.Client(
        base_url=f"http://127.0.0.1:{port}/api/chats/{chat['id']}", timeout=10
    ) as http:
        yield http, fake
    fake.release.set()
    server.should_exit = True
    thread.join(10)


def _read(lines) -> dict:
    return json.loads(next(line for line in lines if line.startswith("data: "))[6:])


def _leave_after_the_first_event(http) -> None:
    with http.stream(
        "POST", "/messages", json={"content": "Plan next week"}
    ) as response:
        assert _read(response.iter_lines())["type"] == "tool_call"


def test_a_turn_goes_on_after_the_browser_leaves_and_can_be_rejoined(live):
    http, fake = live
    _leave_after_the_first_event(http)

    assert http.post("/messages", json={"content": "Are you there?"}).status_code == 409
    with http.stream("GET", "/stream") as response:
        lines = response.iter_lines()
        assert _read(lines) == {
            "type": "history",
            "items": [{"type": "message", "role": "user", "content": "Plan next week"}],
        }
        assert (
            _read(lines)["type"] == "tool_call"
        )  # replayed, although the first reader already had it
        fake.release.set()
        assert [_read(lines)["type"] for _ in range(3)] == ["step", "message", "done"]

    assert http.get("/stream").status_code == 204
    assert http.get("/messages").json()[-1]["content"] == "Here is the draft."


def test_stop_ends_a_turn_for_whoever_is_watching(live):
    http, _ = live
    _leave_after_the_first_event(http)
    with http.stream("GET", "/stream") as response:
        lines = response.iter_lines()
        assert [_read(lines)["type"] for _ in range(2)] == ["history", "tool_call"]
        assert http.post("/stop").status_code == 204
        assert _read(lines) == {
            "type": "error",
            "message": "Stopped before the orchestrator finished this turn.",
        }
        assert _read(lines) == {"type": "done"}
    assert http.get("/stream").status_code == 204


def _chat_with(client, monkeypatch, fake) -> str:
    """A new chat whose turns run on `fake`. Returns its URL."""

    async def get_fake():
        return fake

    monkeypatch.setattr(chat_module, "get_orchestrator", get_fake)
    (zoe,) = client.get("/api/influencers").json()
    return (
        f"/api/chats/{client.post(f'/api/influencers/{zoe["id"]}/chats').json()['id']}"
    )


def test_progress_and_a_failure_are_still_there_later(client, monkeypatch, caplog):
    class Failing(FakeOrchestrator):
        async def astream(self, payload, config, stream_mode):
            turn = super().astream(payload, config, stream_mode)
            yield await anext(turn)
            yield await anext(turn)
            raise RuntimeError("the model timed out")

    fake = Failing()
    fake.messages = [HumanMessage("from before the log"), AIMessage("An old answer.")]
    chat = _chat_with(client, monkeypatch, fake)
    client.post(f"{chat}/messages", json={"content": "Plan next week"})

    history = client.get(f"{chat}/messages").json()
    assert [row.get("content") or row["type"] for row in history[:-1]] == [
        "from before the log",
        "An old answer.",
        "Plan next week",
        "tool_call",
        "step",
    ]
    assert (
        history[-1]["type"] == "error"
        and "the model timed out" in history[-1]["message"]
    )
    assert "RuntimeError: the model timed out" in caplog.text  # with its traceback


def test_a_turn_cut_off_by_a_restart_says_so(client, monkeypatch):
    chat = _chat_with(client, monkeypatch, FakeOrchestrator())
    turn = db.start_turn(int(chat.rsplit("/", 1)[1]), "Plan next week")
    db.record_turn_event(turn, {"type": "step", "name": "character_design_agent"})

    with TestClient(app) as restarted:
        history = restarted.get(f"{chat}/messages").json()

    assert [row["type"] for row in history] == ["message", "step", "error"]
    assert (
        history[-1]["message"]
        == "The server restarted before the orchestrator finished this turn."
    )


def test_skill_lifecycle(client):
    created = client.post(
        "/api/skills", json={"agent": "sm_writer_agent", "content": SKILL}
    )
    assert created.status_code == 201
    assert created.json()["id"] == "HOOK_VARIETY"

    assert (
        client.post(
            "/api/skills", json={"agent": "sm_writer_agent", "content": SKILL}
        ).status_code
        == 409
    )
    agents = client.get("/api/skills/agents").json()
    assert [a["id"] for a in agents] == ["sm_writer_agent"]
    assert agents[0]["skill_count"] == 1

    edited = SKILL.replace("three", "five")
    assert (
        client.put(
            "/api/skills/sm_writer_agent/HOOK_VARIETY", json={"content": edited}
        ).status_code
        == 200
    )
    assert (
        "five"
        in client.get("/api/skills/sm_writer_agent/HOOK_VARIETY").json()["content"]
    )

    assert client.delete("/api/skills/sm_writer_agent/HOOK_VARIETY").status_code == 204
    assert client.get("/api/skills").json() == []


def test_other_agents_skills_are_not_exposed(client):
    assert (
        client.post(
            "/api/skills", json={"agent": "backstory_agent", "content": SKILL}
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/skills/draft",
            json={"agent": "personality_agent", "request": "teach it something"},
        ).status_code
        == 404
    )

    backstory_skills = (
        skills_module.SKILLS_ROOT
        / "persona_identity"
        / "specialists"
        / "backstory_agent"
        / "skills"
    )
    backstory_skills.mkdir(parents=True)
    (backstory_skills / "EXISTING.md").write_text(SKILL, encoding="utf-8")
    assert client.get("/api/skills/backstory_agent/EXISTING").status_code == 404
    assert client.get("/api/skills").json() == []


@pytest.mark.parametrize(
    "content",
    [
        "no frontmatter at all",
        "---\nname: X\n---\nbody",
        "---\nname: X\ndescription: d\n---\n",
    ],
)
def test_skill_needs_name_description_and_body(client, content):
    assert (
        client.post(
            "/api/skills", json={"agent": "sm_writer_agent", "content": content}
        ).status_code
        == 422
    )


def test_skill_paths_cannot_escape_the_skills_folder(client):
    assert client.get("/api/skills/sm_writer_agent/..%2F..%2Fsecrets").status_code in (
        400,
        404,
    )
    assert client.get("/api/skills/not_an_agent/X").status_code == 404
