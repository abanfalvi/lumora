"""The skill creator: drafts skill files from a person's request or from the auditor's findings."""

import json
import re

import frontmatter
from pydantic import BaseModel

from .models import chat_model, fallback_models

MAX_SKILLS_PER_PROPOSAL = 3
PROPOSAL_TRIES = 3

skill_converter_model = chat_model("everyday", temperature=0.1, max_tokens=8192)
skill_converter_fallback_models = fallback_models(
    "everyday", temperature=0.1, max_tokens=8192
)


class SkillDraft(BaseModel):
    skill_name: str
    skill_content: str


class SkillProposal(BaseModel):
    skills: list[SkillDraft]


def _structured(schema: type[BaseModel]):
    return (
        skill_converter_model.with_structured_output(schema)
        .with_fallbacks(
            [
                model.with_structured_output(schema)
                for model in skill_converter_fallback_models
            ]
        )
        .with_config(metadata={"lc_agent_name": "skill_converter"})
    )


draft_model = _structured(SkillDraft)
proposal_model = _structured(SkillProposal)

_SKILL_FORMAT = """
When creating the skill content, follow the latest best practices of writing SKILL files:
- skill_content must start with YAML frontmatter delimited by "---" lines,
  containing at minimum a `name` field and a `description` field.
- `description` must explain both what the skill does and when to use it.
- Follow the frontmatter with a Markdown body (starting with a `# Title`)
  describing the workflow: when to use it, the steps, and the checks to run.

The skill must be universal: it must apply to every influencer the agency runs.

Keep the skill name short, uppercase, and underscore_separated (no spaces),
since it is used as the filename; use the same value for the frontmatter `name`.
"""


def skill_id(name: str) -> str:
    """The name as a safe file name."""
    return re.sub(
        r"[^A-Z0-9_]", "", name.strip().upper().replace(" ", "_").replace("-", "_")
    )[:80]


def _normalized(draft: SkillDraft) -> SkillDraft:
    """A draft whose file name and frontmatter name agree, so an agent that lists it can load it."""
    name = skill_id(draft.skill_name)
    post = frontmatter.loads(draft.skill_content)
    if not (
        name
        and str(post.metadata.get("description", "")).strip()
        and post.content.strip()
    ):
        raise ValueError(f"the draft {draft.skill_name!r} is not a complete skill")
    post["name"] = name
    return SkillDraft(skill_name=name, skill_content=frontmatter.dumps(post) + "\n")


async def draft_skill(agent_name: str, agent_role: str, request: str) -> SkillDraft:
    "Write a skill file for `agent_name` from a person's description of what it should do (used by the web app's skill creator)."
    prompt = f"""
    Write a SKILL.md for the {agent_role} agent (`{agent_name}`) of an AI influencer
    agency, based on the request below. The agent loads the skill on its next runs.
    Don't name a specific influencer unless the request explicitly asks for it.

    Return your answer in the predefined schema.
    {_SKILL_FORMAT}

    Request: {request}
    """
    draft = await draft_model.ainvoke(prompt)
    draft.skill_name = draft.skill_name.strip().upper().replace(" ", "_")
    return draft


def propose_skills(
    agent_name: str,
    findings: list[dict],
    existing: dict[str, str],
    attempts: list[dict],
) -> list[SkillDraft]:
    """New or refined skills for what the auditor found. `attempts` are the earlier
    proposals that failed their eval, each with the reason."""
    prompt = f"""
    The auditor of an AI influencer agency recorded the findings below about the
    `{agent_name}` agent. Turn them into at most {MAX_SKILLS_PER_PROPOSAL} skills that
    make the agent finish its work with fewer model and tool calls, fewer tokens
    and less time, without lowering the quality of the result.

    Prefer refining an existing skill over adding an overlapping one: to refine, reuse
    its exact name and return its full new content. Success findings are behaviour
    to reproduce; failure findings are behaviour to avoid. Keep each skill short,
    since the agent pays for every token it loads.

    The agent only sees a skill's name and description until it decides to load it,
    so the description must make clear when loading it is worth it.

    Do not name any influencer or anything unique to one run.
    {_SKILL_FORMAT}

    Findings:
    {json.dumps(findings, indent=2)}

    Existing skills:
    {json.dumps(existing, indent=2) if existing else "none"}
    """
    if attempts:
        prompt += f"""
    Your earlier proposals were tried in an eval and rejected. Change the approach
    according to the reasons rather than rewording:
    {json.dumps(attempts, indent=2)}
    """
    # A reply that skips the schema comes back as None, which no fallback model catches.
    for tried in range(1, PROPOSAL_TRIES + 1):
        try:
            proposal = proposal_model.invoke(prompt)
            if proposal is None:
                raise ValueError("the skill creator didn't answer in the schema")
            drafts = [_normalized(draft) for draft in proposal.skills]
            break
        except Exception:
            if tried == PROPOSAL_TRIES:
                raise
    return list({d.skill_name: d for d in drafts}.values())[:MAX_SKILLS_PER_PROPOSAL]
