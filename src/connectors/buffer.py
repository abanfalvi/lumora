from __future__ import annotations

import json
import os
from typing import Any

import httpx
from dotenv import load_dotenv
from langchain_mcp_adapters.client import MultiServerMCPClient

from .base import (
    AuthCapability,
    AuthField,
    Channel,
    CredentialSource,
    SchedulingProvider,
)

load_dotenv()


async def _fetch_json(url: str) -> dict:
    """GET a JSON document. Extracted so tests can stub the network."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.get(url)
        response.raise_for_status()
        return response.json()


def _payload(raw: Any) -> Any:
    """The data in a tool result. The MCP adapter returns a list of content
    blocks whose text holds the JSON; a list result may be one block per item."""
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError:
            return None
    if isinstance(raw, list) and any(
        isinstance(b, dict) and b.get("type") == "text" and "text" in b for b in raw
    ):
        parts = [
            _payload(b["text"])
            for b in raw
            if isinstance(b, dict) and isinstance(b.get("text"), str)
        ]
        return parts[0] if len(parts) == 1 else parts
    return raw


def _records(payload: Any, *keys: str) -> list[dict]:
    """The list of records in a payload: the payload itself, or the list under
    one of `keys`, however deep it is nested. A reply can come in several parts
    (the data, then a remark about it), so a list is searched part by part
    before its own items are taken as the records."""
    if isinstance(payload, list):
        for part in sorted(
            payload, key=lambda p: not isinstance(p, list)
        ):  # lists first
            if isinstance(part, (list, dict)) and (found := _records(part, *keys)):
                return found
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in keys:
            if isinstance(payload.get(key), list):
                return _records(payload[key])
        for value in payload.values():
            if isinstance(value, dict) and (found := _records(value, *keys)):
                return found
    return []


def _channel(item: dict) -> Channel | None:
    channel_id = (
        item.get("id")
        or item.get("_id")
        or item.get("channelId")
        or item.get("channel_id")
    )
    if channel_id is None:
        return None
    name = (
        item.get("displayName")
        or item.get("name")
        or item.get("handle")
        or item.get("username")
        or channel_id
    )
    service = item.get("service") or item.get("platform") or item.get("type") or ""
    return Channel(id=str(channel_id), name=str(name), service=str(service))


def _channel_ids(value: Any) -> set[str]:
    """Every channel id named anywhere in a tool's arguments or result."""
    found: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            name = key.replace("_", "").lower()
            if name in ("channelid", "channelids"):
                found.update(
                    str(i) for i in (item if isinstance(item, list) else [item]) if i
                )
            elif name == "channel" and isinstance(item, dict) and item.get("id"):
                found.add(str(item["id"]))
            else:
                found |= _channel_ids(item)
    elif isinstance(value, list):
        for item in value:
            found |= _channel_ids(item)
    return found


class _CurrentBearer(httpx.Auth):
    """Signs each request with the connection's token as it is right now."""

    def __init__(self, source: CredentialSource, token_of):
        self._source = source
        self._token_of = token_of

    async def async_auth_flow(self, request):
        token = self._token_of(await self._source())
        if token:
            request.headers["Authorization"] = f"Bearer {token}"
        yield request


