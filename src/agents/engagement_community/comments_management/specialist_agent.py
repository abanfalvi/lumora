from collections.abc import Callable
from pathlib import Path

from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain.agents.middleware import (
    ModelFallbackMiddleware,
    ToolCallLimitMiddleware,
    wrap_model_call,
)
from langchain.agents.middleware.types import ModelRequest, ModelResponse

from ....memory_store import shared_memory_store
from ....models import chat_model, fallback_models
from ....paths import influencer_path
from ....tracing import prompt_link, track, versioned_prompt
from ...persona_summaries import stored_summary
from ...turn_guard import TurnGuard
from ..utils import checkpointer
from .guardrails import moderate_reply
from .state import EngagementState
from .tools import AgentTools

load_dotenv()

response_handling_model = chat_model("everyday", temperature=0.2, max_tokens=2048)

model_fallback = ModelFallbackMiddleware(*fallback_models("everyday"))

SYSTEM_PROMPT, SYSTEM_PROMPT_VERSION = versioned_prompt(
    "engagement_specialist/system", Path(__file__).parent / "SYSTEM_PROMPT.md"
)

all_tools = [
    AgentTools.get_comments,
    AgentTools.get_media_insights,
    AgentTools.get_threads_media_insights,
    AgentTools.list_recent_media,
    AgentTools.reply_to_comment,
]

STEP_CONFIG = {
    "get_insights": {
        "tools": [
            AgentTools.get_media_insights,
            AgentTools.get_threads_media_insights,
            AgentTools.list_recent_media,
        ]
    },
    "answer_comments": {},
}


@wrap_model_call
def apply_step_config(
    request: ModelRequest,
    handler: Callable[[ModelRequest], ModelResponse],
) -> ModelResponse:
    step = request.state.get("active_step", "get_insights")
    if step == "answer_comments":
        return handler(request)

    step_config = STEP_CONFIG[step]
    request = request.override(tools=step_config["tools"])
    return handler(request)


@wrap_model_call
def extend_system_prompt_config(
    request: ModelRequest,
    handler: Callable[[ModelRequest], ModelResponse],
) -> ModelResponse:
    influencer_name = request.state.get("influencer_name")

    # The stored summary, or the file itself while there is no valid one.
    persona = []
    for identity in ("PERSONALITY", "BACKSTORY"):
        summary = stored_summary(shared_memory_store, influencer_name, identity)
        path = influencer_path(influencer_name, f"{identity}.md")
        if summary:
            persona.append(str(summary))
        elif path.exists():
            persona.append(path.read_text(encoding="utf-8"))

    persona_note = ""
    if len(persona) == 2:
        persona_note = f"\n\nIn any of your interactions, stick to the following personality: {persona[0]} and {persona[1]}"

    request = request.override(system_prompt=f"{SYSTEM_PROMPT}{persona_note}")
    return handler(request)


response_engagement_agent = create_agent(
    model=response_handling_model,
    tools=all_tools,
    system_prompt=SYSTEM_PROMPT,
    middleware=[
        TurnGuard(),
        prompt_link(SYSTEM_PROMPT_VERSION),
        moderate_reply,
        ToolCallLimitMiddleware(tool_name="reply_to_comment", run_limit=5),
        extend_system_prompt_config,
        apply_step_config,
        model_fallback,
    ],
    state_schema=EngagementState,
    name="engagement_specialist",
    checkpointer=checkpointer,
)

response_engagement_agent = track(response_engagement_agent)
