"""Middleware that delivers a rendered video to the model as a HumanMessage."""

from typing import Any

from langchain.agents.middleware import before_model
from langchain.messages import HumanMessage, RemoveMessage

from .state import CreatorAgentState

RENDER_PREVIEW_SOURCE = "render_preview"
"""`lc_source` marker on the HumanMessage that carries a render preview."""


@before_model(state_schema=CreatorAgentState)
def show_render(state: CreatorAgentState, runtime) -> dict[str, Any] | None:
    video = state.get("pending_video")
    if not video:
        return None
    messages: list = [
        RemoveMessage(id=m.id)
        for m in state.get("messages", [])
        if m.id
        and isinstance(m, HumanMessage)
        and m.additional_kwargs.get("lc_source") == RENDER_PREVIEW_SOURCE
    ]
    messages.append(
        HumanMessage(
            content=[
                {
                    "type": "text",
                    "text": "The latest render follows, as a downscaled preview. Review it before downloading the finished version.",
                },
                {
                    "type": "video",
                    "source_type": "base64",
                    "data": video,
                    "mime_type": "video/mp4",
                },
            ],
            additional_kwargs={"lc_source": RENDER_PREVIEW_SOURCE},
        )
    )
    return {
        "pending_video": None,
        "messages": messages,
    }
