import os
from pathlib import Path

from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain.agents.middleware import (
    ModelFallbackMiddleware,
    ToolErrorMiddleware,
    dynamic_prompt,
)
from langchain.agents.middleware.types import ModelRequest

from .....memory_store import shared_memory_store
from .....models import chat_model, fallback_models
from .....paths import influencer_path
from .....tracing import prompt_link, track, versioned_prompt
from ....send_backs import reset_send_backs
from ....turn_guard import TurnGuard
from ...utils import checkpointer, on_tool_error, verify_artifact
from .state import PersonalityState
from .tools import AgentTools

load_dotenv()

personality_model = chat_model(
    "multimodal", temperature=0.4, max_tokens=4096, frequency_penalty=0.3
)

model_fallback = ModelFallbackMiddleware(*fallback_models("multimodal"))

SYSTEM_PROMPT, SYSTEM_PROMPT_VERSION = versioned_prompt(
    "personality_agent/system", Path(__file__).parent / "SYSTEM_PROMPT.md"
)


@dynamic_prompt
def inject_character_design(request: ModelRequest) -> str:
    prompt = SYSTEM_PROMPT

    influencer_name = request.state.get("influencer_name")
    if not influencer_name:
        return prompt
    path = influencer_path(influencer_name, "CHARACTER.md")
    if not os.path.exists(path):
        return prompt
    with open(path, encoding="utf-8") as f:
        character = f.read()
    return f"{prompt}\n\n---\n\nThe following character has already been designed. Keep personality and voice choices consistent with it:\n\n{character}"


all_tools = [
    AgentTools.append_content,
    AgentTools.edit_influencer_personality,
    AgentTools.read_influencer_personality,
    AgentTools.preview_voice,
    AgentTools.select_influencer_voice,
    AgentTools.check_existing_influencers,
]

personality_agent = create_agent(
    model=personality_model,
    tools=all_tools,
    system_prompt=SYSTEM_PROMPT,
    middleware=[
        TurnGuard(),
        prompt_link(SYSTEM_PROMPT_VERSION),
        reset_send_backs,
        inject_character_design,
        ToolErrorMiddleware(
            on_error=on_tool_error,
            tools=["append_content", "edit_influencer_personality"],
        ),
        model_fallback,
        verify_artifact,
    ],
    name="personality_agent",
    state_schema=PersonalityState,
    checkpointer=checkpointer,
    store=shared_memory_store,
)

personality_agent = track(personality_agent)
