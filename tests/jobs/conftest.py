import pytest

from src.api import db
from src.jobs import store


@pytest.fixture(autouse=True)
def web_db(tmp_path, monkeypatch):
    """Each test gets its own web app database too: a routine run creates a chat."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "web_app.db")
    db.init_db()


@pytest.fixture(autouse=True)
def jobs_db(tmp_path, monkeypatch):
    """Each test gets its own jobs database."""
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "jobs.db")
    store._initialized = False
    yield
    store._initialized = False
