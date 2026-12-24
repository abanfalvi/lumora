"""Per-influencer connection resolution and the manager agent cache."""

import asyncio
import json
import time
from types import SimpleNamespace

import pytest
from langchain.tools import tool

from src.agents.content_production.manager import agent as manager
from src.agents.content_production.manager.guardrails import make_channel_guard
from src.api import db
from src.connectors.crypto import encrypt_credentials, generate_key
from src.connectors.resolve import ResolvedConnection, fresh_credentials


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def clear_cache():
    manager._agent_cache.clear()
    yield
    manager._agent_cache.clear()


def _resolved(**overrides):
    base = {
        "provider": "buffer",
        "connection_id": 7,
        "channel_id": "chan-1",
        "channel_name": "Zoe",
        "credentials": {"access_token": "tok", "expires_at": int(time.time()) + 3600},
        "connection_updated_at": "2026-01-01T00:00:00+00:00",
    }
    base.update(overrides)
    return ResolvedConnection(**base)


@pytest.fixture
def connect_zoe(tmp_path, monkeypatch):
    """Map zoe to a connection with the given credentials, in a real web-app
    database. Returns the connection's id."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "web_app.db")
    monkeypatch.setattr(db, "INFLUENCERS_DIR", tmp_path / "influencers")
    monkeypatch.setenv("CONNECTOR_ENC_KEY", generate_key())
    db.init_db()

    def connect(credentials):
        influencer = db.create_influencer("Zoe", "")
        db.link_influencer(influencer["id"], "zoe")
        connection = db.create_connection("buffer", "main", "oauth", credentials)
        db.set_channel_mapping(influencer["id"], connection["id"], "chan-1", "Zoe")
        return connection["id"]

    return connect


@pytest.fixture
def token_endpoint(monkeypatch):
    """Stands in for the provider. Like a real one, it takes each refresh token once."""
    used = []

    async def refresh(credentials):
        if credentials["expires_at"] > time.time() + 60:
            return credentials, False
        token = credentials["refresh_token"]
        assert token not in used, f"{token} was already used"
        used.append(token)
        await asyncio.sleep(0.01)  # lets a concurrent caller in
        return {
            **credentials,
            "access_token": "new",
            "refresh_token": f"{token}+",
            "expires_at": int(time.time()) + 3600,
        }, True

    monkeypatch.setattr("src.connectors.resolve.refresh_if_expired", refresh)
    return used


EXPIRED = {"access_token": "old", "refresh_token": "ref", "expires_at": 0}


# ---------- resolution ----------


def test_no_slug_resolves_to_none():
    assert run(manager.resolve_for_influencer(None)) is None
    assert run(manager.resolve_for_influencer("")) is None


def test_unmapped_influencer_resolves_to_none(monkeypatch):
    monkeypatch.setattr("src.api.db.resolve_influencer_connection", lambda slug: None)
    assert run(manager.resolve_for_influencer("zoe")) is None


def test_mapped_influencer_resolves_with_its_credentials(connect_zoe):
    connect_zoe({"access_token": "tok"})
    resolved = run(manager.resolve_for_influencer("zoe"))
    assert resolved.provider == "buffer"
    assert resolved.channel_id == "chan-1"
    assert resolved.credentials == {"access_token": "tok"}


def test_expired_tokens_are_refreshed_and_persisted(connect_zoe, token_endpoint):
    connection_id = connect_zoe(EXPIRED)
    resolved = run(manager.resolve_for_influencer("zoe"))
    assert resolved.credentials["access_token"] == "new"
    assert db.get_connection_credentials(connection_id) == resolved.credentials
    assert (
        resolved.connection_updated_at == db.get_connection(connection_id)["updated_at"]
    )


def test_concurrent_callers_share_one_refresh(connect_zoe, token_endpoint):
    connection_id = connect_zoe(EXPIRED)

    async def both():
        return await asyncio.gather(
            manager.resolve_for_influencer("zoe"), fresh_credentials(connection_id)
        )

    resolved, (credentials, _) = run(both())
    assert token_endpoint == ["ref"]
    assert resolved.credentials == credentials
    assert credentials["access_token"] == "new"


# ---------- provider fallback and channel note ----------


def test_unmapped_influencers_fall_back_to_the_env_default(monkeypatch):
    monkeypatch.setenv("BUFFER_API_KEY", "env-key")
    provider, credentials = manager._provider_and_credentials(None)
    assert provider.name == "buffer"
    assert credentials == {"api_key": "env-key"}


def test_channel_note_names_the_connection_and_channel():
    note = manager._channel_note(_resolved(), manager.get_provider("buffer"))
    assert "Buffer" in note and "Zoe" in note and "chan-1" in note
    assert manager._channel_note(None, manager.get_provider("buffer")) == ""


# ---------- the channel guard ----------


@tool
def get_post(postId: str) -> list:
    "Read a post, in the shape the MCP adapter returns."
    if postId == "broken":
        raise RuntimeError("Buffer is down")
    channel = {"mine": "chan-1", "other": "chan-2"}.get(postId)
    return [
        {
            "type": "text",
            "id": "lc_1",
            "text": json.dumps({"post": {"id": postId, "channelId": channel}}),
        }
    ]


@pytest.mark.parametrize(
    "name, args, allowed",
    [
        ("create_post", {"channelId": "chan-1", "text": "hi"}, True),
        ("create_post", {"channelId": "chan-2", "text": "hi"}, False),
        ("create_post", {"text": "hi"}, False),
        ("edit_post", {"postId": "mine"}, True),
        ("delete_post", {"postId": "other"}, False),
        ("delete_post", {"postId": "unknown", "channelId": "chan-1"}, False),
        ("delete_post", {"postId": "broken"}, False),
        ("new_tool", {"input": {"channelIds": ["chan-1", "chan-2"]}}, False),
        ("list_posts", {"organizationId": "o"}, True),
        ("upload_asset", {"organizationId": "o"}, True),
        ("mark_posted", {"content_id": "p1"}, True),
    ],
)
def test_publishing_stays_on_the_influencers_channel(name, args, allowed):
    async def handler(request):
        return "ran"

    guard = make_channel_guard("chan-1", manager.get_provider("buffer"), [get_post])
    request = SimpleNamespace(tool_call={"name": name, "args": args, "id": "1"})
    result = run(guard.awrap_tool_call(request, handler))
    assert (result == "ran") is allowed
    if not allowed:
        assert result.status == "error" and "chan-1" in result.content


# ---------- the agent cache ----------


async def _no_resolution(slug):
    return None


def test_cache_reuses_one_agent_per_influencer(monkeypatch):
    builds = []
    monkeypatch.setattr(manager, "resolve_for_influencer", _no_resolution)

    async def fake_build(influencer_name=None, resolved=None):
        builds.append(influencer_name)
        return object()

    monkeypatch.setattr(manager, "build_content_manager_agent", fake_build)

    first = run(manager.get_content_manager_agent("zoe"))
    second = run(manager.get_content_manager_agent("zoe"))
    assert first is second
    assert builds == ["zoe"]


def test_cache_separates_influencers_and_rebuilds_on_remapping(monkeypatch):
    channels = {"zoe": "chan-1", "ada": "chan-2"}

    async def fake_resolve(slug):
        return _resolved(channel_id=channels[slug])

    monkeypatch.setattr(manager, "resolve_for_influencer", fake_resolve)
    monkeypatch.setattr(
        manager,
        "build_content_manager_agent",
        lambda influencer_name=None, resolved=None: _fake_build(influencer_name),
    )

    zoe_first = run(manager.get_content_manager_agent("zoe"))
    ada = run(manager.get_content_manager_agent("ada"))
    assert zoe_first is not ada
    assert run(manager.get_content_manager_agent("zoe")) is zoe_first

    # Re-mapping zoe to another channel builds a fresh agent.
    channels["zoe"] = "chan-9"
    assert run(manager.get_content_manager_agent("zoe")) is not zoe_first


def test_a_refreshed_token_replaces_the_cached_agent(
    connect_zoe, token_endpoint, monkeypatch
):
    connection_id = connect_zoe({**EXPIRED, "expires_at": int(time.time()) + 3600})

    async def fake_build(influencer_name=None, resolved=None):
        return resolved.credentials["access_token"]

    monkeypatch.setattr(manager, "build_content_manager_agent", fake_build)
    assert run(manager.get_content_manager_agent("zoe")) == "old"

    # Time passes: the token expires without the connection being updated.
    with db.connect() as conn:
        conn.execute(
            "UPDATE connections SET credentials = ? WHERE id = ?",
            (encrypt_credentials(EXPIRED), connection_id),
        )
    assert run(manager.get_content_manager_agent("zoe")) == "new"
    assert len(manager._agent_cache) == 1  # the agent with the old token is gone


async def _fake_build(influencer_name):
    return object()


def test_tools_read_the_token_as_it_is_when_they_are_used(connect_zoe, token_endpoint):
    """The token an agent was built with can expire during slow media generation."""
    connection_id = connect_zoe({**EXPIRED, "expires_at": int(time.time()) + 3600})
    current = manager._current_credentials(_resolved(connection_id=connection_id))
    assert run(current())["access_token"] == "old"

    with db.connect() as conn:  # the token expires while the agent is working
        conn.execute(
            "UPDATE connections SET credentials = ? WHERE id = ?",
            (encrypt_credentials(EXPIRED), connection_id),
        )
    assert run(current())["access_token"] == "new"


def test_the_environment_default_needs_no_token_lookup():
    assert manager._current_credentials(None) is None


def test_a_deleted_connection_fails_the_tool_call(connect_zoe):
    connection_id = connect_zoe({"access_token": "tok"})
    current = manager._current_credentials(_resolved(connection_id=connection_id))
    with db.connect() as conn:
        conn.execute("DELETE FROM channel_mappings")
    db.delete_connection(connection_id)
    with pytest.raises(RuntimeError, match="deleted"):
        run(current())
