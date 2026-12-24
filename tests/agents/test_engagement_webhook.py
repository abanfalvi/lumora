"""The Meta webhook's HTTP layer and intake: signature, handshake, dedup, queueing.

The agent is never invoked here — queueing is faked via TASK_BY_KIND, and the
worker task is covered in tests/jobs/test_engagement_events.py.
"""

import asyncio
import hashlib
import hmac
import json

import pytest
from fastapi import HTTPException

from src.agents.engagement_community import intake, webhook
from src.jobs import dispatch, store, tasks

SECRET = "test-app-secret"
VERIFY_TOKEN = "test-verify-token"
ACCOUNT_ID = "12345"


class FakeRequest:
    def __init__(
        self, body: bytes = b"", headers: dict | None = None, query: dict | None = None
    ):
        self._body = body
        self.headers = headers or {}
        self.query_params = query or {}

    async def body(self) -> bytes:
        return self._body


class FakeSchedule:
    """Stands in for a Huey task wrapper: records schedule() calls."""

    def __init__(self):
        self.calls = []

    def schedule(self, args, delay):
        self.calls.append((args, delay))


@pytest.fixture(autouse=True)
def jobs_db(tmp_path, monkeypatch):
    """Each test gets its own jobs database."""
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "jobs.db")
    store._initialized = False
    yield
    store._initialized = False


@pytest.fixture(autouse=True)
def meta_env(monkeypatch):
    monkeypatch.setenv("META_APP_SECRET", SECRET)
    monkeypatch.setenv("META_WEBHOOK_VERIFY_TOKEN", VERIFY_TOKEN)
    monkeypatch.setenv("ZOE_INSTAGRAM_USER_ID", ACCOUNT_ID)


@pytest.fixture
def scheduled(monkeypatch):
    """The engagement task, faked so queueing never runs the agent inline."""
    fake = FakeSchedule()
    monkeypatch.setitem(tasks.TASK_BY_KIND, "engagement_event", fake)
    return fake


def signed_headers(body: bytes) -> dict:
    digest = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    return {"X-Hub-Signature-256": f"sha256={digest}"}


def meta_body(
    change: dict | None = None, account_id: str = ACCOUNT_ID, object_: str = "instagram"
) -> bytes:
    change = change or {
        "field": "comments",
        "value": {"id": "c1", "text": "nice photo"},
    }
    return json.dumps(
        {"object": object_, "entry": [{"id": account_id, "changes": [change]}]}
    ).encode()


def post(body: bytes, headers: dict | None = None):
    request = FakeRequest(
        body, headers if headers is not None else signed_headers(body)
    )
    return asyncio.run(webhook.receive_webhook(request))


def test_valid_notification_queues_a_job(scheduled):
    response = post(meta_body())

    assert response.status_code == 200
    jobs = store.list_jobs()
    assert len(jobs) == 1
    job = jobs[0]
    assert job["kind"] == "engagement_event"
    assert job["status"] == "queued"
    assert job["payload"]["influencer_name"] == "zoe"
    assert job["payload"]["platform"] == "instagram"
    assert job["payload"]["event_key"] == "instagram:c1"
    assert scheduled.calls == [((job["id"],), 1)]


def test_duplicate_notification_queues_only_once(scheduled):
    body = meta_body()
    assert post(body).status_code == 200
    assert post(body).status_code == 200  # Meta's redelivery

    assert len(store.list_jobs()) == 1
    assert len(scheduled.calls) == 1


def test_bad_signature_is_rejected(scheduled):
    with pytest.raises(HTTPException) as error:
        post(meta_body(), headers={"X-Hub-Signature-256": "sha256=wrong"})

    assert error.value.status_code == 401
    assert store.list_jobs() == []


def test_malformed_json_is_rejected(scheduled):
    body = b"this is not json"
    with pytest.raises(HTTPException) as error:
        post(body)

    assert error.value.status_code == 400
    assert store.list_jobs() == []


def test_non_dict_payload_is_rejected(scheduled):
    body = b"123"
    with pytest.raises(HTTPException) as error:
        post(body)

    assert error.value.status_code == 400


def test_unknown_account_is_acked_without_a_job(scheduled):
    response = post(meta_body(account_id="99999"))

    assert response.status_code == 200
    assert store.list_jobs() == []


@pytest.mark.parametrize(
    "author",
    [
        {"id": ACCOUNT_ID, "username": "zoe"},
        {"id": "999", "username": "zoe", "self_ig_scoped_id": "999"},
    ],
)
def test_the_influencers_own_comment_is_not_queued(scheduled, author):
    """Each reply the agent posts comes back as an event; answering it would loop."""
    change = {
        "field": "comments",
        "value": {"id": "c2", "text": "thanks!", "from": author},
    }

    assert post(meta_body(change)).status_code == 200
    assert store.list_jobs() == []


def test_someone_elses_comment_is_queued(scheduled):
    change = {
        "field": "comments",
        "value": {"id": "c3", "text": "nice", "from": {"id": "555"}},
    }

    post(meta_body(change))

    assert len(store.list_jobs()) == 1


def test_queueing_failure_fails_the_webhook_and_releases_the_claim(
    scheduled, monkeypatch
):
    original_dispatch = dispatch.dispatch

    def broken_dispatch(*args, **kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(dispatch, "dispatch", broken_dispatch)

    with pytest.raises(HTTPException) as error:
        post(meta_body())
    assert error.value.status_code == 500
    assert store.list_jobs() == []
    # The claim was released, so Meta's redelivery can try again.
    with store.connect() as conn:
        assert conn.execute("SELECT * FROM webhook_events").fetchall() == []

    monkeypatch.setattr(dispatch, "dispatch", original_dispatch)
    assert post(meta_body()).status_code == 200
    assert len(store.list_jobs()) == 1


def test_handshake_echoes_the_challenge():
    request = FakeRequest(
        query={
            "hub.mode": "subscribe",
            "hub.verify_token": VERIFY_TOKEN,
            "hub.challenge": "ch",
        }
    )
    response = webhook.verify_webhook(request)
    assert response.body == b"ch"


def test_handshake_rejects_a_wrong_token():
    request = FakeRequest(
        query={
            "hub.mode": "subscribe",
            "hub.verify_token": "wrong",
            "hub.challenge": "ch",
        }
    )
    with pytest.raises(HTTPException) as error:
        webhook.verify_webhook(request)
    assert error.value.status_code == 403


def test_event_key_prefers_the_native_id():
    assert (
        intake.event_key("instagram", {"field": "comments", "value": {"id": "c1"}})
        == "instagram:c1"
    )


def test_event_key_falls_back_to_a_stable_hash():
    change = {"field": "mentions", "value": {"text": "hi"}}
    key = intake.event_key("threads", change)
    assert key.startswith("threads:hash:")
    # Key order in the payload must not change the key.
    reordered = {"value": {"text": "hi"}, "field": "mentions"}
    assert intake.event_key("threads", reordered) == key


def test_resolve_influencer_name_reads_the_env(monkeypatch):
    monkeypatch.setenv("ZOE_THREADS_USER_ID", "777")
    assert intake.resolve_influencer_name("777") == "zoe"
    assert intake.resolve_influencer_name(ACCOUNT_ID) == "zoe"
    assert intake.resolve_influencer_name("no-such-account") is None
