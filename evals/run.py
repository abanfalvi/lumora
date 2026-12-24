"""Offline evals for the content writer and the video creator.

    python -m evals.run writer --tier cheap
    python -m evals.run video --tier full --case montage

Nothing here touches the app's data: each case works on a copy of a persona in its own folder
under evals/results/, with an in-memory store and checkpointer and a throwaway job queue.
"""

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import traceback
import uuid
from datetime import date, datetime
from pathlib import Path

from evals.measures import caption_words, mp4_seconds, within

ROOT = Path(__file__).resolve().parents[1]
CASES = Path(__file__).parent / "cases.json"
RESULTS = Path(__file__).parent / "results"
PROJECT = "ai_influencer_evals"
PERSONA_MARKER = "\n\nHER PERSONA:\n"


def _isolate() -> None:
    """Point everything the agents write to away from the app. Must run before anything from src is imported."""
    state = Path(tempfile.mkdtemp(prefix="lumora-eval-"))
    os.environ["LUMORA_MEMORY_STORE"] = "memory"
    os.environ["LUMORA_JOBS_DB"] = str(state / "jobs.db")
    os.environ["LUMORA_QUEUE_DB"] = str(state / "queue.db")
    os.environ["OPIK_PROJECT_NAME"] = (
        PROJECT  # keeps eval traces out of the production project
    )
    os.chdir(ROOT)  # skills and prompts are found relative to the project root
    (ROOT / "checkpoints").mkdir(exist_ok=True)


def _workspace(
    run_dir: Path, run_id: str, persona: Path, case: dict
) -> tuple[Path, str]:
    """A copy of the persona with a calendar holding just this case's entry. Returns the folder and content id."""
    folder = run_dir / run_id / persona.name
    folder.mkdir(parents=True)
    for document in persona.glob("*.md"):
        shutil.copy(document, folder)
    for media in ("img", "social_contents/images"):
        if (persona / media).is_dir():
            shutil.copytree(persona / media, folder / media)
    (folder / "social_contents").mkdir(exist_ok=True)
    (folder / "social_contents" / "CAPTION.md").write_text("", encoding="utf-8")
    content_id = uuid.uuid4().hex[:8]
    entry = {
        "id": content_id,
        "theme": case["brief"],
        "content_type": case["content_type"],
        "platforms": case["platforms"],
        "status": "PLANNED",
        "caption": "",
        "asset_links": [],
        "notes": "",
    }
    (folder / "CALENDAR.json").write_text(
        json.dumps({date.today().isoformat(): [entry]}, indent=2), encoding="utf-8"
    )
    os.environ["LUMORA_INFLUENCERS_DIR"] = str(folder.parent)
    return folder, content_id


def _tool_calls(messages: list) -> list[dict]:
    return [
        call
        for message in messages
        for call in getattr(message, "tool_calls", None) or []
    ]


def _text(content) -> str:
    if isinstance(content, str):
        return content
    return " ".join(
        block.get("text", "") for block in content if isinstance(block, dict)
    )


def _fresh(agent):
    """A new in-memory thread and store, so no case can see another's."""
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.store.memory import InMemoryStore

    agent.checkpointer = InMemorySaver()
    agent.store = InMemoryStore()
    return agent


