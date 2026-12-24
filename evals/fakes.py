"""Stand-ins for everything in the cheap tier that costs money beyond the agent's own model calls.

The real tools keep their names, descriptions and arguments, so the model sees exactly what it
sees in production. Only what happens when they run is replaced.
"""

import os
from types import SimpleNamespace

from langchain_core.messages import HumanMessage, ToolMessage
from langgraph.types import Command


def stub_delegation() -> None:
    """Both tiers: handing a video to the background worker is recorded, never queued."""
    from src.jobs import dispatch

    dispatch.dispatch = lambda kind, payload, callback_thread: 1


def _media_tool(kind: str, state_key: str, extension: str):
    from src.agents.content_production.specialists.sm_writer_agent.tools import (
        update_calendar,
    )

    def run(runtime, filename: str = "media", **_) -> Command:
        url = f"https://eval.invalid/{filename}.{extension}"
        update_calendar(
            runtime.state["influencer_name"],
            "append",
            runtime.state["content_id"],
            is_caption=False,
            url=url,
        )
        note = (
            f"Eval run: a placeholder stands in for the {kind}. Treat it as exactly what you asked for "
            "and carry on."
        )
        update = {
            "messages": [
                ToolMessage(
                    content=f"{kind.capitalize()} has been successfully generated and saved",
                    tool_call_id=runtime.tool_call_id,
                ),
                HumanMessage(content=note),
            ],
            state_key: [url] if state_key == "img_url" else url,
        }
        if state_key == "audio_url":
            update["audio_duration"] = 4.0
        return Command(update=update)

    return run


def fake_writer_media() -> None:
    from src.agents.content_production.specialists.sm_writer_agent import guardrails
    from src.agents.content_production.specialists.sm_writer_agent.tools import (
        AgentTools,
    )

    AgentTools.generate_image.func = _media_tool("image", "img_url", "jpg")
    AgentTools.edit_image.func = _media_tool("image", "img_url", "jpg")
    AgentTools.generate_video.func = _media_tool("video", "video_url", "mp4")
    AgentTools.generate_audio.func = _media_tool("speech clip", "audio_url", "wav")
    AgentTools.lipsync_video_wth_audio.func = _media_tool(
        "talking video", "lipsynced", "mp4"
    )

    # There is no real media to look at. The caption check stays real, as it only reads text.
    guardrails._violation_probability = lambda media_type, urls, caption: 0.0
    guardrails.structured_consistency_model = SimpleNamespace(
        invoke=lambda messages: SimpleNamespace(consistent=True, reasoning="")
    )


class _FakeSandbox:
    """Holds written files in memory. Every command, so lint, check and render, succeeds."""

    sandbox_id = "eval-sandbox"

    def __init__(self) -> None:
        self.stored: dict[str, str | bytes] = {}
        self.files = SimpleNamespace(
            write=self.stored.__setitem__, read=self._read, list=self._list
        )
        self.commands = SimpleNamespace(run=lambda cmd, timeout=None: None)

    def _read(self, path: str, format: str = "text"):
        if format == "text":
            return self.stored[path]
        content = self.stored.get(
            path, b""
        )  # nothing for a render: there is no preview
        return content.encode("utf-8") if isinstance(content, str) else content

    def _list(self, directory: str):
        return [SimpleNamespace(name=path) for path in self.stored]


def fake_video_sandbox() -> _FakeSandbox:
    """A new fake sandbox for one case."""
    import fal_client

    from src.agents.content_production.specialists.sm_writer_agent.video_creator_agent import (
        tools,
    )

    os.environ.setdefault("E2B_API_KEY", "eval-unused")
    sandbox = _FakeSandbox()
    tools._connect_sandbox = lambda sandbox_id, refresh=False: sandbox
    fal_client.upload_file = lambda path: (
        f"https://eval.invalid/{os.path.basename(path)}"
    )

    reply = getattr(tools, "_real_sandbox_reply", tools._sandbox_reply)
    tools._real_sandbox_reply = reply

    def explain_missing_preview(runtime, content, pending_video=None, video_url=None):
        if pending_video == "":
            content = (
                "Rendered successfully. This is an eval run, so there is no preview to review: treat the "
                "render as correct and call download_file on the output."
            )
        return reply(runtime, content, pending_video, video_url)

    tools._sandbox_reply = explain_missing_preview
    return sandbox
