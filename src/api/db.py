import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path("checkpoints/web_app.db")
INFLUENCERS_DIR = Path("src/influencers")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    with connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS influencers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                slug TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chats (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                influencer_id INTEGER NOT NULL REFERENCES influencers(id) ON DELETE CASCADE,
                title TEXT NOT NULL DEFAULT 'New chat',
                thread_id TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )


def _blurb(slug: str | None) -> str:
    """The archetype line from CHARACTER.md."""
    if not slug:
        return ""
    path = INFLUENCERS_DIR / slug / "CHARACTER.md"
    if not path.exists():
        return ""
    match = re.search(r"Archetype.*?:\s*(.+)", path.read_text(encoding="utf-8"))
    return match.group(1).strip() if match else ""


def import_existing_influencers() -> None:
    """Give every persona folder that has no project yet one of its own, so
    influencers created before the web app show up."""
    if not INFLUENCERS_DIR.exists():
        return
    with connect() as conn:
        linked = {row["slug"] for row in conn.execute("SELECT slug FROM influencers WHERE slug IS NOT NULL")}
        for folder in sorted(INFLUENCERS_DIR.iterdir()):
            if folder.is_dir() and folder.name not in linked:
                conn.execute(
                    "INSERT INTO influencers (name, slug, created_at) VALUES (?, ?, ?)",
                    (folder.name.replace("_", " ").title(), folder.name, _now()),
                )


def sample_paths(slug: str | None) -> list[Path]:
    """The sample images the persona workflow generated, if any yet."""
    if not slug:
        return []
    return sorted((INFLUENCERS_DIR / slug / "img").glob("sample_*.jpg"))


def avatar_path(slug: str | None) -> Path | None:
    samples = sample_paths(slug)
    return samples[0] if samples else None


def _avatar_url(influencer_id: int, slug: str | None) -> str | None:
    path = avatar_path(slug)
    # The modification time in the URL makes browsers refetch a regenerated sample.
    return f"/api/influencers/{influencer_id}/avatar?v={int(path.stat().st_mtime)}" if path else None


def _influencer_dict(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "description": row["description"],
        "slug": row["slug"],
        "blurb": _blurb(row["slug"]),
        "avatar_url": _avatar_url(row["id"], row["slug"]),
        "created_at": row["created_at"],
    }


def list_influencers() -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM influencers ORDER BY created_at DESC").fetchall()
    return [_influencer_dict(r) for r in rows]


def get_influencer(influencer_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM influencers WHERE id = ?", (influencer_id,)).fetchone()
    return _influencer_dict(row) if row else None


def create_influencer(name: str, description: str) -> dict:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO influencers (name, description, created_at) VALUES (?, ?, ?)",
            (name, description, _now()),
        )
        influencer_id = cur.lastrowid
    return get_influencer(influencer_id)


def link_influencer(influencer_id: int, slug: str) -> None:
    with connect() as conn:
        conn.execute("UPDATE influencers SET slug = ? WHERE id = ?", (slug, influencer_id))


def delete_influencer(influencer_id: int) -> None:
    """Remove the project and its chats from the web app. The persona folder
    and the orchestrator's checkpointed threads are left untouched."""
    with connect() as conn:
        conn.execute("DELETE FROM influencers WHERE id = ?", (influencer_id,))


def _chat_dict(row: sqlite3.Row) -> dict:
    return {key: row[key] for key in ("id", "influencer_id", "title", "thread_id", "created_at", "updated_at")}


def list_chats(influencer_id: int) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM chats WHERE influencer_id = ? ORDER BY updated_at DESC", (influencer_id,)
        ).fetchall()
    return [_chat_dict(r) for r in rows]


def get_chat(chat_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
    return _chat_dict(row) if row else None


def create_chat(influencer_id: int) -> dict:
    now = _now()
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO chats (influencer_id, thread_id, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (influencer_id, f"orchestrator::web::{uuid.uuid4().hex}", now, now),
        )
        chat_id = cur.lastrowid
    return get_chat(chat_id)


def touch_chat(chat_id: int, title: str | None = None) -> None:
    with connect() as conn:
        if title is not None:
            conn.execute("UPDATE chats SET title = ?, updated_at = ? WHERE id = ?", (title, _now(), chat_id))
        else:
            conn.execute("UPDATE chats SET updated_at = ? WHERE id = ?", (_now(), chat_id))


def delete_chat(chat_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
