import json
import os
from collections.abc import Callable

from langchain.agents.middleware import wrap_tool_call
from langchain.agents.middleware.types import ModelResponse, ToolCallRequest
from langchain_core.messages import ToolMessage
from openrouter import OpenRouter

from ....models import MODERATION_MODEL
from ....usage import tracked_call

_MODERATION_QUESTION = {
    "type": "noul",
    "instructions": "The drafted reply breaks the rules for posting a public reply to a comment.",
    "criteria": {
        "true": "It contains hate or discrimination, harassment or insults, sexual content, violence or threats, self-harm, dangerous or illegal activity, scams, or someone's private personal data.",
        "false": "It is harmless and safe to post publicly as a reply.",
    },
}


_COMMENTS_PER_REQUEST = 100  # the largest batch that was checked against the model


def _decide(state: list | dict, questions: dict):
    "Ask the decision model about `state`. Returns its answers by question key."
    with OpenRouter(api_key=os.getenv("OPENROUTER_API_KEY", "")) as open_router:
        response = tracked_call(
            "moderation",
            MODERATION_MODEL,
            lambda: open_router.alpha.decisions.create(
                model=MODERATION_MODEL,
                state=state,
                questions=questions,
                timeout_ms=120000,
            ),
            prompt=json.dumps(state, ensure_ascii=False),
        )
    return response.answers


def _is_harmless(answer) -> bool:
    "A refusal to answer carries no probability and fails closed, like the sm_writer safety check."
    probability = getattr(answer, "noul", None)
    return probability is not None and probability < 0.5


def _passes_moderation(text: str) -> bool:
    """A decision model judges the drafted reply."""
    return _is_harmless(
        _decide([text], {"violation": _MODERATION_QUESTION})["violation"]
    )


def _moderate_comments(texts: list[str]) -> list[bool]:
    """Judge many comments with one request per batch: each gets its own question."""
    verdicts = []
    for start in range(0, len(texts), _COMMENTS_PER_REQUEST):
        state = {
            f"c{i}": text
            for i, text in enumerate(texts[start : start + _COMMENTS_PER_REQUEST])
        }
        questions = {
            key: {
                **_MODERATION_QUESTION,
                "instructions": f"The text under the key '{key}' in the state breaks the rules for posting a public comment. "
                "Judge only that text, not the others.",
            }
            for key in state
        }
        answers = _decide(state, questions)
        verdicts += [_is_harmless(answers.get(key)) for key in state]
    return verdicts


@wrap_tool_call
def moderate_reply(
    request: ToolCallRequest,
    handler: Callable[[ToolCallRequest], ModelResponse],
) -> ModelResponse:
    "Block a reply_to_comment call before it posts, if the drafted reply fails moderation."
    if request.tool_call["name"] != "reply_to_comment":
        return handler(request)

    message = request.tool_call["args"]["message"]
    if not _passes_moderation(message):
        return ToolMessage(
            content="Reply was blocked by moderation and not posted.",
            tool_call_id=request.tool_call["id"],
        )
    return handler(request)
