from __future__ import annotations

from functools import cache
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from langchain.agents.middleware import before_agent  # noqa: E402
from opik import Opik, Prompt, opik_context  # noqa: E402
from opik import track as _opik_track  # noqa: E402
from opik.integrations.langchain import OpikTracer, track_langgraph  # noqa: E402


def track(graph):
    """Attach Opik tracing to a compiled graph. Each graph gets its own tracer: the tracer stores the
    graph's structure, so a shared one would show the last-tracked graph on every trace."""
    return track_langgraph(graph, OpikTracer())


def track_call(name: str, **kwargs):
    """`opik.track` for a plain function. Inside a tracked graph it nests as a span of the graph's trace."""
    return _opik_track(name=name, **kwargs)


def set_span_details(**kwargs) -> None:
    """Add details to the current span, or do nothing when there is none (best effort)."""
    if opik_context.get_current_span_data() is not None:
        opik_context.update_current_span(**kwargs)


@cache
def _client() -> Opik:
    return Opik()


def versioned_prompt(name: str, path: Path) -> tuple[str, Prompt | None]:
    """Read a prompt file and register it as an Opik prompt version.

    An unchanged file adds nothing; an edited one becomes a new version. Registration is best effort,
    so an Opik outage never stops an agent from starting.
    """
    text = path.read_text(encoding="utf-8")
    try:
        return text, _client().create_prompt(name=name, prompt=text)
    except Exception:
        return text, None


def prompt_link(prompt: Prompt | None):
    """Agent middleware that attaches the prompt version to the run's trace."""

    @before_agent
    def link_prompt_version(state, runtime):
        if prompt is not None and opik_context.get_current_trace_data() is not None:
            opik_context.attach_prompt_to_current_trace(prompt)
        return None

    return link_prompt_version
