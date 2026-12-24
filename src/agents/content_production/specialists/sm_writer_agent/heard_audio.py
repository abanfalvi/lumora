"""Audio is large, and every later model call and checkpoint would carry it again."""

from langchain.agents.middleware import after_model
from langchain_core.messages import HumanMessage

HEARD_NOTE = {
    "type": "text",
    "text": "(The audio was removed from the history after you heard it.)",
}


def _is_audio(block) -> bool:
    return isinstance(block, dict) and block.get("type") == "audio"


@after_model
def drop_heard_audio(state, runtime):
    """Once the model has answered, replace the audio it was given with a note. The clip stays on disk."""
    heard = [
        message.model_copy(
            update={
                "content": [HEARD_NOTE if _is_audio(b) else b for b in message.content]
            }
        )
        for message in state["messages"]
        if isinstance(message, HumanMessage)
        and isinstance(message.content, list)
        and any(map(_is_audio, message.content))
    ]
    return (
        {"messages": heard} if heard else None
    )  # same ids, so they replace the originals
