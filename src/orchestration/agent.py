import asyncio

from dotenv import load_dotenv
from pathlib import Path

from langchain.agents import create_agent
from langchain.agents.middleware import ModelFallbackMiddleware

from ..models import chat_model, fallback_models
from ..tracing import prompt_link, track, versioned_prompt
from ..agents.turn_guard import TurnGuard
from .tools import AgentTools
from .state import OrchestratorState
from .utils import get_checkpointer
from ..memory_store import shared_memory_store

load_dotenv()

orchestrator_model = chat_model(
    "reasoning",
    temperature=0.2,
    max_tokens=4096
)

model_fallback = ModelFallbackMiddleware(*fallback_models("reasoning"))

SYSTEM_PROMPT, SYSTEM_PROMPT_VERSION = versioned_prompt("orchestrator/system", Path(__file__).parent / "SYSTEM_PROMPT.md")

all_tools = [
    AgentTools.call_content_production_manager,
    AgentTools.run_persona_creation_workflow,
    AgentTools.submit_persona_review,
    AgentTools.read_persona_info,
    AgentTools.call_response_engagement_agent,
    AgentTools.schedule_task,
    AgentTools.list_scheduled_tasks,
    AgentTools.edit_scheduled_task,
    AgentTools.delete_scheduled_task,
]

async def build_orchestrator():
    checkpointer = await get_checkpointer()
    orchestrator_agent = create_agent(
        model=orchestrator_model,
        tools=all_tools,
        system_prompt=SYSTEM_PROMPT,
        middleware=[TurnGuard(), prompt_link(SYSTEM_PROMPT_VERSION), model_fallback],
        name="orchestrator",
        state_schema=OrchestratorState,
        checkpointer=checkpointer,
        store=shared_memory_store,
    )

    return track(orchestrator_agent)

orchestrator_agent = None
_build_lock = asyncio.Lock()

async def get_orchestrator_agent():
    global orchestrator_agent
    async with _build_lock:
        if orchestrator_agent is None:
            orchestrator_agent = await build_orchestrator()
    return orchestrator_agent