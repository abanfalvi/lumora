from langgraph.types import Command
from langchain_core.messages import ToolMessage
from langchain.tools import tool, ToolRuntime

import json
from dotenv import load_dotenv
from typing import Literal

load_dotenv()

from .state import OrchestratorState
from ..agents.persona_summaries import stored_summary


def persona_workflow_config(orchestrator_thread_id: str) -> dict:
    "The config persona_gen_workflow runs under for one orchestrator conversation."
    return {"configurable": {"thread_id": f"{orchestrator_thread_id}:persona_gen_workflow"}}


def _summarize_persona_result(persona_workflow: dict, pending_prefix: str) -> str:
    "Build the human-readable summary for a persona_gen_workflow result, whether paused for review or finished."
    heading = (
        pending_prefix if persona_workflow.get("__interrupt__")
        else f"Finalized influencer: {persona_workflow.get('influencer_name', 'unknown')}"
    )
    summaries = persona_workflow.get("profile_summaries") or {}
    return (
        f"{heading}\n\n"
        f"Character:\n{summaries.get('CHARACTER', 'N/A')}\n\n"
        f"Personality:\n{summaries.get('PERSONALITY', 'N/A')}\n\n"
        f"Backstory:\n{summaries.get('BACKSTORY', 'N/A')}"
    )


