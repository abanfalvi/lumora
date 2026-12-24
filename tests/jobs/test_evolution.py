"""The skill evolution loop, with the skill creator and the eval scripted."""

from types import SimpleNamespace

import pytest
from langgraph.store.memory import InMemoryStore

from src import self_evolution
from src.jobs import evolution, store
from src.self_evolution import SkillDraft

NAMESPACE = ("content_production", "zoe", "auditing")


def skill(name: str, body: str = "Do less.") -> str:
    return f"---\nname: {name}\ndescription: When to use it.\n---\n# {name}\n{body}\n"


def run(
    tokens=1000,
    price=1.0,
    seconds=100.0,
    score=1.0,
    loaded=(),
    crashed=False,
    unpriced=0,
):
    return {
        "usage": {"m": {"input": tokens, "output": 0, "cost": tokens * price / 1000}},
        "seconds": seconds,
        "scores": {"follows_brief": score},
        "skills_loaded": list(loaded),
        "crashed": crashed,
        "unpriced_calls": unpriced,
    }


BETTER = run(tokens=500, loaded=["FAST"])


@pytest.fixture
def skills(tmp_path, monkeypatch):
    folder = tmp_path / "skills"
    folder.mkdir()
    (folder / "OLD.md").write_text(skill("OLD"), encoding="utf-8")
    monkeypatch.setenv("LUMORA_WRITER_SKILLS_DIR", str(folder))
    monkeypatch.setattr(evolution, "RESULTS", tmp_path / "results")
    return folder


@pytest.fixture
def memory():
    memory = InMemoryStore()
    memory.put(
        NAMESPACE,
        "1",
        {"type": "failure", "active_agent": "sm_content_writer_agent", "Title": "t"},
    )
    return memory


@pytest.fixture
def creator(monkeypatch):
    """Proposes the skill FAST every time. Keeps the feedback it was given."""
    asked = []

    def propose(agent_name, findings, existing, attempts):
        asked.append([a["rejected_because"] for a in attempts])
        return [SkillDraft(skill_name="FAST", skill_content=skill("FAST"))]

    monkeypatch.setattr(self_evolution, "propose_skills", propose)
    return asked


def scripted_eval(monkeypatch, *candidates):
    """The first eval is the baseline, then one per attempt. Records each one's skills."""
    results = [[run()], *([c] for c in candidates)]
    seen = []

    def fake(suite, persona, skills_dir, out):
        seen.append(sorted(p.stem for p in skills_dir.glob("*.md")))
        return results[len(seen) - 1]

    monkeypatch.setattr(evolution, "run_eval", fake)
    return seen


def evolve(memory, may_continue=lambda: True):
    evolution.evolve("zoe", 1, may_continue, memory=memory)
    return [j for j in reversed(store.list_jobs()) if j["kind"] == "skill_evolution"]


def names(folder):
    return sorted(p.stem for p in folder.glob("*.md"))


def test_a_skill_that_helps_is_saved_and_its_findings_are_used_up(
    skills, memory, creator, monkeypatch
):
    seen = scripted_eval(monkeypatch, BETTER)

    (job,) = evolve(memory)

    assert seen == [["OLD"], ["FAST", "OLD"]]
    assert names(skills) == ["FAST", "OLD"]
    assert memory.search(NAMESPACE) == []
    assert job["status"] == "done" and "Saved: FAST" in job["result"]


def test_a_rejected_skill_is_refined_with_the_reason(
    skills, memory, creator, monkeypatch
):
    scripted_eval(monkeypatch, run(loaded=["FAST"]), BETTER)

    evolve(memory)

    assert creator[0] == []
    assert "neither cost nor time" in creator[1][0]
    assert names(skills) == ["FAST", "OLD"]


def test_after_three_refinements_nothing_is_added(skills, memory, creator, monkeypatch):
    same = run(loaded=["FAST"])
    seen = scripted_eval(monkeypatch, same, same, same, same)

    (job,) = evolve(memory)

    assert len(seen) == 5  # the baseline, the first draft and three refinements
    assert names(skills) == ["OLD"]
    assert memory.search(NAMESPACE) == []
    assert "Refinement limit reached" in job["result"]


