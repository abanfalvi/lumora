"""Resolve which connection an influencer publishes through."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from .oauth import refresh_if_expired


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
    """
    from ..api import db

    async with _refresh_locks.setdefault(connection_id, asyncio.Lock()):
        # Read under the lock: whoever held it before may have just refreshed them.
        credentials = db.get_connection_credentials(connection_id)
        if credentials is None:
            return None
        credentials, changed = await refresh_if_expired(credentials)
        if changed:
            db.update_connection_credentials(connection_id, credentials)
        connection = db.get_connection(connection_id)
        return (credentials, connection["updated_at"]) if connection else None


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
        raise RuntimeError(f"The publishing connection of {slug} no longer exists; choose another one.")
    credentials, updated_at = fresh
    return ResolvedConnection(
        provider=resolved["provider"],
        connection_id=resolved["connection_id"],
        channel_id=resolved["channel_id"],
        channel_name=resolved["channel_name"],
        credentials=credentials,
        connection_updated_at=updated_at,
    )
