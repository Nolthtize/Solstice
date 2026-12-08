"""Shared serialization, errors, paths, and atomic persistence."""
from __future__ import annotations

import errno
import json
import os
import re
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any

if getattr(sys, "frozen", False):
    # The onefile bootloader extracts Python modules into a temporary folder.
    # Persistent paths belong beside .runtime/OneShotBackend.exe instead.
    PROJECT = Path(sys.executable).resolve().parent.parent
    STATE = PROJECT / ".runtime" / "state"
else:
    PROJECT = Path(__file__).resolve().parents[2]
    STATE = Path(__file__).resolve().parent / ".state"
EDITIONS = ("lite", "standard", "full")
APP_VERSION = "2.2.0"


class BackendError(Exception):
    """An internal error carrying a contract error code."""

    def __init__(self, code: str, message: str, detail: dict | None = None) -> None:
        """Initialize a safe error without storing draft data."""
        super().__init__(message)
        self.code, self.detail = code, detail or {}


def error_dict(exc: Exception, secret: str = "") -> dict:
    """Map errors to the contract and redact any known API key."""
    if isinstance(exc, BackendError):
        result = {"code": exc.code, "message": str(exc), "detail": exc.detail}
    else:
        code = "E_DISK_SPACE" if isinstance(exc, OSError) and exc.errno == errno.ENOSPC else (
            "E_IO" if isinstance(exc, OSError) else "E_INTERNAL")
        result = {"code": code, "message": "操作失败", "detail": {
            "type": type(exc).__name__, "message": str(exc)}}
    if secret:
        result = json.loads(json.dumps(result, ensure_ascii=False).replace(
            json.dumps(secret, ensure_ascii=False)[1:-1], "[REDACTED]"))
    return result


def json_bytes(value: Any) -> bytes:
    """Serialize canonical, sorted, indented UTF-8 JSON with LF endings."""
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2,
                       allow_nan=False) + "\n").encode("utf-8")


def atomic_json(path: Path, value: Any) -> None:
    """Replace a JSON file atomically after flushing its complete contents."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".partial")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(json_bytes(value))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def read_json(path: Path, default: Any) -> Any:
    """Read UTF-8 JSON, using the default only when the file is absent."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def safe_name(value: object) -> bool:
    """Check a single portable Windows filename without traversal or devices."""
    return isinstance(value, str) and bool(value) and len(value) <= 200 and not (
        re.search(r'[<>:"/\\|?*\x00-\x1f]', value) or value.endswith((".", " "))
        or value in (".", "..") or re.fullmatch(
            r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", value))


def files_under(root: Path) -> list[Path]:
    """List regular files deterministically, rejecting links and junctions."""
    root = Path(os.path.abspath(os.fspath(root)))
    walk_root = os.fspath(root)
    if os.name == "nt" and not walk_root.startswith("\\\\?\\"):
        walk_root = ("\\\\?\\UNC\\" + walk_root[2:] if walk_root.startswith("\\\\")
                     else "\\\\?\\" + walk_root)
    paths = []

    def fail(error: OSError) -> None:
        # os.walk otherwise hides unreadable/deep directories and can turn a
        # partial inventory into a self-consistent but incomplete release.
        raise error

    for current, directories, files in os.walk(
            walk_root, followlinks=False, onerror=fail):
        for name in directories + files:
            logical_current = current[4:] if current.startswith("\\\\?\\") else current
            path = Path(logical_current) / name
            info = os.lstat(os.fspath(path) if os.name != "nt" or os.fspath(path).startswith("\\\\?\\")
                            else "\\\\?\\" + os.fspath(path))
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise BackendError("E_IO", "基座或附件包含链接", {"path": str(path)})
            if stat.S_ISREG(info.st_mode):
                paths.append(path)
    return sorted(paths, key=lambda path: path.relative_to(root).as_posix())
