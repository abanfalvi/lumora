from typing import Any

from langchain.agents import AgentState
from langchain.agents.middleware import before_agent
from langchain.messages import HumanMessage
from typing_extensions import NotRequired

MAX_SEND_BACKS = 3


class SendBackState(AgentState):
    send_backs: NotRequired[dict[str, int]]  # check name -> times it sent this run's answer back


def send_back(state: dict, check: str, feedback: str) -> dict[str, Any] | None:
    """Jump back to the model with `feedback`, or None once `check` has used up its attempts.
    The caller decides what running out means."""
    counts = state.get("send_backs") or {}
    if counts.get(check, 0) >= MAX_SEND_BACKS:
        return None
    return {
        "jump_to": "model",
        "send_backs": {**counts, check: counts.get(check, 0) + 1},
        "messages": [HumanMessage(content=feedback)],
    }


@before_agent(state_schema=SendBackState)
def reset_send_backs(state: SendBackState, runtime) -> dict[str, Any] | None:
    """Threads are persisted, so each new run starts its count again."""
    return {"send_backs": {}} if state.get("send_backs") else None
