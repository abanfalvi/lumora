from typing import Literal

from langchain.agents import AgentState


class AuditorState(AgentState):
    influencer_name: str
    department_name: Literal[
        "persona_identity", "content_production", "engagement_community"
    ]
    active_step: str
