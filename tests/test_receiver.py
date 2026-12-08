"""Consent gating and JSONL integration against the actual signed demo package."""
import io
import hashlib
import json
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import zipfile

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from builder.executor import ExecutorError, FakeEngine
from builder.executor.package import extract_package
from builder.executor.filesystem import io_path
from builder.executor.receiver import Receiver, serve


DEMO = Path(__file__).parent / "demo/orders/OneShot-standard-T-20261029-001.zip"


def receiver(tmp_path, package=DEMO, **kwargs):
    return Receiver(package, engine="fake", run_dir=tmp_path / "runs", output_dir=tmp_path / "reports",
                    engine_factory=lambda selected: FakeEngine(step_delay=0.01), **kwargs)


def wait_for(predicate, timeout=5):
    limit = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < limit
        time.sleep(0.005)


def test_preview_verifies_and_refusal_leaves_no_run_report_or_worker(tmp_path):
    messages = []
    controller = receiver(tmp_path, emit=messages.append)
    view = controller.preview()
    assert set(view) == {"taskId", "objective", "successCriteria", "maxRounds", "deadlineMinutes",
                         "edition", "engine", "permissions"}
    assert view["engine"] == "fake"
    assert "model" not in json.dumps(view) and "secret" not in json.dumps(view)
    assert controller.status()["state"] == "idle"
    assert controller._session is None
    controller.close()
    assert list(tmp_path.iterdir()) == []
    assert not messages


def test_start_requires_explicit_preview_and_rejects_source_swapped_after_consent(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    package = extract_package(DEMO, source)
    controller = receiver(tmp_path, package)
    with pytest.raises(ExecutorError, match="同意"):
        controller.start()
    assert not (tmp_path / "runs").exists()
    controller.preview()
    path = package / "config/task.pack.json"
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ExecutorError) as error:
        controller.start()
    assert error.value.code == "E_PACK_TAMPERED"
    assert controller._session is None
    assert not (tmp_path / "reports").exists()
    controller.close()