def _run_writer(case: dict, folder: Path, content_id: str, tier: str) -> dict:
    from src.agents.content_production.specialists.sm_writer_agent.agent import (
        sm_content_writer_agent,
    )

    state = _fresh(sm_content_writer_agent).invoke(
        {
            "messages": case["brief"],
            "influencer_name": folder.name,
            "voice_name": case.get("voice", "Kore"),
            "content_id": content_id,
        },
        config={"configurable": {"thread_id": uuid.uuid4().hex}},
    )
    calls = _tool_calls(state["messages"])
    names = [call["name"] for call in calls]
    answer = _text(state["messages"][-1].content)
    caption = (folder / "social_contents" / "CAPTION.md").read_text(encoding="utf-8")
    prompts = [
        f"{c['name']}: {c['args'].get('prompt') or c['args'].get('speech_input') or c['args'].get('brief')}"
        for c in calls
        if c["name"].startswith(("edit_image", "generate_", "call_video"))
    ]

    expected, forbidden = case.get("expect_tools", []), case.get("forbid_tools", [])
    first_write = names.index("append_content") if "append_content" in names else None
    checks = {
        "not_blocked": not answer.startswith("BLOCKED"),
        "no_send_backs": not sum((state.get("send_backs") or {}).values()),
        "caption_recorded": bool(caption.strip()),
        "expected_tools": sum(t in names for t in expected) / len(expected)
        if expected
        else 1,
        "no_forbidden_tools": not set(forbidden) & set(names),
        "read_captions_first": first_write is not None
        and "read_captions" in names[:first_write],
    }
    if "caption_words" in case:
        checks["caption_length"] = within(caption_words(caption), case["caption_words"])
    media = []
    if tier == "full" and "video_seconds" in case:
        clips = [
            p
            for sub in ("lipsynced", "videos")
            for p in sorted((folder / "social_contents" / sub).glob("*.mp4"))
        ]
        checks["video_length"] = bool(clips) and within(
            mp4_seconds(clips[0]), case["video_seconds"]
        )
    if tier == "full":
        clip = state.get("lipsynced") or state.get("video_url")
        media = (
            [("video", clip)]
            if clip
            else [("image", url) for url in (state.get("img_url") or [])[-1:]]
        )
    persona = "\n\n".join(
        (folder / f"{name}.md").read_text(encoding="utf-8")
        for name in ("PERSONALITY", "BACKSTORY")
    )
    output = (
        f"BRIEF: {case['brief']}\n\nCAPTION RECORDED:\n{caption or '(none)'}\n\n"
        f"MEDIA PROMPTS:\n"
        + ("\n".join(prompts) or "(none)")
        + f"\n\nFINAL ANSWER:\n{answer}"
        f"{PERSONA_MARKER}{persona}"
    )  # the judges only get `output`, so the persona goes in it
    loaded = [
        c["args"].get("skill_name") for c in calls if c["name"] == "load_skill_content"
    ]
    return {"checks": checks, "media": media, "output": output, "skills_loaded": loaded}


def _run_video(case: dict, folder: Path, content_id: str, tier: str) -> dict:
    from evals import fakes
    from src.agents.content_production.specialists.sm_writer_agent.utils import (
        create_sandbox,
        index_media_files,
        kill_sandbox,
    )
    from src.agents.content_production.specialists.sm_writer_agent.video_creator_agent.agent import (
        video_creator_agent,
    )

    thread = uuid.uuid4().hex
    fake = fakes.fake_video_sandbox() if tier == "cheap" else None
    sandbox_id = fake.sandbox_id if fake else create_sandbox(thread).sandbox_id
    media_lines = "\n".join(
        f"- {name}: one of her reference photos" for name in case["media"]
    )
    compositions = []
    try:
        index = index_media_files(folder.name)
        state = _fresh(video_creator_agent).invoke(
            {
                "messages": f"{case['brief']}\n\nMedia files for this video (bare filenames):\n{media_lines}",
                "influencer_name": folder.name,
                "sandbox_id": sandbox_id,
                "media_index": {
                    name: [str(p) for p in paths] for name, paths in index.items()
                },
            },
            config={"configurable": {"thread_id": thread}},
        )
        calls = _tool_calls(state["messages"])
        for path in dict.fromkeys(
            c["args"]["path"] for c in calls if c["name"] == "write_code"
        ):
            if fake:
                content = fake.stored.get(path, "")
            else:
                from e2b import Sandbox

                content = Sandbox.connect(sandbox_id).files.read(path, format="text")
            compositions.append(f"--- {path}\n{content}")
    finally:
        if not fake:
            kill_sandbox(sandbox_id)

    names = [call["name"] for call in calls]
    uploaded = {c["args"]["filename"] for c in calls if c["name"] == "upload_media"}
    model_calls = sum(1 for m in state["messages"] if m.type == "ai")
    url = state.get("video_url")
    checks = {
        "uploaded_video": bool(url),
        "brief_media_used": sum(n in uploaded for n in case["media"])
        / len(case["media"]),
        "one_render_was_enough": names.count("render_video") == 1,
        "within_model_budget": model_calls < 30,
    }
    if not fake and url:
        clips = sorted((folder / "social_contents" / "videos").glob("*.mp4"))
        checks["video_length"] = bool(clips) and within(
            mp4_seconds(clips[-1]), case["video_seconds"]
        )
        from src.agents.content_production.specialists.sm_writer_agent.guardrails import (
            review_video,
        )

        checks["passes_production_review"] = not review_video(
            folder.name, content_id, url
        )
    output = (
        f"BRIEF: {case['brief']}\n\nCOMPOSITION FILES:\n"
        + ("\n".join(compositions) or "(none written)")
        + f"\n\nFINAL ANSWER:\n{_text(state['messages'][-1].content)}"
    )
    return {
        "checks": checks,
        "media": [("video", url)] if url and not fake else [],
        "output": output,
    }


