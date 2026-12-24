"""The worker's one event loop."""

import asyncio
import sys
import threading
from collections.abc import Coroutine
from typing import Any, TypeVar

T = TypeVar("T")

_lock = threading.Lock()
_loop: asyncio.AbstractEventLoop | None = None
_thread: threading.Thread | None = None


def _get_loop() -> asyncio.AbstractEventLoop:
    global _loop, _thread
    with _lock:
        if _loop is None:
            _loop = asyncio.new_event_loop()
            _thread = threading.Thread(
                target=_loop.run_forever, name="lumora-jobs-loop", daemon=True
            )
            _thread.start()
        return _loop


def run(coroutine: Coroutine[Any, Any, T]) -> T:
    """Run a coroutine on the job loop and wait for its result."""
    return asyncio.run_coroutine_threadsafe(coroutine, _get_loop()).result()


async def _close_checkpointers() -> None:
    """Their aiosqlite threads are non-daemon and would keep the worker alive.
    Only modules that were loaded need closing."""
    for name in ("src.orchestration.utils", "src.agents.content_production.utils"):
        if name in sys.modules:
            await sys.modules[name].close_checkpointer()


def shutdown() -> None:
    """Close the checkpointers and stop the loop. Does nothing if no job ran."""
    global _loop, _thread
    with _lock:
        if _loop is None:
            return
        try:
            asyncio.run_coroutine_threadsafe(_close_checkpointers(), _loop).result(
                timeout=10
            )
        finally:
            _loop.call_soon_threadsafe(_loop.stop)
            _thread.join(timeout=10)
            _loop = _thread = None
