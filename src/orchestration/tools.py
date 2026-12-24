import json
from datetime import datetime
from typing import Literal, get_args
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from langchain.tools import ToolRuntime, tool
from langchain_core.messages import HumanMessage, ToolMessage
from langgraph.types import Command
from pydantic import ValidationError

load_dotenv()

from ..agents.persona_summaries import stored_summary
from ..paths import influencer_path
from .state import OrchestratorState

Weekday = Literal[
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"
]
WEEKDAYS = list(get_args(Weekday))


def _chat_influencer(runtime: ToolRuntime) -> dict | None:
    """The influencer whose chat this is: scheduled tasks belong to her."""
    from ..api import db
    from ..jobs.dispatch import root_thread_id

    chat = db.get_chat_by_thread(
        root_thread_id(runtime.config["configurable"]["thread_id"])
    )
    return db.get_influencer(chat["influencer_id"]) if chat else None


def _in_scheduled_run(runtime: ToolRuntime) -> bool:
    """A scheduled run must not add, change or remove tasks: nobody asked it to just now."""
    asked = next(
        (
            m.text
            for m in reversed(runtime.state["messages"])
            if isinstance(m, HumanMessage)
        ),
        "",
    )
    if asked.startswith("[Active influencer:"):
        asked = asked.split("\n\n", 1)[-1]
    return asked.startswith(("[Background job #", "[Scheduled routine #"))


def _tasks_of(influencer: dict | None) -> dict[int, dict]:
    from ..jobs import store

    if influencer is None:
        return {}
    return {
        r["id"]: r
        for r in store.list_routines()
        if r["influencer_id"] == influencer["id"]
    }


def _describe(routine: dict) -> str:
    when = {
        "daily": "daily",
        "weekly": f"every {WEEKDAYS[routine['day'] or 0]}",
        "monthly": f"monthly on day {routine['day']}",
    }[routine["frequency"]]
    if routine["active"]:
        first = datetime.fromisoformat(routine["next_run_at"]).astimezone(
            ZoneInfo(routine["timezone"])
        )
        state = f"next run {first:%A %d %B %Y at %H:%M}"
    else:
        state = "paused"
    return f"Task #{routine['id']}: {when} at {routine['time']} ({routine['timezone']}), {state}. {routine['instruction']}"


def persona_workflow_config(orchestrator_thread_id: str) -> dict:
    "The config persona_gen_workflow runs under for one orchestrator conversation."
    return {
        "configurable": {"thread_id": f"{orchestrator_thread_id}:persona_gen_workflow"}
    }


