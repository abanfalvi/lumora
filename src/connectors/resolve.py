"""Resolve which connection an influencer publishes through."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any

from .oauth import ReconnectNeeded, refresh_if_expired


@dataclass(frozen=True)
class ResolvedConnection:
    provider: str
    connection_id: int
    channel_id: str
    channel_name: str
    credentials: dict[str, Any]
    connection_updated_at: str


# One per connection: a refresh token may only work once, so two refreshes of
# the same connection must never overlap. Enough because the app is one process.
_refresh_locks: dict[int, asyncio.Lock] = {}


async def fresh_credentials(connection_id: int) -> tuple[dict[str, Any], str] | None:
    """The connection's credentials and the `updated_at` they belong to, or
    None when the connection doesn't exist. An expired OAuth token is refreshed
    and persisted first.

    Raises ReconnectNeeded, and records it on the connection, when the sign-in
    is dead.
    """
    from ..api import db

    async with _refresh_locks.setdefault(connection_id, asyncio.Lock()):
        # Read under the lock: whoever held it before may have just refreshed them.
        found = db.get_connection_with_credentials(connection_id)
        if found is None:
            return None
        connection, credentials = found
        if connection["needs_reconnect"]:
            raise _reconnect_needed(connection)
        try:
            credentials, changed = await refresh_if_expired(credentials)
            # API keys carry no expiry, so only a spent OAuth token lands here.
            expires_at = credentials.get("expires_at")
            if (
                expires_at is not None
                and expires_at <= time.time()
                and not credentials.get("refresh_token")
            ):
                raise ReconnectNeeded("The saved sign-in expired.")
        except ReconnectNeeded:
            db.mark_needs_reconnect(connection_id)
            raise _reconnect_needed(connection) from None
        if changed:
            db.update_connection_credentials(connection_id, credentials)
            connection = db.get_connection(connection_id)  # for the new updated_at
        return (credentials, connection["updated_at"]) if connection else None


def _reconnect_needed(connection: dict[str, Any]) -> ReconnectNeeded:
    name = connection["label"] or connection["provider"]
    return ReconnectNeeded(
        f"Reconnect needed: sign in again to the connection '{name}' under Connectors."
    )


async def replace_credentials(connection_id: int, credentials: dict[str, Any]) -> None:
    """Save a new sign-in, without a refresh in flight overwriting it."""
    from ..api import db

    async with _refresh_locks.setdefault(connection_id, asyncio.Lock()):
        db.update_connection_credentials(connection_id, credentials)


async def resolve_for_influencer(slug: str | None) -> ResolvedConnection | None:
    """The influencer's mapped connection, with fresh credentials.

    None means "no mapping" — callers fall back to the provider's
    environment default. A mapping that can't be used raises instead, so
    nothing is published through the wrong account. The web-app import is lazy.
    """
    if not slug:
        return None
    from ..api import db

    resolved = db.resolve_influencer_connection(slug)
    if resolved is None:
        return None
    fresh = await fresh_credentials(resolved["connection_id"])
    if fresh is None:
        raise RuntimeError(
            f"The publishing connection of {slug} no longer exists; choose another one."
        )
    credentials, updated_at = fresh
    return ResolvedConnection(
        provider=resolved["provider"],
        connection_id=resolved["connection_id"],
        channel_id=resolved["channel_id"],
        channel_name=resolved["channel_name"],
        credentials=credentials,
        connection_updated_at=updated_at,
    )
