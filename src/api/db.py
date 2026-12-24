import json
import re
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import get_args

from ..paths import influencers_dir

DB_PATH = Path("checkpoints/web_app.db")
INFLUENCERS_DIR = influencers_dir()


def _now() -> str:
    return datetime.now(UTC).isoformat()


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
                updated_at TEXT NOT NULL,
                routine_id INTEGER  -- the scheduled task this chat is a run of; NULL for an ordinary chat
            );
            -- What each turn showed while it ran, including what the orchestrator's
            -- checkpoints don't hold: progress steps and errors.
            CREATE TABLE IF NOT EXISTS turns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
                text TEXT NOT NULL,
                earlier INTEGER,  -- checkpointed messages before this turn; NULL if they were never read
                finished INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS turn_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                turn_id INTEGER NOT NULL REFERENCES turns(id) ON DELETE CASCADE,
                event TEXT NOT NULL
            );
            -- App-level publishing connections, shared across influencers.
            -- Several connections per provider are allowed (Model B).
            CREATE TABLE IF NOT EXISTS connections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                provider TEXT NOT NULL,
                label TEXT NOT NULL DEFAULT '',
                auth_type TEXT NOT NULL,
                credentials TEXT NOT NULL,  -- encrypted JSON, see src/connectors/crypto.py
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                needs_reconnect INTEGER NOT NULL DEFAULT 0  -- the provider no longer accepts the sign-in
            );
            -- Which channel of which connection each influencer publishes through.
            CREATE TABLE IF NOT EXISTS channel_mappings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                influencer_id INTEGER NOT NULL UNIQUE REFERENCES influencers(id) ON DELETE CASCADE,
                connection_id INTEGER NOT NULL REFERENCES connections(id) ON DELETE CASCADE,
                channel_id TEXT NOT NULL,
                channel_name TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            """
        )
        # Columns added after a table first shipped. The app and the worker may both get here at once.
        for statement in (
            "ALTER TABLE chats ADD COLUMN routine_id INTEGER",
            "ALTER TABLE connections ADD COLUMN needs_reconnect INTEGER NOT NULL DEFAULT 0",
        ):
            try:
                conn.execute(statement)
            except sqlite3.OperationalError as error:
                if "duplicate column" not in str(error):
                    raise


def _blurb(slug: str | None) -> str:
    """The archetype line from CHARACTER.md."""
    if not slug:
        return ""
    path = INFLUENCERS_DIR / slug / "CHARACTER.md"
    if not path.exists():
        return ""
    match = re.search(r"Archetype.*?:\s*(.+)", path.read_text(encoding="utf-8"))
    return match.group(1).strip() if match else ""


def persona_voice(slug: str) -> str | None:
    """The voice chosen for the persona, as recorded in PERSONALITY.md, or None if it names none."""
    from ..models import VOICE_NAMES

    path = INFLUENCERS_DIR / slug / "PERSONALITY.md"
    if not path.exists():
        return None
    match = re.search(
        r"Selected voice[*\s]*:[*\s]*([a-z]+)",
        path.read_text(encoding="utf-8"),
        re.IGNORECASE,
    )
    written = match.group(1).lower() if match else None
    return next(
        (name for name in get_args(VOICE_NAMES) if name.lower() == written), None
    )


def import_existing_influencers() -> None:
    """Give every persona folder that has no project yet one of its own, so
    influencers created before the web app show up."""
    if not INFLUENCERS_DIR.exists():
        return
    with connect() as conn:
        linked = {
            row["slug"]
            for row in conn.execute(
                "SELECT slug FROM influencers WHERE slug IS NOT NULL"
            )
        }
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
    return (
        f"/api/influencers/{influencer_id}/avatar?v={int(path.stat().st_mtime)}"
        if path
        else None
    )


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
        rows = conn.execute(
            "SELECT * FROM influencers ORDER BY created_at DESC"
        ).fetchall()
    return [_influencer_dict(r) for r in rows]


def get_influencer(influencer_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM influencers WHERE id = ?", (influencer_id,)
        ).fetchone()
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
        conn.execute(
            "UPDATE influencers SET slug = ? WHERE id = ?", (slug, influencer_id)
        )


def delete_influencer(influencer_id: int) -> None:
    """Remove the project and its chats from the web app. The persona folder
    and the orchestrator's checkpointed threads are left untouched."""
    with connect() as conn:
        conn.execute("DELETE FROM influencers WHERE id = ?", (influencer_id,))


def chat_title(text: str) -> str:
    """A chat's title, from the message or instruction that started it."""
    line = " ".join(text.split())
    return line[:60] + ("…" if len(line) > 60 else "")


def _chat_dict(row: sqlite3.Row) -> dict:
    keys = (
        "id",
        "influencer_id",
        "title",
        "thread_id",
        "created_at",
        "updated_at",
        "routine_id",
    )
    return {key: row[key] for key in keys}


