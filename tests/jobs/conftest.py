import pytest

from src.jobs import store


@pytest.fixture(autouse=True)
def jobs_db(tmp_path, monkeypatch):
    """Each test gets its own jobs database."""
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "jobs.db")
    store._initialized = False
    yield
    store._initialized = False
