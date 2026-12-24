"""OAuth 2.1 helpers for providers that support it"""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
from dataclasses import dataclass
from urllib.parse import urlencode

import httpx

from .base import AuthCapability, SchedulingProvider


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def generate_pkce() -> tuple[str, str]:
    """(code_verifier, code_challenge) for the S256 method."""
    verifier = _b64url(secrets.token_bytes(32))
    challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
    return verifier, challenge


async def register_client(
    capability: AuthCapability, client_name: str, redirect_uri: str
) -> dict:
    """Dynamic client registration (RFC 7591). Returns the client metadata."""
    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.post(
            capability.registration_endpoint,
            json={
                "client_name": client_name,
                "redirect_uris": [redirect_uri],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "none",
                "scope": " ".join(capability.scopes),
            },
        )
        response.raise_for_status()
        return response.json()


def build_authorize_url(
    capability: AuthCapability,
    client_id: str,
    redirect_uri: str,
    state: str,
    challenge: str,
) -> str:
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": " ".join(capability.scopes),
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return f"{capability.authorization_endpoint}?{urlencode(params)}"


async def exchange_code(
    capability: AuthCapability,
    client_id: str,
    redirect_uri: str,
    code: str,
    verifier: str,
) -> dict:
    """Swap the authorization code for tokens (public client, PKCE)."""
    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.post(
            capability.token_endpoint,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "code_verifier": verifier,
            },
        )
        response.raise_for_status()
        return response.json()


def credentials_from_token(
    token: dict, client_id: str, capability: AuthCapability
) -> dict:
    return {
        "access_token": token["access_token"],
        "refresh_token": token.get("refresh_token"),
        "expires_at": int(time.time()) + int(token.get("expires_in", 3600)),
        "client_id": client_id,
        "token_endpoint": capability.token_endpoint,
        "scopes": list(capability.scopes),
    }


class ReconnectNeeded(RuntimeError):
    """The sign-in is dead: only the user signing in again can fix it."""


# RFC 6749 token errors that retrying can't fix.
_DEAD_GRANT_ERRORS = {"invalid_grant", "invalid_client", "unauthorized_client"}


def _is_dead_grant(response: httpx.Response) -> bool:
    if response.status_code not in (400, 401):
        return False
    try:
        return response.json().get("error") in _DEAD_GRANT_ERRORS
    except (ValueError, AttributeError):
        return False


async def refresh_if_expired(credentials: dict) -> tuple[dict, bool]:
    """(credentials, changed): refresh the access token when it has expired.

    Without a refresh token there is nothing to do. Raises ReconnectNeeded
    when the provider rejects the refresh token or the client for good.
    """
    if credentials.get("expires_at", 0) > time.time() + 60 or not credentials.get(
        "refresh_token"
    ):
        return credentials, False
    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.post(
            credentials["token_endpoint"],
            data={
                "grant_type": "refresh_token",
                "refresh_token": credentials["refresh_token"],
                "client_id": credentials["client_id"],
            },
        )
        if _is_dead_grant(response):
            raise ReconnectNeeded("The provider rejected the saved sign-in.")
        response.raise_for_status()
        token = response.json()
    return (
        {
            **credentials,
            "access_token": token["access_token"],
            "refresh_token": token.get("refresh_token", credentials["refresh_token"]),
            "expires_at": int(time.time()) + int(token.get("expires_in", 3600)),
        },
        True,
    )


@dataclass
class PendingFlow:
    """Everything the callback needs to finish an OAuth flow."""

    provider: str
    label: str
    capability: AuthCapability
    client_id: str
    code_verifier: str
    redirect_uri: str
    connection_id: int | None = (
        None  # set when signing in again to an existing connection
    )


class OAuthBroker:
    """Holds in-flight OAuth flows. In-memory: a server restart simply
    means starting the flow again."""

    def __init__(self, callback_url: str):
        self.callback_url = callback_url
        self._pending: dict[str, PendingFlow] = {}

    async def start(
        self, provider: SchedulingProvider, label: str, connection_id: int | None = None
    ) -> str:
        """Register the client and return the URL to send the user to."""
        capability = await provider.discover_auth()
        if capability.kind != "oauth" or not capability.registration_endpoint:
            raise RuntimeError(f"{provider.display_name} does not support OAuth")
        registration = await register_client(
            capability, provider.display_name, self.callback_url
        )
        verifier, challenge = generate_pkce()
        state = secrets.token_urlsafe(16)
        self._pending[state] = PendingFlow(
            provider=provider.name,
            label=label,
            capability=capability,
            client_id=registration["client_id"],
            code_verifier=verifier,
            redirect_uri=self.callback_url,
            connection_id=connection_id,
        )
        return build_authorize_url(
            capability, registration["client_id"], self.callback_url, state, challenge
        )

    async def complete(self, state: str, code: str) -> tuple[PendingFlow, dict]:
        """Exchange the code for tokens. Returns (the finished flow, credentials)."""
        pending = self._pending.pop(state, None)
        if pending is None:
            raise RuntimeError(
                "Unknown or expired OAuth state; start the connection again."
            )
        token = await exchange_code(
            pending.capability,
            pending.client_id,
            pending.redirect_uri,
            code,
            pending.code_verifier,
        )
        return pending, credentials_from_token(
            token, pending.client_id, pending.capability
        )
