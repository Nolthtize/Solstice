"""Windows long-path spelling for I/O without changing logical task paths.

These functions do not grant access, resolve links, or validate ownership.
Callers keep their existing path, link, and ownership checks.
"""
from __future__ import annotations

import os
from pathlib import Path


def io_path(path: Path | str) -> Path:
    """Return an absolute extended Windows path for filesystem operations.

    Use the returned spelling only at the I/O boundary. In particular, do not
    put its prefix into session paths, reports, or comparisons of ownership.
    abspath is lexical: junctions and symlinks remain visible to lstat checks.
    """
    result = Path(path)
    if os.name != "nt":
        return result
    value = os.fspath(result)
    if value.startswith("\\\\?\\"):
        return result
    absolute = os.path.abspath(value)
    if absolute.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + absolute[2:])
    return Path("\\\\?\\" + absolute)


def logical_path(path: Path | str) -> Path:
    """Remove only the extended I/O spelling; perform no filesystem lookup."""
    value = os.fspath(path)
    if os.name == "nt":
        if value[:8].casefold() == "\\\\?\\unc\\":
            value = "\\\\" + value[8:]
        elif value.startswith("\\\\?\\"):
            value = value[4:]
    return Path(value)