def test_preview_tamper_or_bad_signature_never_starts_engine(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    package = extract_package(DEMO, source)
    signature = package / "config/signature.bin"
    signature.write_bytes(b"bad signature")
    controller = receiver(tmp_path, package)
    with pytest.raises(ExecutorError) as error:
        controller.preview()
    assert error.value.code == "E_PACK_UNTRUSTED"
    assert controller._approved is None
    assert not (tmp_path / "runs").exists()
    with pytest.raises(ExecutorError):
        controller.start()
    controller.close()


def test_valid_resigned_replacement_still_needs_new_consent(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    package = extract_package(DEMO, source)
    constructions = []
    controller = Receiver(package, engine="fake", run_dir=tmp_path / "runs", output_dir=tmp_path / "reports",
        engine_factory=lambda selected: constructions.append(selected) or FakeEngine())
    controller.preview()
    assert not constructions
    task = json.loads((package / "config/task.pack.json").read_bytes())
    task["goal"]["objective"] = "另一个已正确签名但未经用户授权的目标"
    (package / "config/task.pack.json").write_text(json.dumps(task, ensure_ascii=False), encoding="utf-8")
    key = Ed25519PrivateKey.generate()
    (package / "pubkey.pem").write_bytes(key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))
    entries = []
    for path in sorted(package.rglob("*")):
        name = path.relative_to(package).as_posix()
        if path.is_file() and name not in {"config/manifest.json", "config/signature.bin"}:
            raw = path.read_bytes()
            entries.append({"path": name, "sha256": hashlib.sha256(raw).hexdigest(), "sizeBytes": len(raw)})
    manifest = json.dumps({"files": entries}, sort_keys=True).encode("utf-8")
    (package / "config/manifest.json").write_bytes(manifest)
    (package / "config/signature.bin").write_bytes(key.sign(manifest))
    with pytest.raises(ExecutorError) as error:
        controller.start()
    assert error.value.code == "E_PACK_TAMPERED"
    assert not constructions
    assert controller._session is None
    controller.close()


def test_complete_q_and_a_report_redaction_and_single_start(tmp_path):
    messages = []
    controller = receiver(tmp_path, emit=messages.append)
    controller.preview()
    report = tmp_path / "chosen/中文记录.zip"
    controller.start(str(report))
    try:
        wait_for(lambda: controller.status()["state"] == "waiting_user")
        with pytest.raises(ExecutorError) as error:
            controller.call("answer", {"questionId": "confirm", "text": "  "})
        assert error.value.code == "E_ANSWER"
        assert controller.status()["state"] == "waiting_user"
        answer = "已核对，中文完全一致。 😀"
        assert controller.call("answer", {"questionId": "confirm", "text": answer})["accepted"]
        wait_for(lambda: any(item["event"] == "complete" for item in messages))
        result = next(item["data"] for item in messages if item["event"] == "complete")
        assert result["state"] == "done" and result["reportError"] is None
        assert result["rounds"] == 4 and result["cleanup"]["work"] == "removed"
        with zipfile.ZipFile(report) as archive:
            events = [json.loads(line) for line in archive.read("data/session.jsonl").splitlines()]
        assert [item["data"]["text"] for item in events if item["kind"] == "answer"] == [answer]
        assert len([item for item in messages if item["event"] == "complete"]) == 1
        with pytest.raises(ExecutorError):
            controller.start(str(report))
        assert controller.status()["complete"]
        assert "model.key" not in json.dumps(messages)
    finally:
        controller.close()


def test_host_paths_and_engine_are_not_rpc_parameters(tmp_path):
    controller = receiver(tmp_path)
    for method, params in (("start", {"package": "another.zip"}), ("preview", {"engine": "fake"}),
                           ("answer", {"questionId": "confirm", "text": "a", "path": "x"})):
        with pytest.raises(ExecutorError) as error:
            controller.call(method, params)
        assert error.value.code == "E_SCHEMA"
    assert not list(tmp_path.iterdir())


def test_auto_selects_actual_engine_from_verified_edition(tmp_path):
    controller = Receiver(DEMO, run_dir=tmp_path / "runs", output_dir=tmp_path / "reports")
    assert controller.preview()["engine"] == "dsh"
    assert controller._session is None
    controller.close()
    assert not list(tmp_path.iterdir())


def _frozen_layout(tmp_path, monkeypatch):
    """Represent an installed receiver backend, independently of repo/.runtime."""
    backend = tmp_path / "release/runtime/OneShotReceiverBackend.exe"
    backend.parent.mkdir(parents=True)
    backend.write_bytes(b"not executed")
    dsh = backend.parent / "dsh"
    (dsh / "runtime").mkdir(parents=True)
    (dsh / "node.exe").write_bytes(b"not executed")
    (dsh / "dsh_worker.mjs").write_text("// not executed\n", encoding="utf-8")
    (dsh / "runtime/package.json").write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(backend))
    return dsh


def test_frozen_dsh_preview_checks_bundle_without_constructing_or_starting_engine(tmp_path, monkeypatch):
    from builder.executor.adapters import dsh
    _frozen_layout(tmp_path, monkeypatch)

    def forbidden(*args, **kwargs):
        pytest.fail("preview must not construct an engine, read PATH or launch a process")

    monkeypatch.setattr(dsh, "DSHEngine", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr("builder.executor.receiver.shutil.which", forbidden)
    controller = Receiver(DEMO, run_dir=tmp_path / "runs", output_dir=tmp_path / "reports")
    view = controller.preview()
    assert view["edition"] == "standard" and view["engine"] == "dsh"
    assert controller._session is None
    assert not (tmp_path / "runs").exists()
    assert not (tmp_path / "reports").exists()
    controller.close()


@pytest.mark.parametrize("missing", ["node.exe", "dsh_worker.mjs", "runtime/package.json"])
def test_frozen_dsh_missing_bundle_has_explicit_dependency_error(tmp_path, monkeypatch, missing):
    dsh = _frozen_layout(tmp_path, monkeypatch)
    (dsh / missing).unlink()
    monkeypatch.setattr("builder.executor.receiver.shutil.which", lambda *args: pytest.fail("no PATH fallback"))
    controller = Receiver(DEMO, run_dir=tmp_path / "runs", output_dir=tmp_path / "reports")
    with pytest.raises(ExecutorError) as error:
        controller.preview()
    assert error.value.code == "E_ENGINE_DEPENDENCY"
    assert error.value.detail["missing"] == ["dsh/" + missing]
    assert controller._approved is None and controller._session is None
    assert not (tmp_path / "runs").exists()
    controller.close()


def test_frozen_lite_bundle_cannot_silently_run_standard_task(tmp_path, monkeypatch):
    backend = tmp_path / "OneShotReceiverBackend.exe"
    backend.write_bytes(b"not executed")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(backend))
    controller = Receiver(DEMO, run_dir=tmp_path / "runs", output_dir=tmp_path / "reports")
    with pytest.raises(ExecutorError) as error:
        controller.preview()
    assert error.value.code == "E_ENGINE_DEPENDENCY"
    assert set(error.value.detail["missing"]) == {
        "dsh/node.exe", "dsh/dsh_worker.mjs", "dsh/runtime/package.json"}
    with pytest.raises(ExecutorError) as error:
        controller.start()
    assert error.value.code == "E_CONSENT"
    assert not (tmp_path / "runs").exists()
    controller.close()


