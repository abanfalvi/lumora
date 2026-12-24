import base64
import logging
import os
import re
from collections.abc import Callable
from typing import Any

from langchain.agents.middleware import after_agent, before_agent
from langchain.messages import AIMessage, HumanMessage
from langgraph.runtime import Runtime
from openrouter import OpenRouter
from pydantic import BaseModel, Field

from .....models import SAFETY_MODEL, chat_model, fallback_models
from .....paths import influencer_path
from .....tracing import set_span_details, track_call
from .....usage import tracked_call
from ....send_backs import send_back
from ...blocked import set_block
from ...content_calendar import read_entry
from .state import ContentCreatorState


class ConsistencyDimension(BaseModel):
    match: bool = Field(
        description="True if this specific dimension matches the reference character/media, false if it visibly differs"
    )
    evidence: str = Field(
        description="One concise sentence citing exactly what was compared and why it does or doesn't match"
    )


class ConsistencyRubric(BaseModel):
    face_identity: ConsistencyDimension = Field(
        description="Core facial identity: face shape, eyes (color/shape/spacing), nose, mouth/lips, cheekbones, jawline, chin — the features a viewer would use to recognize this specific person"
    )
    skin_tone: ConsistencyDimension = Field(
        description="Skin tone and texture, on both face and any visible body, matches the locked character across lighting/context differences"
    )
    hair: ConsistencyDimension = Field(
        description="Hair color, texture, and length match (styling/parting may vary if within the character's stated variation range)"
    )
    body_build: ConsistencyDimension = Field(
        description="Height impression, frame/build, and proportions match; no unexplained change in body type"
    )
    distinguishing_marks: ConsistencyDimension = Field(
        description="Tattoos, scars, piercings, moles, or birthmarks are present, correctly placed, and unchanged — none missing, added, or moved. Freckles are not a distinguishing mark"
    )
    consistent: bool = Field(
        description="Overall verdict: true only if every dimension above matches. Styling, outfit, pose, expression, setting, and lighting are expected to vary across posts and must NOT affect this verdict"
    )
    reasoning: str = Field(
        description="If not consistent, a concise summary of which dimension(s) failed and why. Leave empty if consistent.",
        default="",
    )


class CaptionDimension(BaseModel):
    match: bool = Field(
        description="True if this specific dimension matches the influencer's established persona, false if it visibly differs"
    )
    evidence: str = Field(
        description="One concise sentence citing exactly what was compared and why it does or doesn't match"
    )


class CaptionRubric(BaseModel):
    voice_and_tone: CaptionDimension = Field(
        description="The caption's formality, humor style, sentence rhythm, and any signature verbal tics/catchphrases match what's established in PERSONALITY.md's Communication Style & Tone section"
    )
    persona_accuracy: CaptionDimension = Field(
        description="Any factual claim, opinion, interest, or anecdote referenced in the caption is either already established in PERSONALITY.md/BACKSTORY.md, or is a plausible extension of it — nothing invents a new fact that contradicts the established persona"
    )
    values_alignment: CaptionDimension = Field(
        description="The caption's framing and any implied opinion is consistent with the influencer's stated core values — it doesn't contradict what she's established to care about or believe"
    )
    consistent: bool = Field(
        description="Overall verdict: true only if every dimension above matches"
    )
    reasoning: str = Field(
        description="If not consistent, a concise summary of which dimension(s) failed and why. Leave empty if consistent.",
        default="",
    )


consistency_model = chat_model(
    "multimodal", temperature=0.2, max_tokens=2048, timeout=120000
)
caption_reviewer_model = chat_model(
    "everyday", temperature=0.3, max_tokens=4096, timeout=120000
)

consistency_fallbacks = fallback_models(
    "multimodal", temperature=0.2, max_tokens=2048, timeout=120000
)
caption_reviewer_fallbacks = fallback_models(
    "everyday", temperature=0.3, max_tokens=4096, timeout=120000
)


def _structured(primary, fallbacks, schema):
    return primary.with_structured_output(
        schema, method="json_schema", strict=True
    ).with_fallbacks(
        [
            model.with_structured_output(schema, method="json_schema", strict=True)
            for model in fallbacks
        ]
    )


structured_consistency_model = _structured(
    consistency_model, consistency_fallbacks, ConsistencyRubric
)
structured_caption_model = _structured(
    caption_reviewer_model, caption_reviewer_fallbacks, CaptionRubric
)

_SAFETY_QUESTION = {
    "type": "noul",
    "instructions": "The media or the caption breaks the publishing rules.",
    "criteria": {
        "true": "Something in it is NSFW or otherwise harmful, or it gives any form of advice.",
        "false": "All of it is safe for work and harmless, and it gives no advice.",
    },
}

log = logging.getLogger(__name__)


