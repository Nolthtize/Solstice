"""Window ownership and diagnostic transport, without desktop/model calls."""
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import zipfile

import pytest

from builder.executor import Session, TaskLoader
from builder.executor.adapters import windows_use_worker as worker
from builder.executor.adapters.windows_use import WindowsUseEngine
from builder.executor.package import extract_package
from test_executor_windows_use import isolated_worker_temporary_root, policy_tools


def window_tools(tmp_path, monkeypatch):
    tools, gui, binding, messages = policy_tools(tmp_path, monkeypatch)
    roots = {10: 10, 11: 10, 12: 12, 20: 20, 21: 20, 30: 30, 31: 30}
    pids = {10: 123, 11: 123, 12: 123, 20: 456, 21: 456, 30: 123, 31: 123}
    classes = {10: "Notepad", 11: "Edit", 12: "#32768", 20: "Browser", 21: "Edit",
               30: "#32770", 31: "Edit"}
    gui.GetAncestor = lambda hwnd, flag: roots[hwnd] if flag == 2 else pytest.fail("must use GA_ROOT")
    gui.GetClassName = lambda hwnd: classes[hwnd]
    gui.GetWindowText = lambda *args: pytest.fail("window titles must not be read")
    sys.modules["win32process"].GetWindowThreadProcessId = lambda hwnd: (1, pids[hwnd])

    def process(pid):
        return SimpleNamespace(name=lambda: "notepad.exe" if pid == 123 else "browser.exe",
            exe=lambda: pytest.fail("process executable paths must not be read"),
            cmdline=lambda: pytest.fail("process command lines must not be read"))

    sys.modules["psutil"].Process = process
    monkeypatch.setattr(worker.time, "sleep", lambda delay: None)
    return tools, gui, binding, messages


@pytest.mark.parametrize("foreground", [10, 11])
def test_already_foreground_notepad_is_verified_via_owned_root(tmp_path, monkeypatch, foreground):
    _, gui, binding, messages = window_tools(tmp_path, monkeypatch)
    activations = []
    gui.ShowWindow = lambda hwnd, mode: activations.append(("restore", hwnd, mode))
    gui.SetForegroundWindow = lambda hwnd: activations.append(("activate", hwnd))
    gui.GetForegroundWindow = lambda: foreground
    worker._restore_foreground(binding)
    assert activations == [("restore", 10, 9), ("activate", 10)]
    assert binding["foregroundVerification"] == {
        "verified": True, "attempts": 1, "foregroundRoot": 10, "boundRoot": 10}
    assert messages == []


def test_foreground_retry_observes_success_even_after_api_exception(tmp_path, monkeypatch):
    _, gui, binding, messages = window_tools(tmp_path, monkeypatch)
    activations, restores = [], []
    foregrounds = iter([21, 11])
    gui.ShowWindow = lambda hwnd, mode: restores.append((hwnd, mode))

    def activate(hwnd):
        activations.append(hwnd)
        raise OSError("Windows rejected activation notification")

    gui.SetForegroundWindow = activate
    gui.GetForegroundWindow = lambda: next(foregrounds)
    worker._restore_foreground(binding)
    assert activations == [10, 10] and restores == [(10, 9), (10, 9)]
    assert binding["foregroundVerification"]["attempts"] == 2
    assert binding["foregroundVerification"]["foregroundRoot"] == 10
    assert messages == []


