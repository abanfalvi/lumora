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


def make_routine(client, influencer_id, **overrides):
    body = {
        "influencer_id": influencer_id,
        "instruction": "produce today's post",
        "frequency": "daily",
        "time": "09:00",
        "timezone": "Europe/Budapest",
        **overrides,
    }
    return client.post("/api/routines", json=body)


def test_routine_lifecycle(client, monkeypatch):
    influencer = client.post("/api/influencers", json={"name": "Zoe"}).json()
    assert client.get("/api/routines").json() == []

    response = make_routine(client, influencer["id"])
    assert response.status_code == 201
    routine = response.json()
    assert (
        routine["frequency"],
        routine["time"],
        routine["day"],
        routine["active"],
    ) == ("daily", "09:00", None, 1)

    # A task has no chat of its own; its runs make them.
    assert client.get(f"/api/influencers/{influencer['id']}/chats").json() == []

    assert [r["influencer_id"] for r in client.get("/api/routines").json()] == [
        influencer["id"]
    ]

    url = f"/api/routines/{routine['id']}"
    assert client.patch(url, json={"active": False}).json()["active"] == 0
    assert store.due_routines("9999") == []
    assert client.patch(url, json={"active": True}).json()["active"] == 1

    fired = []
    monkeypatch.setattr(
        "src.jobs.tasks.run_routine_turn.schedule",
        lambda args, delay: fired.append(args[0]),
    )
    assert [client.post(f"{url}/run").json()["job_id"] for _ in range(2)] == fired
    assert store.get_job(fired[0])["payload"]["instruction"] == "produce today's post"

    runs = client.get(f"{url}/runs").json()  # newest first, each on a thread of its own
    assert [run["thread_id"] for run in runs] == [
        store.get_job(job)["callback_thread"] for job in reversed(fired)
    ]
    assert len({run["thread_id"] for run in runs}) == 2
    assert {(run["routine_id"], run["title"]) for run in runs} == {
        (routine["id"], "produce today's post")
    }

    assert client.delete(url).status_code == 204
    assert client.delete(url).status_code == 404
    assert client.patch(url, json={"active": False}).status_code == 404
    assert client.post(f"{url}/run").status_code == 404
    assert client.get(f"{url}/runs").status_code == 404

    # Its past runs stay, as ordinary chats.
    kept = client.get(f"/api/influencers/{influencer['id']}/chats").json()
    assert sorted(chat["id"] for chat in kept) == sorted(run["id"] for run in runs)
    assert {chat["routine_id"] for chat in kept} == {None}


def test_editing_a_routine(client):
    influencer = client.post("/api/influencers", json={"name": "Zoe"}).json()
    routine = make_routine(client, influencer["id"]).json()
    url = f"/api/routines/{routine['id']}"
    body = {
        key: routine[key]
        for key in ("instruction", "frequency", "time", "day", "timezone")
    }
    client.patch(url, json={"active": False})

    edited = client.put(
        url, json={**body, "instruction": "two posts", "frequency": "weekly", "day": 4}
    ).json()
    assert (edited["instruction"], edited["frequency"], edited["day"]) == (
        "two posts",
        "weekly",
        4,
    )
    assert (edited["active"], edited["influencer_id"]) == (
        0,
        influencer["id"],
    )  # still paused

    assert client.put(url, json={**body, "time": "9am"}).status_code == 422
    assert client.put("/api/routines/999", json=body).status_code == 404


@pytest.mark.parametrize(
    "overrides",
    [
        {"instruction": "   "},
        {"frequency": "yearly"},
        {"time": "24:00"},
        {"timezone": "Mars/Olympus"},
        {"frequency": "weekly"},
        {"frequency": "weekly", "day": 7},
        {"frequency": "monthly", "day": 0},
    ],
)
def test_routine_validation(client, overrides):
    influencer = client.post("/api/influencers", json={"name": "Zoe"}).json()
    assert make_routine(client, influencer["id"], **overrides).status_code == 422


def test_a_routine_needs_an_existing_influencer(client):
    assert make_routine(client, 999).status_code == 404


def test_deleting_a_runs_chat_leaves_its_task(client, monkeypatch):
    monkeypatch.setattr(
        "src.jobs.tasks.run_routine_turn.schedule", lambda args, delay: None
    )
    influencer = client.post("/api/influencers", json={"name": "Zoe"}).json()
    routine = make_routine(client, influencer["id"]).json()
    url = f"/api/routines/{routine['id']}"
    client.post(f"{url}/run")
    (run,) = client.get(f"{url}/runs").json()

    assert client.delete(f"/api/chats/{run['id']}").status_code == 204

    assert store.get_routine(routine["id"]) == routine
    assert client.get(f"{url}/runs").json() == []


def test_deleting_an_influencer_removes_its_routines(client):
    influencer = client.post("/api/influencers", json={"name": "Zoe"}).json()
    routine = make_routine(client, influencer["id"]).json()

    assert client.delete(f"/api/influencers/{influencer['id']}").status_code == 204

    assert store.get_routine(routine["id"]) is None


def test_a_database_from_before_scheduled_tasks_gets_the_new_column(client):
    with db.connect() as conn:
        conn.execute("ALTER TABLE chats DROP COLUMN routine_id")

    db.init_db()

    _, chat = make_chat(client)
    assert chat["routine_id"] is None


def test_a_new_chat_is_registered_for_audits(client):
    _, chat = make_chat(client)

    (audit,) = store.list_audits()
    assert (audit["thread_id"], audit["chat_id"], audit["last_run_at"]) == (
        chat["thread_id"],
        chat["id"],
        None,
    )


def test_an_older_chat_is_registered_when_a_message_is_sent(client, monkeypatch):
    _, chat = make_chat(client)
    store.delete_chat_audit(chat["id"])  # as if it was created before scheduled audits

    async def unavailable():
        raise RuntimeError("no orchestrator in this test")

    monkeypatch.setattr("src.api.chat.get_orchestrator", unavailable)
    for _ in range(2):
        assert (
            client.post(
                f"/api/chats/{chat['id']}/messages", json={"content": "hi"}
            ).status_code
            == 200
        )

    assert [audit["chat_id"] for audit in store.list_audits()] == [chat["id"]]


@pytest.mark.parametrize("delete", ["chats", "influencers"])
def test_deleting_a_chat_or_influencer_removes_its_audit(client, delete):
    influencer, chat = make_chat(client)
    _, other = make_chat(client)
    for thread in (chat["thread_id"], other["thread_id"]):
        store.set_audited_step(
            f"{thread}:content_manager_agent:content_strategist_agent", 7
        )

    target = chat if delete == "chats" else influencer
    assert client.delete(f"/api/{delete}/{target['id']}").status_code == 204

    assert [audit["chat_id"] for audit in store.list_audits()] == [other["id"]]
    assert (
        store.audited_step(
            f"{chat['thread_id']}:content_manager_agent:content_strategist_agent"
        )
        == -1
    )
    assert (
        store.audited_step(
            f"{other['thread_id']}:content_manager_agent:content_strategist_agent"
        )
        == 7
    )
