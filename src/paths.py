"""Where the agents keep their files.

Every influencer file is reached through `influencers_dir()`, so a run can be pointed at a
throwaway copy (the evals do this) by setting LUMORA_INFLUENCERS_DIR.
"""

import os
from pathlib import Path


def influencers_dir() -> Path:
    # Read on each call, so the root can change between runs in one process.
    return Path(os.environ.get("LUMORA_INFLUENCERS_DIR", "src/influencers"))


def writer_skills_dir() -> Path:
    """The content writer's skills. An eval sets LUMORA_WRITER_SKILLS_DIR to try candidate skills."""
    return Path(
        os.environ.get(
            "LUMORA_WRITER_SKILLS_DIR",
            "src/agents/content_production/specialists/sm_writer_agent/skills",
        )
    )


def influencer_path(influencer_name: str | None, *parts: str) -> Path:
    """A file or folder of one influencer. With no name the path points nowhere, so existence checks say no."""
    return influencers_dir().joinpath(str(influencer_name), *parts)
