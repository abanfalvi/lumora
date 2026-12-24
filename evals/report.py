"""Time, cost and steps of each run, written to files you can read without the Opik UI.

Steps and timings come from the Opik span tree of the run. Costs come from src/usage.py, which
records every model call, including the ones made straight through an SDK.
"""

import dataclasses
import json
import threading
from pathlib import Path

from opik.evaluation.metrics import base_metric, score_result
from opik.integrations.langchain.response_cost_extractors import extractor
from opik.message_processing.emulation.models import SpanModel


class _OpenRouterCost:
    """Opik only reads LiteLLM's cost header. OpenRouter puts the price in the reply's metadata."""

    def try_get_response_cost(self, response_metadata: dict):
        return response_metadata.get("cost")


extractor._REGISTERED_RESPONSE_COST_EXTRACTORS.insert(0, _OpenRouterCost())


class StepRecorder(base_metric.BaseMetric):
    """Keeps each run's span tree. Opik passes it in because `score` asks for `task_span`."""

    def __init__(self) -> None:
        super().__init__(name="duration_s", track=False)
        self.spans: dict[str, SpanModel] = {}

    def score(self, task_span: SpanModel, **ignored):
        run_id = (task_span.output or {}).get("run_id")
        self.spans[run_id] = task_span
        seconds = (task_span.end_time - task_span.start_time).total_seconds()
        return score_result.ScoreResult(name=self.name, value=round(seconds, 1))


def usage_entries(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line
    ]


def wait_for_cost_lookups() -> None:
    """Speech prices are looked up in the background. Wait until both lookup threads are idle."""
    from src import usage

    barrier = threading.Barrier(3)
    for _ in range(2):
        usage._lookups.submit(barrier.wait)
    barrier.wait()


def _short(value, limit: int = 160) -> str:
    text = (
        value
        if isinstance(value, str)
        else json.dumps(value, default=str, ensure_ascii=False)
    )
    text = " ".join(text.split()).replace("|", "\\|")
    return text if len(text) <= limit else text[:limit] + "…"


def _reply(span: SpanModel) -> dict:
    """The message a model call returned, or nothing for any other span."""
    try:
        return span.output["generations"][-1][-1]["message"]["kwargs"]
    except (KeyError, IndexError, TypeError):
        return {}


def _detail(span: SpanModel) -> str:
    if span.type == "llm":
        message = _reply(span)
        if not message:
            return _short(span.output or "")
        calls = [call["name"] for call in message.get("tool_calls") or []]
        return (
            f"calls {', '.join(calls)}"
            if calls
            else _short(message.get("content") or "")
        )
    given = {k: v for k, v in (span.input or {}).items() if k != "runtime"}
    return _short(given) if given else ""


def _is_step(span: SpanModel) -> bool:
    sdk_calls = ("image.", "video.", "speech.", "safety.", "guardrail.")
    return (
        span.type in ("llm", "tool")
        or span.name.startswith(sdk_calls)
        or ".after_agent" in span.name
    )


def _walk(span: SpanModel, depth: int = 0):
    for child in sorted(span.spans, key=lambda s: s.start_time):
        if _is_step(child):
            yield child, depth
            yield from _walk(child, depth + 1)
        else:
            yield from _walk(child, depth)


