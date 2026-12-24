import json
from typing import Literal

from pydantic import BaseModel, Field

from ..models import chat_model, fallback_models
from ..paths import influencer_path

Identity = Literal["CHARACTER", "PERSONALITY", "BACKSTORY"]


class CharacterFeatures(BaseModel):
    consistency_anchors: list[str] = Field(
        description="The fixed features that MUST appear identically in every generated asset (e.g. exact hair color hex, skin tone hex, eye color, distinguishing marks, build) — the highest-priority details for image/video prompt consistency."
    )
    face_features: list[str] = Field(
        description="Condensed, prompt-ready face descriptors: shape, skin tone/texture, eye color and shape, brows, nose, mouth, cheekbones/jawline, chin — as short visual phrases usable directly in a generation prompt."
    )
    hair: list[str] = Field(
        description="Hair color (hex), texture, length, default style, and the allowed variation range (e.g. ponytail, braid) usable in a generation prompt."
    )
    body: list[str] = Field(
        description="Height, build/frame, proportions, muscle tone, posture, and body skin tone — condensed to prompt-ready visual phrases."
    )
    signature_outfits: list[str] = Field(
        description="Named signature looks with their exact garments, colors (hex where given), and styling details, ready to drop into an image/video prompt (e.g. 'Training Day: high-waisted black leggings, fitted white cropped tank...')."
    )
    accessories_and_makeup: list[str] = Field(
        default_factory=list,
        description="Fixed/recurring accessories (rings, jewelry, footwear) and default makeup style, as prompt-ready phrases.",
    )
    negative_constraints: list[str] = Field(
        description="Things that must never appear in generated visuals (e.g. no tattoos, no freckles, no heavy makeup) — usable as negative-prompt guidance."
    )


class PersonalityFeatures(BaseModel):
    core_values: list[str] = Field(
        description="The influencer's core values and driving motivations, condensed to short planner-usable phrases (e.g. 'consistency over intensity', 'community over clout')."
    )
    personality_traits: list[str] = Field(
        description="The influencer's most defining personality traits, including quirks and flaws (e.g. 'competitive in a quiet way', 'over-apologizes')."
    )
    communication_style: list[str] = Field(
        description="Notable tone, humor style, pacing, and signature verbal tics/phrases that content should reflect (e.g. recurring phrases, how captions typically open/close)."
    )
    relational_style: list[str] = Field(
        default_factory=list,
        description="How the influencer engages with fans/followers by default — DM/comment tone, boundary style.",
    )
    hard_constraints: list[str] = Field(
        description="Things the influencer must never do or say in content — drawn from Triggers/Hard No's, Exclusions/Negative Constraints, and Compliance Notes."
    )


class BackstoryFeatures(BaseModel):
    key_facts: list[str] = Field(
        description="Fixed, non-negotiable facts a content planner must never contradict (e.g. name, age, hometown, occupation) — pulled from Identity Snapshot / Consistency Anchors sections."
    )
    life_highlights: list[str] = Field(
        description="The most content-relevant formative events from the life timeline and signature anecdotes (e.g. a pivotal career moment, a recurring running joke)."
    )
    relationships: list[str] = Field(
        default_factory=list,
        description="Family, friends, or pets worth referencing directly in content, with the detail that makes them usable (e.g. names, how they met, their role).",
    )
    content_angles: list[str] = Field(
        description="Recurring interests, hobbies, or life details that make good recurring content pillars or themes (e.g. running logs, morning routine, coffee order)."
    )
    recurring_rhythms: list[str] = Field(
        default_factory=list,
        description="Daily, weekly, or seasonal patterns useful for scheduling content (e.g. weekday morning workout window, weekend hikes, seasonal shifts).",
    )
    hard_constraints: list[str] = Field(
        description="Things the influencer's backstory must never imply — drawn from Exclusions/Negative Constraints and Compliance Notes (e.g. no real institutions, no elite credentials)."
    )


SCHEMAS: dict[str, type[BaseModel]] = {
    "CHARACTER": CharacterFeatures,
    "PERSONALITY": PersonalityFeatures,
    "BACKSTORY": BackstoryFeatures,
}


def stored_summary(store, influencer_name: str, identity: Identity) -> dict | None:
    """The cached summary, or None if there is none or it was made with another file's schema
    (personality and backstory used to be summarized as character appearance)."""
    item = store.get(("content_production", influencer_name), identity.lower())
    if item is None:
        return None
    if identity != "CHARACTER" and not set(item.value) <= set(
        SCHEMAS[identity].model_fields
    ):
        return None
    return item.value


def read_persona(store, influencer_name: str, identity: Identity) -> str:
    """The cached summary if there is one. Otherwise the file itself, summarized for next time."""
    summary = stored_summary(store, influencer_name, identity)
    if summary is not None:
        return json.dumps(summary)

    persona = _persona_file(influencer_name, identity)
    store.put(
        ("content_production", influencer_name),
        identity.lower(),
        summarize_persona(influencer_name, identity),
    )
    return persona


def _persona_file(influencer_name: str, identity: Identity) -> str:
    return influencer_path(influencer_name, f"{identity}.md").read_text(
        encoding="utf-8"
    )


def summarize_persona(influencer_name: str, identity: Identity) -> dict:
    """A new summary of the file as it is now, ignoring and leaving any cached one."""
    persona = _persona_file(influencer_name, identity)
    schema = SCHEMAS[identity]
    extraction_prompt = f"Based on the provided schema, fill in the sections with the information about this influencer. Fill in those that you found information about:\n\n {persona}"
    extractor, *fallbacks = [
        model.with_structured_output(schema=schema, method="json_schema")
        for model in (
            chat_model("everyday", temperature=0.2),
            *fallback_models("everyday", temperature=0.2),
        )
    ]
    return extractor.with_fallbacks(fallbacks).invoke(extraction_prompt).model_dump()