def list_chats(influencer_id: int) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM chats WHERE influencer_id = ? ORDER BY updated_at DESC",
            (influencer_id,),
        ).fetchall()
    return [_chat_dict(r) for r in rows]


def get_chat(chat_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
    return _chat_dict(row) if row else None


def get_chat_by_thread(thread_id: str) -> dict | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM chats WHERE thread_id = ?", (thread_id,)
        ).fetchone()
    return _chat_dict(row) if row else None


def create_chat(
    influencer_id: int, title: str = "New chat", routine_id: int | None = None
) -> dict:
    now = _now()
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO chats (influencer_id, title, thread_id, created_at, updated_at, routine_id)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                influencer_id,
                title,
                f"orchestrator::web::{uuid.uuid4().hex}",
                now,
                now,
                routine_id,
            ),
        )
        chat_id = cur.lastrowid
    return get_chat(chat_id)


def list_routine_chats(routine_id: int) -> list[dict]:
    """The chats of a scheduled task's runs, newest first."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM chats WHERE routine_id = ? ORDER BY id DESC", (routine_id,)
        ).fetchall()
    return [_chat_dict(r) for r in rows]


def unlink_routine_chats(routine_id: int) -> None:
    """Turn a deleted task's runs into ordinary chats, so none drops out of sight."""
    with connect() as conn:
        conn.execute(
            "UPDATE chats SET routine_id = NULL WHERE routine_id = ?", (routine_id,)
        )


def touch_chat(chat_id: int, title: str | None = None) -> None:
    with connect() as conn:
        if title is not None:
            conn.execute(
                "UPDATE chats SET title = ?, updated_at = ? WHERE id = ?",
                (title, _now(), chat_id),
            )
        else:
            conn.execute(
                "UPDATE chats SET updated_at = ? WHERE id = ?", (_now(), chat_id)
            )


def last_chat_activity() -> str | None:
    """When any chat was last updated, or None if there are no chats."""
    with connect() as conn:
        return conn.execute("SELECT MAX(updated_at) FROM chats").fetchone()[0]


def delete_chat(chat_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM chats WHERE id = ?", (chat_id,))


# ---------- turn log ----------


def start_turn(chat_id: int, text: str) -> int:
    with connect() as conn:
        return conn.execute(
            "INSERT INTO turns (chat_id, text) VALUES (?, ?)", (chat_id, text)
        ).lastrowid


def set_turn_start(turn_id: int, earlier: int) -> None:
    with connect() as conn:
        conn.execute("UPDATE turns SET earlier = ? WHERE id = ?", (earlier, turn_id))


def record_turn_event(turn_id: int, event: dict) -> None:
    """Keep the events that are rows of the transcript; `done` marks the turn finished."""
    with connect() as conn:
        if event["type"] == "done":
            conn.execute("UPDATE turns SET finished = 1 WHERE id = ?", (turn_id,))
        elif event["type"] in ("tool_call", "step", "message", "error"):
            conn.execute(
                "INSERT INTO turn_events (turn_id, event) VALUES (?, ?)",
                (turn_id, json.dumps(event, default=str)),
            )


def record_background_turn(chat_id: int, earlier: int, events: list[dict]) -> None:
    """Log a finished run that no user message started, in one transaction, so a
    server restart never finds it half-written. Its empty `text` marks it."""
    logged = any(
        turn["text"] == "" and turn["earlier"] == earlier and turn["events"] == events
        for turn in list_turns(chat_id)
    )
    if logged:  # a restart can replay the logging of a run
        return
    with connect() as conn:
        turn_id = conn.execute(
            "INSERT INTO turns (chat_id, text, earlier, finished) VALUES (?, '', ?, 1)",
            (chat_id, earlier),
        ).lastrowid
        conn.executemany(
            "INSERT INTO turn_events (turn_id, event) VALUES (?, ?)",
            [(turn_id, json.dumps(event, default=str)) for event in events],
        )


def list_turns(chat_id: int) -> list[dict]:
    """The chat's logged turns, oldest first, each with its events."""
    with connect() as conn:
        turns = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM turns WHERE chat_id = ? ORDER BY id", (chat_id,)
            )
        ]
        for turn in turns:
            rows = conn.execute(
                "SELECT event FROM turn_events WHERE turn_id = ? ORDER BY id",
                (turn["id"],),
            )
            turn["events"] = [json.loads(row["event"]) for row in rows]
    return turns


def close_unfinished_turns(message: str) -> None:
    """For startup: a turn still unfinished then was cut off with the previous server."""
    with connect() as conn:
        event = json.dumps({"type": "error", "message": message})
        conn.execute(
            "INSERT INTO turn_events (turn_id, event) SELECT id, ? FROM turns WHERE finished = 0",
            (event,),
        )
        conn.execute("UPDATE turns SET finished = 1 WHERE finished = 0")


