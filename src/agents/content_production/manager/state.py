from typing import NotRequired

from langchain.agents import AgentState
from pydantic import BaseModel, Field


class ManagerState(AgentState):
    influencer_name: str
    voice_name: str
    verify_end_retries: NotRequired[int]


class HandOffContract(BaseModel):
    subtask_id: str = Field(
        description="Short unique identifier for this subtask, e.g. 'calendar-2026w35-tue'."
    )
    objective: str = Field(
        description="The single concrete goal the specialist must accomplish."
    )
    acceptance_criteria: list[str] = Field(
        description="Concrete, checkable conditions that must all be true for the output to be accepted."
    )
    constraints: list[str] = Field(
        description="Hard limits the specialist must respect (e.g. platform, tone, length, brand rules)."
    )
    expected_outputs: list[str] = Field(
        description="The specific artifacts the specialist should produce (e.g. 'one Instagram caption', 'one 9:16 image')."
    )
