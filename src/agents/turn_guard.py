from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, RemoveMessage, ToolMessage
from langgraph.graph.message import REMOVE_ALL_MESSAGES

from ..cancellation import raise_if_stopped

INTERRUPTED = (
    "This call was interrupted before it returned a result. "
    "It may have partly taken effect: check before repeating it."
)


class TurnGuard(AgentMiddleware):
    """Lets an agent be stopped, and lets its thread go on afterwards."""

    def before_model(self, state, runtime) -> None:
        raise_if_stopped()

    def before_agent(self, state, runtime) -> dict[str, Any] | None:
        """A run that was stopped or crashed leaves tool calls without a result in
        the thread, which model providers reject. Answer them."""
        messages = state["messages"]
        answered = {m.tool_call_id for m in messages if isinstance(m, ToolMessage)}
        repaired = []
        for message in messages:
            repaired.append(message)
            if isinstance(message, AIMessage):
                repaired += [
                    ToolMessage(
                        content=INTERRUPTED,
                        name=call["name"],
                        tool_call_id=call["id"],
                        status="error",
                    )
                    for call in message.tool_calls
                    if call["id"] not in answered
                ]
        if len(repaired) == len(messages):
            return None
        return {"messages": [RemoveMessage(id=REMOVE_ALL_MESSAGES), *repaired]}
