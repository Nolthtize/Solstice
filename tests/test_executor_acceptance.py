"""Acceptance package provenance and real-engine CLI gates; no desktop input."""
import json
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest

from builder.executor import ExecutorError, TaskLoader
from builder.executor.acceptance import build_acceptance
from builder.executor.package import extract_package
from conftest import build_done


DEMO = Path(__file__).parent / "demo/orders/OneShot-standard-T-20261029-001.zip"


def test_signed_notepad_package_uses_only_model_from_verified_source(tmp_path: Path, api, draft: dict) -> None:
    draft["model"]["baseUrl"] = "https://acceptance-model.invalid/v1"
    status = build_done(api, draft)
    source = Path(status["result"]["zipPath"])
    before = source.read_bytes()
    # Test fixture deliberately has synthetic credentials. Real setup never
    # borrows any task instruction/attachments from the model source.
    result = build_acceptance(tmp_path / "acceptance", model_package=source)
    assert source.read_bytes() == before and result["liveModelConfigured"]
    assert draft["model"]["apiKey"] not in json.dumps(result)
    with zipfile.ZipFile(result["package"]) as archive:
        assert not any(name.endswith(".exe") or "payload" in name for name in archive.namelist())
        task = json.loads(archive.read("OneShot/config/task.pack.json"))
        assert result["marker"] in task["goal"]["objective"] and "ask_tool" in task["goal"]["objective"]
        assert task["edition"] == "lite" and task["allow"] == {"computerUse": True, "systemWrite": False, "irreversible": False}
        assert task["model"]["baseUrl"] == "https://acceptance-model.invalid/v1"
        assert "Test headless packaging" not in archive.read("OneShot/config/task.pack.json").decode()
        assert archive.read("OneShot/config/model.key") == draft["model"]["apiKey"].encode()
    container = tmp_path / "check"
    container.mkdir()
    root = extract_package(Path(result["package"]), container)
    loaded = TaskLoader(capabilities=("computer_ui",), edition="lite").load(root)
    assert loaded.task["taskId"] == result["taskId"] and loaded.task["goal"]["maxRounds"] == 12
    assert not (tmp_path / "acceptance/OneShot").exists()
    assert not list(tmp_path.glob("oneshot-model-source-*"))


def test_no_model_source_is_explicitly_non_live_and_limits_are_signed(tmp_path: Path) -> None:
    result = build_acceptance(tmp_path / "placeholder", max_rounds=1)
    assert not result["liveModelConfigured"] and result["maxRounds"] == 1
    with zipfile.ZipFile(result["package"]) as archive:
        task = json.loads(archive.read("OneShot/config/task.pack.json"))
        assert task["goal"]["maxRounds"] == 1 and task["model"]["baseUrl"] == "https://example.invalid/v1"
    with pytest.raises(ExecutorError):
        build_acceptance(tmp_path / "placeholder")


def test_invalid_model_source_rejected_without_acceptance_package(tmp_path: Path) -> None:
    container = tmp_path / "source"
    container.mkdir()
    root = extract_package(DEMO, container)
    (root / "config/signature.bin").write_bytes(b"invalid")
    with pytest.raises(ExecutorError) as error:
        build_acceptance(tmp_path / "output", model_package=root)
    assert error.value.code == "E_PACK_UNTRUSTED" and not (tmp_path / "output").exists()


def test_windows_use_cli_missing_environment_fails_safely_and_reports(tmp_path: Path) -> None:
    result = subprocess.run([sys.executable, "-B", "-m", "builder.executor", "--package", str(DEMO),
        "--engine", "windows-use", "--engine-python", str(tmp_path / "missing/python.exe"),
        "--output-dir", str(tmp_path / "reports"), "--run-dir", str(tmp_path / "runs")],
        capture_output=True, encoding="utf-8", timeout=15)
    assert result.returncode == 1, result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert data["reason"] == "E_ENGINE_DEPENDENCY" and Path(data["reportPath"]).is_file()
    assert "Traceback" not in result.stderr


def test_windows_use_rejects_standard_task_before_launching_worker(tmp_path: Path) -> None:
    result = subprocess.run([sys.executable, "-B", "-m", "builder.executor", "--package", str(DEMO),
        "--engine", "windows-use", "--engine-python", sys.executable,
        "--output-dir", str(tmp_path / "reports"), "--run-dir", str(tmp_path / "runs")],
        capture_output=True, encoding="utf-8", timeout=15)
    assert result.returncode == 1, result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert data["reason"] == "E_CAPABILITY" and data["rounds"] == 0


