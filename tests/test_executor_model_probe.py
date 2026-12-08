"""Model probes use only a verified package and redact provider failures."""
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError

import pytest

from builder.executor import ExecutorError
from builder.executor.acceptance import build_acceptance
from builder.executor.model_probe import probe


class Response:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def read(self, limit):
        return b'{"choices":[{"message":{"content":"OK"}}]}'


def test_probe_fixed_request_uses_task_endpoint_without_goal_or_desktop(tmp_path: Path, monkeypatch) -> None:
    package = build_acceptance(tmp_path / "acceptance")
    captured = []

    class Opener:
        def open(self, request, timeout):
            captured.append(request)
            return Response()

    monkeypatch.setattr("urllib.request.build_opener", lambda handler: Opener())
    result = probe(Path(package["package"]))
    request = captured[0]
    assert request.full_url == "https://example.invalid/v1/chat/completions"
    assert request.get_header("Authorization") == "Bearer TEST-ONLY-NO-LIVE-MODEL"
    assert "Reply with OK." in request.data.decode() and "记事本" not in request.data.decode()
    assert result["passed"] and result["desktopAccessed"] is False
    assert "TEST-ONLY-NO-LIVE-MODEL" not in str(result)


def test_probe_provider_error_redacts_credentials(tmp_path: Path, monkeypatch) -> None:
    package = build_acceptance(tmp_path / "acceptance")

    class Opener:
        def open(self, request, timeout):
            raise HTTPError(request.full_url, 401, "unauthorized", {}, BytesIO(b'error TEST-ONLY-NO-LIVE-MODEL'))

    monkeypatch.setattr("urllib.request.build_opener", lambda handler: Opener())
    result = probe(Path(package["package"]))
    assert not result["passed"] and result["httpStatus"] == 401
    assert "TEST-ONLY-NO-LIVE-MODEL" not in str(result) and "body omitted" in result["error"]


def test_probe_never_requests_model_before_successful_validation(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "bad"
    (root / "config").mkdir(parents=True)
    (root / "config/task.pack.json").write_bytes(b"{")
    calls = []
    monkeypatch.setattr("urllib.request.build_opener", lambda *args: calls.append(args))
    with pytest.raises(ExecutorError):
        probe(root)
    assert not calls


def test_deep_provider_json_is_structured_failure(tmp_path: Path, monkeypatch) -> None:
    package = build_acceptance(tmp_path / "acceptance")

    class DeepResponse(Response):
        def read(self, limit):
            return b'[' * 2000 + b'0' + b']' * 2000

    class Opener:
        def open(self, request, timeout):
            return DeepResponse()

    monkeypatch.setattr("urllib.request.build_opener", lambda handler: Opener())
    result = probe(Path(package["package"]))
    assert not result["passed"] and result["errorType"] in {"RecursionError", "ValueError"}
