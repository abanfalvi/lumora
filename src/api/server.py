"""`uv run lumora`: start the web app on one port (API + built frontend) plus the
background worker that executes jobs (video creation, scheduled routines, audits).

With INGRESS_ENABLED=true, a second port (INGRESS_PORT, default 8001) answers only
inbound webhook routes and returns 404 for everything else, so a public tunnel can
expose webhooks without exposing the app."""

import argparse
import os
import subprocess
import sys
import threading
from pathlib import Path

import uvicorn
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def run() -> None:
    parser = argparse.ArgumentParser(
        prog="lumora", description="Run the Lumora web app."
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--reload", action="store_true", help="restart on code changes (development)"
    )
    parser.add_argument(
        "--no-worker", action="store_true", help="don't start the background worker"
    )
    args = parser.parse_args()

    # Agents load their prompts and files by paths relative to the project root.
    os.chdir(PROJECT_ROOT)
    load_dotenv()
    if not (PROJECT_ROOT / "frontend" / "dist").exists():
        print("The frontend isn't built yet, so only the API will be served.")
        print("Build it once with:  cd frontend && npm install && npm run build\n")

    worker = None
    if not args.no_worker:
        # The worker is a separate process so long jobs never occupy the API's
        # event loop. It is a child of this process: when the app stops, the
        # worker stops with it (run `lumora-worker` separately to keep it up).
        worker = subprocess.Popen(
            [sys.executable, "-m", "src.worker"], cwd=PROJECT_ROOT
        )
        print(
            "Background worker started (jobs: video creation, scheduled routines, audits)."
        )

    from .ingress import ingress_enabled

    # Opt-in second port for inbound webhooks only; 404 for everything else.
    if ingress_enabled():
        from .ingress import create_ingress_app, ingress_port

        iport = ingress_port()
        ingress_app = create_ingress_app()

        def _run_ingress() -> None:
            uvicorn.run(ingress_app, host=args.host, port=iport, log_level="warning")

        threading.Thread(
            target=_run_ingress, daemon=True, name="lumora-ingress"
        ).start()
        print(f"Ingress (webhooks only): http://{args.host}:{iport}")

    print(f"Lumora: http://{args.host}:{args.port}")
    try:
        uvicorn.run(
            "src.api.main:app", host=args.host, port=args.port, reload=args.reload
        )
    finally:
        if worker is not None:
            worker.terminate()
            try:
                worker.wait(timeout=10)
            except subprocess.TimeoutExpired:
                worker.kill()
