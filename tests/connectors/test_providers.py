"""The connector protocol and the Buffer provider — no network, no LLM."""

import asyncio
import json

import pytest
from langchain.tools import tool

from src.connectors import get_provider, list_providers
from src.connectors.base import AuthCapability, AuthField, Channel
from src.connectors.buffer import BufferProvider


def run(coro):
    return asyncio.run(coro)


def test_registry_lists_buffer():
    providers = list_providers()
    assert [p.name for p in providers] == ["buffer"]
    assert providers[0].display_name == "Buffer"
    assert providers[0].transport == "mcp"
    assert providers[0].description


def test_unknown_provider_raises():
    with pytest.raises(KeyError):
        get_provider("hootsuite")


def test_auth_fields_describe_the_api_key_input():
    fields = BufferProvider().auth_fields()
    assert fields == [AuthField(key="api_key", label="Buffer API key")]


def test_discover_auth_falls_back_to_api_key_when_metadata_is_unreachable(monkeypatch):
    async def down(url):
        raise OSError("no network")

    monkeypatch.setattr("src.connectors.buffer._fetch_json", down)
    capability = run(BufferProvider().discover_auth())
    assert capability.kind == "api_key"
    assert capability.fields[0].key == "api_key"


def test_discover_auth_finds_dynamic_registration(monkeypatch):
    async def metadata(url):
        return {
            "authorization_endpoint": "https://auth.example.com/auth",
            "token_endpoint": "https://auth.example.com/token",
            "registration_endpoint": "https://auth.example.com/reg",
        }

    monkeypatch.setattr("src.connectors.buffer._fetch_json", metadata)
    capability = run(BufferProvider().discover_auth())
    assert capability == AuthCapability(
        kind="oauth",
        registration="dynamic",
        authorization_endpoint="https://auth.example.com/auth",
        token_endpoint="https://auth.example.com/token",
        registration_endpoint="https://auth.example.com/reg",
        scopes=BufferProvider.SCOPES,
    )


def test_discover_auth_without_registration_endpoint_is_api_key(monkeypatch):
    async def metadata(url):
        return {"authorization_endpoint": "https://auth.example.com/auth"}

    monkeypatch.setattr("src.connectors.buffer._fetch_json", metadata)
    assert run(BufferProvider().discover_auth()).kind == "api_key"


class _FakeTool:
    def __init__(self, name):
        self.name = name


class _FakeMCPClient:
    """Stands in for MultiServerMCPClient; records the headers it got."""

    last_headers = None

    def __init__(self, connections):
        _FakeMCPClient.last_headers = connections["buffer"]["headers"]

    async def get_tools(self):
        return [
            _FakeTool("create_post"),
            _FakeTool("get_account"),
            _FakeTool("introspect_schema"),
            _FakeTool("execute_query"),
            _FakeTool("execute_mutation"),
        ]


def test_get_tools_filters_the_denylist_and_uses_the_credential(monkeypatch):
    monkeypatch.setattr("src.connectors.buffer.MultiServerMCPClient", _FakeMCPClient)
    monkeypatch.delenv("BUFFER_API_KEY", raising=False)

    tools = run(BufferProvider().get_tools({"api_key": "secret-key"}))

    assert [t.name for t in tools] == ["create_post", "get_account"]
    assert _FakeMCPClient.last_headers == {"Authorization": "Bearer secret-key"}


def test_only_the_default_credentials_use_the_env_key(monkeypatch):
    monkeypatch.setattr("src.connectors.buffer.MultiServerMCPClient", _FakeMCPClient)
    monkeypatch.setenv("BUFFER_API_KEY", "env-key")
    provider = BufferProvider()

    run(provider.get_tools(provider.default_credentials()))
    assert _FakeMCPClient.last_headers == {"Authorization": "Bearer env-key"}


@pytest.mark.parametrize("credentials", [{}, {"api_key": ""}, {"api_key": "  "}])
def test_a_blank_credential_is_rejected_even_with_an_env_key(monkeypatch, credentials):
    monkeypatch.setenv("BUFFER_API_KEY", "env-key")
    with pytest.raises(RuntimeError, match="No Buffer credential"):
        run(BufferProvider().get_tools(credentials))
    assert "No Buffer credential" in run(BufferProvider().test_connection(credentials))


def test_oauth_access_token_wins_over_api_key(monkeypatch):
    monkeypatch.setattr("src.connectors.buffer.MultiServerMCPClient", _FakeMCPClient)
    run(BufferProvider().get_tools({"access_token": "oauth-token", "api_key": "key"}))
    assert _FakeMCPClient.last_headers == {"Authorization": "Bearer oauth-token"}


def test_tool_classification_sets():
    provider = BufferProvider()
    assert "get_account" in provider.read_only_tool_names()
    assert not provider.read_only_tool_names() & {
        "create_post",
        "edit_post",
        "delete_post",
    }
    assert provider.sensitive_tool_outputs() == {"get_account"}


