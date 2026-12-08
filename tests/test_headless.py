"""Exercise the same headless entry function used by python -m."""
from pathlib import Path
import json

import pytest

from builder.backend.api import Api
from builder.backend.common import atomic_json
from builder.backend.main import main
from builder.backend.pack import verify_zip


def test_headless(api: Api, draft: dict, tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    """The no-UI entry emits a verified ZIP and writes stable metadata back to Draft."""
    sample = tmp_path / "sample.json"
    atomic_json(sample, draft)
    args = ["--headless", "--draft", str(sample), "--out", str(tmp_path / "cli-orders"),
            "--state-dir", str(api._service.state_dir)]
    assert main(args) == 0
    first = json.loads(capsys.readouterr().out)
    verify_zip(Path(first["data"]["zipPath"]))
    normalized = json.loads(sample.read_text(encoding="utf-8"))
    assert normalized["taskId"].startswith("T-") and normalized["createdAt"]
    assert main(args) == 0
    second = json.loads(capsys.readouterr().out)
    assert first["data"]["sha256"] == second["data"]["sha256"]


def test_headless_bad_json(tmp_path: Path, capsys: pytest.CaptureFixture, vault: dict) -> None:
    """Malformed input fails with an envelope and a nonzero exit code."""
    sample = tmp_path / "bad.json"
    sample.write_text("{invalid", encoding="utf-8")
    assert main(["--headless", "--draft", str(sample), "--state-dir", str(tmp_path / "state")]) == 1
    response = json.loads(capsys.readouterr().out)
    assert not response["ok"] and response["error"]["code"] == "E_SCHEMA"


def test_desktop_entry_uses_native_shell(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    """The Python desktop command delegates to C#, without importing pywebview."""
    from types import SimpleNamespace
    from builder.backend import main as desktop

    calls = []

    def launch(command: list[str], **kwargs: object) -> SimpleNamespace:
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(desktop.subprocess, "run", launch)
    assert main(["--state-dir", str(api._service.state_dir)]) == 0
    assert Path(calls[0][0][0]).name == "OneShotShell.exe"
    assert calls[0][0][1:] == ["--state-dir", str(api._service.state_dir.absolute())]
