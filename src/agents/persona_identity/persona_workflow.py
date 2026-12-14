from dotenv import load_dotenv
import os
import base64
from pydantic import BaseModel, Field
from typing import List, Literal, Optional, Tuple
from openrouter import utils, OpenRouter

from langchain_core.messages import HumanMessage
from langgraph.store.base import BaseStore
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer

from langgraph.types import Command, interrupt

from .specialists.backstory_agent.agent import backstory_agent
from .specialists.character_design_agent.agent import character_design_agent
from .specialists.personality_agent.agent import personality_agent
from .utils import checkpointer, llm_structured_retry_loop
from .workflow_state import PersonaWorkflowState
from ..persona_summaries import summarize_persona
from ...models import ROUTER_MODEL, chat_model, fallback_models, model_for
from ...auditor.tools import AgentTools
from ...auditor.agent import auditor_agent
from ...memory_store import shared_memory_store
from ...tracing import track
from ...usage import tracked_call

from langgraph.graph import StateGraph, START, END

load_dotenv()

PROFILES = ("CHARACTER", "PERSONALITY", "BACKSTORY")
_AGENT_PROFILE = {
    "character_design_agent": "CHARACTER",
    "personality_agent": "PERSONALITY",
    "backstory_agent": "BACKSTORY",
}
_PROFILE_NODE = {
    "CHARACTER": "call_character_design_agent",
    "PERSONALITY": "call_personality_agent",
    "BACKSTORY": "call_backstory_agent",
}

_ROUTING_QUESTION = {
    "type": "choice",
    "instructions": "Which agent could best handle the feedback of the user?",
    "criteria": {
        "backstory_agent": "If the feedback is related to the interests, relationship or life narrative (backstory).",
        "personality_agent": "If the feedback is related to the influencer's inner values (personality)",
        "character_design_agent": "If the feedback concerns the visual identity of the influencer.",
    },
}

class PromptsSchema(BaseModel):
    prompts: List[str] = Field(max_length=4)

def _routing_probability(feedback: str) -> str:
    """To which agent would the decision model route to handle the user feedback. A refusal to
    answer carries no probability, so it raises like any other failed check."""
    state = {"User feedback": feedback}
    with OpenRouter(api_key=os.getenv("OPENROUTER_API_KEY", "")) as open_router:
        response = tracked_call("router.decide", ROUTER_MODEL, lambda: open_router.alpha.decisions.create(
            model=ROUTER_MODEL, state=state, questions=_ROUTING_QUESTION, timeout_ms=120000
        ), prompt=feedback)
    return response.answers.choice

def call_specialist_agent(agent: Literal["backstory_agent", "personality_agent", "character_design_agent"], prompt: str, thread_id: str, influencer_name: Optional[str] = None, feedback: str = "") -> str | Tuple[str, str]:
    if feedback:
        prompt += f"\n\n Your work has been reviewed and you received the following feedback to refine your work.\n{feedback}"
    if agent == "backstory_agent":
        config = {"configurable": {"thread_id": thread_id}}
        backstory_result = backstory_agent.invoke(
            {
                "messages": [HumanMessage(content=prompt)],
                "influencer_name": influencer_name,
                "artifact": "BACKSTORY"
            },
            config=config,
        )
        return backstory_result["messages"][-1].content
    elif agent == "personality_agent":
        config = {"configurable": {"thread_id": thread_id}}
        personality_result = personality_agent.invoke(
            {
                "messages": [HumanMessage(content=prompt)],
                "influencer_name": influencer_name,
                "artifact": "PERSONALITY"
            },
            config=config,
        )
        return personality_result["messages"][-1].content, personality_result.get("voice_name")
    elif agent == "character_design_agent":
        config = {"configurable": {"thread_id": thread_id}}
        character_result = character_design_agent.invoke(
            {
                "messages": [HumanMessage(content=prompt)],
                "artifact": "CHARACTER"
            },
            config=config,
        )
        return character_result["messages"][-1].content, character_result.get("influencer_name")

