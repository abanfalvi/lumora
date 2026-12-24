from pathlib import Path

from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain.agents.middleware import ModelFallbackMiddleware, ToolErrorMiddleware

from .....memory_store import shared_memory_store
from .....models import chat_model, fallback_models
from .....tracing import prompt_link, track, versioned_prompt
from ....send_backs import reset_send_backs
from ....turn_guard import TurnGuard
from ...utils import checkpointer, on_tool_error, verify_artifact
from .state import CharacterState
from .tools import AgentTools

load_dotenv()

character_design_model = chat_model(
    "everyday", temperature=0.4, max_tokens=4096, frequency_penalty=0.3
)

model_fallback = ModelFallbackMiddleware(*fallback_models("everyday"))


SYSTEM_PROMPT, SYSTEM_PROMPT_VERSION = versioned_prompt(
    "character_design_agent/system", Path(__file__).parent / "SYSTEM_PROMPT.md"
)

all_tools = [
    AgentTools.append_content,
    AgentTools.create_influencer_files,
    AgentTools.edit_character_design,
    AgentTools.read_character_design,
    AgentTools.check_existing_influencers,
]

# If the agent finishes without fulfilling the proper criteria: add rubric score
character_design_agent = create_agent(
    model=character_design_model,
    tools=all_tools,
    system_prompt=SYSTEM_PROMPT,
    middleware=[
        TurnGuard(),
        prompt_link(SYSTEM_PROMPT_VERSION),
        reset_send_backs,
        ToolErrorMiddleware(
            on_error=on_tool_error, tools=["append_content", "edit_character_design"]
        ),
        model_fallback,
        verify_artifact,
    ],
    name="character_design_agent",
    state_schema=CharacterState,
    checkpointer=checkpointer,
    store=shared_memory_store,
)

character_design_agent = track(character_design_agent)