def test_workspace_smoke_task_never_grants_desktop_permission(tmp_path: Path) -> None:
    result = build_acceptance(tmp_path / "workspace", mode="workspace")
    with zipfile.ZipFile(result["package"]) as archive:
        task = json.loads(archive.read("OneShot/config/task.pack.json"))
    assert task["allow"]["computerUse"] is False
    assert "acceptance.txt" in task["goal"]["objective"] and result["mode"] == "workspace"


@pytest.mark.parametrize("mode", ["workspace", "notepad"])
def test_dsh_acceptance_names_actual_tools_and_standard_edition(tmp_path: Path, mode: str) -> None:
    result = build_acceptance(tmp_path / mode, engine="dsh", mode=mode, ask_user=True)
    with zipfile.ZipFile(result["package"]) as archive:
        task = json.loads(archive.read("OneShot/config/task.pack.json"))
    assert task["edition"] == "standard" and result["engine"] == "dsh"
    assert task["allow"]["computerUse"] is (mode == "notepad")
    assert "finish_goal" in task["goal"]["objective"] and "ask_tool" not in task["goal"]["objective"]
    assert "workspace_file_tool" not in task["goal"]["objective"]
    if mode == "notepad":
        assert "notepad_document" in task["goal"]["objective"]
    else:
        assert "workspace_file" in task["goal"]["objective"] and "ask" in task["goal"]["objective"]
    container = tmp_path / "check"
    container.mkdir()
    root = extract_package(Path(result["package"]), container)
    assert TaskLoader(capabilities=("computer_ui",), edition="standard").load(root).task == task


def test_frozen_cli_selects_bundled_worker_without_developer_python(tmp_path: Path, monkeypatch, capsys) -> None:
    from builder.executor import FakeEngine
    from builder.executor.__main__ import main
    from builder.executor.adapters import windows_use

    metadata = build_acceptance(tmp_path / "acceptance", mode="workspace")
    executable = tmp_path / "portable/OneShotExecutor.exe"
    worker = executable.parent / "worker/OneShotWindowsUseWorker.exe"
    worker.parent.mkdir(parents=True)
    worker.write_bytes(b"unit placeholder, never executed")
    for name in ("vcruntime140.dll", "vcruntime140_1.dll", "vc-runtime.json"):
        (worker.parent / name).write_bytes(b"unit placeholder, never executed")
    selected = []
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))
    monkeypatch.setattr(windows_use, "WindowsUseEngine", lambda **kwargs: selected.append(kwargs) or FakeEngine())
    code = main(["--engine", "windows-use", "--package", metadata["package"], "--answer", "yes",
                 "--output-dir", str(tmp_path / "reports"), "--run-dir", str(tmp_path / "runs")])
    assert code == 0 and json.loads(capsys.readouterr().out)["state"] == "done"
    assert selected == [{"worker_command": (str(worker),)}]


def test_frozen_cli_missing_worker_returns_dependency_report(tmp_path: Path, monkeypatch, capsys) -> None:
    from builder.executor.__main__ import main

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "portable/OneShotExecutor.exe"))
    code = main(["--engine", "windows-use", "--package", str(DEMO),
                 "--output-dir", str(tmp_path / "reports"), "--run-dir", str(tmp_path / "runs")])
    result = json.loads(capsys.readouterr().out)
    assert code == 1 and result["reason"] == "E_ENGINE_DEPENDENCY"
    assert Path(result["reportPath"]).is_file()


def test_dsh_cli_missing_runtime_fails_with_report(tmp_path: Path) -> None:
    result = subprocess.run([sys.executable, "-B", "-m", "builder.executor", "--package", str(DEMO),
        "--engine", "dsh", "--engine-node", sys.executable, "--dsh-runtime", str(tmp_path / "missing"),
        "--output-dir", str(tmp_path / "reports"), "--run-dir", str(tmp_path / "runs")],
        capture_output=True, encoding="utf-8", timeout=15)
    data = json.loads(result.stdout)
    assert result.returncode == 1 and data["reason"] == "E_ENGINE_DEPENDENCY"
    assert Path(data["reportPath"]).is_file() and "Traceback" not in result.stderr
