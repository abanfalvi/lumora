import asyncio
from pathlib import Path

import aiosqlite
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver


class LazyLoopSqliteSaver(AsyncSqliteSaver):
    """AsyncSqliteSaver that binds to the event loop on first use instead of at construction.

    The stock saver calls asyncio.get_running_loop() in __init__, so it can only be created inside
    a running loop. The content production agents are built at import time, which may happen
    before any loop exists (e.g. when a test imports them). Every async method awaits setup()
    first, so capturing the loop there ties the saver to the loop that actually drives it."""

    def __init__(self, conn: aiosqlite.Connection) -> None:
        # Mirrors AsyncSqliteSaver.__init__ minus the get_running_loop() call.
        BaseCheckpointSaver.__init__(self)
        self.jsonplus_serde = JsonPlusSerializer()
        self.conn = conn
        self.lock = asyncio.Lock()
        self.loop = None
        self.is_setup = False

    async def setup(self) -> None:
        self.loop = asyncio.get_running_loop()
        await super().setup()


conn = aiosqlite.connect("./checkpoints/content_production.db", check_same_thread=False)
checkpointer = LazyLoopSqliteSaver(conn)


async def close_checkpointer() -> None:
    """See src/orchestration/utils.py's close_checkpointer — this
    connection's aiosqlite background thread is non-daemon too, and it's
    only ever actually started once the content production agent runs, so
    closing it is a no-op if that never happened this session."""
    await conn.close()


class FileEditingTools:
    @staticmethod
    def read_file(filepath: str) -> str:
        if not Path(filepath).exists():
            with open(filepath, "w", encoding="utf-8") as f:
                f.write("")
        with open(filepath, encoding="utf-8") as f:
            data = f.read()

        return data

    @staticmethod
    def append_filecontent(content: str, filepath: str) -> str:
        with open(filepath, "a", encoding="utf-8") as f:
            f.write(content)

        return f"{content} has been appended to the file"

    @staticmethod
    def edit_filecontent(
        text_to_replace: str, new_text_to_add: str, filepath: str
    ) -> str:
        with open(filepath, encoding="utf-8") as f:
            data = f.read()

        count = data.count(text_to_replace)
        if count == 0:
            return f"Error: old_string not found in {filepath}. Read the file again and copy the exact text to replace."
        if count > 1:
            return f"Error: old_string matches {count} locations in {filepath}. Include more surrounding context so it's unique."
        new_content = data.replace(text_to_replace, new_text_to_add)

        with open(filepath, "w", encoding="utf-8") as f:
            f.write(new_content)

        return "The file has been successfully edited with your changes"