def _blocks(*values):
    """A tool result in the shape the MCP adapter returns it."""
    return [
        {"type": "text", "id": f"lc_{i}", "text": json.dumps(v)}
        for i, v in enumerate(values)
    ]


@tool
def get_account() -> list:
    "The signed-in account."
    return _blocks(
        {"account": {"id": "acc", "organizations": [{"id": "org-1"}, {"id": "org-2"}]}}
    )


@pytest.mark.parametrize(
    "wrap",
    [
        lambda channel: _blocks([channel]),
        lambda channel: _blocks({"channels": [channel]}),
        lambda channel: _blocks({"data": {"channels": [channel]}}),
        lambda channel: _blocks(channel),
    ],
)
def test_list_channels_reads_every_organization(monkeypatch, wrap):
    @tool
    def list_channels(organizationId: str) -> list:
        "The organization's channels."
        return wrap(
            {"id": f"{organizationId}-ch", "name": "zoe", "service": "instagram"}
        )

    monkeypatch.setattr(
        BufferProvider,
        "get_tools",
        lambda self, credentials: _async_tools([get_account, list_channels]),
    )
    assert run(BufferProvider().list_channels({"api_key": "k"})) == [
        Channel(id="org-1-ch", name="zoe", service="instagram"),
        Channel(id="org-2-ch", name="zoe", service="instagram"),
    ]


def test_list_channels_reads_replies_that_come_in_two_parts(monkeypatch):
    """The shape Buffer sends: the data, then a second part with something else."""
    note = {"note": "more about this reply"}

    @tool
    def get_account() -> list:
        "The signed-in account."
        return _blocks(
            {"accountId": "acc", "organizations": [{"organizationId": "org-1"}]}, note
        )

    @tool
    def list_channels(organizationId: str) -> list:
        "The organization's channels."
        channels = [
            {"id": f"{organizationId}-{n}", "name": n, "service": "instagram"}
            for n in ("zoe", "max")
        ]
        return _blocks(channels, note)

    monkeypatch.setattr(
        BufferProvider,
        "get_tools",
        lambda self, credentials: _async_tools([get_account, list_channels]),
    )
    assert run(BufferProvider().list_channels({"api_key": "k"})) == [
        Channel(id="org-1-zoe", name="zoe", service="instagram"),
        Channel(id="org-1-max", name="max", service="instagram"),
    ]


def test_list_channels_never_invents_a_channel(monkeypatch):
    @tool
    def list_channels() -> list:
        "Answers in prose instead of JSON."
        return [{"type": "text", "id": "lc_1", "text": "You have no channels."}]

    monkeypatch.setattr(
        BufferProvider,
        "get_tools",
        lambda self, credentials: _async_tools([list_channels]),
    )
    with pytest.raises(RuntimeError, match="listed no channels"):
        run(BufferProvider().list_channels({"api_key": "k"}))


def test_list_channels_without_a_listing_tool_raises(monkeypatch):
    monkeypatch.setattr(
        BufferProvider,
        "get_tools",
        lambda self, credentials: _async_tools([_FakeTool("create_post")]),
    )
    with pytest.raises(NotImplementedError):
        run(BufferProvider().list_channels({"api_key": "k"}))


async def _async_tools(tools):
    return tools


def test_discover_auth_marks_an_unreachable_answer_as_not_definitive(monkeypatch):
    async def down(url):
        raise OSError("no network")

    monkeypatch.setattr("src.connectors.buffer._fetch_json", down)
    assert run(BufferProvider().discover_auth()).definitive is False


def test_tools_sign_each_request_with_the_current_token(monkeypatch):
    import httpx

    captured = {}

    class Client(_FakeMCPClient):
        def __init__(self, connections):
            super().__init__(connections)
            captured["auth"] = connections["buffer"].get("auth")

    monkeypatch.setattr("src.connectors.buffer.MultiServerMCPClient", Client)
    current = {"access_token": "first"}

    async def source():
        return current

    run(BufferProvider().get_tools({"access_token": "first"}, source))
    auth = captured["auth"]

    async def sign():
        request = httpx.Request(
            "POST",
            "https://mcp.buffer.com/mcp",
            headers={"Authorization": "Bearer first"},
        )
        return (await auth.async_auth_flow(request).__anext__()).headers[
            "Authorization"
        ]

    assert run(sign()) == "Bearer first"
    current["access_token"] = (
        "second"  # the token was refreshed after the tools were built
    )
    assert run(sign()) == "Bearer second"


def test_tools_without_a_source_keep_the_fixed_header(monkeypatch):
    captured = {}

    class Client(_FakeMCPClient):
        def __init__(self, connections):
            super().__init__(connections)
            captured["auth"] = connections["buffer"].get("auth")

    monkeypatch.setattr("src.connectors.buffer.MultiServerMCPClient", Client)
    run(BufferProvider().get_tools({"api_key": "k"}))
    assert captured["auth"] is None
