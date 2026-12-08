"""Per-worker cooperative cancellation and progress without changing contracts."""
from contextvars import ContextVar
from threading import Event
from typing import Callable

from .common import BackendError

cancel_event: ContextVar[Event | None] = ContextVar("cancel_event", default=None)
progress: ContextVar[Callable[[str], None] | None] = ContextVar("progress", default=None)


def checkpoint(step: str | None = None) -> None:
    """Check cancellation and optionally publish a contract step code."""
    event = cancel_event.get()
    if event is not None and event.is_set():
        raise BackendError("E_CANCELLED", "构建已取消")
    callback = progress.get()
    if step and callback:
        callback(step)
