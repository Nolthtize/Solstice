"""E1 report contents, untrusted text escaping, and atomic failure behavior."""
from copy import deepcopy
import json
from pathlib import Path
import zipfile

import pytest

from builder.executor.report import ReportWriter


def report_values() -> dict:
    return {
        "task_bytes": b'{ "taskId": "T-20261031-001", "specVersion": 1 }\r\n',
        "session": {"taskId": "T-20261031-001", "state": "done", "reason": None,
            "startedAt": "2026-10-31T10:00:00+08:00", "finishedAt": "2026-10-31T10:01:00+08:00",
            "rounds": 4, "summary": "执行完成", "cleanup": {"work_removed": True},
            "environment": {"platform": "Windows"}, "warnings": []},
        "actions": [{"kind": "tool", "tool": "fake", "result": "已完成"}],
        "events": [{"kind": "state", "state": "running"}, {"kind": "state", "state": "done"}],
        "evidence": {"engine": "FakeEngine"},
    }


def test_report_contents_and_original_task(tmp_path: Path) -> None:
    values = report_values()
    original = deepcopy(values)
    report = ReportWriter().write(tmp_path / "报告.zip", **values)
    with zipfile.ZipFile(report) as archive:
        expected = {"index.html", "summary.md", "data/actions.json", "data/session.jsonl",
                    "data/events.csv", "shots/", "task.pack"}
        assert expected <= set(archive.namelist())
        assert archive.read("task.pack") == values["task_bytes"]
        assert json.loads(archive.read("data/actions.json")) == values["actions"]
        assert list(map(json.loads, archive.read("data/session.jsonl").splitlines())) == values["events"]
        assert "执行完成" in archive.read("index.html").decode("utf-8")
        assert "Windows" in archive.read("summary.md").decode("utf-8")
        assert "未采集 Windows 系统事件日志" in archive.read("summary.md").decode("utf-8")
        assert len(archive.read("data/events.csv").splitlines()) == 1
        assert not any("model.key" in name or "restore.ps1" in name for name in archive.namelist())
    assert values == original


def test_html_escapes_task_and_engine_text_without_copying_paths(tmp_path: Path) -> None:
    values = report_values()
    payload = '<script>alert("task")</script>'
    values["session"]["summary"] = payload
    values["actions"][0]["result"] = '<img src=x onerror="run()">'
    values["evidence"] = {"screenshot": str(tmp_path / "private.png")}
    (tmp_path / "private.png").write_bytes(b"private-file-content")
    report = ReportWriter().write(tmp_path / "report.zip", **values)
    with zipfile.ZipFile(report) as archive:
        html = archive.read("index.html").decode("utf-8")
        assert "<script>" not in html and "<img " not in html
        assert "&lt;script&gt;" in html and "&lt;img src=" in html
        assert not any("private.png" in name for name in archive.namelist())
        assert all(b"private-file-content" not in archive.read(name) for name in archive.namelist())


def test_markdown_keeps_multiline_untrusted_fields_literal(tmp_path: Path) -> None:
    values = report_values()
    payload = '<script>alert("task")</script>\n\n[click](javascript:run())\n```\n# injected'
    values["session"]["summary"] = payload
    values["session"]["reason"] = payload
    report = ReportWriter().write(tmp_path / "report.zip", **values)
    with zipfile.ZipFile(report) as archive:
        summary = archive.read("summary.md").decode("utf-8")
    for line in summary.splitlines():
        if any(marker in line for marker in ("<script>", "javascript:", "```", "# injected")):
            assert line.startswith("    ")
    assert "执行完成" not in summary


def test_atomic_failure_keeps_existing_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    destination = tmp_path / "report.zip"
    destination.write_bytes(b"previous-report")
    original = zipfile.ZipFile.writestr

    def fail(self: zipfile.ZipFile, name: object, value: object, *args: object, **kwargs: object) -> None:
        if name == "summary.md":
            raise OSError("disk is full")
        original(self, name, value, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "writestr", fail)
    with pytest.raises(OSError, match="disk is full"):
        ReportWriter().write(destination, **report_values())
    assert destination.read_bytes() == b"previous-report"
    assert list(tmp_path.glob("*.partial")) == []


def test_atomic_replace_failure_keeps_existing_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    destination = tmp_path / "report.zip"
    destination.write_bytes(b"previous-report")

    def fail(*args: object, **kwargs: object) -> None:
        raise PermissionError("destination locked")

    monkeypatch.setattr("builder.executor.report.os.replace", fail)
    with pytest.raises(PermissionError, match="destination locked"):
        ReportWriter().write(destination, **report_values())
    assert destination.read_bytes() == b"previous-report"
    assert not list(tmp_path.glob("*.partial"))


