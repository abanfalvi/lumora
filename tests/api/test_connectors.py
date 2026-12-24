"""The connectors API: providers, connections, channels, mappings — with the
network and the real database stubbed out."""

import asyncio
import sqlite3

import httpx
import pytest
from fastapi.testclient import TestClient

import src.api.connectors as connectors_module
import src.api.db as db
from src.api.main import app
from src.connectors.base import AuthCapability, AuthField, Channel
from src.connectors.buffer import BufferProvider
from src.connectors.crypto import generate_key
from src.connectors.oauth import PendingFlow, ReconnectNeeded
from src.connectors.resolve import fresh_credentials

API_KEY_CAPABILITY = AuthCapability(
    kind="api_key", fields=(AuthField(key="api_key", label="Buffer API key"),)
)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "web_app.db")
    monkeypatch.setattr(db, "INFLUENCERS_DIR", tmp_path / "influencers")
    monkeypatch.setenv("CONNECTOR_ENC_KEY", generate_key())
    # No network in tests: discovery and connection tests are stubbed.
    monkeypatch.setitem(connectors_module._auth_cache, "buffer", API_KEY_CAPABILITY)

    async def ok_test(self, credentials):
        return None

    monkeypatch.setattr(BufferProvider, "test_connection", ok_test)
    with TestClient(app) as test_client:
        yield test_client


def _raw_credentials_blob(db_path, connection_id):
    with sqlite3.connect(db_path) as conn:
        return conn.execute(
            "SELECT credentials FROM connections WHERE id = ?", (connection_id,)
        ).fetchone()[0]


def test_providers_show_the_discovered_auth(client):
    response = client.get("/api/connectors/providers")
    assert response.status_code == 200
    [buffer] = response.json()
    assert buffer["name"] == "buffer"
    assert buffer["auth"]["kind"] == "api_key"
    assert buffer["auth"]["fields"] == [
        {"key": "api_key", "label": "Buffer API key", "secret": True}
    ]


def test_providers_include_connection_status(client):
    [buffer] = client.get("/api/connectors/providers").json()
    assert buffer["connected"] is False
    assert buffer["connection_count"] == 0
    assert buffer["description"]
    assert "icon" in buffer

    client.post(
        "/api/connectors/connections",
        json={"provider": "buffer", "credentials": {"api_key": "k"}},
    )
    [buffer] = client.get("/api/connectors/providers").json()
    assert buffer["connected"] is True
    assert buffer["connection_count"] == 1


def test_provider_detail_lists_its_connections(client):
    assert client.get("/api/connectors/providers/nope").status_code == 404
    connection = client.post(
        "/api/connectors/connections",
        json={"provider": "buffer", "label": "main", "credentials": {"api_key": "k"}},
    ).json()
    detail = client.get("/api/connectors/providers/buffer").json()
    assert detail["name"] == "buffer"
    assert detail["connected"] is True
    assert [c["id"] for c in detail["connections"]] == [connection["id"]]


def test_tools_are_empty_until_connected(client):
    assert client.get("/api/connectors/providers/buffer/tools").json() == []
    assert client.get("/api/connectors/providers/nope/tools").status_code == 404


def test_tools_come_from_the_connection(client, monkeypatch):
    client.post(
        "/api/connectors/connections",
        json={"provider": "buffer", "credentials": {"api_key": "k"}},
    )

    class _Tool:
        def __init__(self, name, description):
            self.name = name
            self.description = description

    async def fake_tools(self, credentials):
        assert credentials == {"api_key": "k"}
        return [_Tool("create_post", "Create a post."), _Tool("list_channels", "")]

    monkeypatch.setattr(BufferProvider, "get_tools", fake_tools)
    response = client.get("/api/connectors/providers/buffer/tools")
    assert response.status_code == 200
    assert response.json() == [
        {"name": "create_post"},
        {"name": "list_channels"},
    ]


