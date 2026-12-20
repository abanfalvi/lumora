import logging
from typing import Any, Awaitable, Callable

from langchain.agents.middleware import wrap_model_call, after_agent, wrap_tool_call
from langchain.agents.middleware.pii import detect_email
from langchain.agents.middleware.types import ModelRequest, ModelResponse, ToolCallRequest
from langchain_core.messages import ToolMessage, HumanMessage
from langgraph.runtime import Runtime
from langgraph.types import Command

from .state import ManagerState
from .tools import ManagerTools
from ..blocked import blocked_entry_in
from ....connectors import SchedulingProvider

logger = logging.getLogger(__name__)

# The manager's own tools, per step. Publishing tools are added per agent at
# build time — each influencer may publish through a different connection — so
# this module-level config holds only the local tools; agent.py builds its own
# copy and wraps it with make_apply_step_config.
STEP_CONFIG = {
    "content_creation": {
        "tools": [
            ManagerTools.call_content_strategist_agent,
            ManagerTools.call_sm_content_writer_agent,
            ManagerTools.read_content_calendar,
            ManagerTools.mark_posted
        ]
    },
    "trace_auditing": {
        "tools": [ManagerTools.call_auditor]
    }
}


def _redact(text: str) -> str:
    matches = detect_email(text)
    for m in sorted(matches, key=lambda m: m["start"], reverse=True):
        text = text[: m["start"]] + f"[REDACTED_{m['type'].upper()}]" + text[m["end"] :]
    return text


def make_apply_step_config(step_config: dict):
    """Build the per-step tool-restriction middleware for one agent.

    A factory, not a module-level middleware: each influencer's agent carries
    its own publishing tools, so the config must not be shared global state.
    """
    @wrap_model_call
    async def apply_step_config(
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        """Configure agent behavior based on the current step."""
        active_agent = request.state.get("active_step")

        # Look up step configuration
        stage_config = step_config[active_agent]

        # Inject system prompt and step-specific tools
        request = request.override(
            tools=stage_config["tools"],
        )

        return await handler(request)

    return apply_step_config


def make_output_redactor(tool_names: set[str]):
    """Build the middleware that redacts PII from the given tools' outputs.

    The tool names come from the provider's `sensitive_tool_outputs`.
    """
    @wrap_tool_call
    async def redact_sensitive_outputs(
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]],
    ) -> ToolMessage | Command:
        result = await handler(request)
        if request.tool_call["name"] not in tool_names:
            return result
        if isinstance(result, ToolMessage) and result.content:
            return result.model_copy(update={"content": _redact(str(result.content))})
        if isinstance(result, Command) and result.update.get("messages"):
            msgs = list(result.update["messages"])
            msgs[0] = msgs[0].model_copy(update={"content": _redact(str(msgs[0].content))})
            return Command(update={**result.update, "messages": msgs})
        return result

    return redact_sensitive_outputs


# The manager's own tools. Everything else it can call is the provider's.
_LOCAL_TOOLS = {
    "call_content_strategist_agent", "call_sm_content_writer_agent", "read_content_calendar",
    "call_auditor", "mark_posted",
}


def make_refuse_blocked_posts(read_only_tools: set[str] | None = None):
    """Build the middleware that keeps a BLOCKED calendar entry's media and
    caption away from publishing-capable tools.

    Local tools and the provider's declared read-only tools are exempt;
    everything else is treated as publishing-capable — the safe default.
    """
    exempt = _LOCAL_TOOLS | set(read_only_tools or ())

    @wrap_tool_call
    async def refuse_blocked(request: ToolCallRequest, handler: Callable) -> ToolMessage | Command:
        name = request.tool_call["name"]
        if name not in exempt:
            entry = blocked_entry_in(request.state.get("influencer_name"), request.tool_call["args"])
            if entry is not None:
                return ToolMessage(
                    content=f"Refused: entry {entry['id']} is BLOCKED and must not be published. {' '.join(entry['blocked_by'].values())}",
                    name=name,
                    tool_call_id=request.tool_call["id"],
                    status="error",
                )
        return await handler(request)

    return refuse_blocked


def make_channel_guard(channel_id: str, provider: SchedulingProvider, tools: list):
    """Build the middleware that keeps an influencer on its own channel.

    A connection is shared, so its tools reach every channel of the account.
    A call that may publish runs only when it is known to act on `channel_id`
    and nothing else.
    """
    exempt = _LOCAL_TOOLS | provider.read_only_tool_names() | provider.channelless_tool_names()

    @wrap_tool_call
    async def keep_to_channel(request: ToolCallRequest, handler: Callable) -> ToolMessage | Command:
        name = request.tool_call["name"]
        if name in exempt:
            return await handler(request)
        try:
            targets = await provider.target_channels(name, request.tool_call["args"], tools)
        except Exception:
            logger.exception("Could not tell which channel %s acts on", name)
            targets = set()
        if targets == {channel_id}:
            return await handler(request)
        reason = f"it acts on {', '.join(sorted(targets))}" if targets else "its channel could not be determined"
        return ToolMessage(
            content=f"Refused: {reason}. This influencer may only publish to channel {channel_id}.",
            name=name,
            tool_call_id=request.tool_call["id"],
            status="error",
        )

    return keep_to_channel


MAX_VERIFY_END_RETRIES = 3


@after_agent(can_jump_to=["model"])
def verify_end(state: ManagerState, runtime: Runtime) -> dict[str, Any] | None:
    past_messages = state.get("messages", [])
    last_tool_message = next((m for m in reversed(past_messages) if isinstance(m, ToolMessage)), None)
    if last_tool_message is None or last_tool_message.name in [
        "call_content_strategist_agent", "call_sm_content_writer_agent", "call_auditor", "mark_posted"
    ]:
        # Reset so a later task in the same thread starts this count fresh.
        return {"verify_end_retries": 0} if state.get("verify_end_retries") else None

    retries = state.get("verify_end_retries", 0) + 1
    if retries > MAX_VERIFY_END_RETRIES:
        return {"verify_end_retries": 0}

    return {
        "jump_to": "model",
        "verify_end_retries": retries,
        "messages": [
            HumanMessage(content=(
                "Your last tool call was not directed to call_content_strategist_agent, "
                "call_sm_content_writer_agent, or call_auditor. Your task might not be finished yet!"
            ))
        ],
    }