def generate_sample_images(prompts: List[str], influencer_name: str) -> None:
    full_output_path = f"src/influencers/{influencer_name}/img"
    os.makedirs(full_output_path, exist_ok=True)
    with OpenRouter(api_key=os.getenv("OPENROUTER_API_KEY", "")) as open_router:
        for idx, prompt in enumerate(prompts):
            model = model_for("image")
            res = tracked_call("image.sample", model, lambda: open_router.images.generate(
                model=model,
                prompt=prompt,
                n=1,
                aspect_ratio="1:1",
                output_format="jpeg",
                timeout_ms=60000,
                retries=utils.RetryConfig("backoff", utils.BackoffStrategy(500, 5000, 1.5, 30000), False),
            ), prompt=prompt)
            image_bytes = base64.b64decode(res.data[0].b64_json)
            with open(f"{full_output_path}/sample_{idx+1}.jpg", "wb") as f:
                f.write(image_bytes)

def gen_image_node(state: PersonaWorkflowState) -> dict:
    prompt_gen_model = chat_model("everyday", temperature=0.5)
    structured_model = prompt_gen_model.with_structured_output(schema=PromptsSchema, method="json_schema").with_fallbacks([
        model.with_structured_output(schema=PromptsSchema, method="json_schema")
        for model in fallback_models("everyday", temperature=0.5)
    ])
    outcome = llm_structured_retry_loop(structured_model, f"Provide 4 different prompts for image generation strictly using the provided character description. The character should be in different surroundings, clothes, positions, etc..., so make sure there is enough variety. The person's look should always be the same, so the differences should be in the context and position.\n\n Character description:\n{state.get("character")}")
    if isinstance(outcome, str):
        raise ValueError("The image prompt model could not return a valid answer in the provided schema.")
    generate_sample_images(prompts=outcome.prompts, influencer_name=state.get("influencer_name", ""))
    return {}

def call_character_design_agent_node(state: PersonaWorkflowState, *, config: RunnableConfig, store: BaseStore) -> dict:
    get_stream_writer()({"step": "call_character_design_agent"})

    thread_id = f"{config['configurable']['thread_id']}:character_design_agent"
    prompt = state.get("prompt") or "Create the character design of the next influencer"
    human_feedback = (state.get("rejections") or {}).get("CHARACTER", "")
    _, influencer_name = call_specialist_agent("character_design_agent", prompt, thread_id, feedback=human_feedback)
    influencer_name = influencer_name.strip().lower().replace(" ", "_")
    with open(f"src/influencers/{influencer_name}/CHARACTER.md", "r", encoding="utf-8") as f:
        character_description = f.read()
    return {"influencer_name": influencer_name, "character": character_description}

def call_personality_agent_node(state: PersonaWorkflowState, *, config: RunnableConfig, store: BaseStore) -> dict:
    get_stream_writer()({"step": "call_personality_agent"})

    thread_id = f"{config['configurable']['thread_id']}:personality_agent"
    prompt = "Create the personality of the next influencer"
    human_feedback = (state.get("rejections") or {}).get("PERSONALITY", "")
    _, voice_name = call_specialist_agent("personality_agent", prompt, thread_id, state.get("influencer_name"), feedback=human_feedback)
    with open(f"src/influencers/{state.get("influencer_name")}/PERSONALITY.md", "r", encoding="utf-8") as f:
        personality_description = f.read()
    return {"personality": personality_description, "voice_name": voice_name}

def call_backstory_agent_node(state: PersonaWorkflowState, *, config: RunnableConfig, store: BaseStore) -> dict:
    get_stream_writer()({"step": "call_backstory_agent"})

    thread_id = f"{config['configurable']['thread_id']}:backstory_agent"
    prompt = "Create the backstory of the next influencer"
    human_feedback = (state.get("rejections") or {}).get("BACKSTORY", "")
    _ = call_specialist_agent("backstory_agent", prompt, thread_id, state.get("influencer_name"), feedback=human_feedback)
    with open(f"src/influencers/{state.get("influencer_name")}/BACKSTORY.md", "r", encoding="utf-8") as f:
        backstory_description = f.read()
    return {"backstory": backstory_description}

def summarise_persona_profile_node(state: PersonaWorkflowState) -> dict:
    # A revision round summarizes only what was rewritten, so an approved profile reads as before.
    identities = list(state.get("rejections") or {}) or PROFILES
    name = state.get("influencer_name", "")
    return {"profile_summaries": {identity: summarize_persona(name, identity) for identity in identities}}

def human_review_node(state: PersonaWorkflowState, *, store: BaseStore) -> dict:
    summaries = state.get("profile_summaries", {})
    decision = interrupt({
        "message": "Review the finished influencer persona before ending the task.",
        "character": summaries.get("CHARACTER", ""),
        "personality": summaries.get("PERSONALITY", ""),
        "backstory": summaries.get("BACKSTORY", ""),
    })
    if decision["approved"]:
        for identity in PROFILES:
            store.put(("content_production", state.get("influencer_name", "")), identity.lower(), summaries.get(identity, ""))
        return {"status": "approved"}
    return {"status": "needs_revision", "feedback": decision.get("feedback"), "rejections": decision.get("rejections") or {}}