def test_create_list_and_delete_a_connection(client, tmp_path):
    created = client.post(
        "/api/connectors/connections",
        json={
            "provider": "buffer",
            "label": "main",
            "credentials": {"api_key": "secret-key"},
        },
    )
    assert created.status_code == 201, created.text
    connection = created.json()
    assert connection["label"] == "main"
    assert connection["auth_type"] == "api_key"
    assert "credentials" not in connection  # never serialized back

    [listed] = client.get("/api/connectors/connections").json()
    assert listed["id"] == connection["id"]

    # Encrypted at rest: the raw blob is not the plaintext key.
    blob = _raw_credentials_blob(tmp_path / "web_app.db", connection["id"])
    assert "secret-key" not in blob
    assert db.get_connection_credentials(connection["id"]) == {"api_key": "secret-key"}

    assert (
        client.delete(f"/api/connectors/connections/{connection['id']}").status_code
        == 204
    )
    assert client.get("/api/connectors/connections").json() == []


def test_create_rejects_a_failing_credential(client, monkeypatch):
    async def broken(self, credentials):
        return "401 Unauthorized"

    monkeypatch.setattr(BufferProvider, "test_connection", broken)
    response = client.post(
        "/api/connectors/connections",
        json={"provider": "buffer", "credentials": {"api_key": "bad"}},
    )
    assert response.status_code == 422
    assert "401" in response.text


def test_create_rejects_unknown_providers(client):
    response = client.post(
        "/api/connectors/connections",
        json={"provider": "nope", "credentials": {}},
    )
    assert response.status_code == 404


def test_oauth_providers_cannot_be_created_with_a_key(client, monkeypatch):
    monkeypatch.setitem(
        connectors_module._auth_cache,
        "buffer",
        AuthCapability(kind="oauth", registration="dynamic"),
    )
    response = client.post(
        "/api/connectors/connections",
        json={"provider": "buffer", "credentials": {"api_key": "k"}},
    )
    assert response.status_code == 400
    assert "OAuth" in response.text


def test_channels_come_from_the_provider(client, monkeypatch):
    connection = client.post(
        "/api/connectors/connections",
        json={"provider": "buffer", "label": "main", "credentials": {"api_key": "k"}},
    ).json()

    async def fake_channels(self, credentials):
        assert credentials == {"api_key": "k"}
        return [Channel(id="123", name="Zoe", service="instagram")]

    monkeypatch.setattr(BufferProvider, "list_channels", fake_channels)
    response = client.get(f"/api/connectors/connections/{connection['id']}/channels")
    assert response.status_code == 200
    assert response.json() == [{"id": "123", "name": "Zoe", "service": "instagram"}]


def test_channels_404_for_unknown_connections(client):
    assert client.get("/api/connectors/connections/999/channels").status_code == 404


def test_channel_mapping_roundtrip(client):
    influencer = db.create_influencer("Zoe", "")
    connection = client.post(
        "/api/connectors/connections",
        json={"provider": "buffer", "label": "main", "credentials": {"api_key": "k"}},
    ).json()

    assert client.get(
        f"/api/connectors/influencers/{influencer['id']}/channel"
    ).json() == {"mapping": None}

    response = client.put(
        f"/api/connectors/influencers/{influencer['id']}/channel",
        json={
            "connection_id": connection["id"],
            "channel_id": "123",
            "channel_name": "Zoe",
        },
    )
    assert response.status_code == 200
    mapping = response.json()
    assert mapping["channel_id"] == "123"
    assert mapping["provider"] == "buffer"

    # Re-mapping replaces the previous channel.
    client.put(
        f"/api/connectors/influencers/{influencer['id']}/channel",
        json={
            "connection_id": connection["id"],
            "channel_id": "456",
            "channel_name": "Zoe II",
        },
    )
    assert (
        client.get(f"/api/connectors/influencers/{influencer['id']}/channel").json()[
            "mapping"
        ]["channel_id"]
        == "456"
    )

    assert (
        client.delete(
            f"/api/connectors/influencers/{influencer['id']}/channel"
        ).status_code
        == 204
    )
    assert client.get(
        f"/api/connectors/influencers/{influencer['id']}/channel"
    ).json() == {"mapping": None}


