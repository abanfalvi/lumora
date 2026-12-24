"""Turns the auditor's findings into skills, keeping only those an eval shows to help.

One pass per influencer: run the eval with the live skills, then let the skill
creator propose skills and run the same eval with them. A proposal that makes the
agent cheaper or faster, at no lower quality, joins the live skills. Otherwise the
creator refines it, and after the last refinement the findings are dropped.
"""

import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ..paths import writer_skills_dir
from . import store

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "evals" / "results" / "evolution"

JOB = "skill_evolution"
MAX_REFINEMENTS = 3
# Cost or time must change by these shares to count. Two runs of an unchanged writer
# differed by 1% in tokens, 20% in the providers' price and 9% in time.
COST_MARGIN = 0.10
TIME_MARGIN = 0.20
OUTPUT_WEIGHT = 4  # an output token's price in input tokens, roughly
MAX_QUALITY_DROP = 0.02  # in the mean of all eval scores, which run from 0 to 1
EVAL_TIMEOUT_SECONDS = 2 * 60 * 60
RETRY_AFTER = timedelta(hours=12)


@dataclass(frozen=True)
class Target:
    """An agent whose skills can be evolved: it loads skills and has an eval."""

    department: str
    names: tuple[str, ...]  # what the auditor's findings may call it
    skills_dir: Callable[[], Path]
    suite: str  # in evals/cases.json


TARGETS = (
    Target(
        "content_production",
        ("sm_content_writer_agent", "sm_writer_agent"),
        writer_skills_dir,
        "writer",
    ),
)


# ---------- the verdict ----------


@dataclass(frozen=True)
class Measured:
    """One eval of the whole suite."""

    usage: dict[str, tuple[float, float]]  # model -> (weighted tokens, dollars)
    seconds: float
    quality: float
    priced: bool  # every model call reported a price, so `cost` is complete
    crashed: int
    loaded: frozenset[str]  # skills the agent opened in at least one run


def measure(runs: list[dict]) -> Measured:
    scores = [value for run in runs for value in run["scores"].values()]
    if not scores:
        raise RuntimeError("the eval produced no scores")
    usage: dict[str, tuple[float, float]] = {}
    for run in runs:
        for model, used in run["usage"].items():
            tokens, dollars = usage.get(model, (0, 0))
            usage[model] = (
                tokens + used["input"] + OUTPUT_WEIGHT * used["output"],
                dollars + used["cost"],
            )
    return Measured(
        usage=usage,
        seconds=sum(run["seconds"] for run in runs),
        quality=sum(scores) / len(scores),
        priced=not any(run["unpriced_calls"] for run in runs),
        crashed=sum(run["crashed"] for run in runs),
        loaded=frozenset(name for run in runs for name in run["skills_loaded"] if name),
    )


def cost_change(baseline: Measured, candidate: Measured) -> float | None:
    """The change in cost with both runs' tokens priced at the baseline's rate per
    model, because the same model's price varies with the provider that serves it."""
    before = sum(dollars for _, dollars in baseline.usage.values())
    if not (baseline.priced and candidate.priced and before):
        return None
    after = 0.0
    for model, (tokens, dollars) in candidate.usage.items():
        base_tokens, base_dollars = baseline.usage.get(model, (0, 0))
        after += tokens * base_dollars / base_tokens if base_tokens else dollars
    return after / before - 1


def verdict(baseline: Measured, candidate: Measured, names: set[str]) -> str | None:
    """Why the proposed skills don't earn a place, or None if they do."""
    if candidate.crashed:
        return f"{candidate.crashed} eval run(s) crashed"
    if not names & candidate.loaded:
        return (
            "the agent never loaded them, so their descriptions didn't match any case"
        )
    if candidate.quality < baseline.quality - MAX_QUALITY_DROP:
        return f"quality fell from {baseline.quality:.3f} to {candidate.quality:.3f}"

    seconds = candidate.seconds / baseline.seconds - 1
    cost = cost_change(baseline, candidate)
    described = f"time {seconds:+.0%}, cost " + (
        "unknown" if cost is None else f"{cost:+.0%}"
    )
    measured = [(seconds, TIME_MARGIN)]
    if cost is not None:
        measured.append((cost, COST_MARGIN))
    if not any(change <= -margin for change, margin in measured):
        return f"neither cost nor time fell by enough to rule out noise ({described})"
    if any(change >= margin for change, margin in measured):
        return f"one of cost and time got clearly worse ({described})"
    return None


# ---------- the eval ----------


