import re
from pathlib import Path

import frontmatter
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/skills")

# agent id -> (department, label, whether the agent reads its skills folder today)
SKILL_AGENTS = {
    "character_design_agent": ("persona_identity", "Character Design", True),
    "personality_agent": ("persona_identity", "Personality", True),
    "backstory_agent": ("persona_identity", "Backstory", True),
    "content_strategist_agent": ("content_production", "Content Strategist", False),
    "sm_writer_agent": ("content_production", "SM Content Writer", True),
}

# The only agent whose skills the user can create, update or delete.
EDITABLE_AGENTS = {"sm_writer_agent"}

DEPARTMENT_LABELS = {
    "persona_identity": "Persona & Identity",
    "content_production": "Content Production",
}

SKILLS_ROOT = Path("src/agents")
_SKILL_ID = re.compile(r"^[A-Z0-9_]{1,80}$")


def _skills_dir(agent: str) -> Path:
    if agent not in SKILL_AGENTS:
        raise HTTPException(404, f"Unknown agent: {agent}")
    department = SKILL_AGENTS[agent][0]
    return SKILLS_ROOT / department / "specialists" / agent / "skills"


def _skill_path(agent: str, skill_id: str) -> Path:
    if not _SKILL_ID.match(skill_id):
        raise HTTPException(400, "Skill ids are uppercase letters, digits and underscores")
    return _skills_dir(agent) / f"{skill_id}.md"


def _require_editable(agent: str) -> None:
    if agent not in SKILL_AGENTS:
        raise HTTPException(404, f"Unknown agent: {agent}")
    if agent not in EDITABLE_AGENTS:
        label = SKILL_AGENTS[agent][1]
        raise HTTPException(403, f"{label} skills are read-only; only the SM Content Writer accepts new or changed skills")


def _normalize_id(name: str) -> str:
    return re.sub(r"[^A-Z0-9_]", "", name.strip().upper().replace(" ", "_").replace("-", "_"))


def _parse(content: str) -> frontmatter.Post:
    """Agents read `name` and `description` from the frontmatter, so a skill
    without them would load as a blank entry."""
    try:
        post = frontmatter.loads(content)
    except Exception as exc:
        raise HTTPException(422, f"The frontmatter isn't valid YAML: {exc}")
    if not str(post.metadata.get("name", "")).strip() or not str(post.metadata.get("description", "")).strip():
        raise HTTPException(422, "The skill needs YAML frontmatter with a `name` and a `description`")
    if not post.content.strip():
        raise HTTPException(422, "The skill has no body after its frontmatter")
    return post


def _summary(agent: str, path: Path) -> dict:
    department, label, _ = SKILL_AGENTS[agent]
    try:
        metadata = frontmatter.load(path).metadata
    except Exception:
        metadata = {}
    return {
        "id": path.stem,
        "agent": agent,
        "agent_label": label,
        "department": department,
        "name": str(metadata.get("name", path.stem)),
        "description": " ".join(str(metadata.get("description", "")).split()),
    }


@router.get("/agents")
def list_agents():
    agents = []
    for agent, (department, label, loads_skills) in SKILL_AGENTS.items():
        folder = _skills_dir(agent)
        agents.append({
            "id": agent,
            "label": label,
            "department": department,
            "department_label": DEPARTMENT_LABELS[department],
            "loads_skills": loads_skills,
            "editable": agent in EDITABLE_AGENTS,
            "skill_count": len(list(folder.glob("*.md"))) if folder.exists() else 0,
        })
    return agents


@router.get("")
def list_skills():
    skills = []
    for agent in SKILL_AGENTS:
        folder = _skills_dir(agent)
        if folder.exists():
            skills.extend(_summary(agent, path) for path in sorted(folder.glob("*.md")))
    return skills


@router.get("/{agent}/{skill_id}")
def get_skill(agent: str, skill_id: str):
    path = _skill_path(agent, skill_id)
    if not path.exists():
        raise HTTPException(404, "Skill not found")
    return {**_summary(agent, path), "content": path.read_text(encoding="utf-8")}


class SkillIn(BaseModel):
    agent: str
    content: str = Field(min_length=1)
    overwrite: bool = False


@router.post("", status_code=201)
def create_skill(body: SkillIn):
    post = _parse(body.content)
    _require_editable(body.agent)
    skill_id = _normalize_id(str(post.metadata["name"]))
    if not skill_id:
        raise HTTPException(422, "The skill's `name` needs at least one letter or digit")
    path = _skill_path(body.agent, skill_id)
    if path.exists() and not body.overwrite:
        raise HTTPException(409, f"{body.agent} already has a skill named {skill_id}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body.content, encoding="utf-8")
    return _summary(body.agent, path)


class SkillUpdate(BaseModel):
    content: str = Field(min_length=1)


@router.put("/{agent}/{skill_id}")
def update_skill(agent: str, skill_id: str, body: SkillUpdate):
    _require_editable(agent)
    path = _skill_path(agent, skill_id)
    if not path.exists():
        raise HTTPException(404, "Skill not found")
    _parse(body.content)
    path.write_text(body.content, encoding="utf-8")
    return _summary(agent, path)


@router.delete("/{agent}/{skill_id}", status_code=204)
def delete_skill(agent: str, skill_id: str):
    _require_editable(agent)
    path = _skill_path(agent, skill_id)
    if path.exists():
        path.unlink()


class DraftIn(BaseModel):
    agent: str
    request: str = Field(min_length=1, max_length=8000)


@router.post("/draft")
async def draft_skill(body: DraftIn):
    """Have the skill-writer model draft a skill. Nothing is saved: the draft
    goes back to the page for review, then through create_skill."""
    _require_editable(body.agent)
    from src.self_evolution import draft_skill as write_draft

    try:
        draft = await write_draft(body.agent, SKILL_AGENTS[body.agent][1], body.request)
    except Exception as exc:
        raise HTTPException(502, f"The skill writer failed: {exc}")
    return {"name": draft.skill_name, "content": draft.skill_content}