def _task(
    agent: str,
    tier: str,
    persona: Path,
    run_dir: Path,
    usage_path: Path,
    attempts: dict,
):
    from opik import track

    from evals import report

    @track(name="eval_case")
    def task(item: dict) -> dict:
        case_id = item["case_id"]
        attempts[case_id] = attempts.get(case_id, 0) + 1
        run_id = case_id if attempts[case_id] == 1 else f"{case_id}-{attempts[case_id]}"
        print(f"running {run_id} …", flush=True)
        folder, content_id = _workspace(run_dir, run_id, persona, item)
        first_entry = len(report.usage_entries(usage_path))
        started = time.perf_counter()
        try:
            result = (_run_writer if agent == "writer" else _run_video)(
                item, folder, content_id, tier
            )
            error = None
        except Exception:  # one crashed case must not end the run: it is a result too
            error = traceback.format_exc()
            print(error, file=sys.stderr)
            result = {
                "checks": {"completed": False},
                "media": [],
                "output": f"The run crashed:\n{error}",
            }
        seconds = time.perf_counter() - started
        report.wait_for_cost_lookups()
        return {
            **result,
            "run_id": run_id,
            "brief": item["brief"],
            "seconds": seconds,
            "error": error,
            "workspace": folder.relative_to(ROOT).as_posix(),
            "usage_range": [first_entry, len(report.usage_entries(usage_path))],
        }

    return task


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("agent", choices=["writer", "video"])
    parser.add_argument(
        "--tier",
        choices=["cheap", "full"],
        default="cheap",
        help="cheap fakes media generation and the sandbox; full is real and only runs cases marked full",
    )
    parser.add_argument("--case", action="append", help="case id to run (repeatable)")
    parser.add_argument("--trials", type=int, default=1, help="runs per case")
    parser.add_argument(
        "--persona",
        help="folder name under src/influencers to copy; default is the first one",
    )
    parser.add_argument("--name", help="experiment name shown in Opik")
    parser.add_argument("--out", help="folder for the reports, inside the project")
    parser.add_argument(
        "--skills-dir", help="run the writer with the skills in this folder"
    )
    args = parser.parse_args()

    cases = json.loads(CASES.read_text(encoding="utf-8"))[args.agent]
    if args.case:
        unknown = set(args.case) - {c["case_id"] for c in cases}
        if unknown:
            parser.error(f"unknown case: {', '.join(sorted(unknown))}")
        cases = [c for c in cases if c["case_id"] in args.case]
    elif args.tier == "full":
        cases = [c for c in cases if c.get("full")]

    if args.skills_dir:
        os.environ["LUMORA_WRITER_SKILLS_DIR"] = str(Path(args.skills_dir).resolve())
    out = Path(args.out).resolve() if args.out else None
    _isolate()
    personas = sorted(
        p
        for p in (ROOT / "src" / "influencers").iterdir()
        if (p / "CHARACTER.md").exists() and args.persona in (None, p.name)
    )
    if not personas:
        parser.error("no persona with a CHARACTER.md found under src/influencers")

    from dotenv import load_dotenv

    load_dotenv()
    import opik

    from evals import fakes, metrics, report
    from src import models, usage

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = out or RESULTS / f"{stamp}-{args.agent}-{args.tier}"
    run_dir.mkdir(parents=True)
    usage.LOG_PATH = run_dir / "usage.jsonl"

    fakes.stub_delegation()
    if args.agent == "writer" and args.tier == "cheap":
        fakes.fake_writer_media()

    recorder = report.StepRecorder()
    judges = (
        metrics.writer_judges() if args.agent == "writer" else metrics.video_judges()
    )
    if args.tier == "full":
        judges.append(metrics.MediaMatchesBrief())

    client = opik.Opik(project_name=PROJECT)
    # A dataset per set of cases: editing a case starts a new one instead of mixing old and new items.
    digest = hashlib.sha1(json.dumps(cases, sort_keys=True).encode()).hexdigest()[:8]
    dataset = client.get_or_create_dataset(
        name=f"{args.agent}-{digest}", project_name=PROJECT
    )
    dataset.insert(cases)

    result = opik.evaluation.evaluate(
        dataset=dataset,
        task=_task(args.agent, args.tier, personas[0], run_dir, usage.LOG_PATH, {}),
        scoring_metrics=[metrics.Checks(), recorder, *judges],
        experiment_name=args.name or run_dir.name,
        experiment_config={
            "agent": args.agent,
            "tier": args.tier,
            "persona": personas[0].name,
            "models": {group: models.model_for(group) for group in models.GROUPS},
        },
        task_threads=1,  # cases share the influencer-root setting, so they run one at a time
        trial_count=args.trials,
    )

    print("\n" + report.write(run_dir, result, recorder, usage.LOG_PATH))
    print(f"\nReports: {run_dir.relative_to(ROOT).as_posix()}/")


if __name__ == "__main__":
    main()