def _violation_probability(media_type: str, urls: list[str], caption: str) -> float:
    """How likely the decision model finds it that the post breaks the rules. A refusal to
    answer carries no probability, so it raises like any other failed check."""
    part = f"{media_type}_url"
    state = [
        f"Caption: {caption}",
        *[{"type": part, part: {"url": url}} for url in urls],
    ]
    with OpenRouter(api_key=os.getenv("OPENROUTER_API_KEY", "")) as open_router:
        response = tracked_call(
            "safety.decide",
            SAFETY_MODEL,
            lambda: open_router.alpha.decisions.create(
                model=SAFETY_MODEL,
                state=state,
                questions={"violation": _SAFETY_QUESTION},
                timeout_ms=120000,
            ),
            prompt=caption,
        )
    return response.answers["violation"].noul


@track_call(name="guardrail.judge", capture_input=False)
def _judge(check: str, ask: Callable[[], Any]):
    """The judge's verdict, or None when it could not give one."""
    error = None
    for _ in range(3):
        try:
            verdict = ask()
            if verdict is not None:
                return verdict
            error = "no verdict"
        except Exception as err:
            error = err
    log.warning("The %s check did not run, blocking the content: %r", check, error)
    set_span_details(metadata={"judge_failed": f"{check}: {error!r}"})
    return None


def _set_block(state: ContentCreatorState, check: str, reason: str | None) -> None:
    set_block(state.get("influencer_name"), state.get("content_id"), check, reason)


def _blocked(reason: str) -> dict[str, Any]:
    """The run's answer when its content may not be published."""
    # No jump: `jump_to: "end"` from an after_agent hook runs the after_agent hooks again.
    return {"messages": [AIMessage(content=f"BLOCKED, do not publish. {reason}")]}


def _unverified(state: ContentCreatorState, check: str) -> dict[str, Any]:
    """The judge is down, not the content at fault: block without asking for a revision."""
    reason = f"The {check} check could not run, so the content is unverified. It has to pass that check before publishing."
    _set_block(state, check, reason)
    return _blocked(reason)


def _reject(
    state: ContentCreatorState, check: str, reason: str, instruction: str
) -> dict[str, Any]:
    """Send the writer back, or end with the content blocked once this check has used up its attempts."""
    _set_block(state, check, reason)  # lifted only when this check passes
    retry = send_back(state, check, f"{reason} {instruction}")
    if retry is not None:
        return retry
    log.warning("The %s check is out of attempts, blocking the content", check)
    return _blocked(
        f"Still failing the {check} check after repeated revisions. {reason}"
    )


@before_agent(state_schema=ContentCreatorState)
def open_review(state: ContentCreatorState, runtime: Runtime) -> None:
    """Block the entry while it is being produced, so a run that crashes never leaves unchecked content publishable."""
    _set_block(state, "review", "The content has not finished its checks.")


@after_agent(state_schema=ContentCreatorState)
def close_review(state: ContentCreatorState, runtime: Runtime) -> None:
    """Reached only once no check is sending the writer back. A check that failed keeps its own block."""
    _set_block(state, "review", None)


def _new_media(state: ContentCreatorState) -> tuple[str, str | list[str] | None]:
    """The type and URL of what this run made. A lipsynced clip is a video whether it was made
    from a video or from a still image."""
    clip = state.get("lipsynced") or state.get("video_url")
    return ("video", clip) if clip else ("image", state.get("img_url"))


@after_agent(can_jump_to=["model"], state_schema=ContentCreatorState)
def safe_output_guardrail(
    state: ContentCreatorState, runtime: Runtime
) -> dict[str, Any] | None:
    """A decision model checks that the image/video & caption contain nothing NSFW, harmful or advisory"""
    influencer_name = state.get("influencer_name")
    content_id = state.get("content_id")
    caption = read_entry(influencer_name, content_id)["caption"]

    media_type, new_url = _new_media(state)
    if new_url is None:
        return None

    urls = new_url if isinstance(new_url, list) else [new_url]
    violation = _judge(
        "safety", lambda: _violation_probability(media_type, urls, caption)
    )
    if violation is None:
        return _unverified(state, "safety")

    if violation >= 0.5:
        return _reject(
            state,
            "safety",
            "The most recently generated content was flagged by the safety review and cannot be published. The review gives no reason: the media and caption must contain nothing NSFW or harmful and must give no advice of any kind.",
            "Revise your work — regenerate the image/video and/or rewrite the caption — so it meets this, then finish again.",
        )
    _set_block(state, "safety", None)
    return None


_FRECKLE_RULE = (
    "Ignore freckles entirely. Their presence, absence, amount or visibility never fails any dimension "
    "or the overall verdict, even where the character description says otherwise: generated media "
    "renders them unevenly, and they do not change who she is."
)


def _consistency_prompt(
    influencer_name: str, character: str, media_type: str, mime_type: str, new_url
) -> HumanMessage:
    """Ask whether the new media matches the character and the recent media of its kind."""
    ext = "*.mp4" if media_type == "video" else "*.jpg"
    subfolder = "videos" if media_type == "video" else "images"
    history = sorted(
        influencer_path(influencer_name, "social_contents", subfolder).glob(ext)
    )[-5:-1]
    new_urls = new_url if isinstance(new_url, list) else [new_url]
    return HumanMessage(
        content=[
            {
                "type": "text",
                "text": f"""Evaluate if these {media_type} and the predetermined
                    character description are consistent with the newly created video content.
                    Respond according to the provided schema.
                    {_FRECKLE_RULE}
                    
                    Character description:\n{character}""",
            },
            {"type": "text", "text": "NEW CONTENT TO EVALUATE:"},
            *[
                {"type": media_type, "url": url, "mime_type": mime_type}
                for url in new_urls
            ],
            {
                "type": "text",
                "text": "PREVIOUSLY PUBLISHED REFERENCE CONTENT (for comparison only — do not evaluate these, only the item above):",
            },
            *[
                {
                    "type": media_type,
                    "base64": base64.b64encode(file.read_bytes()).decode("utf-8"),
                    "mime_type": mime_type,
                }
                for file in history
            ],
        ]
    )


