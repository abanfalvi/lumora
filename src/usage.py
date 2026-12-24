import json
import logging
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.runnables.config import ensure_config
from langchain_core.tracers.context import register_configure_hook
from openrouter import OpenRouter

from .cancellation import raise_if_stopped
from .tracing import set_span_details, track_call

log = logging.getLogger(__name__)

LOG_PATH = Path(__file__).resolve().parents[1] / "logs" / "token_usage.jsonl"

DEPARTMENTS = {
    "orchestrator": "orchestration",
    "character_design_agent": "persona_identity",
    "personality_agent": "persona_identity",
    "backstory_agent": "persona_identity",
    "persona_workflow": "persona_identity",
    "content_manager": "content_production",
    "content_strategist_agent": "content_production",
    "sm_content_writer_agent": "content_production",
    "engagement_specialist": "engagement_community",
    "auditor": "auditing",
    "skill_converter": "auditing",
}

_LOOKUP_ATTEMPTS = 4  # OpenRouter takes a moment to publish a call's stats
_LOOKUP_WAIT = 1.5  # seconds between attempts

_logger = logging.getLogger("token_usage")
_logger.setLevel(logging.INFO)
_logger.propagate = False
_handler_lock = threading.Lock()
_file_handler: logging.Handler | None = None
_lookups = ThreadPoolExecutor(max_workers=2, thread_name_prefix="cost-lookup")


def _write(
    metadata: dict,
    model: str | None,
    *,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    cost: float | None = None,
    generation_id: str | None = None,
) -> None:
    global _file_handler
    with _handler_lock:
        if _file_handler is None:  # opened on the first call, not at import
            LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            _file_handler = RotatingFileHandler(
                LOG_PATH, maxBytes=1_000_000, backupCount=5, encoding="utf-8"
            )
            _logger.addHandler(_file_handler)
    agent = metadata.get("lc_agent_name")
    _logger.info(
        json.dumps(
            {
                "time": datetime.now(UTC).isoformat(),
                "department": DEPARTMENTS.get(agent),
                "agent": agent,
                "node": metadata.get("langgraph_node"),
                "thread_id": metadata.get("thread_id"),
                "model": model,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cost": cost,  # USD; null when the provider reports no price
                "generation_id": generation_id,
            }
        )
    )


class UsageLogger(BaseCallbackHandler):
    run_inline = True

    def __init__(self) -> None:
        self._runs: dict = {}  # run_id -> the metadata the call started with

    def on_chat_model_start(
        self, serialized, messages, *, run_id, metadata=None, **kwargs
    ) -> None:
        self._runs[run_id] = metadata or {}

    def on_llm_end(self, response, *, run_id, **kwargs) -> None:
        metadata = self._runs.pop(run_id, {})
        for generations in response.generations:
            for generation in generations:
                message = getattr(generation, "message", None)
                reply = getattr(message, "response_metadata", None) or {}
                usage = getattr(message, "usage_metadata", None) or {}
                _write(
                    metadata,
                    reply.get("model_name") or metadata.get("ls_model_name"),
                    input_tokens=usage.get("input_tokens"),
                    output_tokens=usage.get("output_tokens"),
                    cost=reply.get("cost"),
                    generation_id=reply.get("id"),
                )

    def on_llm_error(self, error, *, run_id, **kwargs) -> None:
        self._runs.pop(run_id, None)


# A context variable with a default is how LangChain lets a callback attach itself to every run.
_usage_logger: ContextVar[UsageLogger] = ContextVar(
    "usage_logger", default=UsageLogger()
)
register_configure_hook(_usage_logger, inheritable=True)


def _number(value: Any) -> float | None:
    """The SDK marks absent fields with an UNSET object rather than None: only a number counts."""
    return value if isinstance(value, (int, float)) else None


def _look_up_cost(metadata: dict, model: str, generation_id: str) -> None:
    """Price a call whose reply carried no price (speech comes back as audio)."""
    cost = None
    try:
        with OpenRouter(api_key=os.environ.get("OPENROUTER_API_KEY")) as client:
            for attempt in range(_LOOKUP_ATTEMPTS):
                try:
                    cost = float(
                        client.generations.get_generation(
                            id=generation_id
                        ).data.total_cost
                    )
                    break
                except Exception:  # usually "not published yet"
                    if attempt == _LOOKUP_ATTEMPTS - 1:
                        raise
                    time.sleep(_LOOKUP_WAIT)
    except Exception:
        log.warning("Could not look up the cost of %s", generation_id, exc_info=True)
    _write(metadata, model, cost=cost, generation_id=generation_id)


def record_response(model: str, response: Any) -> None:
    """Record a call made straight through an SDK."""
    metadata = ensure_config().get("metadata") or {}
    headers = getattr(response, "headers", None)
    generation_id = headers.get("x-generation-id") if headers is not None else None
    if generation_id:
        _lookups.submit(_look_up_cost, metadata, model, generation_id)
        return
    usage = getattr(response, "usage", None)
    cost = _number(getattr(usage, "cost", None))
    _write(
        metadata,
        model,
        input_tokens=_number(
            getattr(usage, "prompt_tokens", getattr(usage, "input_tokens", None))
        ),
        output_tokens=_number(
            getattr(usage, "completion_tokens", getattr(usage, "output_tokens", None))
        ),
        cost=cost,
    )
    if cost is not None:
        set_span_details(total_cost=cost)


def tracked_call(
    name: str, model: str, call: Callable[[], Any], prompt: str | None = None
) -> Any:
    """Run an SDK call as its own Opik span and record its usage. The response is not captured: it is media."""

    raise_if_stopped()

    @track_call(name=name, capture_input=False, capture_output=False)
    def run():
        set_span_details(model=model, input={"prompt": prompt} if prompt else None)
        response = call()
        record_response(model, response)
        return response

    return run()