@pytest.mark.parametrize(
    "candidate, reason",
    [
        (run(tokens=500), "never loaded"),
        (run(tokens=500, score=0.9, loaded=["FAST"]), "quality fell"),
        (run(tokens=500, loaded=["FAST"], crashed=True), "crashed"),
        (run(tokens=950, seconds=85, loaded=["FAST"]), "neither cost nor time"),
        (run(price=0.5, loaded=["FAST"]), "neither cost nor time"),  # cheaper provider
        (run(tokens=500, seconds=130, loaded=["FAST"]), "clearly worse"),
        (run(tokens=500, unpriced=1, loaded=["FAST"]), "cost unknown"),
        (BETTER, None),
        (run(price=1.4, seconds=50, loaded=["FAST"]), None),
    ],
)
def test_what_counts_as_an_improvement(candidate, reason):
    got = evolution.verdict(
        evolution.measure([run()]), evolution.measure([candidate]), {"FAST"}
    )

    assert got is None if reason is None else reason in got


def test_nothing_runs_without_findings(skills, creator, monkeypatch):
    seen = scripted_eval(monkeypatch)

    assert evolve(InMemoryStore()) == []
    assert seen == []


def test_a_pause_keeps_the_findings(skills, memory, creator, monkeypatch):
    seen = scripted_eval(monkeypatch, run(loaded=["FAST"]))
    answers = iter([True, False])

    (job,) = evolve(memory, may_continue=lambda: next(answers))

    assert len(seen) == 2
    assert "Paused" in job["result"]
    assert len(memory.search(NAMESPACE)) == 1
    assert names(skills) == ["OLD"]


def test_a_failed_eval_keeps_the_findings_and_waits_before_retrying(
    skills, memory, creator, monkeypatch
):
    def fail(*args):
        raise RuntimeError("no network")

    monkeypatch.setattr(evolution, "run_eval", fail)

    evolve(memory)
    (job,) = evolve(memory)  # too early for a retry

    assert job["status"] == "failed" and "no network" in job["error"]
    assert len(memory.search(NAMESPACE)) == 1


def test_a_skill_edited_during_the_eval_is_not_overwritten(
    skills, memory, creator, monkeypatch
):
    results = iter([[run()], [BETTER]])

    def edit_while_the_candidate_runs(suite, persona, skills_dir, out):
        if out.name != "baseline":
            (skills / "OLD.md").write_text(skill("OLD", "edited"), encoding="utf-8")
        return next(results)

    monkeypatch.setattr(evolution, "run_eval", edit_while_the_candidate_runs)

    (job,) = evolve(memory)

    assert "edited meanwhile" in job["result"]
    assert names(skills) == ["OLD"]
    assert len(memory.search(NAMESPACE)) == 1


def test_the_writer_reads_the_skills_under_evaluation(skills):
    from src.agents.content_production.specialists.sm_writer_agent.tools import (
        AgentTools,
    )

    (listed,) = AgentTools.load_available_skills.invoke({})

    assert listed["name"] == "OLD"
    assert "Do less." in AgentTools.load_skill_content.invoke({"skill_name": "OLD"})


@pytest.mark.parametrize("silent_replies, answered", [(2, True), (3, False)])
def test_the_skill_creator_retries_a_reply_without_the_schema(
    monkeypatch, silent_replies, answered
):
    proposal = self_evolution.SkillProposal(
        skills=[SkillDraft(skill_name="fast path", skill_content=skill("x"))]
    )
    replies = iter([None] * silent_replies + [proposal])
    monkeypatch.setattr(
        self_evolution,
        "proposal_model",
        SimpleNamespace(invoke=lambda prompt: next(replies)),
    )

    if answered:
        (draft,) = self_evolution.propose_skills("writer", [], {}, [])
        assert draft.skill_name == "FAST_PATH"
        assert "name: FAST_PATH" in draft.skill_content
    else:
        with pytest.raises(ValueError, match="schema"):
            self_evolution.propose_skills("writer", [], {}, [])


def test_a_failure_keeps_the_record_of_earlier_attempts(
    skills, memory, creator, monkeypatch
):
    scripted_eval(monkeypatch, run(loaded=["FAST"]))  # then the script runs out

    (job,) = evolve(memory)

    assert job["status"] == "failed"
    assert "Attempt 1 (FAST) rejected" in job["result"]
