from typing import Annotated, Literal, NotRequired, TypedDict


def _merge_profile_summaries(
    old: dict[str, str] | None, new: dict[str, str]
) -> dict[str, str]:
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
    profile_summaries: NotRequired[Annotated[dict[str, dict], _merge_profile_summaries]]
    # Profile name -> the reviewer's feedback, for the revision round in progress.
    rejections: NotRequired[dict[str, str]]
    approved_profiles: NotRequired[list[str]]
    status: Literal["approved", "needs_revision"]
    feedback: str | None
