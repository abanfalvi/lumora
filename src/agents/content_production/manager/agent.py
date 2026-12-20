# Content Production Manager Agent
# Aim: Coordinate the work in the department
from dotenv import load_dotenv
from pathlib import Path

from langchain.agents import create_agent
from langchain.agents.middleware import ModelFallbackMiddleware

from ....connectors import get_provider
from ....connectors.resolve import ResolvedConnection, fresh_credentials, resolve_for_influencer
from ....models import chat_model, fallback_models
from ....tracing import prompt_link, track, versioned_prompt
from ...turn_guard import TurnGuard
from ..utils import checkpointer
from ....memory_store import shared_memory_store
from .state import ManagerState
from .tools import ManagerTools
from .guardrails import (
    make_apply_step_config,
    make_channel_guard,
    make_output_redactor,
    make_refuse_blocked_posts,
    verify_end,
)

load_dotenv()

content_manager_model = chat_model(
    "reasoning",
    temperature=0.2,
    max_tokens=2048
)

model_fallback = ModelFallbackMiddleware(*fallback_models("reasoning"))

SYSTEM_PROMPT, SYSTEM_PROMPT_VERSION = versioned_prompt("content_manager/system", Path(__file__).parents[1] / "SYSTEM_PROMPT.md")

# The manager's own tools. Publishing tools come from the influencer's
# connection and are added at build time.
_LOCAL_TOOLS = [
    ManagerTools.call_content_strategist_agent,
    ManagerTools.call_sm_content_writer_agent,
    ManagerTools.read_content_calendar,
    ManagerTools.mark_posted,
]


def build_step_config(publishing_tools):
    """The per-step tool sets for one built agent. Per-agent, not module-level:
    each influencer's agent carries its own publishing tools."""
    return {
        "content_creation": {"tools": [*_LOCAL_TOOLS, *publishing_tools]},
        "trace_auditing": {"tools": [ManagerTools.call_auditor]},
    }


def _provider_and_credentials(resolved: ResolvedConnection | None):
    if resolved is None:
        # No mapped connection: the provider's environment default (BUFFER_API_KEY).
        provider = get_provider("buffer")
        return provider, provider.default_credentials()
    return get_provider(resolved.provider), resolved.credentials


def _channel_note(resolved: ResolvedConnection | None, provider) -> str:
    if resolved is None:
        return ""
    return (
        "\n\n## Connected publishing channel\n"
        f"This influencer publishes through the {provider.display_name} connection "
        f"'{resolved.channel_name}' (channel id: {resolved.channel_id}). "
        "Always publish to this channel, never to any other channel the connection can see."
    )


async def _load_publishing_tools(provider, credentials, current_credentials=None):
    """The provider's tools for this connection. Patch point for tests."""
    return await provider.get_tools(credentials, current_credentials)


def _current_credentials(resolved: ResolvedConnection | None):
    """How the tools look up their token on each call. An agent keeps its tools
    for many turns and through slow media generation, so the token they were
    built with can expire before the post goes out."""
    if resolved is None:
        return None  # a fixed key from the environment never expires

    async def current() -> dict:
        fresh = await fresh_credentials(resolved.connection_id)
        if fresh is None:
            raise RuntimeError("The publishing connection was deleted; choose another one.")
        return fresh[0]

    return current


async def build_content_manager_agent(
    influencer_name: str | None = None,
    resolved: ResolvedConnection | None = None,
):
    provider, credentials = _provider_and_credentials(resolved)
    publishing_tools = await _load_publishing_tools(provider, credentials, _current_credentials(resolved))
    step_config = build_step_config(publishing_tools)
    channel_guard = [make_channel_guard(resolved.channel_id, provider, publishing_tools)] if resolved else []
    agent = create_agent(
        model=content_manager_model,
        tools=[
            ManagerTools.call_content_strategist_agent,
            ManagerTools.call_sm_content_writer_agent,
            ManagerTools.read_content_calendar,
            ManagerTools.call_auditor,
            ManagerTools.mark_posted,
            *publishing_tools,
        ],
        system_prompt=SYSTEM_PROMPT + _channel_note(resolved, provider),
        state_schema=ManagerState,
        name="content_manager",
        middleware=[
            TurnGuard(),
            prompt_link(SYSTEM_PROMPT_VERSION),
            make_apply_step_config(step_config),
            verify_end,
            model_fallback,
            make_refuse_blocked_posts(provider.read_only_tool_names()),
            *channel_guard,
            make_output_redactor(provider.sensitive_tool_outputs()),
        ],
        checkpointer=checkpointer,
        store=shared_memory_store,
        )
    return track(agent)


# The latest agent built for each influencer, with the key it was built for.
# It is replaced when the mapping or the connection's credentials change, since
# an agent's tools carry the access token they were loaded with.
_agent_cache: dict[str | None, tuple[tuple, object]] = {}


def _cache_key(resolved: ResolvedConnection | None) -> tuple:
    if resolved is None:
        return ("env-default",)
    return (
        resolved.provider,
        resolved.connection_id,
        resolved.channel_id,
        resolved.connection_updated_at,
    )


async def get_content_manager_agent(influencer_name: str | None = None):
    resolved = await resolve_for_influencer(influencer_name)
    key = _cache_key(resolved)
    cached = _agent_cache.get(influencer_name)
    if cached is not None and cached[0] == key:
        return cached[1]
    agent = await build_content_manager_agent(influencer_name, resolved)
    _agent_cache[influencer_name] = (key, agent)
    return agent
