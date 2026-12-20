"""The stop signal of a chat turn. Cancelling the turn's task doesn't end work
that already runs in a worker thread (the specialists and the persona workflow),
so that work asks for itself, before every step that costs money."""

import threading
from contextvars import ContextVar

# Worker threads get a copy of the turn's context, and so the same Event.
_stopped: ContextVar[threading.Event | None] = ContextVar("turn_stopped", default=None)


class TurnStopped(BaseException):
    """Not an Exception, like asyncio.CancelledError: retries, model fallbacks and
    the content judges must not take a stop for a failure they should handle."""


def listen_to(stopped: threading.Event) -> None:
    """Tie the work started from this context to `stopped`."""
    _stopped.set(stopped)


def raise_if_stopped() -> None:
    """Does nothing outside a chat turn."""
    stopped = _stopped.get()
    if stopped is not None and stopped.is_set():
        raise TurnStopped
