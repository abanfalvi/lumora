from langchain.agents import AgentState
from typing_extensions import NotRequired

class OrchestratorState(AgentState):
    influencer_name: NotRequired[str]
    area_of_speciality: NotRequired[str]
    voice_name: NotRequired[str]
    timezone: NotRequired[str]  # the user's IANA zone, from their browser