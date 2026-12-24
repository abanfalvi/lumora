"""The provider-agnostic OAuth helpers — PKCE, DCR, exchange, refresh."""

import asyncio
import base64
import hashlib
import time

import pytest

from src.connectors.base import AuthCapability
from src.connectors.oauth import (
    OAuthBroker,
    build_authorize_url,
    credentials_from_token,
    generate_pkce,
    refresh_if_expired,
)

CAPABILITY = AuthCapability(
    kind="oauth",
    registration="dynamic",
    authorization_endpoint="https://auth.example.com/auth",
    token_endpoint="https://auth.example.com/token",
    registration_endpoint="https://auth.example.com/reg",
    scopes=("offline_access", "posts:write"),
)


def run(coro):
    return asyncio.run(coro)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def test_pkce_challenge_is_s256_of_verifier():
    verifier, challenge = generate_pkce()
    assert challenge == _b64url(hashlib.sha256(verifier.encode()).digest())
    assert verifier != challenge


def test_authorize_url_carries_the_oauth_params():
    url = build_authorize_url(
        CAPABILITY, "client-1", "https://app.example.com/cb", "state-1", "chal-1"
    )
    assert url.startswith("https://auth.example.com/auth?")
    for fragment in (
        "client_id=client-1",
        "state=state-1",
        "code_challenge=chal-1",
        "code_challenge_method=S256",
        "response_type=code",
    ):
        assert fragment in url
    assert "scope=offline_access+posts%3Awrite" in url


def test_credentials_from_token_records_expiry():
    before = int(time.time())
    credentials = credentials_from_token(
        {"access_token": "tok", "refresh_token": "ref", "expires_in": 3600},
        "client-1",
        CAPABILITY,
    )
    assert credentials["access_token"] == "tok"
    assert credentials["refresh_token"] == "ref"
    assert before + 3600 <= credentials["expires_at"] <= before + 3601
    assert credentials["token_endpoint"] == "https://auth.example.com/token"


def test_refresh_leaves_a_fresh_token_alone():
    credentials = {"access_token": "tok", "expires_at": int(time.time()) + 3600}
    updated, changed = run(refresh_if_expired(credentials))
    assert updated == credentials and changed is False


def test_refresh_without_refresh_token_leaves_expired_token_alone():
    credentials = {"access_token": "tok", "expires_at": int(time.time()) - 10}
    updated, changed = run(refresh_if_expired(credentials))
    assert updated == credentials and changed is False


class _FakeResponse:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class _FakeAsyncClient:
    """Records POSTs and replays a canned token response."""

    posts = []
    payload = {}

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def post(self, url, **kwargs):
        _FakeAsyncClient.posts.append((url, kwargs))
        return _FakeResponse(_FakeAsyncClient.payload)


def test_refresh_exchanges_the_refresh_token(monkeypatch):
    monkeypatch.setattr("src.connectors.oauth.httpx.AsyncClient", _FakeAsyncClient)
    _FakeAsyncClient.posts = []
    _FakeAsyncClient.payload = {
        "access_token": "new-tok",
        "refresh_token": "new-ref",
        "expires_in": 3600,
    }
    credentials = {
        "access_token": "old-tok",
        "refresh_token": "old-ref",
        "expires_at": int(time.time()) - 10,
        "client_id": "client-1",
        "token_endpoint": "https://auth.example.com/token",
    }
    updated, changed = run(refresh_if_expired(credentials))
    assert changed is True
    assert updated["access_token"] == "new-tok"
    assert updated["refresh_token"] == "new-ref"
    [url, kwargs] = _FakeAsyncClient.posts[0]
    assert url == "https://auth.example.com/token"
    assert kwargs["data"]["grant_type"] == "refresh_token"
    assert kwargs["data"]["refresh_token"] == "old-ref"


class _FakeProvider:
    name = "fake"
    display_name = "Fake"

    async def discover_auth(self):
        return CAPABILITY


def test_broker_start_registers_and_builds_the_url(monkeypatch):
    async def fake_register(capability, client_name, redirect_uri):
        assert capability == CAPABILITY
        assert redirect_uri == "https://app.example.com/cb"
        return {"client_id": "client-9"}

    monkeypatch.setattr("src.connectors.oauth.register_client", fake_register)
    broker = OAuthBroker("https://app.example.com/cb")
    url = run(broker.start(_FakeProvider(), "main"))
    assert "client_id=client-9" in url
    assert "redirect_uri=https%3A%2F%2Fapp.example.com%2Fcb" in url


def test_broker_complete_exchanges_the_code(monkeypatch):
    async def fake_register(capability, client_name, redirect_uri):
        return {"client_id": "client-9"}

    async def fake_exchange(capability, client_id, redirect_uri, code, verifier):
        assert (client_id, code) == ("client-9", "the-code")
        assert verifier  # the PKCE verifier generated at start
        return {"access_token": "tok", "refresh_token": "ref", "expires_in": 3600}

    monkeypatch.setattr("src.connectors.oauth.register_client", fake_register)
    monkeypatch.setattr("src.connectors.oauth.exchange_code", fake_exchange)
    broker = OAuthBroker("https://app.example.com/cb")
    url = run(broker.start(_FakeProvider(), "main"))
    state = url.split("state=")[1].split("&")[0]

    flow, credentials = run(broker.complete(state, "the-code"))
    assert (flow.provider, flow.label, flow.connection_id) == ("fake", "main", None)
    assert credentials["access_token"] == "tok"

    # The state is single-use.
    with pytest.raises(RuntimeError, match="Unknown or expired OAuth state"):
        run(broker.complete(state, "the-code"))


def test_broker_rejects_providers_without_oauth():
    class ApiKeyOnly:
        name = "plain"
        display_name = "Plain"

        async def discover_auth(self):
            return AuthCapability(kind="api_key")

    broker = OAuthBroker("https://app.example.com/cb")
    with pytest.raises(RuntimeError, match="does not support OAuth"):
        run(broker.start(ApiKeyOnly(), ""))
