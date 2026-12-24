# Convert successful traces into skills + let the directors add to extend the capabilities of their specialists
import os
from typing import Literal

from pydantic import BaseModel

from .models import chat_model, fallback_models

skill_converter_model = chat_model("everyday", temperature=0.1, max_tokens=8192)
skill_converter_fallback_models = fallback_models(
    "everyday", temperature=0.1, max_tokens=8192
)


class SkillSchema(BaseModel):
    agent_name: Literal[
        "backstory_agent",
        "character_design_agent",
        "personality_agent",
        "content_strategist_agent",
        "sm_writer_agent",
    ]
    skill_name: str
    skill_content: str


structured_model = skill_converter_model.with_structured_output(
    SkillSchema
).with_fallbacks(
    [
        model.with_structured_output(SkillSchema)
        for model in skill_converter_fallback_models
    ]
)


class SkillDraft(BaseModel):
    skill_name: str
    skill_content: str


draft_model = (
    skill_converter_model.with_structured_output(SkillDraft)
    .with_fallbacks(
        [
            model.with_structured_output(SkillDraft)
            for model in skill_converter_fallback_models
        ]
    )
    .with_config(metadata={"lc_agent_name": "skill_converter"})
)


async def draft_skill(agent_name: str, agent_role: str, request: str) -> SkillDraft:
    "Write a skill file for `agent_name` from a person's description of what it should do (used by the web app's skill creator)."
    prompt = f"""
    Write a SKILL.md for the {agent_role} agent (`{agent_name}`) of an AI influencer
    agency, based on the request below. The agent loads the skill on its next runs.

    Return your answer in the predefined schema. When creating the skill content,
    make sure to follow the latest best practices of writing SKILL files:
    - skill_content must start with YAML frontmatter delimited by "---" lines,
      containing at minimum a `name` field and a `description` field.
    - `description` must explain both what the skill does and when to use it.
    - Follow the frontmatter with a Markdown body (starting with a `# Title`)
      describing the workflow: when to use it, the steps, and the checks to run.

    The skill must be universal: it must apply to every influencer the agency runs,
    so don't name a specific influencer unless the request explicitly asks for it.

    Keep the skill name short, uppercase, and underscore_separated (no spaces),
    since it is used as the filename; use the same value for the frontmatter `name`.

    Request: {request}
    """
    draft = await draft_model.ainvoke(prompt)
    draft.skill_name = draft.skill_name.strip().upper().replace(" ", "_")
    return draft


def convert_to_skill(
    current_influencer: str | None,
    department_name: Literal[
        "persona_identity", "content_production", "engagement_community"
    ],
    store,
) -> None:
    successful_traces = store.search(
        (department_name, current_influencer, "auditing"), filter={"type": "success"}
    )

    for trace in successful_traces:
        converter_prompt = f"""
        Convert the following successful, reinforcing trace into a skill.md, so
        the next time the agent can easily recreate this successful step.

        Return your answer in the predefined schema. When creating the skill content,
        make sure to follow the latest best practices of writing SKILL files:
        - skill_content must start with YAML frontmatter delimited by "---" lines,
          containing at minimum a `name` field and a `description` field.
        - `description` must explain both what the skill does and when to use it.
        - Follow the frontmatter with a Markdown body (starting with a `# Title`)
          describing the workflow.

        The skill must be universal: write it as a generalizable workflow that
        applies to creating content not just the one this trace came from. 
        Do not name the specific influencer or any content unique to this one trace anywhere in the
        skill_name, description, or content — describe the transferable
        pattern (the tool sequence, the reasoning, the checks to run) only.

        Make sure to keep the skill name short, uppercase, and underscore_separated
        (no spaces) since it is used as the filename.

        Trace to work with: {trace}
        """
        for _ in range(3):
            try:
                outcome = structured_model.invoke(converter_prompt)
                outcome.skill_name = (
                    outcome.skill_name.strip().upper().replace(" ", "_")
                )

                os.makedirs(
                    f"src/agents/{department_name}/specialists/{outcome.agent_name}/skills",
                    exist_ok=True,
                )
                with open(
                    f"src/agents/{department_name}/specialists/{outcome.agent_name}/skills/{outcome.skill_name}.md",
                    "w",
                ) as f:
                    f.write(outcome.skill_content)
                store.delete(
                    (department_name, current_influencer, "auditing"), trace.key
                )
                break
            except Exception as e:
                print(e)
                continue