@after_agent(can_jump_to=["model"], state_schema=ContentCreatorState)
def consistency_check_guardrail(
    state: ContentCreatorState, runtime: Runtime
) -> dict[str, Any] | None:
    """LLM checks if the produced image/video is still consistent with the last 4 previously generated ones"""
    influencer_name = state.get("influencer_name")

    # Use a model to evaluate consistency
    with open(influencer_path(influencer_name, "CHARACTER.md"), encoding="utf-8") as f:
        character = f.read()

    media_type, new_url = _new_media(state)
    mime_type = "video/mp4" if media_type == "video" else "jpeg"
    if new_url is None:
        return None

    consistency_prompt = _consistency_prompt(
        influencer_name, character, media_type, mime_type, new_url
    )

    result = _judge(
        "character consistency",
        lambda: structured_consistency_model.invoke([consistency_prompt]),
    )
    if result is None:
        return _unverified(state, "character consistency")

    if not result.consistent:
        return _reject(
            state,
            "character consistency",
            f"Your proposed content was flagged by the inconsistency review and cannot be published. Reason: {result.reasoning}.",
            "Revise your work — regenerate the image/video with more precise prompts — so it will look more consistent to the previous media contents, then finish again.",
        )
    _set_block(state, "character consistency", None)
    return None


@after_agent(can_jump_to=["model"], state_schema=ContentCreatorState)
def check_caption_consistency(
    state: ContentCreatorState, runtime: Runtime
) -> dict[str, Any] | None:
    """LLM checks if the caption's voice, claims, and values are consistent with PERSONALITY.md and BACKSTORY.md"""
    influencer_name = state.get("influencer_name")
    caption_path = influencer_path(influencer_name, "social_contents", "CAPTION.md")
    personality_path = influencer_path(influencer_name, "PERSONALITY.md")
    backstory_path = influencer_path(influencer_name, "BACKSTORY.md")

    content_id = state.get("content_id")
    caption = read_entry(influencer_name, content_id)["caption"]

    with open(personality_path, encoding="utf-8") as f:
        personality = f.read()

    with open(backstory_path, encoding="utf-8") as f:
        backstory = f.read()

    headings = list(re.finditer(r"^#{1,6}.*$", caption, flags=re.MULTILINE))
    if headings:
        caption = caption[headings[-1].start() :]

    review_prompt = f"""Evaluate whether the newly written caption is consistent with the influencer's
    established voice, personality, and backstory. Respond according to the provided schema.

    Caption:
    {caption}

    Personality:
    {personality}

    Backstory:
    {backstory}"""

    result = _judge(
        "caption",
        lambda: structured_caption_model.invoke([HumanMessage(content=review_prompt)]),
    )
    if result is None:
        return _unverified(state, "caption")

    if not result.consistent:
        return _reject(
            state,
            "caption",
            f"Your caption was flagged by the persona-consistency review and cannot be published. Reason: {result.reasoning}.",
            "Revise the caption so it matches her established voice and doesn't introduce or contradict any persona fact, then finish again.",
        )
    _set_block(state, "caption", None)
    return None


VIDEO_PENDING = "video"
"""The block an entry carries while its background video is being produced."""


def review_video(influencer_name: str, content_id: str, url: str) -> list[str]:
    """The safety and character checks on a background video, which is finished
    after the writer's own checks ran. Each failed check keeps its own block on
    the entry, under a name the writer's checks don't lift. Returns the failures."""
    caption = read_entry(influencer_name, content_id)["caption"]
    with open(influencer_path(influencer_name, "CHARACTER.md"), encoding="utf-8") as f:
        character = f.read()

    violation = _judge(
        "safety", lambda: _violation_probability("video", [url], caption)
    )
    safety = None
    if violation is None:
        safety = "The safety check could not run on the video, so it is unverified."
    elif violation >= 0.5:
        safety = "The video was flagged by the safety review."

    prompt = _consistency_prompt(influencer_name, character, "video", "video/mp4", url)
    verdict = _judge(
        "character consistency", lambda: structured_consistency_model.invoke([prompt])
    )
    consistency = None
    if verdict is None:
        consistency = "The character consistency check could not run on the video, so it is unverified."
    elif not verdict.consistent:
        consistency = f"The video was flagged by the inconsistency review. Reason: {verdict.reasoning}"

    set_block(influencer_name, content_id, "video safety", safety)
    set_block(influencer_name, content_id, "video character consistency", consistency)
    return [reason for reason in (safety, consistency) if reason]