def _summarize_persona_result(persona_workflow: dict, pending_prefix: str) -> str:
    "Build the human-readable summary for a persona_gen_workflow result, whether paused for review or finished."
    heading = (
        pending_prefix
        if persona_workflow.get("__interrupt__")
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
    def run_persona_creation_workflow(
        instruction: str, runtime: ToolRuntime[None, OrchestratorState]
    ) -> Command:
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
            return Command(
                update={
                    "messages": [
                        ToolMessage(
                            content="A persona review is already pending for this influencer — "
                            "call submit_persona_review with the user's decision instead of "
                            "starting a new workflow.",
                            tool_call_id=runtime.tool_call_id,
                        )
                    ]
                }
            )

        writer = runtime.stream_writer
        persona_workflow = {}
        # A second persona in the same chat reuses the thread, so the last review is cleared.
        start = {
            "prompt": instruction,
            "feedback": None,
            "rejections": {},
            "approved_profiles": [],
        }
        for mode, data in persona_gen_workflow.stream(
            start, config=config, stream_mode=["values", "custom"]
        ):
            if mode == "custom":
                writer(
                    data
                )  # {"node": "agent_node_name"} relayed straight up, unchanged
            elif mode == "values":
                persona_workflow = data

        # Token usage for this workflow is logged per specialist inside
        # persona_workflow.py itself (call_specialist_agent, gen_image_node,
        # call_review_router_node) — PersonaWorkflowState carries no `messages`
        # of its own to diff here; the actual LLM calls happen one level down,
        # each on its own separate checkpointed thread.

        summary = _summarize_persona_result(
            persona_workflow,
            "The persona draft is ready for human review before it can be finalized.",
        )

        return Command(
            update={
                "messages": [
                    ToolMessage(content=summary, tool_call_id=runtime.tool_call_id)
                ],
                "influencer_name": persona_workflow.get("influencer_name"),
                "voice_name": persona_workflow.get("voice_name"),
            }
        )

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
            return Command(
                update={
                    "messages": [
                        ToolMessage(
                            content="There's no persona review currently pending — nothing to resume.",
                            tool_call_id=runtime.tool_call_id,
                        )
                    ]
                }
            )

        by_profile = {
            "CHARACTER": character_feedback,
            "PERSONALITY": personality_feedback,
            "BACKSTORY": backstory_feedback,
        }
        rejections = {
            profile: text.strip()
            for profile, text in by_profile.items()
            if text.strip()
        }
        approved = approved and not rejections
        if not approved and not rejections and not feedback.strip():
            return Command(
                update={
                    "messages": [
                        ToolMessage(
                            content="The review is still pending: a rejection needs feedback. Ask the user what to change.",
                            tool_call_id=runtime.tool_call_id,
                        )
                    ]
                }
            )

        writer = runtime.stream_writer
        persona_workflow = {}
        for mode, data in persona_gen_workflow.stream(
            Command(
                resume={
                    "approved": approved,
                    "feedback": feedback,
                    "rejections": rejections,
                }
            ),
            config=config,
            stream_mode=["values", "custom"],
        ):
            if mode == "custom":
                writer(data)
            elif mode == "values":
                persona_workflow = data

        summary = _summarize_persona_result(
            persona_workflow,
            "The revised persona draft is ready for another round of human review.",
        )

        return Command(
            update={
                "messages": [
                    ToolMessage(content=summary, tool_call_id=runtime.tool_call_id)
                ],
                "influencer_name": persona_workflow.get("influencer_name"),
                "voice_name": persona_workflow.get("voice_name"),
            }
        )

    @staticmethod
    @tool
    async def call_content_production_manager(
        instruction: str, runtime: ToolRuntime[None, OrchestratorState]
    ):
        """Delegate to the Content Production department manager to plan or produce content
        for the currently active influencer.

        Use this once an influencer persona already exists (`influencer_name` is set in state).
        The manager decides on its own whether the request needs calendar planning or actual
        content generation — you only need to state the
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
        content_manager_agent = await get_content_manager_agent(
            runtime.state.get("influencer_name")
        )
        writer = runtime.stream_writer
        result = {}
        async for mode, data in content_manager_agent.astream(
            {
                "messages": instruction,
                "influencer_name": runtime.state.get("influencer_name"),
                "voice_name": runtime.state.get("voice_name"),
            },
            config={"configurable": {"thread_id": content_manager_thread_id}},
            stream_mode=["values", "custom"],
        ):
            if mode == "custom":
                writer(
                    data
                )  # {"node": "agent_node_name"} relayed straight up, unchanged
            elif mode == "values":
                result = data
        return result["messages"][-1].content

    @tool
    @staticmethod
    def call_response_engagement_agent(
        instruction: str, runtime: ToolRuntime[None, OrchestratorState]
    ) -> str:
        "Delegate to the Engagement & Community department for the currently active influencer to get insights into how her content is performing online (e.g. recent media/Threads performance, engagement metrics). This only surfaces insights — it cannot be used to reply to audience comments, which is handled by a separate automated flow. `instruction` must state the concrete request. Requires an active influencer."
        from ..agents.engagement_community.comments_management.specialist_agent import (
            response_engagement_agent,
        )

        thread_id = runtime.config["configurable"]["thread_id"]
        result = response_engagement_agent.invoke(
            {
                "messages": instruction,
                "influencer_name": runtime.state.get("influencer_name"),
                "active_step": "get_insights",
            },
            config={
                "configurable": {"thread_id": f"{thread_id}:response_engagement_agent"}
            },
        )

        return result["messages"][-1].content

    @tool
    @staticmethod
    def read_persona_info(
        identity: Literal["CHARACTER", "PERSONALITY", "BACKSTORY"],
        runtime: ToolRuntime[None, OrchestratorState],
    ) -> str:
        "Read the influencer's CHARACTER.md, PERSONALITY.md, or BACKSTORY.md file content"
        influencer_name = runtime.state.get("influencer_name")

        summary = stored_summary(runtime.store, influencer_name, identity)
        if summary is not None:
            return json.dumps(summary)

        persona_path = influencer_path(influencer_name, f"{identity}.md")

        with open(persona_path, encoding="utf-8") as f:
            persona = f.read()

        return persona

    @tool
    @staticmethod
    def schedule_task(
        instruction: str,
        frequency: Literal["daily", "weekly", "monthly"],
        time: str,
        runtime: ToolRuntime[None, OrchestratorState],
        weekday: Weekday | None = None,
        day_of_month: int | None = None,
    ) -> str:
        """Create a recurring task for this chat's influencer. It appears in the Scheduled tab and
        runs the instruction daily, weekly or monthly, each run showing in a new chat of its own.

        Call this only when the user asks for something to repeat on a schedule. It does not do the
        work now, and it cannot schedule a one-off.

        Args:
            instruction: What to do on each run. The runs can't see this conversation, so state
                everything they need. Leave the schedule itself out of it.
            frequency: How often it runs.
            time: When, as 24-hour HH:MM in the user's local time. Ask the user if they gave none.
            weekday: Required for a weekly task.
            day_of_month: Required for a monthly task, 1 to 31. Shorter months run on their last day.

        Returns:
            What was scheduled and when it first runs, or why nothing was.
        """
        from ..api.jobs import RoutineIn, create_routine

        if frequency == "daily" and weekday is not None and day_of_month is not None:
            return "Cannot provide a weekday and/or day of month for a task that should run daily at a given time."
        elif frequency == "weekly" and day_of_month is not None:
            return "Cannot provide the day of month for a task that is scheduled to run weekly."

        if _in_scheduled_run(runtime):
            return "Not scheduled: this is already a scheduled run. Carry out the instruction instead."
        influencer = _chat_influencer(runtime)
        if influencer is None or not influencer["slug"]:
            return "Not scheduled: this chat's influencer has no persona yet. Create the persona first."
        if not runtime.state.get("timezone"):
            return "Not scheduled: the user's time zone is unknown. Ask them to send the request again from the app."

        days = {
            "weekly": WEEKDAYS.index(weekday) if weekday else None,
            "monthly": day_of_month,
        }
        try:
            body = RoutineIn(
                influencer_id=influencer["id"],
                instruction=instruction,
                frequency=frequency,
                time=time,
                day=days.get(frequency),
                timezone=runtime.state["timezone"],
            )
        except ValidationError as error:
            return f"Not scheduled: {error.errors()[0]['msg']}"

        same = body.model_dump(
            include={"instruction", "frequency", "time", "day", "timezone"}
        )
        for routine in _tasks_of(influencer).values():
            # A repeated call, e.g. after an interrupted turn, must not add a second copy.
            if same.items() <= routine.items():
                state = (
                    ""
                    if routine["active"]
                    else " It is paused; the user can resume it in the Scheduled tab."
                )
                return f"Already scheduled as task #{routine['id']}.{state}"
        return f"Scheduled. {_describe(create_routine(body))}"

    @tool
    @staticmethod
    def list_scheduled_tasks(runtime: ToolRuntime[None, OrchestratorState]) -> str:
        """List this chat's influencer's scheduled tasks, with their ids, schedules and instructions.
        Call it before editing or deleting one, to find the task the user means."""
        tasks = _tasks_of(_chat_influencer(runtime))
        return (
            "\n".join(map(_describe, tasks.values()))
            or "This influencer has no scheduled tasks."
        )

    @tool
    @staticmethod
    def edit_scheduled_task(
        task_id: int,
        runtime: ToolRuntime[None, OrchestratorState],
        instruction: str | None = None,
        frequency: Literal["daily", "weekly", "monthly"] | None = None,
        time: str | None = None,
        weekday: Weekday | None = None,
        day_of_month: int | None = None,
        paused: bool | None = None,
    ) -> str:
        """Change, pause or resume a scheduled task. Pass only what the user wants changed.

        Args:
            task_id: From `list_scheduled_tasks`.
            instruction: The new instruction, complete and self-contained; it replaces the old one.
            frequency: The new frequency. Switching to weekly needs `weekday`, to monthly `day_of_month`.
            time: The new time, 24-hour HH:MM in the user's local time.
            weekday: The new day of a weekly task.
            day_of_month: The new day of a monthly task, 1 to 31.
            paused: True to pause it, False to resume it.

        Returns:
            The task as it now is, or why nothing changed.
        """
        from ..api.jobs import RoutineSpec, save_routine

        if _in_scheduled_run(runtime):
            return "Not changed: a scheduled run cannot edit tasks."
        routine = _tasks_of(_chat_influencer(runtime)).get(task_id)
        if routine is None:
            return f"Not changed: this influencer has no task #{task_id}."

        new_frequency = frequency or routine["frequency"]
        day = {
            "weekly": WEEKDAYS.index(weekday) if weekday else None,
            "monthly": day_of_month,
        }.get(new_frequency)
        if day is None and new_frequency == routine["frequency"]:
            day = routine["day"]
        try:
            body = RoutineSpec(
                instruction=routine["instruction"]
                if instruction is None
                else instruction,
                frequency=new_frequency,
                time=time or routine["time"],
                day=day,
                # A new time is meant where the user is now; otherwise the task keeps its zone.
                timezone=(time and runtime.state.get("timezone"))
                or routine["timezone"],
            )
        except ValidationError as error:
            return f"Not changed: {error.errors()[0]['msg']}"

        active = bool(routine["active"]) if paused is None else not paused
        return f"Updated. {_describe(save_routine(routine, body, active))}"

    @tool
    @staticmethod
    def delete_scheduled_task(
        task_id: int, runtime: ToolRuntime[None, OrchestratorState]
    ) -> str:
        """Delete a scheduled task for good. The chats of its past runs are kept. Call it only when
        the user asked for this task to be deleted; to stop it for a while, pause it instead.

        Args:
            task_id: From `list_scheduled_tasks`.
        """
        from ..api.jobs import remove_routine

        if _in_scheduled_run(runtime):
            return "Not deleted: a scheduled run cannot delete tasks."
        if task_id not in _tasks_of(_chat_influencer(runtime)):
            return f"Not deleted: this influencer has no task #{task_id}."
        remove_routine(task_id)
        return f"Deleted task #{task_id}."
