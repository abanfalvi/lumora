"""Test-session setup shared by everything under tests/.

A handful of project modules do real work at *import* time — src/memory_store.py
opens a live Postgres connection and calls .setup(), and the agent modules
register their system prompts with Opik, which is a network request.
That's fine for the running app, but
it means simply importing an agent module — even just to unit-test a plain
tool function — would otherwise require live Postgres/Opik access. Stubbing
both here, before any test module imports project code, keeps the test suite
fast, deterministic, and runnable offline/in CI.

Several tools/agents also load files (e.g. SYSTEM_PROMPT.md) via paths that
are relative to the project root, so tests must run with that as the cwd.
"""

import os
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

if "src.memory_store" not in sys.modules:
    _fake_memory_store = types.ModuleType("src.memory_store")

    class _FakeStore:
        """Stands in for the real PostgresStore in tests — nothing under
        tests/ should depend on the long-term memory store actually
        persisting anything."""

        def get(self, *args, **kwargs):
            return None

        def put(self, *args, **kwargs):
            return None

        def delete(self, *args, **kwargs):
            return None

        def search(self, *args, **kwargs):
            return []

        def setup(self):
            return None

    _fake_memory_store.shared_memory_store = _FakeStore()
    # src/self_evolution.py imports `shared_store` (not `shared_memory_store`)
    # from this module — that name doesn't actually exist in the real
    # src/memory_store.py (a real bug there, flagged separately), but the
    # stub still needs to provide it so importing anything that chains
    # through auditor/tools.py -> self_evolution doesn't fail here too.
    _fake_memory_store.shared_store = _fake_memory_store.shared_memory_store
    sys.modules["src.memory_store"] = _fake_memory_store

os.environ["OPIK_TRACK_DISABLE"] = "true"  # no traces leave the test run
os.environ["ENVIRONMENT"] = (
    "pytest"  # the Huey queue runs in immediate mode (src/jobs/queue.py)
)

# The jobs store and the Huey queue get a session-local home, so tests never
# touch the real checkpoints/jobs.db or checkpoints/queue.db.
_TEST_STATE_DIR = tempfile.mkdtemp(prefix="lumora-test-state-")
os.environ["LUMORA_JOBS_DB"] = str(Path(_TEST_STATE_DIR) / "jobs.db")
os.environ["LUMORA_QUEUE_DB"] = str(Path(_TEST_STATE_DIR) / "queue.db")

import opik  # noqa: E402
import pytest  # noqa: E402

opik.Opik.create_prompt = lambda self, **kwargs: None  # no prompt registration


@pytest.fixture(autouse=True)
def model_settings(tmp_path, monkeypatch):
    """Tests see the default models, never the selection made in the app."""
    from src import models

    monkeypatch.setattr(models, "DATA_DIR", tmp_path / "model_settings")


@pytest.fixture(autouse=True)
def usage_log(tmp_path, monkeypatch):
    """Each test records model usage into its own file, never into logs/."""
    from src import usage

    path = tmp_path / "token_usage.jsonl"
    monkeypatch.setattr(usage, "LOG_PATH", path)
    monkeypatch.setattr(usage, "_file_handler", None)
    yield path
    if usage._file_handler is not None:
        usage._logger.removeHandler(usage._file_handler)
        usage._file_handler.close()