class AgentTools:

    @tool
    @staticmethod
    def run_persona_creation_workflow(instruction: str, runtime: ToolRuntime[None, OrchestratorState]) -> Command:
        """Delegate to the Persona & Identity department to create a brand-new AI influencer from scratch.

        This runs the full persona creation workflow: character design, personality, and
        backstory generation, plus sample images. Partway through, the workflow pauses at a
        human review checkpoint and needs the drafted character/personality/backstory relayed
        to the user for approval (or revision feedback) before it can finish — once the user
        responds, call `submit_persona_review` (not this tool again) to relay their decision.
        Call this only when the user wants a new influencer to exist, not to modify or produce
        content for one that already exists, and not to relay review feedback on one already
        in progress.

        Args:
            instruction: The user's request or creative direction for the new influencer
                (e.g. desired niche, tone, or theme) — pass along what the user actually said
                rather than inventing details on their behalf.

        Returns:
            A Command updating the orchestrator's state with the new influencer's
            `influencer_name` and `voice_name` once the workflow completes.
        """
        from ..agents.persona_identity.persona_workflow import persona_gen_workflow

        config = persona_workflow_config(runtime.config["configurable"]["thread_id"])

        # Not `.next`: that is also set when a stopped or failed run never got to its review.
        if persona_gen_workflow.get_state(config).interrupts:
            return Command(update={
                "messages": [
                    ToolMessage(
                        content="A persona review is already pending for this influencer — "
                                "call submit_persona_review with the user's decision instead of "
                                "starting a new workflow.",
                        tool_call_id=runtime.tool_call_id,
                    )
                ]
            })

        writer = runtime.stream_writer
        persona_workflow = {}
        # A second persona in the same chat reuses the thread, so the last review is cleared.
        start = {"prompt": instruction, "feedback": None, "rejections": {}, "approved_profiles": []}
        for mode, data in persona_gen_workflow.stream(start, config=config, stream_mode=["values", "custom"]):
            if mode == "custom":
                writer(data) # {"node": "agent_node_name"} relayed straight up, unchanged
            elif mode == "values":
                persona_workflow = data

        # Token usage for this workflow is logged per specialist inside
        # persona_workflow.py itself (call_specialist_agent, gen_image_node,
        # call_review_router_node) — PersonaWorkflowState carries no `messages`
        # of its own to diff here; the actual LLM calls happen one level down,
        # each on its own separate checkpointed thread.

        summary = _summarize_persona_result(
            persona_workflow, "The persona draft is ready for human review before it can be finalized."
        )

        return Command(update={
            "messages": [
                ToolMessage(content=summary, tool_call_id=runtime.tool_call_id)
            ],
            "influencer_name": persona_workflow.get("influencer_name"),
            "voice_name": persona_workflow.get("voice_name")
        })

    @tool
    @staticmethod
    def submit_persona_review(
        approved: bool,
        runtime: ToolRuntime[None, OrchestratorState],
        feedback: str = "",
        character_feedback: str = "",
        personality_feedback: str = "",
        backstory_feedback: str = "",
    ) -> Command:
        """Relay the user's decision on a persona draft that run_persona_creation_workflow paused for review.

        Call this once the user has responded to a pending persona review, and only then —
        calling it with no review pending is a no-op that reports there's nothing to resume.

        Args:
            approved: True only if the user approved the whole draft as-is; False if they want
                any change.
            feedback: The user's revision request when they did not say which profile it is
                about. Leave empty when using the per-profile arguments.
            character_feedback: The user's requested change to the character, in their words.
                Leave empty if they approved it.
            personality_feedback: The same for the personality.
            backstory_feedback: The same for the backstory.

        Returns:
            A Command updating the orchestrator's state once the workflow finalizes, or another
            round of review details if the revision itself needs re-approval.
        """
        from ..agents.persona_identity.persona_workflow import persona_gen_workflow

        config = persona_workflow_config(runtime.config["configurable"]["thread_id"])

        if not persona_gen_workflow.get_state(config).interrupts:
            return Command(update={
                "messages": [
                    ToolMessage(
                        content="There's no persona review currently pending — nothing to resume.",
                        tool_call_id=runtime.tool_call_id,
                    )
                ]
            })

        by_profile = {
            "CHARACTER": character_feedback,
            "PERSONALITY": personality_feedback,
            "BACKSTORY": backstory_feedback,
        }
        rejections = {profile: text.strip() for profile, text in by_profile.items() if text.strip()}
        approved = approved and not rejections
        if not approved and not rejections and not feedback.strip():
            return Command(update={
                "messages": [
                    ToolMessage(
                        content="The review is still pending: a rejection needs feedback. Ask the user what to change.",
                        tool_call_id=runtime.tool_call_id,
                    )
                ]
            })

        writer = runtime.stream_writer
        persona_workflow = {}
        for mode, data in persona_gen_workflow.stream(
            Command(resume={"approved": approved, "feedback": feedback, "rejections": rejections}),
            config=config,
            stream_mode=["values", "custom"],
        ):
            if mode == "custom":
                writer(data)
            elif mode == "values":
                persona_workflow = data

        summary = _summarize_persona_result(
            persona_workflow, "The revised persona draft is ready for another round of human review."
        )

        return Command(update={
            "messages": [
                ToolMessage(content=summary, tool_call_id=runtime.tool_call_id)
            ],
            "influencer_name": persona_workflow.get("influencer_name"),
            "voice_name": persona_workflow.get("voice_name")
        })

    @staticmethod
    @tool
    async def call_content_production_manager(instruction: str, runtime: ToolRuntime[None, OrchestratorState]):
        """Delegate to the Content Production department manager to plan or produce content
        for the currently active influencer.

        Use this once an influencer persona already exists (`influencer_name` is set in state).
        The manager decides on its own whether the request needs calendar planning or actual
        content generation, and handles auditing internally — you only need to state the
        concrete content task.

        Args:
            instruction: The concrete content task to hand off (e.g. "plan next week's content"
                or "produce today's scheduled post"), not a vague instruction.

        Returns:
            The content manager's reported result for this task.
        """
        from ..agents.content_production.manager import get_content_manager_agent

        thread_id = runtime.config["configurable"]["thread_id"]
        content_manager_thread_id = f"{thread_id}:content_manager_agent"
        content_manager_agent = await get_content_manager_agent(runtime.state.get("influencer_name"))
        writer = runtime.stream_writer
        result = {}
        async for mode, data in content_manager_agent.astream({
                "messages": instruction,
                "influencer_name": runtime.state.get("influencer_name"),
                "voice_name": runtime.state.get("voice_name"),
                "active_step": "content_creation",
            },
            config={"configurable": {"thread_id": content_manager_thread_id}},
            stream_mode=["values", "custom"]):

            if mode == "custom":
                writer(data) # {"node": "agent_node_name"} relayed straight up, unchanged
            elif mode == "values":
                result = data
        return result["messages"][-1].content

    @tool
    @staticmethod
    def call_response_engagement_agent(instruction: str, runtime: ToolRuntime[None, OrchestratorState]) -> str:
        "Delegate to the Engagement & Community department for the currently active influencer to get insights into how her content is performing online (e.g. recent media/Threads performance, engagement metrics). This only surfaces insights — it cannot be used to reply to audience comments, which is handled by a separate automated flow. `instruction` must state the concrete request. Requires an active influencer."
        from ..agents.engagement_community.specialist_agent import response_engagement_agent

        thread_id = runtime.config["configurable"]["thread_id"]
        result = response_engagement_agent.invoke({
                "messages": instruction,
                "influencer_name": runtime.state.get("influencer_name"),
                "active_step": "get_insights",
            }, config={"configurable": {"thread_id": f"{thread_id}:response_engagement_agent"}})
        
        return result["messages"][-1].content

    @tool
    @staticmethod
    def read_persona_info(identity: Literal["CHARACTER", "PERSONALITY", "BACKSTORY"], runtime: ToolRuntime[None, OrchestratorState]) -> str:
        "Read the influencer's CHARACTER.md, PERSONALITY.md, or BACKSTORY.md file content"
        influencer_name = runtime.state.get("influencer_name")

        summary = stored_summary(runtime.store, influencer_name, identity)
        if summary is not None:
            return json.dumps(summary)

        persona_path = f"src/influencers/{influencer_name}/{identity}.md"

        with open(persona_path, "r", encoding="utf-8") as f:
            persona = f.read()

        return persona