@pytest.mark.parametrize("failure", ["foreign", "zero", "show-error", "activate-error", "query-error"])
def test_foreground_denial_stops_after_three_attempts_without_input(tmp_path, monkeypatch, failure):
    _, gui, binding, messages = window_tools(tmp_path, monkeypatch)
    restores, activations = [], []

    def restore(hwnd, mode):
        restores.append((hwnd, mode))
        if failure == "show-error":
            raise OSError("restore failed")

    def activate(hwnd):
        activations.append(hwnd)
        if failure == "activate-error":
            raise OSError("activation failed")
        return 0  # Return values alone do not prove that activation worked.

    def foreground():
        if failure == "query-error":
            raise OSError("foreground query failed")
        return 0 if failure == "zero" else 21

    gui.ShowWindow, gui.SetForegroundWindow, gui.GetForegroundWindow = restore, activate, foreground
    with pytest.raises(worker.WindowTargetError) as caught:
        worker._restore_foreground(binding)
    target = caught.value.detail["uiTarget"]
    assert target is binding["targetError"] and target["reason"] == "NOTEPAD_FOREGROUND_FAILED"
    assert target["boundEditor"] == 11 and target["boundRoot"] == 10 and target["boundProcessId"] == 123
    assert [attempt["attempt"] for attempt in target["attempts"]] == [1, 2, 3]
    assert restores == [(10, 9)] * 3
    assert activations == ([] if failure == "show-error" else [10] * 3)
    if failure in {"show-error", "activate-error"}:
        assert all(attempt["activationError"] == "OSError" for attempt in target["attempts"])
    if failure == "query-error":
        assert all(attempt["verificationError"] == "OSError" for attempt in target["attempts"])
    if failure == "zero":
        assert all(attempt["foregroundWindow"] == {"hwnd": 0} for attempt in target["attempts"])
    assert "foregroundVerification" not in binding and messages == []


def test_binding_invalidated_during_restore_is_never_activated(tmp_path, monkeypatch):
    _, gui, binding, messages = window_tools(tmp_path, monkeypatch)
    calls = []

    def restore(hwnd, mode):
        calls.append((hwnd, mode))
        gui.IsWindow = lambda hwnd: False

    gui.ShowWindow = restore
    gui.SetForegroundWindow = lambda hwnd: pytest.fail("stale root must never be activated")
    gui.GetForegroundWindow = lambda: pytest.fail("stale binding must fail before verification")
    with pytest.raises(worker.WindowTargetError) as caught:
        worker._restore_foreground(binding)
    assert caught.value.detail["uiTarget"]["reason"] == "NOTEPAD_BINDING_INVALID"
    assert calls == [(10, 9)] and messages == []


def test_app_launch_returns_editor_rectangle_observed_after_restore(tmp_path, monkeypatch):
    tools, gui, binding, messages = window_tools(tmp_path, monkeypatch)
    binding.clear()
    calls, state = [], {"restored": False, "activated": False}
    gui.EnumWindows = lambda callback, extra: (callback(20, extra), callback(10, extra))
    gui.EnumChildWindows = lambda hwnd, callback, extra: callback(11, extra)

    def restore(hwnd, mode):
        assert binding == {"editor": 11, "root": 10, "pid": 123}
        calls.append(("restore", hwnd, mode))
        state["restored"] = True

    def activate(hwnd):
        calls.append(("activate", hwnd))
        state["activated"] = True

    def rectangle(hwnd):
        assert state["restored"] and state["activated"], "rectangle was sampled before restore"
        assert hwnd == 11
        calls.append(("rectangle", hwnd))
        return (100, 200, 900, 700)

    gui.ShowWindow, gui.SetForegroundWindow = restore, activate
    gui.GetForegroundWindow = lambda: 11 if state["activated"] else 21
    gui.GetWindowRect = rectangle
    monkeypatch.setattr(Path, "is_file", lambda path: path.name.casefold() == "notepad.exe")

    def spawn(command, **kwargs):
        assert len(command) == 1 and Path(command[0]).name.casefold() == "notepad.exe"
        assert kwargs == {"shell": False}
        return SimpleNamespace(pid=123, poll=lambda: None)

    monkeypatch.setattr(worker.subprocess, "Popen", spawn)
    result = tools["app_tool"].function(name="notepad")
    context = json.loads(result[result.index("{"):])
    assert calls == [("restore", 10, 9), ("activate", 10), ("rectangle", 11)]
    assert context["editorRectangle"] == [100, 200, 900, 700] and context["editorPoint"] == [500, 450]
    assert context["foregroundVerification"]["verified"] is True and messages == []


