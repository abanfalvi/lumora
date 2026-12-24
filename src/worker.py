"""The background worker: a Huey consumer running Lumora's jobs in its own process."""

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
os.chdir(PROJECT_ROOT)

from .api import db  # noqa: E402
from .jobs import loop, store, tasks  # noqa: F401,E402 — tasks registers the task wrappers on `huey`
from .jobs.queue import huey  # noqa: F401,E402 — re-exported for huey_consumer


def run() -> None:
    import sys

    from huey.bin.huey_consumer import consumer_main

    lock = store.acquire_worker_lock()
    if lock is None:
        print(
            "A background worker is already running for this install; not starting another."
        )
        return
    sys.argv = ["huey_consumer", "src.worker.huey", "-w", "3", "-k", "thread"]
    try:
        db.init_db()  # a run creates its chat, possibly before the app has migrated the database
        tasks.recover_interrupted()
        consumer_main()
    finally:
        loop.shutdown()
        lock.close()


if __name__ == "__main__":
    run()
