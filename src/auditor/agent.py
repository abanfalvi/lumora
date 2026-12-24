# Content Strategist Agent
# Aim: Design the content calendar to follow

from pathlib import Path

from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain.agents.middleware import ModelFallbackMiddleware

from ..agents.turn_guard import TurnGuard
from ..memory_store import shared_memory_store
from ..models import chat_model, fallback_models
from ..tracing import prompt_link, track, versioned_prompt
from .state import AuditorState
from .tools import AgentTools

load_dotenv()

auditor_model = chat_model("everyday", temperature=0.2, max_tokens=4096)

model_fallback = ModelFallbackMiddleware(*fallback_models("everyday"))

SYSTEM_PROMPT, SYSTEM_PROMPT_VERSION = versioned_prompt(
    "auditor/system", Path(__file__).parent / "SYSTEM_PROMPT.md"
)

all_tools = [
    AgentTools.save_learnable_traces,
    AgentTools.read_existing_skills,
]


auditor_agent = create_agent(
    model=auditor_model,
    tools=all_tools,
    system_prompt=SYSTEM_PROMPT,
    middleware=[TurnGuard(), prompt_link(SYSTEM_PROMPT_VERSION), model_fallback],
    name="auditor",
    state_schema=AuditorState,
    store=shared_memory_store,
)

auditor_agent = track(auditor_agent)


def audit_traces(
    agent_name: str, department_name: str, influencer_name: str, traces: list[dict]
) -> str:
    """Have the auditor save the lessons in a specialist's traces. Returns its summary."""
    result = auditor_agent.invoke(
        {
            "messages": [
                (
                    "user",
                    f"""
            Analyse the following traces from {agent_name} by collecting the steps that were successully
            taken to solve the next part of the question AND should serve as a reinforcing
            example of how this question/issue should be solved.
            In addition, make sure to collect those steps where the agent had troubles/failed
            to successfully, or smoothly, solve the part of the question/issue at hand AND should
            serve as a learning trace of what should be avoided in the future.

            Traces collected for this run: {traces}

            Followingly, return back a summary of the traces you saved to the user.
        """,
                )
            ],
            "influencer_name": influencer_name,
            "department_name": department_name,
            "agent_name": agent_name,
        }
    )
    return result["messages"][-1].text