def test_a_connection_in_use_cannot_be_deleted(client):
    influencer = db.create_influencer("Zoe", "")
    connection = db.create_connection("buffer", "main", "api_key", {"api_key": "k"})
    mapping_url = f"/api/connectors/influencers/{influencer['id']}/channel"
    connection_url = f"/api/connectors/connections/{connection['id']}"
    client.put(
        mapping_url, json={"connection_id": connection["id"], "channel_id": "123"}
    )

    refused = client.delete(connection_url)
    assert refused.status_code == 409 and "Zoe" in refused.json()["detail"]
    assert client.get(mapping_url).json()["mapping"]["channel_id"] == "123"

    client.delete(mapping_url)
    assert client.delete(connection_url).status_code == 204


def test_mapping_rejects_unknown_influencers_and_connections(client):
    connection = client.post(
        "/api/connectors/connections",
        json={"provider": "buffer", "credentials": {"api_key": "k"}},
    ).json()
    assert (
        client.put(
            "/api/connectors/influencers/999/channel",
            json={"connection_id": connection["id"], "channel_id": "1"},
        ).status_code
        == 404
    )

    influencer = db.create_influencer("Zoe", "")
    assert (
        client.put(
            f"/api/connectors/influencers/{influencer['id']}/channel",
            json={"connection_id": 999, "channel_id": "1"},
        ).status_code
        == 404
    )


def test_resolve_influencer_connection_join_everything(client, tmp_path):
    influencer = db.create_influencer("Zoe", "")
    db.link_influencer(influencer["id"], "zoe_wanderlyst")
    connection = client.post(
        "/api/connectors/connections",
        json={"provider": "buffer", "label": "main", "credentials": {"api_key": "k"}},
    ).json()
    client.put(
        f"/api/connectors/influencers/{influencer['id']}/channel",
        json={
            "connection_id": connection["id"],
            "channel_id": "123",
            "channel_name": "Zoe",
        },
    )

    resolved = db.resolve_influencer_connection("zoe_wanderlyst")
    assert resolved["channel_id"] == "123"
    assert resolved["credentials"] == {"api_key": "k"}
    assert resolved["provider"] == "buffer"
    assert db.resolve_influencer_connection("nobody") is None


def test_oauth_callback_surfaces_provider_errors(client):
    response = client.get(
        "/api/connectors/oauth/callback", params={"error": "access_denied"}
    )
    assert response.status_code == 400
    assert "access_denied" in response.text


def test_oauth_start_rejects_unknown_providers(client):
    assert client.get("/api/connectors/providers/nope/oauth/start").status_code == 404


def test_an_unreachable_auth_probe_is_not_remembered(monkeypatch):
    """One failed metadata request must not hide OAuth until the server restarts."""
    import asyncio

    monkeypatch.setattr(connectors_module, "_auth_cache", {})
    monkeypatch.setattr(connectors_module, "_fallback_cache", {})
    answers = [
        AuthCapability(kind="api_key", definitive=False),
        AuthCapability(kind="oauth", registration="dynamic"),
    ]
    probes = []

    async def discover(self):
        probes.append(1)
        return answers[len(probes) - 1]

    monkeypatch.setattr(BufferProvider, "discover_auth", discover)
    clock = [1000.0]
    monkeypatch.setattr(connectors_module.time, "monotonic", lambda: clock[0])

    capability = lambda: asyncio.run(connectors_module._capability("buffer"))
    assert capability().kind == "api_key"
    assert (
        capability().kind == "api_key" and len(probes) == 1
    )  # not hammered while down
    clock[0] += connectors_module.FALLBACK_TTL_SECONDS + 1
    assert (
        capability().kind == "oauth" and len(probes) == 2
    )  # asked again, and now it's known
    assert (
        capability().kind == "oauth" and len(probes) == 2
    )  # definitive answers stay cached


