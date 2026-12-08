"""Atomic JSON history with queued, successful, failed and cancelled orders."""
from pathlib import Path
from threading import RLock

from .common import STATE, atomic_json, read_json

_lock = RLock()


class OrderStore:
    """Store public history records without secrets or original drafts."""

    def __init__(self, path: Path = STATE / "orders.json") -> None:
        """Bind an independent history file."""
        self.path = path

    def append(self, record: dict) -> None:
        """Insert or replace an order while preserving other records."""
        with _lock:
            records = read_json(self.path, [])
            records = [item for item in records if item["orderId"] != record["orderId"]]
            atomic_json(self.path, [dict(record), *records])

    def list_recent(self, limit: int = 20) -> list[dict]:
        """Return the most recently updated records first."""
        with _lock:
            return read_json(self.path, [])[:max(0, limit)]


def append(record: dict) -> None:
    """Append a record to the application's default history store."""
    OrderStore().append(record)


def list_recent(limit: int = 20) -> list[dict]:
    """Read the application's default history store."""
    return OrderStore().list_recent(limit)