def test_frozen_dsh_engine_uses_exact_bundle_paths_without_path_lookup(tmp_path, monkeypatch):
    from builder.executor.adapters import dsh
    layout = _frozen_layout(tmp_path, monkeypatch)
    constructed = []

    class Adapter:
        def __init__(self, **kwargs):
            constructed.append(kwargs)

    monkeypatch.setattr(dsh, "DSHEngine", Adapter)
    monkeypatch.setattr("builder.executor.receiver.shutil.which", lambda *args: pytest.fail("no PATH fallback"))
    controller = Receiver(DEMO, run_dir=tmp_path / "runs", output_dir=tmp_path / "reports")
    adapter = controller._make_engine("dsh")
    assert constructed == [{"node_executable": layout / "node.exe", "runtime_root": layout / "runtime"}]
    assert adapter.worker_script == layout / "dsh_worker.mjs"
    assert controller._session is None
    controller.close()


def test_frozen_engine_edition_mismatch_is_rejected_before_dsh_dependency_check(tmp_path, monkeypatch):
    _frozen_layout(tmp_path, monkeypatch)
    controller = Receiver(DEMO, engine="windows-use", run_dir=tmp_path / "runs", output_dir=tmp_path / "reports")
    with pytest.raises(ExecutorError) as error:
        controller.preview()
    assert error.value.code == "E_CAPABILITY"
    assert controller._approved is None
    assert not (tmp_path / "runs").exists()
    controller.close()


def test_serve_schema_errors_are_jsonl_and_shutdown_before_consent_is_clean(tmp_path):
    controller = receiver(tmp_path)
    incoming = io.StringIO('invalid\n' + json.dumps({"id": "p", "method": "preview"}) + '\n' +
                          json.dumps({"id": "q", "method": "shutdown"}) + '\n')
    outgoing = io.StringIO()
    serve(controller, incoming, outgoing)
    responses = [json.loads(line) for line in outgoing.getvalue().splitlines()]
    assert responses[0]["error"]["code"] == "E_SCHEMA"
    assert responses[1]["id"] == "p" and responses[1]["ok"]
    assert responses[2] == {"id": "q", "ok": True, "data": {"closed": True}}
    assert not list(tmp_path.iterdir())


