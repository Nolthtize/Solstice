"""UTF-8 JSON Lines transport for the native desktop shell; no CLR or GUI imports."""
from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import json
from pathlib import Path
import sys
from typing import TextIO

from .api import Api
from .common import BackendError, STATE, error_dict

METHODS = frozenset({
    "bootstrap", "validate", "build", "status", "cancel", "orders", "reveal",
    "openFolder", "pickFile", "pickFolder", "bases", "refreshBases",
    "getSettings", "saveSettings", "listModels",
})
MAX_LINE = 1024 * 1024


def dispatch(api: Api, request: object) -> dict:
    """Validate the transport envelope before calling an explicitly allowed API."""
    request_id = None
    try:
        if not isinstance(request, dict):
            raise BackendError("E_SCHEMA", "桥接请求必须是对象")
        candidate = request.get("id")
        if type(candidate) not in (int, str) or (isinstance(candidate, str) and not 0 < len(candidate) <= 128):
            raise BackendError("E_SCHEMA", "桥接请求编号无效")
        request_id = candidate
        method, args = request.get("method"), request.get("args", [])
        if not isinstance(method, str) or method not in METHODS:
            raise BackendError("E_SCHEMA", "未知接口方法")
        if not isinstance(args, list):
            raise BackendError("E_SCHEMA", "桥接参数必须是数组")
        return {"id": request_id, "result": getattr(api, method)(*args)}
    except Exception as exc:
        # Only schema/transport errors arrive here. API errors redact secrets
        # within Api's envelope decorator; request bodies are never logged.
        return {"id": request_id, "result": {"ok": False, "error": error_dict(exc)}}


def serve(api: Api, incoming: TextIO, outgoing: TextIO, errors: TextIO) -> None:
    """Keep stdout protocol-only and shut down all builds when stdin closes."""
    try:
        while line := incoming.readline(MAX_LINE + 1):
            if len(line) > MAX_LINE:
                while line and not line.endswith("\n"):
                    line = incoming.readline(MAX_LINE + 1)
                response = {"id": None, "result": {"ok": False, "error": {
                    "code": "E_SCHEMA", "message": "桥接请求过大", "detail": {}}}}
            else:
                try:
                    request = json.loads(line)
                except (ValueError, RecursionError):
                    response = {"id": None, "result": {"ok": False, "error": {
                        "code": "E_SCHEMA", "message": "桥接请求不是合法 JSON", "detail": {}}}}
                else:
                    with redirect_stdout(errors):
                        response = dispatch(api, request)
            outgoing.write(json.dumps(response, ensure_ascii=False, allow_nan=False) + "\n")
            outgoing.flush()
    finally:
        with redirect_stdout(errors):
            api._service.builds.shutdown()


def main(argv: list[str] | None = None) -> int:
    """Run the native-shell transport using the bundled Python interpreter."""
    parser = argparse.ArgumentParser(description="OneShot native shell backend")
    parser.add_argument("--state-dir", type=Path, default=STATE)
    args = parser.parse_args(argv)
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="strict")
    try:
        serve(Api(args.state_dir), sys.stdin, sys.stdout, sys.stderr)
        return 0
    except BrokenPipeError:
        return 0
    except Exception as exc:
        # Do not put exception messages or tracebacks on stderr: they may
        # include arguments from third-party code or user-provided data.
        print("OneShot backend stopped: " + type(exc).__name__, file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
