"""Which model does what.

Models that play the same part form a group, and the web app can change a group's model while
the agents are running. Call sites name a group, never a model. Fallbacks stay fixed.
"""

import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, get_args

from langchain_openrouter import ChatOpenRouter

# Importing the registry also sets up tracing and usage recording, which every agent needs.
from . import model_catalog, tracing, usage  # noqa: F401

# Gemini TTS voices the personality agent chooses from. A speech model has to offer all of them.
VOICE_NAMES = Literal[
    "Achernar",
    "Aoede",
    "Autonoe",
    "Callirrhoe",
    "Despina",
    "Erinome",
    "Gacrux",
    "Kore",
    "Laomedeia",
    "Leda",
    "Pulcherrima",
    "Sulafat",
    "Vindemiatrix",
    "Zephyr",
]

Group = Literal["reasoning", "everyday", "multimodal", "image", "audio", "video"]


@dataclass(frozen=True)
class ModelGroup:
    label: str
    used_by: str
    default: str
    output: Literal["text", "image", "speech", "video"]
    inputs: frozenset[str] = frozenset({"text"})
    needs_tools: bool = False
    voices: frozenset[str] = frozenset()
    fallbacks: tuple[str, ...] = ()

    def accepts(self, model: dict) -> bool:
        """Whether a catalog entry can do this group's job."""
        return (
            self.output in model["output"]
            and self.inputs <= set(model["input"])
            and (not self.needs_tools or "tools" in model["parameters"])
            and self.voices <= set(model["voices"])
        )


_TEXT_FALLBACKS = ("qwen/qwen3.7-flash", "deepseek/deepseek-v4-flash-0731")

GROUPS: dict[Group, ModelGroup] = {
    "reasoning": ModelGroup(
        label="Strong reasoner",
        used_by="Orchestrator, content production manager, persona review router",
        default="upstage/solar-pro4",
        output="text",
        needs_tools=True,
        fallbacks=_TEXT_FALLBACKS,
    ),
    "everyday": ModelGroup(
        label="Everyday reasoner",
        used_by="Character design, backstory, content calendar, replies, auditor, skill writer, summaries, caption review",
        default="upstage/solar-pro4",
        output="text",
        needs_tools=True,
        fallbacks=_TEXT_FALLBACKS,
    ),
    "multimodal": ModelGroup(
        label="Multimodal",
        used_by="Content writer, personality (listens to voices), character-consistency check",
        default="xiaomi/mimo-v2.6-flash",
        output="text",
        inputs=frozenset({"text", "image", "audio", "video"}),
        needs_tools=True,
        fallbacks=("google/gemini-3.5-flash-lite",),
    ),
    "image": ModelGroup(
        label="Image",
        used_by="Persona samples, post images, image edits",
        default="meta/muse-image",
        output="image",
        inputs=frozenset({"text", "image"}),
    ),
    "audio": ModelGroup(
        label="Audio",
        used_by="Voice previews and speech",
        default="google/gemini-3.1-flash-tts-preview",
        output="speech",
        voices=frozenset(get_args(VOICE_NAMES)),
    ),
    "video": ModelGroup(
        label="Video",
        used_by="Post videos",
        default="x-ai/grok-imagine-video-1.5-lite",
        output="video",
        inputs=frozenset({"text", "image"}),
    ),
}

# Not selectable.
SAFETY_MODEL = "heygen/heygen-decision-1-turbo"
ROUTER_MODEL = "respan/span-02"
LIPSYNC_MODEL = "heygen/heygen-avatar-6-turbo"  # talking avatar from audio + image/video, via OpenRouter
MODERATION_MODEL = "liquid/d1.2"  # comment-reply moderation, via OpenRouter
VIDEO_CREATOR_MODEL = "minimax/minimax-m3.1-flash"

DATA_DIR = Path(__file__).resolve().parents[1] / "checkpoints"


def _read(name: str) -> dict:
    path = DATA_DIR / name
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _write(name: str, data: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temporary = DATA_DIR / f"{name}.tmp"
    temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(
        temporary, DATA_DIR / name
    )  # a model call reading meanwhile never sees half a file


def model_for(group: Group) -> str:
    return _read("model_selection.json").get(group, GROUPS[group].default)


def catalog() -> dict:
    """The last fetched model list: `fetched_at` and `models`. Empty before the first refresh."""
    return _read("openrouter_models.json") or {"fetched_at": None, "models": []}


def options(group: Group) -> list[dict]:
    return [model for model in catalog()["models"] if GROUPS[group].accepts(model)]


def select(group: Group, model: str) -> None:
    """Use `model` for the group from the next call on."""
    if model not in {option["id"] for option in options(group)}:
        raise ValueError(f"{model} is not in the model list for {GROUPS[group].label}")
    _write("model_selection.json", {**_read("model_selection.json"), group: model})


def refresh_catalog() -> None:
    """Fetch OpenRouter's public model lists. A failed fetch leaves the stored list as it was."""
    models = model_catalog.fetch()
    if not models:
        raise ValueError("OpenRouter returned no models")
    _write(
        "openrouter_models.json",
        {"fetched_at": datetime.now(UTC).isoformat(), "models": models},
    )


class GroupChatModel(ChatOpenRouter):
    """A chat model that looks up its group's model on every request, so agents built at import
    time follow a selection made later."""

    group: Group

    @property
    def _default_params(self) -> dict:  # what is sent to OpenRouter
        return {**super()._default_params, "model": model_for(self.group)}

    @property
    def _identifying_params(self) -> dict:  # what tracing reports
        return {**super()._identifying_params, "model": model_for(self.group)}


def chat_model(group: Group, **settings) -> GroupChatModel:
    return GroupChatModel(group=group, model=model_for(group), **settings)


def fallback_models(group: Group, **settings) -> list[ChatOpenRouter]:
    return [
        ChatOpenRouter(model=model, **settings) for model in GROUPS[group].fallbacks
    ]
