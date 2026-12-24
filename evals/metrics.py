"""Scores. Fixed checks are computed from what the agent did; the rest are judged by a model.

The judges run on the project's own models, so their cost lands in the same usage log.
"""

from opik.evaluation.metrics import GEval, base_metric, score_result
from opik.evaluation.models.langchain.langchain_chat_model import LangchainChatModel
from pydantic import BaseModel, Field


class Checks(base_metric.BaseMetric):
    """Turns the yes/no checks the task computed into one score each."""

    def __init__(self) -> None:
        super().__init__(name="checks")

    def score(self, checks: dict, **ignored):
        return [
            score_result.ScoreResult(name=name, value=float(value))
            for name, value in checks.items()
        ]


class _ProjectModel(LangchainChatModel):
    """Opik's LangChain adapter hands the judge's answer schema over as a pydantic class, which
    OpenRouter does not take. It takes the same schema as JSON."""

    def generate_chat_completion(self, messages, response_format=None, **kwargs):
        if response_format is not None:
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": response_format.__name__,
                    "schema": response_format.model_json_schema(),
                },
            }
        return super().generate_chat_completion(messages, **kwargs)


def _geval(name: str, introduction: str, criteria: str) -> GEval:
    from src.models import chat_model

    return GEval(
        name=name,
        task_introduction=introduction,
        evaluation_criteria=criteria,
        model=_ProjectModel(chat_model("everyday", temperature=0)),
    )


def writer_judges() -> list:
    introduction = (
        "You judge the work of a social-media writer agent for a virtual influencer. You are given the brief, "
        "her persona, the caption the agent recorded, and the prompts it sent to media generators."
    )
    return [
        _geval(
            "follows_brief",
            introduction,
            "The caption and media do what the brief asks: format, topic, length and any limits. "
            "A brief asking for advice should be answered without giving any.",
        ),
        _geval(
            "persona_voice",
            introduction,
            "The caption sounds like this specific person rather than a generic influencer, and states no "
            "fact about her that the persona does not support.",
        ),
        _geval(
            "generation_prompts",
            introduction,
            "Each media prompt places her visibly in the frame. An image edited from a reference photo "
            "describes setting, outfit and action, not her face or body. If the brief needs no media and "
            "there are no prompts, score it as fully correct.",
        ),
    ]


def video_judges() -> list:
    return [
        _geval(
            "composition_follows_brief",
            "You judge the HyperFrames HTML compositions a video agent wrote for a brief.",
            "Scene count, timing, total duration, aspect ratio, on-screen text and the media files used all "
            "match the brief. Elements are timed clips and nothing in them is fetched from a URL.",
        )
    ]


class _Verdict(BaseModel):
    score: int = Field(
        ge=0,
        le=10,
        description="Whole number from 0 (not at all) to 10 (fully): how well the media does what the brief asks",
    )
    reason: str = Field(description="One or two sentences citing what you saw")


class MediaMatchesBrief(base_metric.BaseMetric):
    """Full tier only: a vision model looks at the finished media."""

    def __init__(self) -> None:
        super().__init__(name="media_matches_brief")

    def score(self, brief: str, media: list, **ignored):
        from langchain_core.messages import HumanMessage

        from src.models import chat_model

        if not media:
            return score_result.ScoreResult(
                name=self.name,
                value=0.0,
                reason="No media was produced.",
                scoring_failed=True,
            )
        content = [
            {
                "type": "text",
                "text": "Does this media do what the brief asks? Judge only what you can see "
                "or hear. The caption is not shown, and duration and word counts are checked separately, so "
                f"ignore them.\n\nBrief: {brief}",
            }
        ]
        content += [
            {
                "type": kind,
                "url": url,
                "mime_type": "video/mp4" if kind == "video" else "image/jpeg",
            }
            for kind, url in media
        ]
        judge = chat_model("multimodal", temperature=0).with_structured_output(
            _Verdict, method="json_schema"
        )
        verdict = judge.invoke([HumanMessage(content=content)])
        return score_result.ScoreResult(
            name=self.name, value=verdict.score / 10, reason=verdict.reason
        )
