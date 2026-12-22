"""`uv run lumora`: start the web app on one port (API + built frontend) plus the
background worker that executes jobs (video creation, scheduled routines, audits)."""
import argparse
import os
import subprocess
import sys
from pathlib import Path

import uvicorn

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def run() -> None:
    parser = argparse.ArgumentParser(prog="lumora", description="Run the Lumora web app.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true", help="restart on code changes (development)")
    parser.add_argument("--no-worker", action="store_true", help="don't start the background worker")
    args = parser.parse_args()

    # Agents load their prompts and files by paths relative to the project root.
    os.chdir(PROJECT_ROOT)

    if not (PROJECT_ROOT / "frontend" / "dist").exists():
        print("The frontend isn't built yet, so only the API will be served.")
        print("Build it once with:  cd frontend && npm install && npm run build\n")

    worker = None
    if not args.no_worker:
        # The worker is a separate process so long jobs never occupy the API's
        # event loop. It is a child of this process: when the app stops, the
        # worker stops with it (run `lumora-worker` separately to keep it up).
        worker = subprocess.Popen([sys.executable, "-m", "src.worker"], cwd=PROJECT_ROOT)
        print("Background worker started (jobs: video creation, scheduled routines, audits).")

    print(f"Lumora: http://{args.host}:{args.port}")
    try:
        uvicorn.run("src.api.main:app", host=args.host, port=args.port, reload=args.reload)
    finally:
        if worker is not None:
            worker.terminate()
            try:
                worker.wait(timeout=10)
            except subprocess.TimeoutExpired:
                worker.kill()
