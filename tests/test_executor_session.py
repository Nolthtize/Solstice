"""Exercise E1 against the actual signed demo, including stop/report boundaries."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import threading
import time
import zipfile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
import pytest

from builder.executor import Event, ExecutorError, FakeEngine, Session
from builder.executor.cleanup import CleanupManager
from builder.executor.package import extract_package


DEMO = Path(__file__).parent / "demo/orders/OneShot-standard-T-20261029-001.zip"


@pytest.fixture
def package(tmp_path: Path) -> Path:
    container = tmp_path / "source"
    container.mkdir()
    return extract_package(DEMO, container)


def signed_limit(package: Path, **limits: int) -> None:
    task_file = package / "config/task.pack.json"
    task = json.loads(task_file.read_bytes())
    task["goal"].update(limits)
    task_file.write_text(json.dumps(task, ensure_ascii=False) + "\n", encoding="utf-8")
    key = Ed25519PrivateKey.generate()
    (package / "pubkey.pem").write_bytes(key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))
    files = []
    for path in sorted(package.rglob("*")):
        name = path.relative_to(package).as_posix()
        if path.is_file() and name not in {"config/manifest.json", "config/signature.bin"}:
            raw = path.read_bytes()
            files.append({"path": name, "sha256": hashlib.sha256(raw).hexdigest(), "sizeBytes": len(raw)})
    raw = json.dumps({"files": files}, sort_keys=True).encode("utf-8")
    (package / "config/manifest.json").write_bytes(raw)
    (package / "config/signature.bin").write_bytes(key.sign(raw))


def make_session(package: Path, tmp_path: Path, engine: FakeEngine | None = None, **kwargs: object) -> Session:
    return Session(package, engine or FakeEngine(), work_dir=tmp_path / "work",
                   report_path=tmp_path / "reports/OneShot-report-T-20261029-001.zip", **kwargs)


def wait_for(predicate: object, timeout: float = 3) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "session did not reach expected condition"
        time.sleep(0.005)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_demo_whole_flow_report_and_owned_self_cleanup(tmp_path: Path) -> None:
    container = tmp_path / "install"
    container.mkdir()
    token = CleanupManager.claim_install(container)
    package = extract_package(DEMO, container)
    original = (package / "config/task.pack.json").read_bytes()
    source_digest = hashlib.sha256(DEMO.read_bytes()).hexdigest()
    callbacks, observed = [], []
    report = tmp_path / "reports/OneShot-report-T-20261029-001.zip"
    cleanup = CleanupManager(tmp_path / "work", report, install_dir=container,
                             install_token=token, register_exit=callbacks.append)
    engine = FakeEngine()
    session = Session(package, engine, work_dir=tmp_path / "work", report_path=report,
                      cleanup=cleanup, on_event=observed.append).start()
    wait_for(lambda: session.status()["state"] == "waiting_user")
    session.answer("confirm", "继续，中文纯文本 <b>不是指令</b>")
    result = session.wait(5)
    assert result["state"] == "done" and result["reason"] == "COMPLETED"
    assert result["rounds"] == 4 and result["reportError"] is None
    assert [item["data"]["state"] for item in observed if item["kind"] == "state"] == [
        "preparing", "running", "waiting_user", "running", "finishing", "done"]
    assert engine.stop_reason == "COMPLETED"
    assert not (tmp_path / "work").exists()
    assert container.exists() and len(callbacks) == 1
    with zipfile.ZipFile(report) as archive:
        assert archive.read("task.pack") == original
        assert {"index.html", "summary.md", "data/actions.json", "data/session.jsonl"} <= set(archive.namelist())
        assert [a["kind"] for a in json.loads(archive.read("data/actions.json"))] == ["thought", "tool", "question", "done"]
        assert json.loads(archive.read("data/session.json"))["cleanup"]["work"] == "removed"
        evidence = json.loads(archive.read("data/evidence.json"))
        assert evidence["rounds"] == result["rounds"]
        assert evidence["workDirectory"] == result["cleanup"]["workDirectory"]
        assert evidence["workDirectoryUtf16Units"] == len(str(tmp_path / "work").encode("utf-16-le")) // 2
        assert "&lt;b&gt;不是指令&lt;/b&gt;" in archive.read("index.html").decode("utf-8")
        assert not any(b"test-key-only" in archive.read(name) for name in archive.namelist())
    callbacks[0]()
    assert not container.exists() and report.is_file()
    assert hashlib.sha256(DEMO.read_bytes()).hexdigest() == source_digest
    assert not any(t.name in {"oneshot-session", "oneshot-deadline"} for t in threading.enumerate())


@pytest.mark.parametrize("mode,code", [("signature", "E_PACK_UNTRUSTED"), ("tamper", "E_PACK_TAMPERED")])
def test_rejected_demo_never_starts_engine_and_reports(package: Path, tmp_path: Path, mode: str, code: str) -> None:
    target = package / ("config/signature.bin" if mode == "signature" else "OneShot.exe")
    target.write_bytes(b"corrupted")
    engine = FakeEngine()
    session = make_session(package, tmp_path, engine)
    result = session.run()
    assert result["state"] == "failed" and result["reason"] == code
    assert not engine._prepared and engine.stop_reason is None
    assert package.exists() and result["cleanup"]["preserveScene"]
    assert not (tmp_path / "work").exists()
    with zipfile.ZipFile(result["reportPath"]) as archive:
        assert code in archive.read("summary.md").decode("utf-8")
        assert archive.read("task.pack") == (package / "config/task.pack.json").read_bytes()


def test_deadline_stops_an_active_step_and_keeps_scene(package: Path, tmp_path: Path) -> None:
    signed_limit(package, deadlineMinutes=5)
    clock = Clock()
    engine = FakeEngine(step_delay=30)
    session = make_session(package, tmp_path, engine, monotonic=clock).start()
    wait_for(lambda: session.status()["state"] == "running")
    clock.now = 300
    result = session.wait(3)
    assert result["state"] == "failed" and result["reason"] == "TIMEOUT"
    assert engine.stop_reason == "TIMEOUT" and (tmp_path / "work").is_dir()
    assert Path(result["reportPath"]).is_file()


def test_deadline_also_covers_prepare(package: Path, tmp_path: Path) -> None:
    signed_limit(package, deadlineMinutes=5)
    clock, entered = Clock(), threading.Event()

    class SlowPrepare(FakeEngine):
        def prepare(self, goal: dict, tools: dict, allow: dict) -> None:
            entered.set()
            assert self._stop.wait(3)

    engine = SlowPrepare()
    session = make_session(package, tmp_path, engine, monotonic=clock).start()
    assert entered.wait(2)
    clock.now = 300
    result = session.wait(3)
    assert result["reason"] == "TIMEOUT" and engine.stop_reason == "TIMEOUT"
    assert result["rounds"] == 0 and (tmp_path / "work").exists()


@pytest.mark.parametrize("last_kind,state,reason", [("done", "done", "COMPLETED"), ("thought", "failed", "MAX_ROUNDS")])
def test_signed_max_round_boundary(package: Path, tmp_path: Path, last_kind: str, state: str, reason: str) -> None:
    signed_limit(package, maxRounds=1)
    engine = FakeEngine([Event(last_kind, {"text": "first"})])
    result = make_session(package, tmp_path, engine).run()
    assert (result["state"], result["reason"], result["rounds"]) == (state, reason, 1)
    assert (tmp_path / "work").exists() == (state == "failed")


@pytest.mark.parametrize("phase", ["running", "waiting_user"])
def test_user_cancel_rollback_precedes_terminal_and_retains_scene(package: Path, tmp_path: Path, phase: str) -> None:
    stop_entered, release_stop = threading.Event(), threading.Event()

    class SlowRollback(FakeEngine):
        def stop(self, reason: str) -> None:
            stop_entered.set()
            assert release_stop.wait(3)
            super().stop(reason)

    engine = SlowRollback(step_delay=30 if phase == "running" else 0)
    session = make_session(package, tmp_path, engine).start()
    try:
        wait_for(lambda: session.status()["state"] == phase)
        assert session.cancel()
        assert stop_entered.wait(2)
        assert session.status()["state"] not in {"done", "failed", "cancelled"}
        assert (tmp_path / "work").is_dir()
        with pytest.raises(TimeoutError):
            session.wait(0.01)
    finally:
        release_stop.set()
    result = session.wait(3)
    assert result["state"] == "cancelled" and result["reason"] == "USER_CANCELLED"
    assert engine.stop_reason == "USER_CANCELLED" and (tmp_path / "work").exists()
    assert Path(result["reportPath"]).is_file() and not session.cancel()


def test_question_timeout_is_skipped_and_engine_continues(package: Path, tmp_path: Path) -> None:
    engine, observed = FakeEngine(), []
    result = make_session(package, tmp_path, engine, question_timeout_seconds=0.03, on_event=observed.append).run()
    assert result["state"] == "done" and engine.evidence()["answers"] == [""]
    answers = [event["data"] for event in observed if event["kind"] == "answer"]
    assert answers == [{"id": "confirm", "status": "skipped", "text": ""}]


def test_deadline_during_question_takes_priority_over_skip(package: Path, tmp_path: Path) -> None:
    signed_limit(package, deadlineMinutes=5)
    clock = Clock()
    engine = FakeEngine()
    session = make_session(package, tmp_path, engine, monotonic=clock).start()
    wait_for(lambda: session.status()["state"] == "waiting_user")
    clock.now = 300
    result = session.wait(3)
    assert result["reason"] == "TIMEOUT" and engine.evidence()["answers"] == []


def test_plain_text_answers_and_only_one_pending_question(package: Path, tmp_path: Path) -> None:
    observed = []
    session = make_session(package, tmp_path, on_event=observed.append).start()
    wait_for(lambda: session.status()["state"] == "waiting_user")
    with pytest.raises(ExecutorError, match="同时只能"):
        session.ask({"id": "second", "text": "another"})
    with pytest.raises(ExecutorError):
        session.answer("wrong", "text")
    with pytest.raises(ExecutorError):
        session.answer("confirm", {"command": "not plain text"})
    session.answer("confirm", "<script>literal answer</script>")
    assert session.wait(3)["state"] == "done"
    assert any(e["kind"] == "answer" and e["data"]["text"] == "<script>literal answer</script>" for e in observed)


def test_surrogate_answer_is_rejected_before_event_or_engine_and_can_be_retried(package: Path, tmp_path: Path) -> None:
    engine, observed = FakeEngine(), []
    session = make_session(package, tmp_path, engine, on_event=observed.append).start()
    wait_for(lambda: session.status()["state"] == "waiting_user")
    with pytest.raises(ExecutorError) as caught:
        session.answer("confirm", "bad\udcaeanswer")
    assert caught.value.code == "E_ANSWER" and session.status()["state"] == "waiting_user"
    assert not any(event["kind"] == "answer" for event in observed)
    session.answer("confirm", "有效中文 😀")
    result = session.wait(3)
    assert result["state"] == "done" and result["reportError"] is None
    assert engine.evidence()["answers"] == ["有效中文 😀"]
    with pytest.raises(ExecutorError):
        session.answer("confirm", "too late")


def test_adapter_can_use_injected_ask(package: Path, tmp_path: Path) -> None:
    class AskingEngine(FakeEngine):
        def step(self) -> Event:
            self.reply = self.ask({"id": "inline", "text": "adapter question"})
            return Event("done", {"summary": self.reply})

    engine = AskingEngine()
    session = make_session(package, tmp_path, engine).start()
    wait_for(lambda: session.status()["pendingQuestion"] is not None)
    session.answer("inline", "reply")
    assert session.wait(3)["summary"] == "reply" and engine.reply == "reply"


def test_secret_is_redacted_in_events_evidence_and_errors(package: Path, tmp_path: Path) -> None:
    key = (package / "config/model.key").read_text(encoding="utf-8")

    class LeakyEngine(FakeEngine):
        def step(self) -> Event:
            if not self._index:
                self._index += 1
                return Event("tool", {"output": "key=" + key, "apiKey": "other-secret"})
            raise RuntimeError("engine exception " + key)

        def evidence(self) -> dict:
            return {"output": key, "authorization": "Bearer another-secret"}

    observed = []
    result = make_session(package, tmp_path, LeakyEngine(), on_event=observed.append).run()
    assert result["reason"] == "E_ENGINE"
    assert key not in json.dumps(result) and key not in json.dumps(observed)
    with zipfile.ZipFile(result["reportPath"]) as archive:
        for name in archive.namelist():
            raw = archive.read(name)
            assert key.encode() not in raw and b"other-secret" not in raw and b"another-secret" not in raw


def test_report_failure_does_not_block_cleanup(package: Path, tmp_path: Path) -> None:
    class BrokenWriter:
        def write(self, *args: object, **kwargs: object) -> None:
            raise OSError("disk full")

    result = make_session(package, tmp_path, FakeEngine([Event("done")]), report_writer=BrokenWriter()).run()
    assert result["state"] == "done" and result["reportError"]["code"] == "E_REPORT"
    assert result["reportError"]["path"] == result["reportPath"]
    assert not (tmp_path / "work").exists() and package.exists()
    diagnostics = Path(result["reportError"]["diagnosticsPath"])
    saved = json.loads(diagnostics.read_bytes())
    assert saved["session"]["state"] == "done" and saved["actions"][0]["kind"] == "done"
    assert saved["events"][-1]["data"]["state"] == "done"
    assert saved["evidence"]["rounds"] == saved["session"]["rounds"] == result["rounds"] == 1
    assert saved["reportError"]["code"] == "E_REPORT" and diagnostics.parent == Path(result["reportPath"]).parent


def test_report_failure_sidecar_keeps_redacted_actions_and_surrogate_diagnostics(package: Path, tmp_path: Path) -> None:
    secret = (package / "config/model.key").read_text(encoding="utf-8").strip()

    class BrokenWriter:
        def write(self, *args: object, **kwargs: object) -> None:
            raise UnicodeEncodeError("utf-8", "\udcae", 0, 1, "test render failure")

    class EvidenceEngine(FakeEngine):
        def evidence(self) -> dict:
            return {"workerDiagnostics": {"stderr": "invalid\udcae " + secret, "exitCode": 7},
                    "apiKey": "also-secret"}

    engine = EvidenceEngine([Event("tool", {"output": secret}), Event("done")])
    result = make_session(package, tmp_path, engine, report_writer=BrokenWriter()).run()
    path = Path(result["reportError"]["diagnosticsPath"])
    raw = path.read_bytes()
    raw.decode("utf-8", errors="strict")
    saved = json.loads(raw)
    assert secret.encode() not in raw and b"also-secret" not in raw
    assert saved["evidence"]["workerDiagnostics"] == {"stderr": "invalid\udcae [REDACTED]", "exitCode": 7}
    assert saved["actions"][0]["data"]["output"] == "[REDACTED]"
    assert saved["evidence"]["workDirectory"] == result["cleanup"]["workDirectory"]
    assert saved["evidence"]["workDirectoryUtf16Units"] == len(str(tmp_path / "work").encode("utf-16-le")) // 2
    assert saved["session"]["rounds"] == 2 and not (tmp_path / "work").exists()
    assert saved["evidence"]["rounds"] == saved["session"]["rounds"]


def test_unwritable_report_parent_falls_back_to_session_directory(package: Path, tmp_path: Path) -> None:
    blocked = tmp_path / "blocked"
    blocked.write_text("existing user file", encoding="utf-8")
    report = blocked / "OneShot-report-test.zip"
    result = Session(package, FakeEngine([Event("done")]), work_dir=tmp_path / "run/work", report_path=report).run()
    assert result["state"] == "done" and result["reportError"]["code"] == "E_REPORT"
    diagnostics = Path(result["reportError"]["diagnosticsPath"])
    assert diagnostics.parent == tmp_path / "run" and diagnostics.is_file()
    assert json.loads(diagnostics.read_bytes())["session"]["state"] == "done"
    assert blocked.read_text(encoding="utf-8") == "existing user file"


def test_sidecar_write_failure_is_reported_without_blocking_waiters(package: Path, tmp_path: Path, monkeypatch) -> None:
    class BrokenWriter:
        def write(self, *args: object, **kwargs: object) -> None:
            raise OSError("ZIP denied")

    def denied(*args: object, **kwargs: object) -> None:
        raise PermissionError("sidecar denied")

    monkeypatch.setattr("builder.executor.session.save_diagnostics", denied)
    result = make_session(package, tmp_path, FakeEngine([Event("done")]), report_writer=BrokenWriter()).run()
    assert result["state"] == "done" and not (tmp_path / "work").exists()
    assert result["reportError"]["diagnosticsError"]["type"] == "PermissionError"


def test_cyclic_adapter_evidence_cannot_break_final_report_or_waiters(package: Path, tmp_path: Path) -> None:
    class CyclicEvidence(FakeEngine):
        def evidence(self) -> dict:
            value = {}
            value["cycle"] = value
            return value

    result = make_session(package, tmp_path, CyclicEvidence([Event("done")])).run()
    assert result["state"] == "done" and result["reportError"] is None
    assert any("证据序列化失败" in warning for warning in result["warnings"])
    with zipfile.ZipFile(result["reportPath"]) as archive:
        saved = json.loads(archive.read("data/evidence.json"))
        assert saved == {"collectionError": {"type": "RecursionError"}, "rounds": 1,
                         "workDirectory": str(tmp_path / "work"),
                         "workDirectoryUtf16Units": len(str(tmp_path / "work").encode("utf-16-le")) // 2}


def test_failed_stop_retains_scene(package: Path, tmp_path: Path) -> None:
    class BrokenStop(FakeEngine):
        def stop(self, reason: str) -> None:
            raise OSError("rollback failed")

    result = make_session(package, tmp_path, BrokenStop([Event("done")])).run()
    assert result["state"] == "failed" and result["reason"] == "E_ENGINE_STOP"
    assert (tmp_path / "work").exists() and result["cleanup"]["preserveScene"]


def test_cancel_before_start_never_runs_engine(package: Path, tmp_path: Path) -> None:
    engine = FakeEngine()
    session = make_session(package, tmp_path, engine)
    assert session.cancel()
    assert session.run()["state"] == "cancelled" and not engine._prepared
    with pytest.raises(RuntimeError):
        session.start()


@pytest.mark.parametrize("raw", [
    b'{"model":{"apiKey":"inline-secret-must-not-leak"},"model":{}}',
    b'{"model":{"apiKey":"inline-secret-must-not-leak"}}',
    b'{"nested":' + b'[' * 2000 + b'0' + b']' * 2000 + b'}',
])
def test_invalid_task_cannot_leak_inline_secret_or_hang_finalization(package: Path, tmp_path: Path, raw: bytes) -> None:
    (package / "config/task.pack.json").write_bytes(raw)
    engine = FakeEngine()
    result = make_session(package, tmp_path, engine).start().wait(3)
    assert result["state"] == "failed" and result["reason"] in {"E_PACK_INVALID", "E_PACK_TAMPERED"}
    assert not engine._prepared
    with zipfile.ZipFile(result["reportPath"]) as archive:
        assert "task.pack" not in archive.namelist()
        assert all(b"inline-secret-must-not-leak" not in archive.read(name) for name in archive.namelist())
