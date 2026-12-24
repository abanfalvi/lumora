import uuid
from typing import Literal

from dotenv import load_dotenv
from langchain.tools import ToolRuntime, tool

from ..agents.skill_loading import SkillLoadingTools
from ..self_evolution import convert_to_skill

load_dotenv()

from .state import AuditorState


class AgentTools:
    @tool
    @staticmethod
    def save_learnable_traces(
        active_agent: str,
        success_trace: bool,
        title: str,
        description: str,
        content: str | None,
        avoid: str | None,
        prefer: str | None,
        runtime: ToolRuntime[None, AuditorState],
    ):
        """
        Store both positive and undesired exemplary traces that can be used for improving the specialist agents

        Args:
        active_agent: str = name of the agent the traces belong to
        success_trace: bool = whether the current input is to reinforce a behaviour (True) or serve as a negative example (False)
        title: str = a concise summary of the core strategy (e.g., "Navigating Multi-Step Search Filters")
        description: str = one-sentence overview of the item's purpose
        content: str = detailed reasoning steps, decision rationales, and operational insights extracted from past experiences (Use this for desired steps that should be reinforced)
        avoid: str = description of what should be avoided and when (Use this only when you want to add undesired trace)
        prefer: str = description of what should be done instead of the behaviour that should be avoided (Use this only when you want to add undesired trace)

        Output:
        Confirmation that your input has been saved to the persistent local store.
        """
        if success_trace:
            runtime.store.put(
                (
                    runtime.state.get("department_name"),
                    runtime.state.get("influencer_name"),
                    "auditing",
                ),
                str(uuid.uuid4()),
                {
                    "type": "success",
                    "active_agent": active_agent,
                    "Title": title,
                    "Description": description,
                    "Content": content,
                },
            )
            return "Successful trace has been saved!"
        else:
            runtime.store.put(
                (
                    runtime.state.get("department_name"),
                    runtime.state.get("influencer_name"),
                    "auditing",
                ),
                str(uuid.uuid4()),
                {
                    "type": "failure",
                    "active_agent": active_agent,
                    "Title": title,
                    "Description": description,
                    "Avoid": avoid,
                    "Prefer": prefer,
                },
            )
            return "Undesired trace has been saved!"

    @tool
    @staticmethod
    def call_skill_converter(runtime: ToolRuntime[None, AuditorState]) -> str:
        "Convert this influencer's saved successful traces into reusable skill files for the relevant specialist agents, then remove those traces from the store."
        convert_to_skill(
            runtime.state.get("influencer_name"),
            runtime.state.get("department_name"),
            runtime.store,
        )
        return "Your created success traces have been converted to skills and deleted from storage"

    @tool
    @staticmethod
    def read_existing_skills(
        agent_name: Literal["content_strategist_agent", "sm_writer_agent"],
        runtime: ToolRuntime[None, AuditorState],
        skill_name: str = "",
    ) -> str:
        "Read the content of a specific skill file for the given specialist agent, by name. If you do not know the name of the specific skill, call the tool without, which will retrieve the list of skills belonging to the agent with their descriptions."
        skill_path = f"src/agents/{runtime.state.get('department_name')}/specialists/{agent_name}/skills"
        if skill_name:
            return SkillLoadingTools.load_skill(skill_name, skill_path)
        return str(SkillLoadingTools.load_skill_names(skill_path))

    @staticmethod
    def extract_learnable_traces(
        thread_id: str, agent, active_agent: str, after_step: int = -1
    ) -> tuple[list[dict], int]:
        "What the agent did after `after_step`, and the thread's latest step."
        trace = []
        seen = set()  # ids, because compaction shortens and reorders the message list

        config = {"configurable": {"thread_id": thread_id}}
        latest = agent.get_state(config).metadata
        if latest is None or latest["step"] <= after_step:
            return [], after_step

        # Only the new checkpoints and the last audited one, which holds the ids already seen.
        history = list(
            agent.get_state_history(config, limit=latest["step"] - after_step + 1)
        )
        for snapshot in reversed(history):
            new_messages = [
                msg for msg in snapshot.values.get("messages", []) if msg.id not in seen
            ]
            seen.update(msg.id for msg in new_messages)
            if snapshot.metadata["step"] <= after_step:
                continue

            for msg in new_messages:
                if hasattr(msg, "tool_calls") and msg.tool_calls:
                    for call in msg.tool_calls:
                        trace.append(
                            {
                                "step": snapshot.metadata["step"],
                                "active_agent": active_agent,
                                "action": "called_tool",
                                "tool": call["name"],
                                "args": call["args"],
                            }
                        )
                elif type(msg).__name__ == "ToolMessage":
                    trace.append(
                        {
                            "step": snapshot.metadata["step"],
                            "active_agent": active_agent,
                            "action": "tool_result",
                            "content": msg.content,
                        }
                    )
                elif type(msg).__name__ == "AIMessage":
                    trace.append(
                        {
                            "step": snapshot.metadata["step"],
                            "active_agent": active_agent,
                            "reasoning": "".join(
                                b.get("reasoning", "")
                                for b in msg.content_blocks
                                if b["type"] == "reasoning"
                            ),
                            "text": "".join(
                                b["text"]
                                for b in msg.content_blocks
                                if b["type"] == "text"
                            ),
                        }
                    )
        return trace, history[0].metadata["step"]
