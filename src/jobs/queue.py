"""The Huey instance backing Lumora's background jobs."""

import os
from pathlib import Path

from huey import SqliteHuey

QUEUE_PATH = Path(os.environ.get("LUMORA_QUEUE_DB", "checkpoints/queue.db"))
QUEUE_PATH.parent.mkdir(parents=True, exist_ok=True)

huey = SqliteHuey(
    "lumora",
    filename=str(QUEUE_PATH),
    results=False,  # job state is tracked in jobs.db, not in Huey's result store
    immediate=os.environ.get("ENVIRONMENT") == "pytest",
)
