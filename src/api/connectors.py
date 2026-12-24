"""Connection management: providers, connections, OAuth, channel mappings.

Credentials are never serialized back to the client — connections list
metadata only, and the decrypted secrets stay server-side.
"""

from __future__ import annotations

import os
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from ..connectors import get_provider, list_providers
from ..connectors.base import AuthCapability
from ..connectors.oauth import OAuthBroker, ReconnectNeeded
from ..connectors.resolve import fresh_credentials, replace_credentials
from . import db

router = APIRouter(prefix="/api/connectors")

# A definitive discovery result is stable per provider, so probe once and cache.
# A fallback (the metadata was unreachable) is only trusted briefly: remembering
# it would hide the OAuth option until the server restarts.
_auth_cache: dict[str, AuthCapability] = {}
_fallback_cache: dict[str, tuple[float, AuthCapability]] = {}
FALLBACK_TTL_SECONDS = 30.0
_broker: OAuthBroker | None = None


async def _capability(provider_name: str) -> AuthCapability:
    if provider_name in _auth_cache:
        return _auth_cache[provider_name]
    fallback = _fallback_cache.get(provider_name)
    if fallback is not None and fallback[0] > time.monotonic():
        return fallback[1]
    capability = await get_provider(provider_name).discover_auth()
    if capability.definitive:
        _auth_cache[provider_name] = capability
        _fallback_cache.pop(provider_name, None)
    else:
        _fallback_cache[provider_name] = (
            time.monotonic() + FALLBACK_TTL_SECONDS,
            capability,
        )
    return capability


def _broker_for(request: Request) -> OAuthBroker:
    global _broker
    callback = str(request.base_url).rstrip("/") + "/api/connectors/oauth/callback"
    if _broker is None or _broker.callback_url != callback:
        _broker = OAuthBroker(callback)
    return _broker


def _provider_or_404(provider_name: str):
    try:
        return get_provider(provider_name)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from None


async def _fresh_or_409(connection_id: int):
    try:
        return await fresh_credentials(connection_id)
    except ReconnectNeeded as exc:
        raise HTTPException(409, str(exc)) from None


# ---------- providers ----------


def _provider_option(
    provider, capability: AuthCapability, connections: list[dict]
) -> dict:
    mine = [c for c in connections if c["provider"] == provider.name]
    return {
        "name": provider.name,
        "display_name": provider.display_name,
        "description": provider.description,
        "icon": provider.icon,
        "transport": provider.transport,
        "connected": bool(mine),
        "connection_count": len(mine),
        "reconnect_count": sum(c["needs_reconnect"] for c in mine),
        "auth": {
            "kind": capability.kind,
            "registration": capability.registration,
            "fields": [
                {"key": f.key, "label": f.label, "secret": f.secret}
                for f in capability.fields
            ],
        },
    }


@router.get("/providers")
async def list_provider_options():
    connections = db.list_connections()
    options = []
    for provider in list_providers():
        capability = await _capability(provider.name)
        options.append(_provider_option(provider, capability, connections))
    return options


@router.get("/providers/{provider_name}")
async def get_provider_option(provider_name: str):
    provider = _provider_or_404(provider_name)
    capability = await _capability(provider_name)
    connections = db.list_connections()
    option = _provider_option(provider, capability, connections)
    option["connections"] = [c for c in connections if c["provider"] == provider_name]
    return option


@router.get("/providers/{provider_name}/tools")
async def list_provider_tools(provider_name: str):
    """The tools this provider's most recent connection exposes. Empty when
    nothing is connected — the UI shows a 'connect to use tools' state."""
    provider = _provider_or_404(provider_name)
    mine = [c for c in db.list_connections() if c["provider"] == provider_name]
    if not mine:
        return []
    connection = next((c for c in mine if not c["needs_reconnect"]), mine[0])
    fresh = await _fresh_or_409(connection["id"])
    if fresh is None:
        return []
    credentials, _ = fresh
    try:
        tools = await provider.get_tools(credentials)
    except Exception as exc:
        raise HTTPException(502, f"Couldn't list tools: {exc}") from None
    return [{"name": t.name} for t in tools]


# ---------- connections ----------


@router.get("/connections")
def list_connections():
    return db.list_connections()


class ConnectionIn(BaseModel):
    provider: str
    label: str = Field(default="", max_length=80)
    credentials: dict