def test_real_pipe_eof_cancels_waiting_session_without_fabricating_answer(tmp_path):
    process = subprocess.Popen([sys.executable, "-B", "-m", "builder.executor.receiver", "--package", str(DEMO),
        "--engine", "fake", "--run-dir", str(tmp_path / "runs"), "--output-dir", str(tmp_path / "reports")],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
    messages = queue.Queue()
    thread = threading.Thread(target=lambda: [messages.put(json.loads(line)) for line in process.stdout], daemon=True)
    thread.start()
    try:
        process.stdin.write(json.dumps({"id": "p", "method": "preview"}) + '\n')
        process.stdin.write(json.dumps({"id": "s", "method": "start"}) + '\n')
        process.stdin.flush()
        collected = []
        while True:
            item = messages.get(timeout=8)
            collected.append(item)
            if item.get("event") == "session" and item["data"]["kind"] == "question":
                break
        process.stdin.close()
        assert process.wait(8) == 0
        thread.join(2)
        while not messages.empty():
            collected.append(messages.get_nowait())
        result = next(item["data"] for item in collected if item.get("event") == "complete")
        assert result["state"] == "cancelled" and result["reason"] == "USER_CANCELLED"
        assert result["reportError"] is None and result["cleanup"]["preserveScene"]
        with zipfile.ZipFile(result["reportPath"]) as archive:
            events = [json.loads(line) for line in archive.read("data/session.jsonl").splitlines()]
        assert not [event for event in events if event["kind"] == "answer"]
        assert process.stderr.read() == ""
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(4)


def test_lost_output_cancels_without_waiting_for_input_eof(tmp_path):
    process = subprocess.Popen([sys.executable, "-B", "-m", "builder.executor.receiver", "--package", str(DEMO),
        "--engine", "fake", "--run-dir", str(tmp_path / "runs"), "--output-dir", str(tmp_path / "reports")],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
    try:
        process.stdin.write(json.dumps({"id": "p", "method": "preview"}) + '\n')
        process.stdin.write(json.dumps({"id": "s", "method": "start"}) + '\n')
        process.stdin.flush()
        while True:
            item = json.loads(process.stdout.readline())
            if item.get("event") == "session" and item["data"]["kind"] == "question":
                break
        # Keep stdin open: loss of the UI's output channel alone must stop the
        # session and release the process, even while its reader awaits input.
        process.stdout.close()
        exit_code = process.wait(8)
        assert exit_code in {0, 120}  # CPython can report final stdout flush failure.
        reports = list((tmp_path / "reports").glob("*.zip"))
        assert len(reports) == 1
        with zipfile.ZipFile(reports[0]) as archive:
            session = json.loads(archive.read("data/session.json"))
            events = [json.loads(line) for line in archive.read("data/session.jsonl").splitlines()]
        assert session["state"] == "cancelled" and session["reason"] == "USER_CANCELLED"
        assert not [event for event in events if event["kind"] == "answer"]
        assert "Fatal Python error" not in process.stderr.read()
    finally:
        process.stdin.close()
        if process.poll() is None:
            process.kill()
            process.wait(4)


def test_deep_dependency_directory_snapshot_fake_core_and_owned_cleanup(tmp_path):
    """A signed long dependency survives consent, copying, loading and exit."""
    from tests.test_package_long_paths import LONG_PAYLOAD, make_long_signed_zip
    source_zip = make_long_signed_zip(tmp_path / "signed-long.zip")
    source_container = tmp_path / "source"
    source_container.mkdir()
    source = extract_package(source_zip, source_container)
    before = io_path(source / LONG_PAYLOAD).read_bytes()
    runs = tmp_path / ("long-run-" + "r" * 65)
    messages = []
    controller = Receiver(source, engine="fake", run_dir=runs, output_dir=tmp_path / "reports",
        engine_factory=lambda selected: FakeEngine(step_delay=.01), emit=messages.append)
    try:
        assert controller.preview()["engine"] == "fake"
        controller.start()
        wait_for(lambda: controller.status()["state"] == "waiting_user")
        run = next(runs.iterdir())
        installed = run / "install/OneShot" / LONG_PAYLOAD
        assert len(str(installed).encode("utf-16-le")) // 2 > 260
        assert io_path(installed).read_bytes() == before
        controller.call("answer", {"questionId": "confirm", "text": "深路径与中文均一致。 😀"})
        wait_for(lambda: any(item["event"] == "complete" for item in messages))
        result = next(item["data"] for item in messages if item["event"] == "complete")
        assert result["state"] == "done" and result["reportError"] is None
        assert result["rounds"] == 4 and result["cleanup"]["work"] == "removed"
        assert not str(result["cleanup"]["workDirectory"]).startswith("\\\\?\\")
        with zipfile.ZipFile(result["reportPath"]) as archive:
            evidence = json.loads(archive.read("data/evidence.json"))
            assert not evidence["workDirectory"].startswith("\\\\?\\")
            assert evidence["engine"] == "fake" and evidence["simulated"] is True
        assert io_path(source / LONG_PAYLOAD).read_bytes() == before
        assert not (run / "work").exists()
        controller._session.cleanup._delete_install_after_exit()
        assert not (run / "install").exists()
        assert Path(result["reportPath"]).is_file()
    finally:
        controller.close()