def call_review_router_node(state: PersonaWorkflowState) -> Command:
    rejections = state.get("rejections") or {}
    if not rejections:  # feedback that names no profile: the router picks the one it is about
        agent = _routing_probability(state.get("feedback") or "")
        if agent not in _AGENT_PROFILE:
            raise ValueError(f"Unknown agent to review: {agent!r}")
        rejections = {_AGENT_PROFILE[agent]: state.get("feedback") or ""}
    # A rejected character is redone first, because the other specialists build on it.
    profiles = ["CHARACTER"] if "CHARACTER" in rejections else list(rejections)
    return Command(
        update={
            "rejections": rejections,
            "approved_profiles": [profile for profile in PROFILES if profile not in rejections],
        },
        goto=[_PROFILE_NODE[profile] for profile in profiles],
    )

def lessons_learned_node(state: PersonaWorkflowState, *, store: BaseStore, config: RunnableConfig) -> dict:
    get_stream_writer()({"step": "auditor_agent"})
    all_traces = {}
    for (name, agent) in [
        ("character_design_agent", character_design_agent),
        ("personality_agent", personality_agent),
        ("backstory_agent", backstory_agent),
    ]:
        agent_thread_id = f"{config['configurable']['thread_id']}:{name}"
        traces = AgentTools.extract_learnable_traces(thread_id=agent_thread_id, agent=agent, active_agent=name)
        result = auditor_agent.invoke({"messages": [("user", f"""
                    Analyse the following traces from {name} by collecting the steps that were successully
                    taken to solve the next part of the question AND should serve as a reinforcing
                    example of how this question/issue should be solved. 
                    In addition, make sure to collect those steps where the agent had troubles/failed
                    to successfully, or smoothly, solve the part of the question/issue at hand AND should
                    serve as a learning trace of what should be avoided in the future. 
        
                    Traces collected for this run: {traces}

                    Followingly, return back a summary of the traces you saved to the user.
        """)],
            "influencer_name": state.get("influencer_name"),
            "department_name": "persona_identity",
            "active_step": "save_traces"
        })
        all_traces[name] = result["messages"][-1].content

    return {"lessons_learned": all_traces}

def after_character_design(state: PersonaWorkflowState) -> list[str]:
    rejections = state.get("rejections")
    if not rejections:  # the first draft
        return ["call_personality_agent", "call_backstory_agent", "gen_image_samples"]
    others = [_PROFILE_NODE[profile] for profile in ("PERSONALITY", "BACKSTORY") if profile in rejections]
    return (others or ["summarise_persona_profile"]) + ["gen_image_samples"]

builder = StateGraph(PersonaWorkflowState)
builder.add_node("call_character_design_agent", call_character_design_agent_node)
builder.add_node("call_personality_agent", call_personality_agent_node)
builder.add_node("call_backstory_agent", call_backstory_agent_node)
builder.add_node("summarise_persona_profile", summarise_persona_profile_node)
builder.add_node("human_review", human_review_node)
builder.add_node("call_review_router", call_review_router_node, metadata={"lc_agent_name": "persona_workflow"})
builder.add_node("gen_image_samples", gen_image_node, metadata={"lc_agent_name": "persona_workflow"})
builder.add_node("lessons_learned_path", lessons_learned_node)

builder.add_edge(START, "call_character_design_agent")
builder.add_conditional_edges(
    "call_character_design_agent",
    after_character_design,
    ["call_personality_agent", "call_backstory_agent", "summarise_persona_profile", "gen_image_samples"],
    )
builder.add_edge("gen_image_samples", END)
builder.add_edge("call_personality_agent", "summarise_persona_profile")
builder.add_edge("call_backstory_agent", "summarise_persona_profile")
builder.add_edge("summarise_persona_profile", "human_review")

builder.add_conditional_edges(
    "human_review", 
    lambda state: END if state["status"] == "approved" else "call_review_router",
    )
# builder.add_edge("lessons_learned_path", END)

persona_gen_graph = builder.compile(checkpointer, store=shared_memory_store)

persona_gen_workflow = track(persona_gen_graph)