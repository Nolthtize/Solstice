"""Stable execution errors; task-load errors follow docs/08 verbatim."""
from __future__ import annotations

from typing import Any


class ExecutorError(Exception):
    """Carry a code and safe diagnostics without task credentials."""

    def __init__(self, code: str, message: str, detail: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.detail = detail or {}

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": str(self), "detail": self.detail}
