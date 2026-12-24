from typing import NotRequired

from langchain.agents import AgentState


class ContentPlanningState(AgentState):
    influencer_name: str
    active_step: NotRequired[str]