# ---------- connections ----------
# Credentials are encrypted at rest; the crypto import is lazy so importing
# this module stays light (src.connectors pulls in the MCP client stack).


def _connection_dict(row: sqlite3.Row) -> dict:
    keys = ("id", "provider", "label", "auth_type", "created_at", "updated_at")
    return {
        **{key: row[key] for key in keys},
        "needs_reconnect": bool(row["needs_reconnect"]),
    }


def create_connection(
    provider: str, label: str, auth_type: str, credentials: dict
) -> dict:
    from ..connectors.crypto import encrypt_credentials

    now = _now()
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO connections (provider, label, auth_type, credentials, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (provider, label, auth_type, encrypt_credentials(credentials), now, now),
        )
        connection_id = cur.lastrowid
    return get_connection(connection_id)


def get_connection(connection_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM connections WHERE id = ?", (connection_id,)
        ).fetchone()
    return _connection_dict(row) if row else None


def list_connections() -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM connections ORDER BY created_at DESC"
        ).fetchall()
    return [_connection_dict(r) for r in rows]


def get_connection_credentials(connection_id: int) -> dict | None:
    """The decrypted credentials, for server-side use only — never serialized to the API."""
    from ..connectors.crypto import decrypt_credentials

    with connect() as conn:
        row = conn.execute(
            "SELECT credentials FROM connections WHERE id = ?", (connection_id,)
        ).fetchone()
    return decrypt_credentials(row["credentials"]) if row else None


def get_connection_with_credentials(connection_id: int) -> tuple[dict, dict] | None:
    """The connection and its decrypted credentials, read together. Server-side use only."""
    from ..connectors.crypto import decrypt_credentials

    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM connections WHERE id = ?", (connection_id,)
        ).fetchone()
    return (
        (_connection_dict(row), decrypt_credentials(row["credentials"]))
        if row
        else None
    )


def update_connection_credentials(connection_id: int, credentials: dict) -> None:
    """Persist working credentials: a refreshed OAuth token, or a new sign-in."""
    from ..connectors.crypto import encrypt_credentials

    with connect() as conn:
        conn.execute(
            "UPDATE connections SET credentials = ?, updated_at = ?, needs_reconnect = 0 WHERE id = ?",
            (encrypt_credentials(credentials), _now(), connection_id),
        )


def mark_needs_reconnect(connection_id: int) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE connections SET needs_reconnect = 1 WHERE id = ?", (connection_id,)
        )


def connection_users(connection_id: int) -> list[str]:
    """The names of the influencers that publish through this connection."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT i.name FROM channel_mappings m JOIN influencers i ON i.id = m.influencer_id"
            " WHERE m.connection_id = ? ORDER BY i.name",
            (connection_id,),
        ).fetchall()
    return [row["name"] for row in rows]


def delete_connection(connection_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM connections WHERE id = ?", (connection_id,))


def get_influencer_by_slug(slug: str) -> dict | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM influencers WHERE slug = ?", (slug,)
        ).fetchone()
    return _influencer_dict(row) if row else None


# ---------- channel mappings ----------


def set_channel_mapping(
    influencer_id: int, connection_id: int, channel_id: str, channel_name: str
) -> dict:
    with connect() as conn:
        conn.execute(
            "INSERT INTO channel_mappings (influencer_id, connection_id, channel_id, channel_name, created_at)"
            " VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT (influencer_id) DO UPDATE SET"
            " connection_id = excluded.connection_id, channel_id = excluded.channel_id,"
            " channel_name = excluded.channel_name",
            (influencer_id, connection_id, channel_id, channel_name, _now()),
        )
    return get_channel_mapping(influencer_id)


def get_channel_mapping(influencer_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT m.connection_id, m.channel_id, m.channel_name, c.provider, c.label,"
            " c.updated_at AS connection_updated_at"
            " FROM channel_mappings m JOIN connections c ON c.id = m.connection_id"
            " WHERE m.influencer_id = ?",
            (influencer_id,),
        ).fetchone()
    return dict(row) if row else None


def delete_channel_mapping(influencer_id: int) -> None:
    with connect() as conn:
        conn.execute(
            "DELETE FROM channel_mappings WHERE influencer_id = ?", (influencer_id,)
        )


def resolve_influencer_connection(slug: str) -> dict | None:
    """The connection and channel an influencer publishes through, with
    decrypted credentials — or None when the influencer isn't mapped."""
    influencer = get_influencer_by_slug(slug)
    if influencer is None:
        return None
    mapping = get_channel_mapping(influencer["id"])
    if mapping is None:
        return None
    credentials = get_connection_credentials(mapping["connection_id"])
    if credentials is None:
        return None
    return {**mapping, "credentials": credentials, "influencer_id": influencer["id"]}
