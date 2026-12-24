import json
import sqlite3
from json import JSONDecodeError
from typing import Any

from langchain.agents.middleware import after_agent
from langchain.agents.middleware.types import ToolCallRequest
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.runtime import Runtime

from ...paths import influencer_path, influencers_dir
from ..persona_summaries import stored_summary
from ..send_backs import SendBackState, send_back

conn = sqlite3.connect("./checkpoints/persona_identity.db", check_same_thread=False)
checkpointer = SqliteSaver(conn)


def on_tool_error(exc: Exception, request: ToolCallRequest) -> str | None:
    if isinstance(exc, JSONDecodeError):
        return f"`{request.tool_call['name']}` failed; fix the input and retry. Following error returned: {exc}"
    return None


@after_agent(can_jump_to=["model"], state_schema=SendBackState)
def verify_artifact(state: SendBackState, runtime: Runtime) -> None | dict[str, Any]:
    """Send the specialist back until its persona file exists and has content, a few times at most."""
    influencer_name = state.get("influencer_name")
    artifact = state.get("artifact")
    path = influencer_path(influencer_name, f"{artifact}.md")
    if path.exists() and path.read_text(encoding="utf-8").strip():
        return None
    retry = send_back(
        state,
        "artifact",
        (
            f"No artifact has been created for the {artifact} of this influencer {influencer_name}. "
            "Make sure to create it before returning."
        ),
    )
    if retry is None:  # carrying on would only fail later, on reading the missing file
        raise RuntimeError(
            f"{artifact}.md was still not written for {influencer_name} after repeated attempts."
        )
    return retry


class FileEditingTools:
    @staticmethod
    def read_file(filepath: str) -> str:
        with open(filepath, encoding="utf-8") as f:
            data = f.read()

        return data

    @staticmethod
    def append_filecontent(content: str, filepath: str) -> str:
        with open(filepath, "a", encoding="utf-8") as f:
            f.write(content)

        return f"{content} has been appended to the file"

    @staticmethod
    def edit_filecontent(
        text_to_replace: str, new_text_to_add: str, filepath: str
    ) -> str:
        with open(filepath, encoding="utf-8") as f:
            data = f.read()

        count = data.count(text_to_replace)
        if count == 0:
            return f"Error: old_string not found in {filepath}. Read the file again and copy the exact text to replace."
        if count > 1:
            return f"Error: old_string matches {count} locations in {filepath}. Include more surrounding context so it's unique."
        new_content = data.replace(text_to_replace, new_text_to_add)

        with open(filepath, "w", encoding="utf-8") as f:
            f.write(new_content)

        return "The file has been successfully edited with your changes"


def check_previous_influencers_persona(current_influencer: str | None, store) -> str:
    """Summarize every other already-designed influencer's persona, pulling the
    distilled character/personality/backstory summaries Content Production
    already saved to the shared store (same ("content_production", name)
    namespace read_persona_info populates) rather than re-reading full .md
    files, so a new persona can be checked for overlap without flooding
    context with entire character bibles."""
    root = influencers_dir()
    if not root.exists():
        return "No other influencers exist yet — nothing to compare against."

    others = sorted(
        p.name for p in root.iterdir() if p.is_dir() and p.name != current_influencer
    )
    if not others:
        return "No other influencers exist yet — nothing to compare against."

    profiles = []
    for name in others:
        sections = []
        for identity in ("character", "personality", "backstory"):
            summary = stored_summary(store, name, identity.upper())
            if summary:
                sections.append(f"{identity.upper()}: {json.dumps(summary)}")
        if sections:
            profiles.append(f"## {name}\n" + "\n".join(sections))

    if not profiles:
        return f"{len(others)} other influencer(s) exist ({', '.join(others)}), but none have a summarized persona yet."

    return "\n\n".join(profiles)


def llm_structured_retry_loop(
    model, prompt: str, retry_limit: int = 3
) -> str | dict[str, Any]:
    for attempt in range(retry_limit):
        try:
            result = model.invoke(prompt)
            break
        except:
            if attempt == retry_limit - 1:
                return "The model could not return an answer in the set schema"
            continue

    return result
