"""Best-effort, credential-redacted JSON evidence when ZIP reporting fails."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile


def save_diagnostics(report_path: Path, payload: dict, *, fallback_directory: Path | None = None) -> Path:
    """Save already-redacted data to a new file; never replace an older report.

    ASCII JSON escapes keep even malformed external Unicode reversible. Try the
    requested report directory first, then the caller-owned session directory.
    Both destinations may fail (for example on a full disk); callers must still
    release their session waiters and describe that failure.
    """
    raw = (json.dumps(payload, ensure_ascii=True, sort_keys=True, indent=2,
                      allow_nan=False) + "\n").encode("ascii")
    directories = [Path(report_path).parent]
    if fallback_directory is not None and Path(fallback_directory) not in directories:
        directories.append(Path(fallback_directory))
    last_error: OSError | None = None
    for directory in directories:
        temporary = None
        try:
            directory.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(dir=directory,
                prefix=Path(report_path).stem + ".diagnostics-", suffix=".json")
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            return Path(temporary)
        except OSError as exc:
            last_error = exc
            if temporary is not None:
                try:
                    Path(temporary).unlink(missing_ok=True)
                except OSError:
                    pass
    assert last_error is not None
    raise last_error
