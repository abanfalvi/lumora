"""Build the HyperFrames E2B template.

Run from the project root, with E2B_API_KEY set in .env:

    uv run python sandbox/hyperframes/build.py

The build runs on E2B infrastructure and takes a few minutes. Once it
finishes, sandboxes can be created from the "hyperframes-render" template.
Resource settings below are sized for 1080p renders; adjust to your plan.
"""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from e2b import Template, default_build_logger

sys.path.insert(0, str(Path(__file__).parent))
from template import template  # noqa: E402

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

if __name__ == "__main__":
    if not os.environ.get("E2B_API_KEY"):
        sys.exit("E2B_API_KEY is not set. Add it to .env and try again.")

    info = Template.build(
        template,
        "hyperframes-render",
        cpu_count=2,
        memory_mb=4096,
        # min_free_disk_mb=20480,
        on_build_logs=default_build_logger(),
    )
    print(f"\nTemplate built: {info}")
    print('Create sandboxes with: Sandbox.create("hyperframes-render")')
