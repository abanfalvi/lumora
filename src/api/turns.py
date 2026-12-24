"""Chat turns run on tasks of their own, so a turn goes on when the browser stops
listening: the user opened another chat or page, or reloaded. Running turns are
held in memory, which is enough because the app is a single process. Their events
are also handed to a recorder, so what happened outlives the process."""

import asyncio
import logging
import threading
from collections.abc import AsyncIterator, Callable

from ..cancellation import listen_to

logger = logging.getLogger(__name__)

STOPPED_MESSAGE = "Stopped before the orchestrator finished this turn."
INTERRUPTED_MESSAGE = "The server restarted before the orchestrator finished this turn."
FAILED_MESSAGE = "This turn failed unexpectedly. The server log has the details."


class Turn:
    """One running turn. It keeps its events, so someone who starts watching late gets all of them."""

    def __init__(self, events: AsyncIterator[dict], record: Callable[[dict], None]):
        self.stop_message = STOPPED_MESSAGE  # what is reported if the turn is cancelled
        self._stopped = threading.Event()  # tells the turn's worker threads to give up
        self._record = record
        self._events: list[dict] = []
        self._changed = asyncio.Event()
        self._closed = False
        self.task = asyncio.create_task(self._run(events))
        self.task.add_done_callback(self._close)

    async def _run(self, events: AsyncIterator[dict]) -> None:
        listen_to(self._stopped)
        async for event in events:
            self._publish(event)

    def cancel(self, message: str) -> None:
        self.stop_message = message
        self._stopped.set()
        self.task.cancel()

    def _publish(self, *events: dict) -> None:
        self._events.extend(events)
        self._changed.set()
        self._changed = asyncio.Event()
        for event in events:
            self._record(event)

    def _close(self, task: asyncio.Task) -> None:
        self._closed = True
        self._stopped.set()  # a failed turn can leave threads behind too
        if task.cancelled():
            self._publish(
                {"type": "error", "message": self.stop_message}, {"type": "done"}
            )
        elif (error := task.exception()) is not None:
            logger.error("A chat turn failed unexpectedly", exc_info=error)
            self._publish(
                {"type": "error", "message": FAILED_MESSAGE}, {"type": "done"}
            )
        else:
            self._publish()

    async def follow(self) -> AsyncIterator[dict]:
        """Every event of the turn, from its first one, until it ends."""
        sent = 0
        while True:
            changed = self._changed
            while sent < len(self._events):
                yield self._events[sent]
                sent += 1
            if self._closed and sent == len(self._events):
                return
            await changed.wait()


_running: dict[int, Turn] = {}  # chat id -> its turn


def running(chat_id: int) -> Turn | None:
    return _running.get(chat_id)


def start(
    chat_id: int, events: AsyncIterator[dict], record: Callable[[dict], None]
) -> Turn:
    turn = _running[chat_id] = Turn(events, record)

    def forget(_task: asyncio.Task) -> None:
        if _running.get(chat_id) is turn:
            del _running[chat_id]

    turn.task.add_done_callback(forget)
    return turn


async def stop(chat_id: int, message: str = STOPPED_MESSAGE) -> None:
    """Cancel the chat's turn, if it has one, and wait until it has wound down."""
    turn = _running.get(chat_id)
    if turn is not None:
        turn.cancel(message)
        await asyncio.wait([turn.task])


async def stop_all() -> None:
    for chat_id in list(_running):
        await stop(chat_id, INTERRUPTED_MESSAGE)
