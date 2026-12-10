"""`uv run lumora`: start the web app on one port (API + built frontend)."""
import argparse
import os
from pathlib import Path

import uvicorn

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def run() -> None:
    parser = argparse.ArgumentParser(prog="lumora", description="Run the Lumora web app.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true", help="restart on code changes (development)")
    args = parser.parse_args()

    # Agents load their prompts and files by paths relative to the project root.
    os.chdir(PROJECT_ROOT)

    if not (PROJECT_ROOT / "frontend" / "dist").exists():
        print("The frontend isn't built yet, so only the API will be served.")
        print("Build it once with:  cd frontend && npm install && npm run build\n")
    print(f"Lumora: http://{args.host}:{args.port}")

    uvicorn.run("src.api.main:app", host=args.host, port=args.port, reload=args.reload)