class BufferProvider(SchedulingProvider):
    name = "buffer"
    display_name = "Buffer"
    transport = "mcp"
    description = "Schedule, publish, and analyze posts across your social channels."

    MCP_URL = "https://mcp.buffer.com/mcp"
    AUTH_METADATA_URL = "https://auth.buffer.com/.well-known/oauth-authorization-server"
    # Buffer's MCP server exposes raw schema tools we don't want the agent near.
    NOT_ALLOWED_TOOLS = (
        "introspect_schema",
        "execute_query",
        "execute_mutation",
        "list_ideas",
        "list_idea_groups",
        "create_idea",
        "list_tags",
        "get_tag",
        "create_tag",
        "update_tag",
        "delete_tag",
    )
    SCOPES = (
        "offline_access",
        "posts:read",
        "posts:write",
        "account:read",
        "channels:write",
        "assets:read",
        "assets:write",
    )
    # Read-only tools known by name; the guardrails treat every other provider
    # tool as publishing-capable until proven otherwise.
    READ_ONLY_TOOLS = frozenset(
        {
            "get_account",
            "list_channels",
            "get_channel",
            "list_posts",
            "get_post",
            "list_assets",
        }
    )
    CHANNELLESS_TOOLS = frozenset({"upload_asset", "upload_client_file"})
    SENSITIVE_OUTPUT_TOOLS = frozenset({"get_account"})
    CHANNEL_LISTING_TOOLS = (
        "list_channels",
        "get_channels",
        "list_profiles",
        "get_profiles",
    )

    def auth_fields(self) -> list[AuthField]:
        return [AuthField(key="api_key", label="Buffer API key")]

    async def discover_auth(self) -> AuthCapability:
        try:
            meta = await _fetch_json(self.AUTH_METADATA_URL)
        except Exception:
            # Unreachable is not "no OAuth": say so, so the answer isn't remembered.
            return AuthCapability(
                kind="api_key", fields=tuple(self.auth_fields()), definitive=False
            )
        if meta.get("registration_endpoint"):
            return AuthCapability(
                kind="oauth",
                registration="dynamic",
                authorization_endpoint=meta.get("authorization_endpoint"),
                token_endpoint=meta.get("token_endpoint"),
                registration_endpoint=meta["registration_endpoint"],
                scopes=self.SCOPES,
            )
        return AuthCapability(kind="api_key", fields=tuple(self.auth_fields()))

    def default_credentials(self) -> dict[str, Any]:
        return {"api_key": os.getenv("BUFFER_API_KEY")}

    def _token(self, credentials: dict[str, Any]) -> str:
        return str(
            credentials.get("access_token") or credentials.get("api_key") or ""
        ).strip()

    async def get_tools(
        self,
        credentials: dict[str, Any],
        current_credentials: CredentialSource | None = None,
    ) -> list[Any]:
        token = self._token(credentials)
        if not token:
            raise RuntimeError(
                "No Buffer credential: enter an API key, connect a Buffer connection or set BUFFER_API_KEY."
            )
        connection: dict[str, Any] = {
            "transport": "http",
            "url": self.MCP_URL,
            "headers": {"Authorization": f"Bearer {token}"},
        }
        if current_credentials is not None:
            connection["auth"] = _CurrentBearer(current_credentials, self._token)
        client = MultiServerMCPClient({"buffer": connection})
        tools = await client.get_tools()
        return [t for t in tools if t.name not in self.NOT_ALLOWED_TOOLS]

    def read_only_tool_names(self) -> set[str]:
        return set(self.READ_ONLY_TOOLS)

    def channelless_tool_names(self) -> set[str]:
        return set(self.CHANNELLESS_TOOLS)

    async def target_channels(
        self, tool_name: str, args: dict[str, Any], tools: list[Any]
    ) -> set[str]:
        """Creating a post names its channel. Editing or deleting one names only
        the post, so its channel is looked up."""
        channels = _channel_ids(args)
        if post_id := args.get("postId"):
            get_post = next((t for t in tools if t.name == "get_post"), None)
            post_channels = (
                _channel_ids(_payload(await get_post.ainvoke({"postId": post_id})))
                if get_post
                else set()
            )
            if not post_channels:
                return set()
            channels |= post_channels
        return channels

    def sensitive_tool_outputs(self) -> set[str]:
        return set(self.SENSITIVE_OUTPUT_TOOLS)

    async def list_channels(self, credentials: dict[str, Any]) -> list[Channel]:
        tools = await self.get_tools(credentials)
        listing = next((t for t in tools if t.name in self.CHANNEL_LISTING_TOOLS), None)
        if listing is None:
            raise NotImplementedError(
                "This Buffer connection exposes no channel-listing tool; "
                "enter the channel id manually."
            )
        channels = []
        for args in await self._listing_args(listing, tools):
            payload = _payload(await listing.ainvoke(args))
            records = _records(
                payload, "channels", "profiles", "items", "data", "results"
            )
            if not records and isinstance(payload, dict):
                records = [payload]  # a single channel comes without a list
            channels += [c for c in map(_channel, records) if c is not None]
        if not channels:
            raise RuntimeError(
                "Buffer listed no channels; enter the channel id manually."
            )
        return channels

    async def _listing_args(self, listing: Any, tools: list[Any]) -> list[dict]:
        """One set of arguments per organization: Buffer lists channels per organization."""
        if "organizationId" not in listing.args:
            return [{}]
        account = next((t for t in tools if t.name == "get_account"), None)
        payload = _payload(await account.ainvoke({})) if account else None
        records = _records(payload, "organizations")
        organizations = [
            i for o in records if (i := o.get("organizationId") or o.get("id"))
        ]
        if not organizations:
            raise RuntimeError(
                "Couldn't read the account's Buffer organizations; enter the channel id manually."
            )
        return [{"organizationId": organization} for organization in organizations]
