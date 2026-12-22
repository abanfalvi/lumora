import os
from pathlib import Path
from typing import List

import frontmatter


class SkillLoadingTools:

    def load_skill(skill_name: str, skill_path: str) -> str:
        "Load the content of the specific skill"
        try:
            post = frontmatter.load(f"{skill_path}/{skill_name}.md")
        except:
            return f"{skill_name} cannot be retrieved!"
        return post.content

    def load_skill_names(skill_path: str) -> List[dict] | str:
        "Load the name and descriptions of the available skills"
        os.makedirs(skill_path, exist_ok=True)
        all_skills = list(Path(skill_path).glob("*.md"))
        if all_skills:
            all_metadata = []
            for skill in all_skills:
                post = frontmatter.load(skill)
                all_metadata.append(post.metadata)
            return all_metadata
        else:
            return "No skills available yet!"