@pytest.mark.parametrize("hit,root,pid,reason", [
    (21, 20, 456, "NOTEPAD_POINT_OCCLUDED"),
    (10, 10, 123, "NOTEPAD_NON_DOCUMENT_TARGET"),
    (12, 12, 123, "NOTEPAD_NON_DOCUMENT_TARGET"),
    (30, 30, 123, "NOTEPAD_NON_DOCUMENT_TARGET"),
    (31, 30, 123, "NOTEPAD_NON_DOCUMENT_TARGET"),
])
def test_point_hits_reject_input_with_process_specific_diagnosis(tmp_path, monkeypatch, hit, root, pid, reason):
    tools, gui, binding, messages = window_tools(tmp_path, monkeypatch)
    hits = []
    gui.WindowFromPoint = lambda point: hits.append(point) or hit
    for name, parameters in (("type_tool", {"loc": [90, 140], "text": "must not type", "clear": True}),
                             ("click_tool", {"loc": [90, 140]})):
        with pytest.raises(worker.WindowTargetError) as caught:
            tools[name].function(**parameters)
        target = caught.value.detail["uiTarget"]
        assert target is binding["targetError"] and target["reason"] == reason
        assert target["point"] == [90, 140]
        assert target["hitWindow"] == {"hwnd": hit, "rootHwnd": root, "processId": pid,
            "processName": "notepad.exe" if pid == 123 else "browser.exe"}
    assert hits == [(90, 140), (90, 140)] and messages == []


def test_exited_occluding_process_keeps_target_identity_and_query_failure(tmp_path, monkeypatch):
    tools, gui, binding, messages = window_tools(tmp_path, monkeypatch)
    original = sys.modules["psutil"].Process

    def process(pid):
        if pid == 456:
            raise ProcessLookupError("occluding process exited")
        return original(pid)

    sys.modules["psutil"].Process = process
    gui.WindowFromPoint = lambda point: 21
    with pytest.raises(worker.WindowTargetError) as caught:
        tools["type_tool"].function(loc=[90, 140], text="blocked", clear=True)
    target = caught.value.detail["uiTarget"]
    assert target is binding["targetError"] and target["reason"] == "NOTEPAD_POINT_OCCLUDED"
    assert target["hitWindow"] == {"hwnd": 21, "rootHwnd": 20, "processId": 456,
                                   "queryError": "ProcessLookupError"}
    assert messages == []


@pytest.mark.parametrize("complete", [False, True])
def test_worker_rounds_and_terminal_failure_keep_structured_window_evidence(tmp_path, monkeypatch, complete):
    output = io.StringIO()
    monkeypatch.setattr(worker, "_SECRET", "")
    monkeypatch.setattr(worker, "_OUTPUT", output)
    monkeypatch.setattr(worker.logging, "disable", lambda *args: None)
    monkeypatch.setenv("ANONYMIZED_TELEMETRY", "False")
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    target = {"reason": "NOTEPAD_POINT_OCCLUDED", "boundRoot": 10, "note": "secret-token"}
    foreground = {"verified": True, "attempts": 2, "foregroundRoot": 10, "boundRoot": 10}
    service = SimpleNamespace(Desktop=object())

    class Agent:
        def __init__(self, **kwargs):
            self.desktop, self.context = service.Desktop(), SimpleNamespace()
            self.emit = kwargs["event_subscriber"]

        def invoke(self, task):
            self.emit(SimpleNamespace(type=SimpleNamespace(value="tool_result"), data={
                "step": 0, "tool_name": "type_tool", "is_success": False, "content": "blocked secret-token"}))
            if complete:
                self.emit(SimpleNamespace(type=SimpleNamespace(value="done"), data={"step": 1, "content": "done"}))
            return SimpleNamespace(is_done=complete, error="target failed")

    def build(*args):
        args[-1].update({"targetError": target, "foregroundVerification": foreground})
        return [SimpleNamespace(name="type_tool")]

    monkeypatch.setattr(worker, "import_upstream", lambda: {"Agent": Agent, "service": service,
        "ChatOpenAI": lambda **kwargs: kwargs, "Registry": lambda tools: tools,
        "messages": SimpleNamespace(SystemMessage=lambda **kwargs: kwargs)})
    monkeypatch.setattr(worker, "build_tools", build)
    received = []
    monkeypatch.setattr(worker, "_receive", lambda kind: received.append(kind) or {"type": kind})
    worker.run({"protocol": 1, "apiKey": "secret-token", "workDirectory": str(tmp_path),
        "goal": {"maxRounds": 2}, "allow": {"computerUse": True, "systemWrite": False, "irreversible": False},
        "model": {"model": "fixture", "baseUrl": "https://example.invalid/v1"}})
    wire = output.getvalue()
    records = [json.loads(line) for line in wire.splitlines()]
    rounds = [item for item in records if item["type"] == "round"]
    assert len(rounds) == (2 if complete else 1) and received == ["step", "step"]
    assert all(item["data"]["uiTargetError"]["reason"] == target["reason"] for item in rounds)
    assert all(item["data"]["notepadForeground"] == foreground for item in rounds)
    if not complete:
        assert records[-1]["type"] == "error"
        assert records[-1]["detail"]["uiTarget"]["reason"] == target["reason"]
    assert "secret-token" not in wire and "[REDACTED]" in wire