@router.post("/connections", status_code=201)
async def create_connection(body: ConnectionIn):
    provider = _provider_or_404(body.provider)
    capability = await _capability(body.provider)
    if capability.kind == "oauth":
        raise HTTPException(
            400,
            f"{provider.display_name} supports OAuth — connect through the OAuth flow instead.",
        )
    error = await provider.test_connection(body.credentials)
    if error:
        raise HTTPException(422, f"Connection test failed: {error}")
    return db.create_connection(
        body.provider, body.label.strip(), "api_key", body.credentials
    )


class TestIn(BaseModel):
    provider: str
    credentials: dict


@router.post("/connections/test")
async def test_connection(body: TestIn):
    provider = _provider_or_404(body.provider)
    error = await provider.test_connection(body.credentials)
    return {"ok": error is None, "error": error}


@router.delete("/connections/{connection_id}", status_code=204)
def delete_connection(connection_id: int):
    # Deleting it would also drop the mappings, and those influencers would
    # go on publishing through the default account.
    if users := db.connection_users(connection_id):
        raise HTTPException(
            409,
            f"{', '.join(users)} still publish through this connection. Change or clear their channel first.",
        )
    db.delete_connection(connection_id)


@router.get("/connections/{connection_id}/channels")
async def list_channels(connection_id: int):
    connection = db.get_connection(connection_id)
    if connection is None:
        raise HTTPException(404, "Connection not found")
    provider = _provider_or_404(connection["provider"])
    fresh = await _fresh_or_409(connection_id)
    if fresh is None:  # deleted in the meantime
        raise HTTPException(404, "Connection not found")
    credentials, _ = fresh
    try:
        channels = await provider.list_channels(credentials)
    except NotImplementedError as exc:
        raise HTTPException(422, str(exc)) from None
    except Exception as exc:
        raise HTTPException(502, f"Couldn't list channels: {exc}") from None
    return [{"id": c.id, "name": c.name, "service": c.service} for c in channels]


# ---------- OAuth ----------


@router.get("/providers/{provider_name}/oauth/start")
async def oauth_start(
    provider_name: str,
    request: Request,
    label: str = "",
    connection_id: int | None = None,
):
    """Start signing in. With `connection_id`, the result replaces that
    connection's sign-in, so its channel mappings stay."""
    provider = _provider_or_404(provider_name)
    if connection_id is not None:
        connection = db.get_connection(connection_id)
        if connection is None or connection["provider"] != provider_name:
            raise HTTPException(404, "Connection not found")
    try:
        url = await _broker_for(request).start(provider, label.strip(), connection_id)
    except Exception as exc:
        raise HTTPException(
            502, f"Couldn't start OAuth with {provider.display_name}: {exc}"
        ) from None
    return {"url": url}


def _frontend_url() -> str:
    """Where the web app is served, for sending the browser back after OAuth.

    The provider redirects the browser to this backend. Behind the Vite dev
    server the app lives on another origin (FRONTEND_URL=http://localhost:5173);
    when the backend serves the built app itself, it is empty and the redirect
    stays on the backend's own origin.
    """
    return os.getenv("FRONTEND_URL", "").strip().rstrip("/")


@router.get("/oauth/callback")
async def oauth_callback(
    request: Request, code: str = "", state: str = "", error: str = ""
):
    if error:
        raise HTTPException(400, f"OAuth failed: {error}")
    try:
        flow, credentials = await _broker_for(request).complete(state, code)
    except Exception as exc:
        raise HTTPException(400, str(exc)) from None
    if flow.connection_id is None:
        db.create_connection(flow.provider, flow.label, "oauth", credentials)
    elif db.get_connection(flow.connection_id) is None:
        raise HTTPException(
            404, "That connection was deleted while you were signing in."
        )
    else:
        await replace_credentials(flow.connection_id, credentials)
    return RedirectResponse(f"{_frontend_url()}/#/connectors/{flow.provider}")


# ---------- channel mappings ----------


@router.get("/influencers/{influencer_id}/channel")
def get_mapping(influencer_id: int):
    return {"mapping": db.get_channel_mapping(influencer_id)}


class MappingIn(BaseModel):
    connection_id: int
    channel_id: str = Field(min_length=1)
    channel_name: str = ""


@router.put("/influencers/{influencer_id}/channel")
def put_mapping(influencer_id: int, body: MappingIn):
    if db.get_influencer(influencer_id) is None:
        raise HTTPException(404, "Influencer not found")
    if db.get_connection(body.connection_id) is None:
        raise HTTPException(404, "Connection not found")
    return db.set_channel_mapping(
        influencer_id, body.connection_id, body.channel_id, body.channel_name
    )


@router.delete("/influencers/{influencer_id}/channel", status_code=204)
def delete_mapping(influencer_id: int):
    db.delete_channel_mapping(influencer_id)