def test_report_without_task_and_serialization_failure(tmp_path: Path) -> None:
    values = report_values()
    values["task_bytes"] = None
    values["session"]["state"] = "failed"
    values["session"]["reason"] = "E_PACK_INVALID"
    report = ReportWriter().write(tmp_path / "failed.zip", **values)
    with zipfile.ZipFile(report) as archive:
        assert "task.pack" not in archive.namelist()
        assert "E_PACK_INVALID" in archive.read("summary.md").decode("utf-8")
    values["actions"] = [{"bad": object()}]
    with pytest.raises(TypeError):
        ReportWriter().write(tmp_path / "invalid.zip", **values)
    assert not (tmp_path / "invalid.zip").exists()
    assert not list(tmp_path.glob("*.partial"))


def test_real_engine_report_does_not_claim_fake_replay(tmp_path: Path) -> None:
    values = report_values()
    values["evidence"] = {"engine": "windows-use", "version": "0.8.1", "simulated": False}
    report = ReportWriter().write(tmp_path / "real-report.zip", **values)
    with zipfile.ZipFile(report) as archive:
        for name in ("index.html", "summary.md"):
            content = archive.read(name).decode("utf-8")
            assert "本次使用真实引擎" in content and "E1 使用假引擎" not in content
            assert "未采集 Windows 系统事件日志或实际截图" in content


def test_readable_report_does_not_repeat_native_events_but_raw_records_are_complete(tmp_path: Path) -> None:
    values = report_values()
    payload = "native-payload-" + "x" * 40000
    native = [{"seq": 9, "kind": "tool/result", "data": {"content": payload}}]
    data = {"name": "dsh.round", "summary": "已读回中文", "engineEvents": native,
            "goal": {"id": "goal1", "revision": 2, "phase": "complete", "objective": "task goal"}}
    values["actions"] = [{"round": 1, "kind": "done", "data": data}]
    values["events"] = [{"seq": 1, "kind": "done", "data": data}]
    values["evidence"] = {"engine": "dsh", "simulated": False, "events": native}
    original = deepcopy(values)
    destination = ReportWriter().write(tmp_path / "compact.zip", **values)
    with zipfile.ZipFile(destination) as archive:
        for name in ("index.html", "summary.md"):
            text = archive.read(name).decode("utf-8")
            assert payload not in text and "已读回中文" in text and "complete" in text
            assert "data/actions.json" in text and "data/evidence.json" in text and "data/session.jsonl" in text
            assert len(text.encode("utf-8")) < 15000
        assert json.loads(archive.read("data/actions.json")) == values["actions"]
        assert json.loads(archive.read("data/evidence.json")) == values["evidence"]
        assert list(map(json.loads, archive.read("data/session.jsonl").splitlines())) == values["events"]
    assert values == original


def test_report_keeps_surrogate_diagnostics_and_question_answers_without_losing_archive(tmp_path: Path) -> None:
    values = report_values()
    # A legacy pipe decoded with surrogateescape can put these values in an
    # answer, its event, and a subsequent worker error. Keep the raw distinction
    # between an isolated surrogate and a literal backslash-u sequence.
    text = "中文-\udcae-\ud800-😀-literal\\udcae"
    values["session"].update({"taskId": "T-20261031-001-\udcae", "state": "failed",
                              "reason": "E_ENGINE", "summary": text,
                              "error": {"message": text}, "warnings": [text]})
    values["session"]["environment"]["\udcff"] = text
    values["actions"] = [{"kind": "question", "data": {"question": text, "answer": text}}]
    values["events"] = [{"kind": "answer", "data": {"text": text}},
                        {"kind": "outcome", "data": {"error": text}}]
    values["evidence"] = {"engine": "windows-use", "simulated": False,
                          "workerDiagnostics": {"stderr": text}, "\udc80": text}
    task = {"taskId": "T-20261031-001", "goal": {"objective": text}}
    values["task_bytes"] = (json.dumps(task, ensure_ascii=True) + "\r\n").encode("ascii")
    original = deepcopy(values)

    report = ReportWriter().write(tmp_path / "failure.zip", **values)
    with zipfile.ZipFile(report) as archive:
        # Every textual entry is strict UTF-8, while data consumers can recover
        # the original code points and the signed metadata bytes stay exact.
        contents = {name: archive.read(name).decode("utf-8") for name in archive.namelist()
                    if not name.endswith("/")}
        assert json.loads(contents["data/session.json"]) == values["session"]
        assert json.loads(contents["data/actions.json"]) == values["actions"]
        assert list(map(json.loads, contents["data/session.jsonl"].splitlines())) == values["events"]
        assert json.loads(contents["data/evidence.json"]) == values["evidence"]
        assert archive.read("task.pack") == values["task_bytes"]
        assert json.loads(contents["task.pack"]) == task
        for name in ("index.html", "summary.md"):
            assert "中文-\\udcae-\\ud800-😀-literal\\udcae" in contents[name]
            assert "\\udcff" in contents[name] and "\\udc80" in contents[name]
            assert "E_ENGINE" in contents[name]
            assert "�" not in contents[name]
    assert values == original
    assert not list(tmp_path.glob("*.partial"))