def run_eval(suite: str, persona: str, skills_dir: Path, out: Path) -> list[dict]:
    """The offline eval in its own process, which isolates it from the app's data."""
    command = [sys.executable, "-m", "evals.run", suite]
    command += [
        "--persona",
        persona,
        "--skills-dir",
        str(skills_dir),
        "--out",
        str(out),
    ]
    command += ["--trials", os.environ.get("LUMORA_EVOLVE_TRIALS", "1")]
    for case in os.environ.get("LUMORA_EVOLVE_CASES", "").split(","):
        if case.strip():
            command += ["--case", case.strip()]
    done = subprocess.run(
        command,
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        timeout=EVAL_TIMEOUT_SECONDS,
    )
    if done.returncode:
        raise RuntimeError(f"the eval failed:\n{done.stderr[-2000:]}")
    return json.loads((out / "results.json").read_text(encoding="utf-8"))


# ---------- the loop ----------


def _read_skills(folder: Path) -> dict[str, str]:
    return {p.stem: p.read_text(encoding="utf-8") for p in sorted(folder.glob("*.md"))}


def _pending(memory, target: Target, influencer: str) -> list:
    found = memory.search((target.department, influencer, "auditing"), limit=100)
    return [item for item in found if item.value.get("active_agent") in target.names]


def _evolve_target(
    target: Target,
    influencer: str,
    findings: list[dict],
    may_continue: Callable[[], bool],
    out: Path,
    log: list[str],
) -> tuple[bool, str]:
    """Returns whether the findings are used up, and what happened. `log` collects
    the rejected attempts, so they are on record even if a later one fails."""
    from ..self_evolution import propose_skills

    live = target.skills_dir()
    existing = _read_skills(live)
    baseline = None
    attempts: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="lumora-skills-") as work:
        for attempt in range(1 + MAX_REFINEMENTS):
            if not may_continue():
                return False, "\n".join([*log, "Paused: the app is in use."])
            if baseline is None:
                baseline = measure(
                    run_eval(target.suite, influencer, live, out / "baseline")
                )
                if baseline.crashed:
                    raise RuntimeError("the eval crashed without any new skill")

            drafts = propose_skills(target.names[0], findings, existing, attempts)
            if not drafts:
                return True, "The skill creator found nothing worth a skill."
            trial = Path(work) / f"attempt-{attempt + 1}"
            if live.is_dir():
                shutil.copytree(live, trial)
            trial.mkdir(exist_ok=True)
            for draft in drafts:
                (trial / f"{draft.skill_name}.md").write_text(
                    draft.skill_content, encoding="utf-8"
                )
            candidate = measure(
                run_eval(target.suite, influencer, trial, out / trial.name)
            )

            names = {draft.skill_name for draft in drafts}
            reason = verdict(baseline, candidate, names)
            label = f"Attempt {attempt + 1} ({', '.join(sorted(names))})"
            if reason is None:
                if _read_skills(live) != existing:
                    return (
                        False,
                        f"{label} passed, but the skills were edited meanwhile.",
                    )
                live.mkdir(parents=True, exist_ok=True)
                # Only the loaded ones were measured.
                kept = [d for d in drafts if d.skill_name in candidate.loaded]
                for draft in kept:
                    (live / f"{draft.skill_name}.md").write_text(
                        draft.skill_content, encoding="utf-8"
                    )
                added = ", ".join(d.skill_name for d in kept)
                return True, "\n".join([*log, f"{label} passed. Saved: {added}."])
            log.append(f"{label} rejected: {reason}.")
            attempts.append(
                {"skills": [d.model_dump() for d in drafts], "rejected_because": reason}
            )
    return True, "\n".join([*log, "Refinement limit reached. No skill was added."])


def evolve(
    influencer: str,
    chat_id: int,
    may_continue: Callable[[], bool],
    memory=None,
) -> None:
    """Act on what the auditor found for this influencer. Does nothing without findings.

    Findings stay until a verdict is reached, so a pause or a failure loses nothing.
    """
    if memory is None:
        from ..memory_store import shared_memory_store as memory
    thread = f"skills:{influencer}"
    if store.job_failed_since(
        JOB, thread, (datetime.now(UTC) - RETRY_AFTER).isoformat()
    ):
        return
    for target in TARGETS:
        pending = _pending(memory, target, influencer)
        if not pending:
            continue
        job_id = store.create_job(
            JOB, {"chat_id": chat_id, "influencer_name": influencer}, thread
        )
        store.set_job_running(job_id)
        log: list[str] = []
        try:
            used, result = _evolve_target(
                target,
                influencer,
                [item.value for item in pending],
                may_continue,
                RESULTS / f"job-{job_id}-{datetime.now():%Y%m%d_%H%M%S}",
                log,
            )
        except Exception as error:
            logger.exception("Evolving %s's skills failed", influencer)
            store.finish_job(job_id, "failed", result="\n".join(log), error=repr(error))
            continue
        if used:
            for item in pending:
                memory.delete((target.department, influencer, "auditing"), item.key)
        store.finish_job(job_id, "done", result=result)
