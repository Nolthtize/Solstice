"""Transport-independent API facade: services and error envelopes only."""
from __future__ import annotations

from functools import wraps
from pathlib import Path
from typing import Callable

from .common import STATE, error_dict
from .service import Service
from .models import list_models


def envelope(method: Callable) -> Callable:
    """Catch even argument-binding failures before they can reach JavaScript."""
    @wraps(method)
    def wrapped(self: Api, *args: object, **kwargs: object) -> dict:
        try:
            return {"ok": True, "data": method(self, *args, **kwargs)}
        except Exception as exc:
            draft = args[0] if args else kwargs.get("draft", {})
            model = draft.get("model", {}) if isinstance(draft, dict) else {}
            secret = model.get("apiKey", "") if isinstance(model, dict) else ""
            if isinstance(draft, dict) and isinstance(draft.get("apiKey"), str):
                secret = draft["apiKey"]
            return {"ok": False, "error": error_dict(exc, secret if isinstance(secret, str) else "")}
    return wrapped


class Api:
    """Expose the native shell's explicitly allowed bridge methods."""

    def __init__(self, state_dir: Path = STATE) -> None:
        """Create the facade with an independently configurable state directory."""
        self._service = Service(state_dir)

    @envelope
    def listModels(self, options: dict) -> dict:
        return list_models(options)

    @envelope
    def bootstrap(self) -> dict:
        """Read startup information and report missing bases."""
        return self._service.bootstrap()

    @envelope
    def validate(self, draft: dict) -> dict:
        """Return validation issues and a normalized Draft."""
        return self._service.validate(draft)

    @envelope
    def build(self, draft: dict) -> dict:
        """Start one background build and return its orderId."""
        return self._service.build(draft)

    @envelope
    def status(self, orderId: str) -> dict:
        """Read current build state without doing I/O."""
        return self._service.builds.status(orderId)

    @envelope
    def cancel(self, orderId: str) -> dict:
        """Request cancellation at the next checkpoint."""
        return self._service.builds.cancel(orderId)

    @envelope
    def orders(self, limit: int = 20) -> list[dict]:
        """Read recent public order history."""
        return self._service.history.list_recent(limit)

    @envelope
    def reveal(self, path: str) -> dict:
        """Select a path in Explorer."""
        return self._service.open_path(path, select=True)

    @envelope
    def openFolder(self, path: str) -> dict:
        """Open a folder in Explorer."""
        return self._service.open_path(path)

    @envelope
    def pickFile(self, kind: str) -> dict:
        """Show the native file picker."""
        return self._service.pick(kind)

    @envelope
    def pickFolder(self) -> dict:
        """Show the native folder picker."""
        return self._service.pick()

    @envelope
    def bases(self) -> list[dict]:
        """Return each base and its availability."""
        return self._service.bases()

    @envelope
    def refreshBases(self) -> list[dict]:
        """Rescan all base metadata and payloads."""
        return self._service.bases()

    @envelope
    def getSettings(self) -> dict:
        """Return persisted defaults and live signing status."""
        return self._service.settings.get()

    @envelope
    def saveSettings(self, patch: dict) -> dict:
        """Merge and persist writable settings."""
        return self._service.settings.save(patch)
