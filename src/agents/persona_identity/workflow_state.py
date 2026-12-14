from typing import TypedDict, Literal, Optional, Dict, List, Annotated
from langchain.agents import AgentState
from typing_extensions import NotRequired

def _merge_profile_summaries(
    old: Optional[Dict[str, str]], new: Dict[str, str]
) -> Dict[str, str]:
    """Reducer for profile_summaries: merges a node's update into the running
    dict. Returns a fresh dict — replay after a review resume must not
    mutate `old`. Later updates win per key."""
    merged = dict(old or {})
    merged.update(new or {})
    return merged

class PersonaWorkflowState(TypedDict):
    prompt: NotRequired[str]
    influencer_name: NotRequired[str]
    character: NotRequired[str]
    personality: NotRequired[str]
    backstory: NotRequired[str]
    voice_name: NotRequired[str]
    profile_summaries: NotRequired[Annotated[Dict[str, dict], _merge_profile_summaries]]
    # Profile name -> the reviewer's feedback, for the revision round in progress.
    rejections: NotRequired[Dict[str, str]]
    approved_profiles: NotRequired[List[str]]
    status: Literal["approved", "needs_revision"]
    feedback: Optional[str]
    lessons_learned: Dict[str, str]

class LLExtractorState(AgentState):
    active_step: NotRequired[Literal["save_learnable_traces"]]