# Backstory Agent
# Aim: Design the interests, relationships and life narratives for the influencer

from dotenv import load_dotenv
from pathlib import Path
import os

from langchain.agents import create_agent
from langchain.agents.middleware import dynamic_prompt, ToolErrorMiddleware, ModelFallbackMiddleware
from langchain.agents.middleware.types import ModelRequest

from .....models import chat_model, fallback_models
from .....tracing import prompt_link, track, versioned_prompt
from ....turn_guard import TurnGuard
from ....send_backs import reset_send_backs
from .tools import AgentTools
from .state import BackstoryState
from ...utils import checkpointer, on_tool_error, verify_artifact, render_available_skills
from .....memory_store import shared_memory_store

load_dotenv()

backstory_model = chat_model(
    "everyday",
    temperature=0.4,
    max_tokens=4096,
    frequency_penalty=0.3
)

model_fallback = ModelFallbackMiddleware(*fallback_models("everyday"))

SYSTEM_PROMPT, SYSTEM_PROMPT_VERSION = versioned_prompt("backstory_agent/system", Path(__file__).parent / "SYSTEM_PROMPT.md")

SKILLS_PATH = r"src\agents\persona_identity\specialists\backstory_agent\skills"

@dynamic_prompt
def inject_character_design(request: ModelRequest) -> str:
    prompt = SYSTEM_PROMPT

    skills = render_available_skills(SKILLS_PATH)
    if skills:
        prompt = f"{prompt}\n\n---\n\nThe following skills from past runs are available to guide your work:\n\n{skills}"

    influencer_name = request.state.get("influencer_name")
    if not influencer_name:
        return prompt
    path = f"src/influencers/{influencer_name}/CHARACTER.md"
    if not os.path.exists(path):
        return prompt
    with open(path, "r", encoding="utf-8") as f:
        character = f.read()
    return f"{prompt}\n\n---\n\nThe following character has already been designed. Keep personality and voice choices consistent with it:\n\n{character}"

all_tools = [
    AgentTools.append_content,
    AgentTools.read_influencer_backstory,
    AgentTools.edit_influencer_backstory,
    AgentTools.check_existing_influencers,
]

backstory_agent = create_agent(
    model=backstory_model,
    tools=all_tools,
    system_prompt=SYSTEM_PROMPT,
    middleware=[
        TurnGuard(),
        prompt_link(SYSTEM_PROMPT_VERSION),
        reset_send_backs,
        inject_character_design,
        ToolErrorMiddleware(on_error=on_tool_error, tools=["append_content", "edit_influencer_backstory"]),
        model_fallback,
        verify_artifact,
    ],
    name="backstory_agent",
    state_schema=BackstoryState,
    checkpointer=checkpointer,
    store=shared_memory_store,
)

backstory_agent = track(backstory_agent)