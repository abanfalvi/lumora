"""The contract every scheduling provider implements.

Transport (how tools are reached: an MCP server or plain REST) and auth
(OAuth or API key) are orthogonal — the agent layer only ever sees the
tools a provider returns from `get_tools`.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

# Returns the connection's current credentials, refreshed when they have expired.
CredentialSource = Callable[[], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class AuthField:
    """One credential input the UI must collect for API-key auth."""

    key: str
    label: str
    secret: bool = True


@dataclass(frozen=True)
class AuthCapability:
    """What `discover_auth` found out about how this provider authenticates."""

    kind: str  # "oauth" | "api_key"
    registration: str | None = None  # "dynamic" (RFC 7591) | "manual" | None
    authorization_endpoint: str | None = None
    token_endpoint: str | None = None
    registration_endpoint: str | None = None
    scopes: tuple[str, ...] = ()
    fields: tuple[AuthField, ...] = ()
    # False when this is only a fallback because the metadata couldn't be read,
    # so callers must not remember it.
    definitive: bool = True


@dataclass(frozen=True)
class Channel:
    """One social account a connection can publish to."""

    id: str
    name: str
    service: str = ""


class SchedulingProvider(ABC):
    name: str
    display_name: str
    transport: str  # "mcp" | "rest"
    description: str = ""
    # An image URL or a short text mark; empty means the UI draws a letter avatar.
    icon: str = ""

    @abstractmethod
    def auth_fields(self) -> list[AuthField]:
        """The credential inputs for API-key auth."""

    async def discover_auth(self) -> AuthCapability:
        """Probe the provider's auth metadata. Default: API-key only.

        Providers with OAuth override this to read their well-known
        metadata; a registration endpoint there means dynamic client
        registration (RFC 7591) is available.
        """
        return AuthCapability(kind="api_key", fields=tuple(self.auth_fields()))

    @abstractmethod
    async def get_tools(
        self, credentials: dict[str, Any], current_credentials: CredentialSource | None = None
    ) -> list[Any]:
        """The langchain tools this connection exposes to the agent.

        The tools outlive one request, so an OAuth token baked into them can
        expire while an agent works. With `current_credentials`, a provider
        should ask it for the token on every call instead.
        """

    def default_credentials(self) -> dict[str, Any]:
        """Credentials from the environment, for influencers without a channel
        of their own. `get_tools` never falls back to these by itself, so a
        broken connection cannot publish through another account."""
        return {}

    async def test_connection(self, credentials: dict[str, Any]) -> str | None:
        """None when the credential works, otherwise the error message."""
        try:
            await self.get_tools(credentials)
        except Exception as exc:
            return str(exc)
        return None

    async def list_channels(self, credentials: dict[str, Any]) -> list[Channel]:
        raise NotImplementedError(f"{self.display_name} does not expose channel listing yet")

    def read_only_tool_names(self) -> set[str]:
        """Tools that cannot publish. Everything else is treated as
        publishing-capable by the guardrails — the safe default."""
        return set()

    def channelless_tool_names(self) -> set[str]:
        """Tools that write, but not to any channel (media uploads)."""
        return set()

    async def target_channels(self, tool_name: str, args: dict[str, Any], tools: list[Any]) -> set[str]:
        """The ids of the channels this tool call would act on. Empty when they
        can't be told, which the guardrails treat as a reason to refuse."""
        return set()

    def sensitive_tool_outputs(self) -> set[str]:
        """Tools whose outputs may contain PII and get redacted."""
        return set()