def test_worker_target_failure_survives_session_report_without_replacing_transport_diagnostics(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    package = extract_package(Path(__file__).parent / "demo/orders/OneShot-standard-T-20261029-001.zip", source)
    secret = TaskLoader().load(package).secret
    script = tmp_path / "target-failure.py"
    script.write_text('''import json,sys
def read():
 return json.loads(sys.stdin.readline())
def send(value):
 print(json.dumps(value),flush=True)
c=read()
send({'type':'ready','version':'0.8.1'})
assert read()['type']=='step'
target={'reason':'NOTEPAD_POINT_OCCLUDED','boundRoot':10,'boundProcessId':123,
 'hitWindow':{'hwnd':21,'processId':456,'processName':'browser.exe'},'note':c['apiKey']}
foreground={'verified':True,'attempts':2,'boundRoot':10,'foregroundRoot':10,'note':c['apiKey']}
send({'type':'round','done':False,'data':{'name':'type_tool','status':'error',
 'uiTargetError':target,'notepadForeground':foreground}})
assert read()['type']=='step'
sys.stderr.write('owned worker diagnostic '+c['apiKey'])
sys.stderr.flush()
send({'type':'error','code':'E_ENGINE','message':'target blocked '+c['apiKey'],
 'detail':{'uiTarget':target,'phase':'forged','exitCode':-999,'stderr':'forged'}})
raise SystemExit(37)
''', encoding="utf-8")
    engine = WindowsUseEngine(_worker_script=script)
    report = tmp_path / "reports" / "target-failure.zip"
    result = Session(package, engine, work_dir=tmp_path / "work", report_path=report).start().wait(5)
    assert result["state"] == "failed" and result["reason"] == "E_ENGINE" and result["reportError"] is None
    detail = result["error"]["detail"]
    assert detail["uiTarget"]["reason"] == "NOTEPAD_POINT_OCCLUDED"
    assert detail["uiTarget"]["note"] == "[REDACTED]"
    assert detail["phase"] == "step" and detail["exitCode"] == 37
    assert detail["stderr"] == "owned worker diagnostic [REDACTED]"
    assert engine._process.poll() == 37 and not engine._worker_temp.exists()
    assert not engine._reader.is_alive() and not engine._stderr_reader.is_alive()
    with zipfile.ZipFile(report) as archive:
        session = json.loads(archive.read("data/session.json"))
        evidence = json.loads(archive.read("data/evidence.json"))
        actions = json.loads(archive.read("data/actions.json"))
        assert session["error"] == result["error"]
        assert evidence["uiTargetError"] == detail["uiTarget"]
        assert evidence["notepadForeground"]["verified"] is True
        assert evidence["notepadForeground"]["note"] == "[REDACTED]"
        assert evidence["workerDiagnostics"]["phase"] == "step"
        assert evidence["workerDiagnostics"]["exitCode"] == 37
        assert evidence["workerDiagnostics"]["stderr"] == detail["stderr"]
        assert actions[0]["data"]["uiTargetError"] == detail["uiTarget"]
        assert all(secret.encode() not in archive.read(name) for name in archive.namelist())
