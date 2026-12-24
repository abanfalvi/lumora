from typing import NotRequired

from langchain.agents import AgentState


class CreatorAgentState(AgentState):
    influencer_name: str
    sandbox_id: str
    video_url: NotRequired[str]  # set by download_file
    pending_video: NotRequired[
        str | None
    ]  # base64 MP4 waiting for the show_render middleware
    media_index: NotRequired[
        dict[str, list[str]]
    ]  # bare filename -> local paths, indexed once per brief