@pytest.mark.parametrize(
    "frontend_url, location",
    [
        ("", "/#/connectors/buffer"),
        ("http://localhost:5173", "http://localhost:5173/#/connectors/buffer"),
        (" http://localhost:5173/ ", "http://localhost:5173/#/connectors/buffer"),
    ],
)
def test_oauth_callback_returns_to_the_frontend(
    client, monkeypatch, frontend_url, location
):
    async def complete(self, state, code):
        return PendingFlow("buffer", "main", API_KEY_CAPABILITY, "c", "v", "cb"), {
            "access_token": "tok"
        }

    monkeypatch.setattr(connectors_module.OAuthBroker, "complete", complete)
    monkeypatch.setenv("FRONTEND_URL", frontend_url)

    response = client.get(
        "/api/connectors/oauth/callback",
        params={"code": "c", "state": "s"},
        follow_redirects=False,
    )

    assert response.status_code == 307
    assert response.headers["location"] == location
    assert len(client.get("/api/connectors/connections").json()) == 1


def _expired_oauth_connection():
    return db.create_connection(
        "buffer",
        "main",
        "oauth",
        {
            "access_token": "old",
            "refresh_token": "ref",
            "expires_at": 0,
            "client_id": "c",
            "token_endpoint": "https://auth.example.com/token",
        },
    )


def _token_endpoint_answers(monkeypatch, status, body):
    class Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def post(self, url, **kwargs):
            return httpx.Response(status, json=body, request=httpx.Request("POST", url))

    monkeypatch.setattr("src.connectors.oauth.httpx.AsyncClient", Client)


def test_a_rejected_refresh_token_marks_the_connection(client, monkeypatch):
    connection = _expired_oauth_connection()
    _token_endpoint_answers(monkeypatch, 400, {"error": "invalid_grant"})

    response = client.get(f"/api/connectors/connections/{connection['id']}/channels")

    assert response.status_code == 409
    assert "Reconnect needed" in response.json()["detail"]
    assert db.get_connection(connection["id"])["needs_reconnect"] is True
    [buffer] = client.get("/api/connectors/providers").json()
    assert buffer["reconnect_count"] == 1
    assert client.get("/api/connectors/providers/buffer/tools").status_code == 409


def test_a_server_error_does_not_mark_the_connection(client, monkeypatch):
    connection = _expired_oauth_connection()
    _token_endpoint_answers(monkeypatch, 503, {"error": "temporarily_unavailable"})

    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(fresh_credentials(connection["id"]))

    assert db.get_connection(connection["id"])["needs_reconnect"] is False


def test_an_expired_token_without_a_refresh_token_needs_reconnecting(client):
    connection = db.create_connection(
        "buffer", "main", "oauth", {"access_token": "old", "expires_at": 0}
    )

    with pytest.raises(ReconnectNeeded):
        asyncio.run(fresh_credentials(connection["id"]))

    assert db.get_connection(connection["id"])["needs_reconnect"] is True


def test_reconnecting_keeps_the_connection_and_clears_the_mark(client, monkeypatch):
    connection = _expired_oauth_connection()
    db.mark_needs_reconnect(connection["id"])

    class Broker:
        async def complete(self, state, code):
            flow = PendingFlow(
                "buffer", "main", API_KEY_CAPABILITY, "c", "v", "cb", connection["id"]
            )
            return flow, {"access_token": "new", "expires_at": 2**40}

    monkeypatch.setattr(connectors_module, "_broker_for", lambda request: Broker())

    response = client.get(
        "/api/connectors/oauth/callback?code=x&state=y", follow_redirects=False
    )

    assert response.status_code == 307
    [saved] = db.list_connections()
    assert saved["id"] == connection["id"] and saved["needs_reconnect"] is False
    assert db.get_connection_credentials(connection["id"])["access_token"] == "new"


def test_oauth_start_refuses_an_unknown_connection(client):
    response = client.get(
        "/api/connectors/providers/buffer/oauth/start?connection_id=999"
    )
    assert response.status_code == 404


def test_older_databases_gain_the_reconnect_column(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE connections (id INTEGER PRIMARY KEY, provider TEXT, label TEXT,"
            " auth_type TEXT, credentials TEXT, created_at TEXT, updated_at TEXT)"
        )
        conn.execute(
            "INSERT INTO connections VALUES (1, 'buffer', '', 'api_key', 'x', 'a', 'a')"
        )
    monkeypatch.setattr(db, "DB_PATH", path)

    db.init_db()
    db.init_db()

    assert db.get_connection(1)["needs_reconnect"] is False
