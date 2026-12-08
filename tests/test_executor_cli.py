"""ZIP boundary and a repeatable console smoke run without frontend changes."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import zipfile

import pytest

from builder.executor import ExecutorError
from builder.executor.package import extract_package


DEMO = Path(__file__).parent / "demo/orders/OneShot-standard-T-20261029-001.zip"


def test_demo_cli_keeps_report_and_source_removes_owned_install(tmp_path: Path) -> None:
    result = subprocess.run([sys.executable, "-B", "-m", "builder.executor", "--package", str(DEMO),
                             "--run-dir", str(tmp_path / "runs"), "--output-dir", str(tmp_path / "reports"),
                             "--answer", "继续"], capture_output=True, encoding="utf-8", timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert data["state"] == "done" and data["rounds"] == 4
    assert Path(data["reportPath"]).is_file() and DEMO.is_file()
    assert not list((tmp_path / "runs").rglob("install"))
    assert not list((tmp_path / "runs").rglob("work"))


@pytest.mark.parametrize("entry", ["../outside.txt", "OneShot/../../outside.txt", "C:/oops.txt",
                                    "OneShot/CON", "OneShot/file:ads", "Other/file.txt"])
def test_zip_rejects_unsafe_paths(tmp_path: Path, entry: str) -> None:
    source, container = tmp_path / "bad.zip", tmp_path / "install"
    container.mkdir()
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr(entry, b"bad")
    with pytest.raises(ExecutorError) as exc:
        extract_package(source, container)
    assert exc.value.code == "E_PACK_INVALID" and not (tmp_path / "outside.txt").exists()


def test_zip_rejects_links_and_case_collisions(tmp_path: Path) -> None:
    container = tmp_path / "install"
    container.mkdir()
    for mode in ("link", "collision"):
        source = tmp_path / (mode + ".zip")
        with zipfile.ZipFile(source, "w") as archive:
            if mode == "link":
                info = zipfile.ZipInfo("OneShot/link")
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
                archive.writestr(info, "../../outside")
            else:
                archive.writestr("OneShot/Config/file", b"one")
                archive.writestr("OneShot/config/FILE", b"two")
        with pytest.raises(ExecutorError) as exc:
            extract_package(source, container)
        assert exc.value.code == "E_PACK_INVALID"


def test_invalid_zip_cli_still_reports_and_preserves_scene(tmp_path: Path) -> None:
    source = tmp_path / "broken.zip"
    source.write_bytes(b"not a zip")
    result = subprocess.run([sys.executable, "-B", "-m", "builder.executor", "--package", str(source),
        "--run-dir", str(tmp_path / "runs"), "--output-dir", str(tmp_path / "reports"), "--answer", "yes"],
        capture_output=True, encoding="utf-8", timeout=15)
    assert result.returncode == 1, result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert data["reason"] == "E_PACK_INVALID" and Path(data["reportPath"]).is_file()
    assert source.read_bytes() == b"not a zip" and list((tmp_path / "runs").rglob("install"))


@pytest.mark.parametrize("raw", [
    b'{"taskId":"T-20261101-001","nested":' + b'[' * 2000 + b'0' + b']' * 2000 + b'}',
    b'{"taskId":"T-20261101-001","taskId":"T-20261101-002"}',
    b'{"taskId":"T-20261101-001","value":NaN}',
    b'{"taskId":"T-20261101-001","value":"\xff"}',
])
def test_invalid_task_preview_cli_reports_without_traceback(tmp_path: Path, raw: bytes) -> None:
    container = tmp_path / "source"
    container.mkdir()
    package = extract_package(DEMO, container)
    task_file = package / "config" / "task.pack.json"
    task_file.write_bytes(raw)
    result = subprocess.run([sys.executable, "-B", "-m", "builder.executor", "--package", str(package),
        "--run-dir", str(tmp_path / "runs"), "--output-dir", str(tmp_path / "reports"), "--answer", "yes"],
        capture_output=True, encoding="utf-8", timeout=15)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Traceback" not in result.stderr and "RecursionError" not in result.stderr
    data = json.loads(result.stdout)
    assert data["state"] == "failed" and data["reason"] in {"E_PACK_INVALID", "E_PACK_TAMPERED"}
    report = Path(data["reportPath"])
    assert report.name.startswith("OneShot-report-invalid-") and report.is_file()
    assert data["cleanup"]["preserveScene"] and task_file.read_bytes() == raw
    with zipfile.ZipFile(report) as archive:
        assert "task.pack" not in archive.namelist()


def test_task_preview_limits_read_before_json_parse(tmp_path: Path) -> None:
    from builder.executor.__main__ import _preview_task_id

    (tmp_path / "config").mkdir()
    task_file = tmp_path / "config" / "task.pack.json"
    task_file.write_bytes(b'{"taskId":"T-20261101-001","note":"' + b'x' * (4 * 1024 * 1024) + b'"}')
    assert _preview_task_id(tmp_path) is None
    task_file.write_bytes(b'{"taskId":"T-20261101-001"}')
    assert _preview_task_id(tmp_path) == "T-20261101-001"
    task_file.write_text(json.dumps({"taskId": "T-20261101-001", "note": '\\"' + '[' * 100}), encoding="utf-8")
    assert _preview_task_id(tmp_path) == "T-20261101-001"


@pytest.mark.parametrize("prefix", [b"", "已核对，继续完成\n".encode("cp936")])
def test_redirected_answers_are_strict_utf8_and_bad_line_can_be_retried(tmp_path: Path, prefix: bytes) -> None:
    answer = "已核对中文和 emoji 😀，继续完成"
    result = subprocess.run([sys.executable, "-B", "-m", "builder.executor", "--package", str(DEMO),
        "--run-dir", str(tmp_path / "runs"), "--output-dir", str(tmp_path / "reports")],
        input=prefix + (answer + "\n").encode("utf-8"), capture_output=True, timeout=15,
        env={**os.environ, "PYTHONIOENCODING": "cp936:surrogateescape"})
    stdout, stderr = result.stdout.decode("utf-8"), result.stderr.decode("utf-8")
    assert result.returncode == 0, stdout + stderr
    data = json.loads(stdout[stdout.index("{"):])
    assert data["state"] == "done" and data["reportError"] is None
    assert ("[E_ANSWER]" in stderr) == bool(prefix)
    assert "Traceback" not in stderr
    with zipfile.ZipFile(data["reportPath"]) as archive:
        events = [json.loads(line) for line in archive.read("data/session.jsonl").splitlines()]
        answers = [event["data"]["text"] for event in events if event["kind"] == "answer"]
        assert answers == [answer]
        for name in archive.namelist():
            if name != "task.pack":
                archive.read(name).decode("utf-8", errors="strict")


@pytest.mark.parametrize("raw", [b"", b"\xae\n"])
def test_stdin_eof_cancels_without_answer_and_still_keeps_report(tmp_path: Path, raw: bytes) -> None:
    result = subprocess.run([sys.executable, "-B", "-m", "builder.executor", "--package", str(DEMO),
        "--run-dir", str(tmp_path / "runs"), "--output-dir", str(tmp_path / "reports")],
        input=raw, capture_output=True, timeout=15)
    stdout, stderr = result.stdout.decode("utf-8"), result.stderr.decode("utf-8")
    assert result.returncode == 1 and ("[E_ANSWER]" in stderr) == bool(raw) and "Traceback" not in stderr
    data = json.loads(stdout[stdout.index("{"):])
    assert data["state"] == "cancelled" and data["reason"] == "USER_CANCELLED" and data["reportError"] is None
    assert Path(data["reportPath"]).is_file() and data["cleanup"]["preserveScene"]
    assert Path(data["cleanup"]["workDirectory"]).is_dir()
    assert Path(data["cleanup"]["installDirectory"]).is_dir()
    with zipfile.ZipFile(data["reportPath"]) as archive:
        events = [json.loads(line) for line in archive.read("data/session.jsonl").splitlines()]
        assert any(event["kind"] == "question" for event in events)
        assert not any(event["kind"] == "answer" for event in events)
        assert json.loads(archive.read("data/evidence.json"))["rounds"] == data["rounds"] == 3
        assert json.loads(archive.read("data/session.json"))["rounds"] == data["rounds"]


def test_console_read_failure_stops_session_and_preserves_its_report(tmp_path: Path, monkeypatch, capsys) -> None:
    import threading
    from builder.executor import __main__ as cli

    def broken_input(prompt: str) -> str:
        raise OSError("closed input handle")

    monkeypatch.setattr(cli, "_read_answer", broken_input)
    assert cli.main(["--package", str(DEMO), "--run-dir", str(tmp_path / "runs"),
                     "--output-dir", str(tmp_path / "reports")]) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["state"] == "cancelled" and data["consoleError"]["type"] == "OSError"
    assert data["reportError"] is None and Path(data["reportPath"]).is_file()
    assert not any(thread.name in {"oneshot-session", "oneshot-deadline"} for thread in threading.enumerate())
