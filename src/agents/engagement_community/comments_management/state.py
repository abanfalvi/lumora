from typing import NotRequired

from langchain.agents import AgentState


class EngagementState(AgentState):
    influencer_name: str
    active_step: NotRequired[str]
    last_media_ids: NotRequired[list[str]]
