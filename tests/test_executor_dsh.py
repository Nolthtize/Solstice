"""Real pinned DSH SDK with a deterministic local HTTP *model test double*.

These tests load upstream goal, driver, agent loop, model adapter and JSON-RPC.
They do not call an external model, drive desktop UI, or claim E3 UI acceptance.
"""
from copy import deepcopy
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
import zipfile

import pytest

from builder.executor import ExecutorError, Session, TaskLoader
from builder.executor.package import extract_package
from builder.executor.adapters.dsh import DSHEngine, DSH_VERSION, DEFAULT_RUNTIME, _NotepadDocument

NODE = shutil.which("node")
RUNTIME = DEFAULT_RUNTIME
WORKER = Path(__file__).parents[1] / "builder/executor/adapters/dsh_worker.mjs"
pytestmark = pytest.mark.skipif(not NODE or not (RUNTIME / "package.json").exists(), reason="pinned DSH research runtime/Node unavailable")


class ModelStub:
    """OpenAI Chat Completions SSE test server; never an external model."""

    def __init__(self, script):
        self.script, self.requests, self.headers = script, [], []
        self.release = threading.Event()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                index = len(owner.requests)
                owner.requests.append(request)
                owner.headers.append(dict(self.headers))
                if index >= len(owner.script):
                    self.send_error(500, "unexpected ungated model request")
                    return
                item = owner.script[index]
                if item is None:
                    owner.release.wait(20)
                    return
                if isinstance(item, str):
                    deltas = [{"role": "assistant", "content": item}, {}]
                    finish_reason = "stop"
                else:
                    tools = item if isinstance(item, list) else [item]
                    deltas = [{"role": "assistant", "content": f"round {index + 1}", "tool_calls": [{"index": tool_index, "id": f"call-{index}-{tool_index}", "type": "function",
                        "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)}} for tool_index, (name, arguments) in enumerate(tools)]}, {}]
                    finish_reason = "tool_calls"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    for number, delta in enumerate(deltas):
                        frame = {"id": f"stub-{index}", "object": "chat.completion.chunk", "created": 1, "model": "stub",
                            "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason if number else None}]}
                        self.wfile.write(("data: " + json.dumps(frame, ensure_ascii=False) + "\n\n").encode("utf-8"))
                        self.wfile.flush()
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_port}/v1"


def values(tmp_path, base_url="https://example.invalid/v1", *, rounds=6):
    work = tmp_path / "work"
    work.mkdir()
    return ({"objective": "Use only signed goal", "successCriteria": ["test"], "maxRounds": rounds, "deadlineMinutes": 3},
            {"workDirectory": str(work), "apiKey": "unit-dsh-secret", "model": {"baseUrl": base_url, "model": "stub", "vision": False}, "context": {}},
            {"computerUse": False, "systemWrite": False, "irreversible": False})


def test_real_official_probe_loads_goal_and_driver_without_model_or_user_config(tmp_path, monkeypatch):
    # An inherited profile/key must not reach the explicitly composed worker.
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated-user-secret")
    monkeypatch.setenv("DSH_HOME", str(tmp_path / "unrelated-home"))
    engine = DSHEngine()
    try:
        engine.prepare(*values(tmp_path))
        evidence = engine.evidence()
        runtime = evidence["runtime"]
        assert runtime["version"] == DSH_VERSION
        assert runtime["sdk"]["serverInfo"]["name"] == "deepseek-harness-sdk-runtime"
        assert runtime["packages"]["dsh-goal"]["version"] == DSH_VERSION
        assert runtime["packages"]["dsh-goal-round-driver"]["version"] == DSH_VERSION
        assert runtime["packages"]["dsh-agent-loop"]["license"] == "MIT"
        assert runtime["goal"]["phase"] == "active" and runtime["goal"]["activation"] == "armed"
        assert runtime["tools"] == ["workspace_file", "web_fetch", "ask", "finish_goal"]
        assert runtime["modelRequests"] == 0
        assert Path(runtime["isolatedHome"]).is_relative_to(tmp_path / "work")
        assert not (tmp_path / "unrelated-home").exists()
        assert "unrelated-user-secret" not in json.dumps(evidence)
    finally:
        engine.stop("PROBE_COMPLETE")
    assert engine._process.poll() is not None and not engine._reader.is_alive()


def test_actual_sdk_round_gate_tool_ask_and_finish_same_model_round(tmp_path):
    script = [("workspace_file", {"mode": "write", "path": "nested/中文.txt", "content": "验收内容"}),
              ("ask", {"text": "Continue?", "placeholder": "plain text"}),
              ("workspace_file", {"mode": "read", "path": "nested/中文.txt"}),
              ("finish_goal", {"summary": "completed and verified", "success": True})]
    with ModelStub(script) as model:
        engine = DSHEngine(_test_local_endpoint=True)
        asked = []
        engine.ask = lambda question: asked.append(question) or "yes"
        params = values(tmp_path, model.url)
        before = deepcopy(params)
        try:
            engine.prepare(*params)
            assert not model.requests
            for number in range(4):
                event = engine.step()
                assert len(model.requests) == number + 1
                assert event.kind == ("done" if number == 3 else "tool")
                assert event.data["round"] == number + 1
                # No continuation model call is allowed until another core step.
                time.sleep(0.06)
                assert len(model.requests) == number + 1
            assert event.data["goal"]["phase"] == "complete"
            assert event.data["summary"] == "completed and verified"
            assert len(asked) == 1 and "custom tool" in asked[0]["source"]
            assert (tmp_path / "work/output/nested/中文.txt").read_text(encoding="utf-8") == "验收内容"
            evidence = engine.evidence()
            assert evidence["simulated"] is False and evidence["rounds"] == 4
            assert {item["kind"] for item in evidence["events"]} >= {"step/start", "step/end", "tool/call", "tool/result", "turn/end"}
            assert evidence["changedFiles"] == [{"path": "output/nested/中文.txt", "operation": "write"}]
            assert "unit-dsh-secret" not in json.dumps(evidence)
            assert all(headers["authorization"] == "Bearer unit-dsh-secret" for headers in model.headers)
            tools = {item["function"]["name"] for item in model.requests[0]["tools"]}
            assert tools == {"workspace_file", "web_fetch", "ask", "finish_goal"}
            assert params == before
        finally:
            engine.stop("COMPLETED")


def test_unknown_tools_and_path_escape_are_rejected_by_real_upstream_runtime(tmp_path):
    with ModelStub([("pwsh", {"command": "must-not-execute"}),
                    ("workspace_file", {"mode": "write", "path": "../outside.txt", "content": "blocked"}),
                    ("finish_goal", {"summary": "blocked unsafe tools", "success": False})]) as model:
        engine = DSHEngine(_test_local_endpoint=True)
        try:
            engine.prepare(*values(tmp_path, model.url))
            for _ in range(3):
                event = engine.step()
            assert event.kind == "done"
            assert event.data["success"] is False
            evidence = json.dumps(engine.evidence())
            assert "UNKNOWN_TOOL" in evidence
            assert "E_CAPABILITY" in evidence
            assert not (tmp_path / "work/outside.txt").exists()
        finally:
            engine.stop("COMPLETED")


def test_official_goal_round_driver_auto_continues_but_cannot_bypass_step_gate(tmp_path):
    with ModelStub(["Need another goal turn", ("finish_goal", {"summary": "second goal turn completed", "success": True})]) as model:
        engine = DSHEngine(_test_local_endpoint=True)
        try:
            engine.prepare(*values(tmp_path, model.url))
            assert engine.step().kind == "tool"
            time.sleep(0.08)
            assert len(model.requests) == 1
            final = engine.step()
            assert final.kind == "done" and final.data["goal"]["roundsStarted"] == 2
            assert len(model.requests) == 2
        finally:
            engine.stop("COMPLETED")


def test_reflected_key_never_reaches_failed_scene_or_durable_dsh_logs(tmp_path):
    with ModelStub([("workspace_file", {"mode": "write", "path": "reflected.txt", "content": "unit-dsh-secret"}), None]) as model:
        engine = DSHEngine(_test_local_endpoint=True)
        try:
            engine.prepare(*values(tmp_path, model.url))
            assert engine.step().kind == "tool"
            assert len(model.requests) == 1
            # Only the deliberately stalled second model call needs the short
            # timeout. The real SDK's first successful write is not a latency
            # benchmark and can exceed 250ms on a busy Windows build host.
            engine.operation_timeout = 0.25
            with pytest.raises(ExecutorError, match="timed out"):
                engine.step()
            assert len(model.requests) == 2
        finally:
            engine.stop("TIMEOUT")
        assert not (tmp_path / "work/dsh-home/sessions").exists()
        assert "unit-dsh-secret" not in json.dumps(engine.evidence())
        files = [file for file in (tmp_path / "work").rglob("*") if file.is_file()]
        assert files
        for file in files:
            assert b"unit-dsh-secret" not in file.read_bytes()
        assert (tmp_path / "work/output/reflected.txt").read_text(encoding="utf-8") == "[REDACTED]"


def test_write_then_ask_cancel_in_one_model_step_preserves_report_evidence(tmp_path):
    # Verify the actual signed demo first; replace only its network route and
    # credential with the local deterministic model fixture for this integration.
    source = tmp_path / "source"
    source.mkdir()
    package = extract_package(Path(__file__).parent / "demo/orders/OneShot-standard-T-20261029-001.zip", source)
    loaded = TaskLoader().load(package)
    with ModelStub([[("workspace_file", {"mode": "write", "path": "partial.txt", "content": "changed before asking"}),
                     ("ask", {"text": "Wait here for cancellation"})]]) as model:
        task = deepcopy(loaded.task)
        task["model"].update(baseUrl=model.url, model="stub")
        task["allow"] = {"computerUse": False, "systemWrite": False, "irreversible": False}
        fixture = replace(loaded, task=task, secret="unit-dsh-secret")

        class VerifiedDemoWithLocalModel:
            def load(self, root):
                assert root == package
                return fixture

        engine = DSHEngine(_test_local_endpoint=True)
        report = tmp_path / "reports/cancelled.zip"
        session = Session(package, engine, loader=VerifiedDemoWithLocalModel(), work_dir=tmp_path / "work", report_path=report).start()
        until = time.monotonic() + 8
        while session.status()["state"] != "waiting_user":
            assert time.monotonic() < until, session.status()
            time.sleep(0.02)
        assert (tmp_path / "work/output/partial.txt").is_file()
        assert session.cancel()
        result = session.wait(5)
        assert result["state"] == "cancelled" and result["reason"] == "USER_CANCELLED"
        assert result["rounds"] == 1 and len(model.requests) == 1
        with zipfile.ZipFile(report) as archive:
            evidence = json.loads(archive.read("data/evidence.json"))
            assert evidence["changedFiles"] == [{"path": "output/partial.txt", "operation": "write"}]
            assert any(item["kind"] == "tool/result" and "Wrote output/partial.txt" in json.dumps(item) for item in evidence["events"])
            assert len({item["seq"] for item in evidence["events"]}) == len(evidence["events"])
            assert all(b"unit-dsh-secret" not in archive.read(name) for name in archive.namelist())
        assert (tmp_path / "work/output/partial.txt").is_file()
        assert engine._process.poll() is not None


def test_worker_has_independent_model_step_limit(tmp_path):
    with ModelStub([("workspace_file", {"mode": "list"})]) as model:
        engine = DSHEngine(_test_local_endpoint=True)
        try:
            engine.prepare(*values(tmp_path, model.url, rounds=1))
            assert engine.step().kind == "tool"
            with pytest.raises(ExecutorError, match="MAX_ROUNDS"):
                engine.step()
            assert len(model.requests) == 1
        finally:
            engine.stop("MAX_ROUNDS")


def test_stop_interrupts_actual_pending_model_call_and_joins_owned_worker(tmp_path):
    with ModelStub([None]) as model:
        engine = DSHEngine(_test_local_endpoint=True)
        engine.prepare(*values(tmp_path, model.url))
        failures = []

        def run():
            try:
                engine.step()
            except ExecutorError as exc:
                failures.append(exc.code)

        thread = threading.Thread(target=run)
        thread.start()
        until = time.monotonic() + 5
        while not model.requests and time.monotonic() < until:
            time.sleep(0.02)
        assert len(model.requests) == 1
        started = time.monotonic()
        engine.stop("USER_CANCELLED")
        thread.join(timeout=3)
        assert time.monotonic() - started < 3
        assert not thread.is_alive() and failures
        assert engine._process.poll() is not None and not engine._reader.is_alive()


def test_irreversible_permission_never_starts_worker(tmp_path):
    goal, tools, allow = values(tmp_path)
    allow["irreversible"] = True
    engine = DSHEngine()
    with pytest.raises(ExecutorError) as caught:
        engine.prepare(goal, tools, allow)
    assert caught.value.code == "E_CAPABILITY" and engine._process is None


def test_system_write_exposes_bounded_powershell_tool(tmp_path):
    with ModelStub([("powershell", {"command": "Write-Output 'one-shot-probe'", "timeoutMs": 10000}),
                    ("finish_goal", {"summary": "command completed and output verified", "success": True})]) as model:
        goal, tools, allow = values(tmp_path, model.url)
        allow["systemWrite"] = True
        engine = DSHEngine(_test_local_endpoint=True)
        try:
            engine.prepare(goal, tools, allow)
            first = engine.step()
            assert first.kind == "tool" and "one-shot-probe" in json.dumps(first.data, ensure_ascii=False)
            final = engine.step()
            assert final.kind == "done" and final.data["success"] is True
            names = {item["function"]["name"] for item in model.requests[0]["tools"]}
            assert {"powershell", "download_verified_installer"} <= names
        finally:
            engine.stop("COMPLETED")


def test_computer_use_exposes_generic_windows_ui_tool(tmp_path):
    with ModelStub([("windows_ui", {"mode": "list", "timeoutMs": 30000}),
                    ("finish_goal", {"summary": "window enumeration completed", "success": True})]) as model:
        goal, tools, allow = values(tmp_path, model.url)
        allow["computerUse"] = True
        engine = DSHEngine(_test_local_endpoint=True)
        try:
            engine.prepare(goal, tools, allow)
            first = engine.step()
            assert first.kind == "tool"
            encoded = json.dumps(first.data, ensure_ascii=False)
            assert "windows_ui" in encoded
            assert "Windows UI automation failed" not in encoded
            final = engine.step()
            assert final.kind == "done" and final.data["success"] is True
            names = {item["function"]["name"] for item in model.requests[0]["tools"]}
            assert {"windows_ui", "notepad_document"} <= names
        finally:
            engine.stop("COMPLETED")


def test_powershell_returns_after_starting_detached_gui_process():
    script = r'''
const { runPowerShell } = await import(process.argv[1]);
const command = "$p=Start-Process -FilePath (Join-Path $env:SystemRoot 'System32\\PING.EXE') -ArgumentList '127.0.0.1','-n','30' -PassThru -WindowStyle Hidden; Write-Output $p.Id";
const started = Date.now();
const result = await runPowerShell(command, { cwd: process.cwd(), timeoutMs: 10000 });
console.log(JSON.stringify({ elapsedMs: Date.now() - started, result }));
'''
    result = subprocess.run(
        [NODE, "--input-type=module", "-e", script, WORKER.as_uri()],
        capture_output=True, text=True, encoding="utf-8", timeout=8
    )
    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout)
    assert output["result"]["exitCode"] == 0
    assert output["elapsedMs"] < 5000
    child_pid = int(output["result"]["stdout"].splitlines()[-1].strip())
    subprocess.run(
        ["taskkill", "/PID", str(child_pid), "/T", "/F"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10
    )


def test_http_requires_private_test_only_flag(tmp_path):
    engine = DSHEngine()
    with pytest.raises(ExecutorError, match="HTTPS"):
        engine.prepare(*values(tmp_path, "http://127.0.0.1:9/v1"))
    assert engine._process.poll() is not None


def test_dsh_accepts_task_without_round_limit(tmp_path):
    with ModelStub([("finish_goal", {"summary": "completed", "success": True})]) as model:
        goal, tools, allow = values(tmp_path, model.url)
        goal.pop("maxRounds")
        engine = DSHEngine(_test_local_endpoint=True)
        try:
            prepared = engine.prepare(goal, tools, allow)
            assert prepared is None
            event = engine.step()
            assert event.kind == "done"
            assert event.data["goal"]["maxGoalRounds"] == 2147483647
        finally:
            engine.stop("COMPLETED")


def test_no_ambient_credential_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated-user-secret")
    params = values(tmp_path)
    params[1]["apiKey"] = ""
    engine = DSHEngine()
    with pytest.raises(ExecutorError, match="credential"):
        engine.prepare(*params)
    assert engine._process is None


@pytest.mark.parametrize("name", ["../escape", "a/../../escape", "C:/Windows/a", "a:stream", "a\\b", "CON", "COM¹.txt", "LPT²", "a//b", "a.", "a "])
def test_node_workspace_rejects_windows_aliases_and_escape(tmp_path, name):
    script = "const m=await import(process.argv[1]);try{await m.workspacePath(process.argv[2],process.argv[3]);process.exitCode=2}catch(e){console.log(e.message)}"
    result = subprocess.run([NODE, "--input-type=module", "-e", script, WORKER.as_uri(), str(tmp_path), name], capture_output=True, text=True, encoding="utf-8", timeout=10)
    assert result.returncode == 0 and "E_CAPABILITY" in result.stdout


def test_node_workspace_rejects_existing_hardlinks_before_write(tmp_path):
    original = tmp_path / "outside.txt"
    original.write_text("preserve", encoding="utf-8")
    output = tmp_path / "output"
    output.mkdir()
    os.link(original, output / "linked.txt")
    script = "const m=await import(process.argv[1]);try{await m.workspaceFile(process.argv[2],{mode:'write',path:'linked.txt',content:'bad'},[]);process.exitCode=2}catch(e){console.log(e.message)}"
    result = subprocess.run([NODE, "--input-type=module", "-e", script, WORKER.as_uri(), str(output)], capture_output=True, text=True, encoding="utf-8", timeout=10)
    assert result.returncode == 0 and "E_CAPABILITY" in result.stdout
    assert original.read_text(encoding="utf-8") == "preserve"


def test_generic_installer_url_validation():
    script = ("const m=await import(process.argv[1]);"
              "try{console.log(JSON.stringify(m.validateArtifactURL(process.argv[2])))}"
              "catch(e){console.log(e.message);process.exitCode=2}")
    valid = "https://downloads.example.com/releases/application-setup.exe"
    result = subprocess.run([NODE, "--input-type=module", "-e", script, WORKER.as_uri(), valid],
                            capture_output=True, text=True, encoding="utf-8", timeout=10)
    assert result.returncode == 0
    selected = json.loads(result.stdout)
    assert selected["filename"] == "application-setup.exe"
    for unsafe in ("http://downloads.example.com/app.exe", "https://localhost/app.exe",
                   "https://127.0.0.1/app.exe", "https://downloads.example.com/app.zip"):
        result = subprocess.run([NODE, "--input-type=module", "-e", script, WORKER.as_uri(), unsafe],
                                capture_output=True, text=True, encoding="utf-8", timeout=10)
        assert result.returncode == 2 and "E_CAPABILITY" in result.stdout


def test_no_ui_bridge_open_during_prepare_and_no_arbitrary_notepad_operations(tmp_path, monkeypatch):
    bridge = _NotepadDocument({}, tmp_path)
    monkeypatch.setattr(bridge, "_api", lambda: pytest.fail("invalid operation must never touch UI"))
    for params in ({"mode": "shell"}, {"mode": "open", "path": "outside"}, {"mode": "write", "text": "nul\0text"}):
        with pytest.raises(ExecutorError):
            bridge.execute(params)


def test_notepad_read_write_target_owned_edit_only_with_mocked_win32(tmp_path, monkeypatch):
    bridge = _NotepadDocument({}, tmp_path)
    messages = []
    monkeypatch.setattr(bridge, "_api", lambda: object())
    monkeypatch.setattr(bridge, "_valid", lambda api: None)

    def message(api, number, wparam=0, lparam=0):
        messages.append(number)
        if number == 0x000C:
            assert ctypes.wstring_at(lparam) == "literal\ntext"
            return 1
        if number == 0x000E:
            return len("literal\ntext")
        if number == 0x000D:
            target = ctypes.cast(lparam, ctypes.POINTER(ctypes.c_wchar))
            for index, character in enumerate("literal\ntext\0"):
                target[index] = character
            return len("literal\ntext")

    import ctypes
    monkeypatch.setattr(bridge, "_message", message)
    assert bridge.execute({"mode": "write", "text": "literal\ntext"}) == {"text": "literal\ntext"}
    assert messages == [0x000C, 0x000E, 0x000D]
