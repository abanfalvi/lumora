"""The jobs and routines API routes."""

import pytest
from fastapi.testclient import TestClient

import src.api.db as db
from src.api.main import app
from src.jobs import store


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "web_app.db")
    monkeypatch.setattr(db, "INFLUENCERS_DIR", tmp_path / "influencers")
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "jobs.db")
    store._initialized = False
    with TestClient(app) as test_client:
        yield test_client
    store._initialized = False


def make_chat(client):
    influencer = client.post("/api/influencers", json={"name": "Zoe"}).json()
    chat = client.post(f"/api/influencers/{influencer['id']}/chats").json()
    return influencer, chat


def test_jobs_endpoints(client):
    assert client.get("/api/jobs").json() == []
    assert client.get("/api/jobs/99").status_code == 404
    assert client.get("/api/jobs?status=bogus").status_code == 400

    job_id = store.create_job("video_creator", {"goal": "g"}, "orchestrator::web::abc")
    jobs = client.get("/api/jobs").json()
    assert [j["id"] for j in jobs] == [job_id]
    assert jobs[0]["kind"] == "video_creator"

    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["payload"] == {"goal": "g"}
    assert client.get("/api/jobs?status=done").json() == []


def test_routine_crud(client):
    _, chat = make_chat(client)

    assert client.get(f"/api/chats/{chat['id']}/routines").json() == []

    response = client.post(
        f"/api/chats/{chat['id']}/routines",
        json={"instruction": "produce today's post", "interval_minutes": 60},
    )
    assert response.status_code == 201
    routine = response.json()
    assert routine["instruction"] == "produce today's post"
    assert routine["interval_minutes"] == 60
    assert routine["thread_id"] == chat["thread_id"]
    assert routine["active"] == 1

    routines = client.get(f"/api/chats/{chat['id']}/routines").json()
    assert [r["id"] for r in routines] == [routine["id"]]

    assert client.delete(f"/api/routines/{routine['id']}").status_code == 204
    assert client.delete(f"/api/routines/{routine['id']}").status_code == 404
    assert client.get(f"/api/chats/{chat['id']}/routines").json() == []


def test_routine_validation(client):
    _, chat = make_chat(client)
    assert client.post(
        f"/api/chats/{chat['id']}/routines",
        json={"instruction": "x", "interval_minutes": 0},
    ).status_code == 422
    assert client.post(
        "/api/chats/999/routines",
        json={"instruction": "x", "interval_minutes": 60},
    ).status_code == 404
    assert client.get("/api/chats/999/routines").status_code == 404


@pytest.mark.parametrize("delete", ["chats", "influencers"])
def test_deleting_a_chat_or_influencer_removes_its_routines(client, delete):
    influencer, chat = make_chat(client)
    routine = client.post(
        f"/api/chats/{chat['id']}/routines", json={"instruction": "post", "interval_minutes": 60}
    ).json()

    target = chat if delete == "chats" else influencer
    assert client.delete(f"/api/{delete}/{target['id']}").status_code == 204

    assert store.get_routine(routine["id"]) is None


def test_a_new_chat_is_registered_for_audits(client):
    _, chat = make_chat(client)

    (audit,) = store.list_audits()
    assert (audit["thread_id"], audit["chat_id"], audit["last_run_at"]) == (chat["thread_id"], chat["id"], None)


def test_an_older_chat_is_registered_when_a_message_is_sent(client, monkeypatch):
    _, chat = make_chat(client)
    store.delete_chat_audit(chat["id"])  # as if it was created before scheduled audits

    async def unavailable():
        raise RuntimeError("no orchestrator in this test")

    monkeypatch.setattr("src.api.chat.get_orchestrator", unavailable)
    for _ in range(2):
        assert client.post(f"/api/chats/{chat['id']}/messages", json={"content": "hi"}).status_code == 200

    assert [audit["chat_id"] for audit in store.list_audits()] == [chat["id"]]


@pytest.mark.parametrize("delete", ["chats", "influencers"])
def test_deleting_a_chat_or_influencer_removes_its_audit(client, delete):
    influencer, chat = make_chat(client)
    _, other = make_chat(client)
    for thread in (chat["thread_id"], other["thread_id"]):
        store.set_audited_step(f"{thread}:content_manager_agent:content_strategist_agent", 7)

    target = chat if delete == "chats" else influencer
    assert client.delete(f"/api/{delete}/{target['id']}").status_code == 204

    assert [audit["chat_id"] for audit in store.list_audits()] == [other["id"]]
    assert store.audited_step(f"{chat['thread_id']}:content_manager_agent:content_strategist_agent") == -1
    assert store.audited_step(f"{other['thread_id']}:content_manager_agent:content_strategist_agent") == 7