def _steps_table(root: SpanModel) -> str:
    rows = [
        "| # | step | type | start s | took s | cost $ | tokens in/out | detail |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for number, (span, depth) in enumerate(_walk(root), 1):
        took = (span.end_time - span.start_time).total_seconds() if span.end_time else 0
        start = (span.start_time - root.start_time).total_seconds()
        cost = f"{span.total_cost:.5f}" if span.total_cost is not None else ""
        usage = _reply(span).get("usage_metadata") or {}
        tokens = (
            f"{usage['input_tokens']}/{usage['output_tokens']}"
            if "input_tokens" in usage
            else ""
        )
        error = " ⚠ error" if span.error_info else ""
        rows.append(
            f"| {number} | {'↳ ' * depth}{span.name}{error} | {span.type} | {start:.1f} | {took:.1f} | "
            f"{cost} | {tokens} | {_detail(span)} |"
        )
    return "\n".join(rows)


def _trim(value):
    """Base64 media makes the raw span dump unreadable."""
    if isinstance(value, str) and len(value) > 4000:
        return f"{value[:200]}… ({len(value)} characters)"
    if isinstance(value, dict):
        return {key: _trim(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_trim(item) for item in value]
    return value


def _by_model(calls: list[dict]) -> dict[str, dict]:
    """Tokens and price per model, to compare runs whose providers charged differently."""
    models: dict[str, dict] = {}
    for call in calls:
        used = models.setdefault(
            str(call["model"]), {"input": 0, "output": 0, "cost": 0.0}
        )
        used["input"] += call["input_tokens"] or 0
        used["output"] += call["output_tokens"] or 0
        used["cost"] += call["cost"] or 0
    return models


def write(run_dir: Path, result, recorder: StepRecorder, usage_path: Path) -> str:
    """One file per run with its steps, and a summary of all of them. Returns the summary."""
    wait_for_cost_lookups()
    everything = usage_entries(usage_path)
    summary = [
        "| case | seconds | agent $ | model calls | failed checks and judge scores | report |",
        "|---|---|---|---|---|---|",
    ]
    agent_total = 0.0
    runs = []
    for test in result.test_results:
        output = test.test_case.task_output
        run_id = output["run_id"]
        start, end = output["usage_range"]
        calls = everything[start:end]
        cost = sum(call["cost"] or 0 for call in calls)
        unpriced = sum(1 for call in calls if call["cost"] is None)
        agent_total += cost
        scores = [s for s in test.score_results if s.name != "duration_s"]
        weak = [
            f"{s.name}={'error' if s.scoring_failed else round(s.value, 2)}"
            for s in scores
            if s.scoring_failed or s.value < 1
        ]
        span = recorder.spans.get(run_id)
        runs.append(
            {
                "run_id": run_id,
                "seconds": output["seconds"],
                "cost": cost,
                "usage": _by_model(calls),
                "unpriced_calls": unpriced,
                "crashed": bool(output.get("error")),
                "scores": {s.name: s.value for s in scores if not s.scoring_failed},
                "skills_loaded": output.get("skills_loaded", []),
            }
        )

        lines = [
            f"# {run_id}",
            "",
            f"**Brief:** {output['brief']}",
            "",
            f"- Time: {output['seconds']:.1f} s",
            f"- Agent cost: ${cost:.5f} over {len(calls)} model calls"
            + (f" ({unpriced} with no reported price)" if unpriced else ""),
            f"- Files the run produced: `{output['workspace']}`",
            "",
        ]
        if output.get("error"):
            lines += ["## Error", "", f"```\n{output['error']}\n```", ""]
        lines += ["## Scores", "", "| score | value | why |", "|---|---|---|"]
        lines += [
            f"| {s.name} | {'error' if s.scoring_failed else round(s.value, 2)} | {_short(s.reason or '', 400)} |"
            for s in scores
        ]
        lines += [
            "",
            "## Steps",
            "",
            _steps_table(span) if span else "No spans were recorded.",
            "",
            "## Result",
            "",
            output["output"].split("\n\nHER PERSONA:")[0],
            "",
        ]
        (run_dir / f"{run_id}.md").write_text("\n".join(lines), encoding="utf-8")
        if span:
            (run_dir / f"{run_id}.spans.json").write_text(
                json.dumps(_trim(dataclasses.asdict(span)), default=str, indent=2),
                encoding="utf-8",
            )

        summary.append(
            f"| {run_id} | {output['seconds']:.1f} | {cost:.5f} | {len(calls)} | "
            f"{', '.join(weak) or 'all passed'} | {run_id}.md |"
        )

    total = sum(entry["cost"] or 0 for entry in everything)
    summary += [
        "",
        f"Agent cost ${agent_total:.4f}, judging and other scoring ${total - agent_total:.4f}, "
        f"total ${total:.4f}.",
    ]
    (run_dir / "results.json").write_text(json.dumps(runs, indent=2), encoding="utf-8")
    text = "\n".join(summary)
    (run_dir / "summary.md").write_text(text + "\n", encoding="utf-8")
    return text
