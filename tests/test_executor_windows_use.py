"""Real adapter boundaries and subprocess cancellation, with no UI/model calls.

Transport fixtures speak the private protocol; they are explicitly test doubles
and do not claim to validate the external Agent's desktop task completion.
"""
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import types
import zipfile

import pytest

from builder.executor import ExecutorError, Session, TaskLoader
from builder.executor.adapters.windows_use import WindowsUseEngine, WINDOWS_USE_VERSION, _spawn_owned
from builder.executor.adapters import windows_use_worker
from builder.executor.adapters.windows_use_worker import workspace_path
from builder.executor.package import extract_package


@pytest.fixture(autouse=True)
def isolated_worker_temporary_root(monkeypatch: pytest.MonkeyPatch):
    # Exercise the same short application path without writing test data to
    # the user's real OneShot directory or depending on pytest's deep cwd.
    with tempfile.TemporaryDirectory(prefix="os-wu-") as directory:
        monkeypatch.setenv("LOCALAPPDATA", directory)
        yield Path(directory) / "OneShot" / "tmp"


WORKER = '''import json,os,sys,time
def send(v):
 print(json.dumps(v),flush=True)
def read():
 return json.loads(sys.stdin.readline())
c=read()
assert c['type']=='prepare'
assert 'unit-secret' not in ' '.join(sys.argv)
assert os.environ.get('OPENAI_API_KEY') is None
send({'type':'ready','version':'0.8.1'})
assert read()['type']=='step'
send({'type':'question','question':{'id':'q1','text':'continue?'}})
a=read()
assert a=={'type':'answer','id':'q1','answer':'yes'}
send({'type':'round','done':False,'data':{'name':'workspace_file_tool','status':'ok','result':c['apiKey'],'engineEvents':[{'kind':'thought','data':{'step':0,'thought':'plan'}},{'kind':'tool_result','data':{'step':0,'is_success':True,'content':c['apiKey']}}]}})
assert read()['type']=='step'
send({'type':'round','done':True,'data':{'summary':'complete','engineEvents':[{'kind':'done','data':{'step':1,'content':'complete'}}]}})
sys.stdin.read()  # Graceful EOF lets a onefile bootloader remove its extraction.
'''


def values(tmp_path: Path) -> tuple[dict, dict, dict]:
    work = tmp_path / "work"
    work.mkdir()
    return ({"objective": "unit test", "successCriteria": ["fixture"], "maxRounds": 3, "deadlineMinutes": 5},
            {"workDirectory": str(work), "model": {"baseUrl": "https://example.invalid/v1", "model": "unit", "vision": False},
             "apiKey": "unit-secret", "context": {}},
            {"computerUse": False, "systemWrite": False, "irreversible": False})


def test_round_transport_asks_core_and_redacts_evidence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / "worker.py"
    script.write_text(WORKER, encoding="utf-8")
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated-user-secret")
    engine = WindowsUseEngine(_worker_script=script)
    asked = []
    engine.ask = lambda question: asked.append(question) or "yes"
    goal, tools, allow = values(tmp_path)
    before = deepcopy((goal, tools, allow))
    try:
        engine.prepare(goal, tools, allow)
        event = engine.step()
        assert event.kind == "tool" and event.data["result"] == "[REDACTED]"
        assert len(asked) == 1 and asked[0]["id"] == "q1"
        event = engine.step()
        assert event.kind == "done" and event.data["summary"] == "complete"
        evidence = engine.evidence()
        assert evidence["engine"] == "windows-use" and evidence["version"] == WINDOWS_USE_VERSION
        assert evidence["rounds"] == 2 and evidence["simulated"] is False
        assert "unit-secret" not in json.dumps(evidence)
        assert (goal, tools, allow) == before
    finally:
        engine.stop("COMPLETED")
    assert engine._process.poll() is not None


def test_host_selected_worker_command_preserves_private_transport(tmp_path: Path) -> None:
    script = tmp_path / "packaged worker.py"
    script.write_text(WORKER, encoding="utf-8")
    command = [sys.executable, "-B", "-u", str(script)]
    engine = WindowsUseEngine(worker_command=command)
    command.clear()  # Retain the host's command snapshot, not a mutable alias.
    engine.ask = lambda question: "yes"
    try:
        engine.prepare(*values(tmp_path))
        assert engine.step().kind == "tool"
        assert engine.step().kind == "done"
    finally:
        engine.stop("COMPLETED")
    assert engine._process.poll() is not None
    assert "unit-secret" not in json.dumps(engine.evidence())


@pytest.mark.parametrize("command", ["worker.exe", [], [""], ["worker.exe", "bad\0arg"], [123]])
def test_invalid_host_worker_command_is_rejected(command) -> None:
    with pytest.raises(ValueError):
        WindowsUseEngine(worker_command=command)


@pytest.mark.parametrize("permission", ["systemWrite", "irreversible"])
def test_unsafe_capability_rejected_before_start(tmp_path: Path, permission: str) -> None:
    goal, tools, allow = values(tmp_path)
    allow[permission] = True
    engine = WindowsUseEngine()
    with pytest.raises(ExecutorError) as caught:
        engine.prepare(goal, tools, allow)
    assert caught.value.code == "E_CAPABILITY" and engine._process is None


def test_missing_key_never_falls_back_to_user_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    goal, tools, allow = values(tmp_path)
    tools["apiKey"] = ""
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated-real-key")
    engine = WindowsUseEngine()
    with pytest.raises(ExecutorError, match="密钥"):
        engine.prepare(goal, tools, allow)
    assert engine._process is None


def test_stop_interrupts_blocked_worker_and_joins_reader(tmp_path: Path) -> None:
    script = tmp_path / "blocking.py"
    script.write_text("import json,sys,time\nc=json.loads(sys.stdin.readline())\nprint(json.dumps({'type':'ready','version':'0.8.1'}),flush=True)\nsys.stdin.readline()\ntime.sleep(60)\n", encoding="utf-8")
    engine = WindowsUseEngine(_worker_script=script)
    engine.prepare(*values(tmp_path))
    errors = []

    def blocked():
        try:
            engine.step()
        except ExecutorError as exc:
            errors.append(exc.code)

    thread = threading.Thread(target=blocked)
    thread.start()
    time.sleep(0.05)
    started = time.monotonic()
    engine.stop("USER_CANCELLED")
    thread.join(timeout=3)
    assert time.monotonic() - started < 3
    assert not thread.is_alive() and errors
    assert engine._process.poll() is not None and not engine._reader.is_alive()
    assert not engine._stderr_reader.is_alive()


def test_stop_owns_descendant_process_tree(tmp_path: Path) -> None:
    script = tmp_path / "tree.py"
    # Spawn at the earliest executed instruction, like a onefile bootloader.
    script.write_text("import json,subprocess,sys,time\np=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'])\nc=json.loads(sys.stdin.readline())\nprint(json.dumps({'type':'ready','version':'0.8.1','childPid':p.pid}),flush=True)\ntime.sleep(60)\n", encoding="utf-8")
    engine = WindowsUseEngine(_worker_script=script)
    original_receive = engine._receive
    child = []

    def receive(timeout):
        message = original_receive(timeout)
        if "childPid" in message:
            child.append(message["childPid"])
        return message

    engine._receive = receive
    engine.prepare(*values(tmp_path))
    engine.stop("USER_CANCELLED")
    assert engine._process.poll() is not None
    if os.name == "nt":
        import ctypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel.OpenProcess(0x100000, False, child[0])
        if handle:
            try:
                assert kernel.WaitForSingleObject(handle, 3000) == 0
            finally:
                kernel.CloseHandle(handle)
    else:
        with pytest.raises(ProcessLookupError):
            os.kill(child[0], 0)


def test_unknown_upstream_version_is_rejected_and_worker_stopped(tmp_path: Path) -> None:
    script = tmp_path / "wrong.py"
    script.write_text("import json,sys,time\nsys.stdin.readline()\nprint(json.dumps({'type':'ready','version':'999'}),flush=True)\ntime.sleep(60)\n", encoding="utf-8")
    engine = WindowsUseEngine(_worker_script=script)
    with pytest.raises(ExecutorError, match="版本"):
        engine.prepare(*values(tmp_path))
    assert engine._process.poll() is not None


@pytest.mark.parametrize("value", ["../outside", "nested/../../outside", "C:/Windows/file", "file:stream",
                                    "/absolute", "\\network\\file", "CON", "folder/COM1.txt", "COM¹.txt", "LPT²", "space ", "dot.", "a//b"])
def test_workspace_files_reject_unsafe_paths(tmp_path: Path, value: str) -> None:
    with pytest.raises(ValueError):
        workspace_path(tmp_path, value)


def test_workspace_files_stay_beneath_output(tmp_path: Path) -> None:
    assert workspace_path(tmp_path, "nested/中文.txt") == tmp_path / "nested" / "中文.txt"


def test_worker_module_does_not_import_gui_sdk_on_normal_import() -> None:
    script = Path(__file__).parents[1] / "builder/executor/adapters/windows_use_worker.py"
    result = subprocess.run([sys.executable, "-B", "-c",
        "import runpy,sys; runpy.run_path(sys.argv[1]); "
        "assert 'windows_use' not in sys.modules and 'win32gui' not in sys.modules", str(script)], capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr.decode(errors="replace")


def test_worker_and_parent_redact_secrets_in_dictionary_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = WindowsUseEngine()
    engine._secret = "unit-secret"
    monkeypatch.setattr(windows_use_worker, "_SECRET", "unit-secret")
    value = {"unit-secret": {"prefix-unit-secret-suffix": "unit-secret"}, "apiKey": "other"}
    for result in (engine._redact(value), windows_use_worker._redact(value)):
        assert "unit-secret" not in json.dumps(result)
        assert result["[REDACTED]"]["prefix-[REDACTED]-suffix"] == "[REDACTED]"


def policy_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, computer_use: bool = True):
    """Use dependency stubs to exercise our policy functions without UI/SDKs.

    Pydantic schema compatibility is separately checked in the real-env probe;
    these tests call guarded tool functions and assert no global input occurs.
    """
    pydantic = types.ModuleType("pydantic")
    pydantic.BaseModel = type("BaseModel", (), {})
    pydantic.ConfigDict = dict
    pydantic.Field = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, "pydantic", pydantic)

    class Tool:
        def __init__(self, name, model=None):
            self.name, self.model = name, model
        def __call__(self, function):
            self.function = function
            return self

    binding = {"editor": 11, "root": 10, "pid": 123}
    desktop = types.SimpleNamespace(type=lambda **kwargs: pytest.fail("must never call global Desktop.type"),
                                    click=lambda *args: pytest.fail("must never call global Desktop.click"),
                                    shortcut=lambda *args: pytest.fail("must never call global Desktop.shortcut"))
    messages = []
    monkeypatch.setattr(windows_use_worker, "_edit_message", lambda *args: messages.append(args) or 1)
    monkeypatch.setattr(windows_use_worker, "_edit_text", lambda hwnd: "previous")
    gui = types.ModuleType("win32gui")
    gui.IsWindow = lambda hwnd: True
    gui.GetAncestor = lambda hwnd, flag: 10
    gui.GetClassName = lambda hwnd: "Edit" if hwnd == 11 else "Notepad"
    gui.WindowFromPoint = lambda loc: 11
    gui.ScreenToClient = lambda hwnd, loc: loc
    process = types.ModuleType("win32process")
    process.GetWindowThreadProcessId = lambda hwnd: (1, 123)
    psutil = types.ModuleType("psutil")
    psutil.Process = lambda pid: types.SimpleNamespace(name=lambda: "notepad.exe")
    monkeypatch.setitem(sys.modules, "win32gui", gui)
    monkeypatch.setitem(sys.modules, "win32process", process)
    monkeypatch.setitem(sys.modules, "psutil", psutil)
    registered = windows_use_worker.build_tools({"Tool": Tool},
        {"workDirectory": str(tmp_path), "allow": {"computerUse": computer_use}}, desktop, [], [], binding)
    return {tool.name: tool for tool in registered}, gui, binding, messages


def test_no_computer_use_exposes_no_ui_or_shell_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tools, _, _, _ = policy_tools(tmp_path, monkeypatch, computer_use=False)
    assert set(tools) == {"done_tool", "ask_tool", "workspace_file_tool", "wait_tool"}


@pytest.mark.parametrize("target_class,target_handle", [("#32768", 12), ("#32770", 12), ("Notepad", 10), ("Button", 12)])
def test_menu_title_button_and_dialog_cannot_receive_type_or_click(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                target_class: str, target_handle: int) -> None:
    tools, gui, _, messages = policy_tools(tmp_path, monkeypatch)
    gui.WindowFromPoint = lambda loc: target_handle
    gui.GetClassName = lambda hwnd: target_class if hwnd == target_handle else "Edit"
    for name, parameters in (("type_tool", {"loc": [10, 10], "text": "C:/outside.txt\n", "clear": True}),
                             ("click_tool", {"loc": [10, 10]})):
        with pytest.raises(PermissionError):
            tools[name].function(**parameters)
    assert messages == []


def test_text_is_directed_to_bound_edit_without_click_or_global_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tools, _, _, messages = policy_tools(tmp_path, monkeypatch)
    tools["type_tool"].function(loc=[10, 10], text="literal\ntext\t", clear=True)
    assert messages == [(11, 0x000C, 0, "literal\ntext\t")]
    tools["shortcut_tool"].function(shortcut="ctrl+a")
    assert messages[-1] == (11, 0x00B1, 0, -1)
    with pytest.raises(PermissionError):
        tools["shortcut_tool"].function(shortcut="win+r")
    with pytest.raises(ValueError, match="boolean"):
        tools["type_tool"].function(loc=[10, 10], text="text", clear="false")


def test_unbound_editor_returns_no_desktop_information(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, gui, binding, _ = policy_tools(tmp_path, monkeypatch)
    binding.clear()
    gui.GetWindowText = lambda *args: pytest.fail("must not enumerate/read another app")
    assert "No session document" in windows_use_worker.editor_state(binding)


def test_bound_context_reads_only_editor_text_and_rectangle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, gui, binding, _ = policy_tools(tmp_path, monkeypatch)
    gui.GetWindowRect = lambda hwnd: (10, 20, 110, 220)
    gui.EnumWindows = lambda *args: pytest.fail("must not enumerate unrelated windows")
    state = json.loads(windows_use_worker.editor_state(binding))
    assert state["editorPoint"] == [60, 120]
    assert state["text"] == "previous"


def test_workspace_write_and_read_records_only_bounded_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tools, _, _, _ = policy_tools(tmp_path, monkeypatch, computer_use=False)
    file_tool = tools["workspace_file_tool"].function
    assert file_tool(mode="write", path="nested/中文.txt", content="验收内容") == "Wrote output/nested/中文.txt"
    assert file_tool(mode="read", path="nested/中文.txt") == "验收内容"
    assert json.loads(file_tool(mode="list")) == ["nested/中文.txt"]
    with pytest.raises(ValueError):
        file_tool(mode="write", path="../outside.txt", content="blocked")
    assert not (tmp_path / "outside.txt").exists()


def test_worker_completion_uses_graceful_eof_and_cleans_only_private_temp(tmp_path: Path,
        isolated_worker_temporary_root: Path) -> None:
    script = tmp_path / "worker.py"
    script.write_text(WORKER, encoding="utf-8")
    unrelated = tmp_path / "unrelated-temp"
    unrelated.mkdir()
    (unrelated / "keep.txt").write_bytes(b"user data")
    engine = WindowsUseEngine(_worker_script=script)
    engine.ask = lambda question: "yes"
    engine.prepare(*values(tmp_path))
    owned = engine._worker_temp
    assert owned.parent == isolated_worker_temporary_root and owned.exists()
    assert engine._worker_temp_root_identity == (owned.parent.stat().st_dev, owned.parent.stat().st_ino)
    assert not owned.is_relative_to(tmp_path / "work")
    (owned / "_MEI-test").mkdir()
    (owned / "_MEI-test" / "payload.dll").write_bytes(b"simulated extraction")
    engine.step()
    engine.step()
    engine.stop("COMPLETED")
    assert engine.evidence()["workerExit"] == "graceful"
    assert engine.evidence()["workerTemporaryCleanup"] == "removed"
    assert not owned.exists()
    assert (unrelated / "keep.txt").read_bytes() == b"user data"


def test_cancel_cleans_private_extraction_after_owned_tree_exits(tmp_path: Path) -> None:
    script = tmp_path / "cancel.py"
    script.write_text("import json,os,pathlib,sys,time\nc=json.loads(sys.stdin.readline())\np=pathlib.Path(os.environ['TEMP'])/'_MEI-unit'\np.mkdir()\n(p/'payload.dll').write_bytes(b'payload')\nprint(json.dumps({'type':'ready','version':'0.8.1'}),flush=True)\ntime.sleep(60)\n", encoding="utf-8")
    engine = WindowsUseEngine(_worker_script=script)
    engine.prepare(*values(tmp_path))
    assert (engine._worker_temp / "_MEI-unit" / "payload.dll").exists()
    engine.stop("USER_CANCELLED")
    assert engine._process.poll() is not None and not engine._worker_temp.exists()
    assert engine.evidence()["workerTemporaryCleanup"] == "removed"


def test_private_temp_replacement_is_retained(tmp_path: Path) -> None:
    script = tmp_path / "worker.py"
    script.write_text(WORKER, encoding="utf-8")
    engine = WindowsUseEngine(_worker_script=script)
    engine.prepare(*values(tmp_path))
    owned = engine._worker_temp
    original = owned.with_name("original-owned-temp")
    owned.rename(original)
    owned.mkdir()
    (owned / "unrelated.txt").write_bytes(b"unrelated replacement")
    with pytest.raises(ExecutorError, match="临时目录清理失败"):
        engine.stop("USER_CANCELLED")
    assert owned.exists() and original.exists()
    assert (owned / "unrelated.txt").read_bytes() == b"unrelated replacement"
    assert engine.evidence()["workerTemporaryCleanup"] == "retained"
    assert str(owned) in engine.evidence()["warnings"][-1]


def test_spawn_owned_assigns_job_before_resuming_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if os.name != "nt":
        pytest.skip("Windows suspended launch contract")
    from builder.executor.adapters import windows_use
    original_resume = windows_use._resume_primary_thread
    observed = []

    def resume(process):
        # The child cannot have executed this write before its Job is ready.
        assert not (tmp_path / "started.txt").exists()
        observed.append(process.pid)
        original_resume(process)

    monkeypatch.setattr(windows_use, "_resume_primary_thread", resume)
    process, job = _spawn_owned([sys.executable, "-B", "-c", "from pathlib import Path; import time; Path('started.txt').write_text('started'); time.sleep(60)"],
                                cwd=tmp_path, env=os.environ.copy(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 5
        while not (tmp_path / "started.txt").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert observed == [process.pid] and (tmp_path / "started.txt").exists()
    finally:
        job.close()
        process.wait(timeout=5)
        process.stdout.close()


def test_failed_resume_kills_suspended_owned_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if os.name != "nt":
        pytest.skip("Windows suspended launch contract")
    from builder.executor.adapters import windows_use
    process_holder = []

    def fail_resume(process):
        process_holder.append(process)
        raise RuntimeError("injected resume failure")

    monkeypatch.setattr(windows_use, "_resume_primary_thread", fail_resume)
    with pytest.raises(RuntimeError, match="resume failure"):
        _spawn_owned([sys.executable, "-B", "-c", "raise SystemExit('must not execute')"],
                     cwd=tmp_path, env=os.environ.copy(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    assert len(process_holder) == 1 and process_holder[0].poll() is not None


def test_prepare_exit_reports_phase_exitcode_and_split_secret_stderr(tmp_path: Path) -> None:
    script = tmp_path / "prepare-failed.py"
    script.write_text("""import json,os,sys,time
c=json.loads(sys.stdin.readline())
os.write(2, 'prepare 中文失败 token='.encode('utf-8') + c['apiKey'][:5].encode())
time.sleep(0.03)
os.write(2, c['apiKey'][5:].encode() + b'\\nTraceback: initialization failed\\n')
raise SystemExit(37)
""", encoding="utf-8")
    engine = WindowsUseEngine(_worker_script=script)
    with pytest.raises(ExecutorError, match="提前退出") as caught:
        engine.prepare(*values(tmp_path))
    detail = caught.value.detail
    assert detail["phase"] == "prepare" and detail["exitCode"] == 37
    assert "prepare 中文失败 token=[REDACTED]" in detail["stderr"]
    assert "Traceback: initialization failed" in detail["stderr"]
    assert not detail["stderrTruncated"]
    assert "unit-secret" not in json.dumps(caught.value.as_dict())
    assert engine.evidence()["workerDiagnostics"] == detail
    assert not engine._reader.is_alive() and not engine._stderr_reader.is_alive()
    assert (tmp_path / "work").exists()


def test_stderr_flood_does_not_block_ready_and_retains_only_bounded_tail(tmp_path: Path) -> None:
    script = tmp_path / "noisy.py"
    script.write_text("""import json,sys
c=json.loads(sys.stdin.readline())
sys.stderr.buffer.write(b'x' * (256 * 1024) + b' final-error token=' + c['apiKey'].encode() + b' end')
sys.stderr.buffer.flush()
print(json.dumps({'type':'ready','version':'0.8.1'}),flush=True)
sys.stdin.readline()
raise SystemExit(9)
""", encoding="utf-8")
    engine = WindowsUseEngine(_worker_script=script, startup_timeout=5)
    try:
        engine.prepare(*values(tmp_path))
        with pytest.raises(ExecutorError, match="提前退出") as caught:
            engine.step()
        detail = caught.value.detail
        assert detail["phase"] == "step" and detail["exitCode"] == 9
        assert detail["stderrBytes"] > 64 * 1024 and detail["stderrTruncated"]
        assert len(detail["stderr"]) <= 32 * 1024
        assert detail["stderr"].endswith(" final-error token=[REDACTED] end")
        assert "unit-secret" not in json.dumps(detail)
    finally:
        engine.stop("TEST_COMPLETE")
    assert not engine._stderr_reader.is_alive()


def test_stderr_tail_cut_drops_key_fragment_at_retained_boundary() -> None:
    engine = WindowsUseEngine()
    engine._secret = "unit-secret"
    # The visible tail would begin six characters into the known key. The
    # private overlap must recognize and drop that fragment before publishing.
    engine._append_stderr("z" * 100 + "unit-")
    engine._append_stderr("secret" + "T" * (32 * 1024 - 5))
    detail = engine._worker_diagnostics()
    assert detail["stderr"] == "T" * (32 * 1024 - 5)
    assert detail["stderrTruncated"]
    assert "secret" not in json.dumps(engine.evidence())


def test_stop_joins_stderr_reader_after_unterminated_output(tmp_path: Path) -> None:
    script = tmp_path / "stderr-blocked.py"
    script.write_text("""import json,sys,time
c=json.loads(sys.stdin.readline())
sys.stderr.write('no newline token=' + c['apiKey'])
sys.stderr.flush()
print(json.dumps({'type':'ready','version':'0.8.1'}),flush=True)
time.sleep(60)
""", encoding="utf-8")
    engine = WindowsUseEngine(_worker_script=script)
    engine.prepare(*values(tmp_path))
    started = time.monotonic()
    engine.stop("USER_CANCELLED")
    assert time.monotonic() - started < 3
    assert not engine._reader.is_alive() and not engine._stderr_reader.is_alive()
    assert engine.evidence()["workerDiagnostics"]["stderr"] == "no newline token=[REDACTED]"
    assert "unit-secret" not in json.dumps(engine.evidence())


def test_prepare_failure_report_contains_diagnostics_and_preserves_work(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    package = extract_package(Path(__file__).parent / "demo/orders/OneShot-standard-T-20261029-001.zip", source)
    secret = TaskLoader().load(package).secret
    script = tmp_path / "failed-for-report.py"
    script.write_text("""import json,sys
c=json.loads(sys.stdin.readline())
sys.stderr.write('frozen prepare failed: ' + c['apiKey'] + '\\n')
sys.stderr.flush()
raise SystemExit(23)
""", encoding="utf-8")
    engine = WindowsUseEngine(_worker_script=script)
    report = tmp_path / "reports" / "report.zip"
    result = Session(package, engine, work_dir=tmp_path / "work", report_path=report).start().wait(5)
    assert result["state"] == "failed" and result["reason"] == "E_ENGINE"
    assert result["error"]["detail"]["phase"] == "prepare"
    assert result["error"]["detail"]["exitCode"] == 23
    assert result["cleanup"]["preserveScene"] and (tmp_path / "work").exists()
    with zipfile.ZipFile(report) as archive:
        evidence = json.loads(archive.read("data/evidence.json"))
        assert evidence["workerDiagnostics"]["exitCode"] == 23
        assert "frozen prepare failed: [REDACTED]" in evidence["workerDiagnostics"]["stderr"]
        assert all(secret.encode() not in archive.read(name) for name in archive.namelist())


def test_cancel_inside_worker_question_reports_started_and_completed_rounds(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    package = extract_package(Path(__file__).parent / "demo/orders/OneShot-standard-T-20261029-001.zip", source)
    script = tmp_path / "question-worker.py"
    script.write_text("""import json,sys
from pathlib import Path
def read():
 return json.loads(sys.stdin.readline())
def send(value):
 print(json.dumps(value),flush=True)
c=read()
assert c['type']=='prepare'
work=Path(c['workDirectory'])
(work/'scene.txt').write_text('keep cancellation scene',encoding='utf-8')
send({'type':'ready','version':'0.8.1'})
for number in (1,2):
 assert read()['type']=='step'
 send({'type':'round','done':False,'data':{'name':'fixture_tool','status':'ok','round':number}})
assert read()['type']=='step'
send({'type':'question','question':{'id':'cancel-third-step','text':'Continue?'}})
message=read()  # Remain inside the third step until cancellation kills us.
if message.get('type')=='answer':
 (work/'unexpected-answer.json').write_text(json.dumps(message),encoding='utf-8')
raise RuntimeError('question must be cancelled without an answer')
""", encoding="utf-8")
    engine = WindowsUseEngine(_worker_script=script)
    report = tmp_path / "reports" / "cancelled.zip"
    question_ready = threading.Event()

    def on_event(event):
        if event["kind"] == "question":
            question_ready.set()

    work = tmp_path / "work"
    session = Session(package, engine, work_dir=work, report_path=report, on_event=on_event).start()
    try:
        assert question_ready.wait(5), "worker did not ask during its third step"
        status = session.status()
        assert status["state"] == "waiting_user" and status["rounds"] == 3
        assert status["pendingQuestion"]["id"] == "cancel-third-step"
        private_temp = engine._worker_temp
        assert private_temp.exists() and engine._process.poll() is None
        assert session.cancel()
        result = session.wait(5)
    finally:
        session.cancel()
        session.wait(5)

    assert result["state"] == "cancelled" and result["reason"] == "USER_CANCELLED"
    assert result["rounds"] == 3 and result["reportError"] is None
    assert result["cleanup"]["preserveScene"] and result["cleanup"]["work"] == "retain"
    assert (work / "scene.txt").read_text(encoding="utf-8") == "keep cancellation scene"
    assert not (work / "unexpected-answer.json").exists()
    assert not private_temp.exists() and engine._process.poll() is not None
    assert not engine._reader.is_alive() and not engine._stderr_reader.is_alive()
    with zipfile.ZipFile(report) as archive:
        reported_session = json.loads(archive.read("data/session.json"))
        evidence = json.loads(archive.read("data/evidence.json"))
        events = [json.loads(line) for line in archive.read("data/session.jsonl").splitlines()]
        assert reported_session["rounds"] == evidence["rounds"] == result["rounds"] == 3
        assert evidence["engineCompletedRounds"] == 2
        assert evidence["stopReason"] == "USER_CANCELLED"
        assert evidence["workerTemporaryCleanup"] == "removed"
        assert reported_session["cleanup"] == result["cleanup"]
        assert "    轮次：3\n" in archive.read("summary.md").decode("utf-8")
        assert "<th>轮次</th><td>3</td>" in archive.read("index.html").decode("utf-8")
        assert [event["data"]["state"] for event in events if event["kind"] == "state"] == [
            "preparing", "running", "waiting_user", "finishing", "cancelled"]
        assert [event["data"]["id"] for event in events if event["kind"] == "question"] == ["cancel-third-step"]
        assert not any(event["kind"] == "answer" for event in events)


def test_long_work_uses_short_owned_temp_without_changing_host_temp(tmp_path: Path,
        isolated_worker_temporary_root: Path) -> None:
    # tmp_path already includes basetemp and pytest's per-test directory. Pad
    # only the remaining UTF-16 budget instead of stacking fixed long names.
    base_units = len(str(tmp_path).encode("utf-16-le", errors="surrogatepass")) // 2
    prefix = "long-work-"
    minimum_units = base_units + 1 + len(prefix) + 1
    if os.name == "nt" and minimum_units > 240:
        pytest.skip("basetemp is too deep to build a distinct long work path "
                    f"within the 240 UTF-16 unit test budget (tmp_path={base_units} units)")
    target_units = max(198, minimum_units)
    long_work = tmp_path / (prefix + "x" * (target_units - base_units - 1 - len(prefix)))
    script = tmp_path / "worker.py"
    script.write_text(WORKER, encoding="utf-8")
    goal, tools, allow = values(tmp_path)
    long_work.mkdir(parents=True)
    tools["workDirectory"] = str(long_work)
    original_temp = os.environ.get("TEMP"), os.environ.get("TMP")
    engine = WindowsUseEngine(_worker_script=script)
    try:
        engine.prepare(goal, tools, allow)
        owned = engine._worker_temp
        assert owned.parent == isolated_worker_temporary_root and not owned.is_relative_to(long_work)
        if os.name == "nt":
            assert len(str(long_work).encode("utf-16-le", errors="surrogatepass")) // 2 <= 240
            assert len(str(owned).encode("utf-16-le", errors="surrogatepass")) // 2 <= 120
    finally:
        engine.stop("USER_CANCELLED")
    assert not owned.exists() and long_work.exists()
    assert (os.environ.get("TEMP"), os.environ.get("TMP")) == original_temp


def test_replaced_application_temp_root_is_retained(tmp_path: Path) -> None:
    script = tmp_path / "worker.py"
    script.write_text(WORKER, encoding="utf-8")
    engine = WindowsUseEngine(_worker_script=script)
    engine.prepare(*values(tmp_path))
    root, owned = engine._worker_temp_root, engine._worker_temp
    original = root.with_name("original-root")
    root.rename(original)
    root.mkdir()
    replacement = root / owned.name
    replacement.mkdir()
    (replacement / "keep.txt").write_text("unrelated", encoding="utf-8")
    with pytest.raises(ExecutorError, match="临时目录清理失败") as caught:
        engine.stop("USER_CANCELLED")
    assert caught.value.detail["temporaryDirectory"] == str(owned)
    assert (replacement / "keep.txt").read_text(encoding="utf-8") == "unrelated"
    assert (original / owned.name).exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows onefile path budget")
def test_overlong_local_appdata_fails_before_start_with_actionable_path(tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    base = tmp_path / ("a" * 100)
    monkeypatch.setenv("LOCALAPPDATA", str(base))
    engine = WindowsUseEngine()
    monkeypatch.setattr(engine, "_worker_temp_candidates", lambda: [base / "OneShot" / "tmp"])
    with pytest.raises(ExecutorError, match="足够短的安全临时目录") as caught:
        engine.prepare(*values(tmp_path))
    assert engine._process is None and not base.exists()
    attempt = caught.value.detail["temporaryAttempts"][0]
    assert attempt["temporaryRoot"] == str(base / "OneShot" / "tmp")
    assert attempt["pathLength"] > attempt["maximumLength"]


def test_linked_application_temp_root_is_rejected_before_start(tmp_path: Path,
        isolated_worker_temporary_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "other"
    target.mkdir()
    root = isolated_worker_temporary_root
    root.parent.mkdir()
    if os.name == "nt":
        linked = subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(root), str(target)], capture_output=True)
        assert linked.returncode == 0
    else:
        root.symlink_to(target, target_is_directory=True)
    engine = WindowsUseEngine()
    monkeypatch.setattr(engine, "_worker_temp_candidates", lambda: [root])
    try:
        with pytest.raises(ExecutorError, match="安全临时目录"):
            engine.prepare(*values(tmp_path))
        assert engine._process is None and list(target.iterdir()) == []
    finally:
        # Remove only this exact junction/link, never recurse into its target.
        if os.name == "nt":
            root.rmdir()
        else:
            root.unlink()


def test_failed_external_temp_cleanup_preserves_session_work_and_reports_path(tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    from builder.executor.adapters import windows_use
    source = tmp_path / "source"
    source.mkdir()
    package = extract_package(Path(__file__).parent / "demo/orders/OneShot-standard-T-20261029-001.zip", source)
    script = tmp_path / "done.py"
    script.write_text("""import json,sys
sys.stdin.readline()
print(json.dumps({'type':'ready','version':'0.8.1'}),flush=True)
sys.stdin.readline()
print(json.dumps({'type':'round','done':True,'data':{'summary':'done'}}),flush=True)
sys.stdin.read()
""", encoding="utf-8")
    original = windows_use.shutil.rmtree

    def deny_worker_temp(path, *args, **kwargs):
        if Path(path).name.startswith("wu-"):
            raise PermissionError("injected locked extraction")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(windows_use.shutil, "rmtree", deny_worker_temp)
    engine = WindowsUseEngine(_worker_script=script)
    report = tmp_path / "reports" / "report.zip"
    result = Session(package, engine, work_dir=tmp_path / "work", report_path=report).start().wait(5)
    assert result["state"] == "failed" and result["reason"] == "E_ENGINE_STOP"
    assert result["cleanup"]["preserveScene"] and (tmp_path / "work").exists()
    assert engine._worker_temp.exists()
    with zipfile.ZipFile(report) as archive:
        evidence = json.loads(archive.read("data/evidence.json"))
        assert evidence["workerTemporaryCleanup"] == "retained"
        assert str(engine._worker_temp) in evidence["warnings"][-1]


@pytest.mark.parametrize("suffix", ["u", "unit-", "unit-secre"])
def test_incomplete_key_suffix_is_redacted_in_terminal_stderr_snapshot(suffix: str) -> None:
    engine = WindowsUseEngine()
    engine._secret = "unit-secret"
    engine._append_stderr("error token=" + suffix)
    assert engine._worker_diagnostics()["stderr"] == "error token=[REDACTED]"


def test_overlapping_key_occurrences_crossing_tail_cut_are_all_dropped() -> None:
    engine = WindowsUseEngine()
    engine._secret = "ababa"
    engine._append_stderr("z" * 100 + "abababa" + "T" * (32 * 1024 - 3))
    assert engine._worker_diagnostics()["stderr"] == "T" * (32 * 1024 - 3)


def test_unwritable_temp_candidate_falls_back_without_changing_permissions(tmp_path: Path,
        isolated_worker_temporary_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / "worker.py"
    script.write_text(WORKER, encoding="utf-8")
    blocked = isolated_worker_temporary_root.with_name("blocked")
    selected = isolated_worker_temporary_root
    original = Path.mkdir

    def mkdir(path, *args, **kwargs):
        if path == blocked:
            raise PermissionError(13, "injected denied candidate", str(path))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", mkdir)
    engine = WindowsUseEngine(_worker_script=script)
    monkeypatch.setattr(engine, "_worker_temp_candidates", lambda: [blocked, selected])
    engine.prepare(*values(tmp_path))
    assert engine._worker_temp.parent == selected
    attempts = engine.evidence()["workerTemporaryAttempts"]
    assert attempts[0]["reason"] == "PermissionError" and attempts[0]["errno"] == 13
    assert attempts[0]["operation"] == "createRoot" and attempts[0]["failurePath"] == str(blocked)
    assert attempts[1]["reason"] == "SELECTED"
    context = engine.evidence()["workerTemporaryAllocator"]
    assert context["processRole"] == "executor" and context["processId"] == os.getpid()
    assert context["workerStarted"] is False and context["processId"] != engine._process.pid
    if os.name == "nt":
        assert context["tokenSource"] in {"thread", "process"} and "contextError" not in context
        assert context["userSid"].startswith("S-1-") and context["integritySid"].startswith("S-1-16-")
    engine.stop("USER_CANCELLED")
    assert not engine._worker_temp.exists() and selected.exists() and not blocked.exists()


def test_allocator_context_query_failure_does_not_prevent_worker_preparation(tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / "worker.py"
    script.write_text(WORKER, encoding="utf-8")

    def unavailable():
        raise OSError("token query unavailable")

    monkeypatch.setattr("builder.executor.adapters.windows_use.allocator_context", unavailable)
    engine = WindowsUseEngine(_worker_script=script)
    try:
        engine.prepare(*values(tmp_path))
        assert engine.evidence()["workerTemporaryAllocator"] == {
            "processRole": "executor", "processId": os.getpid(), "workerStarted": False,
            "contextError": {"type": "OSError"}}
    finally:
        engine.stop("USER_CANCELLED")


def test_chinese_and_non_bmp_answer_roundtrips_over_ascii_json_wire(tmp_path: Path) -> None:
    script = tmp_path / "unicode-answer.py"
    script.write_text('''import json,sys
def read():
 raw=sys.stdin.buffer.readline()
 assert raw.isascii(), "Parent protocol must be ASCII JSON"
 return json.loads(raw)
c=read()
print(json.dumps({'type':'ready','version':'0.8.1'}),flush=True)
assert read()['type']=='step'
print(json.dumps({'type':'question','question':{'id':'q1','text':'continue?'}}),flush=True)
a=read()
assert a['type']=='answer'
print(json.dumps({'type':'round','done':True,'data':{'summary':a['answer']}}),flush=True)
sys.stdin.read()
''', encoding="utf-8")
    answer = "已确认中文输入正确，继续完成。\U0001f527"
    engine = WindowsUseEngine(_worker_script=script)
    engine.ask = lambda question: answer
    try:
        engine.prepare(*values(tmp_path))
        event = engine.step()
        assert event.kind == "done" and event.data["summary"] == answer
    finally:
        engine.stop("COMPLETED")
    assert engine._process.returncode == 0 and engine.evidence()["workerExit"] == "graceful"


def test_invalid_answer_is_not_misreported_as_closed_worker_pipe(tmp_path: Path) -> None:
    script = tmp_path / "answer-waiting.py"
    script.write_text('''import json,sys,time
json.loads(sys.stdin.readline())
print(json.dumps({'type':'ready','version':'0.8.1'}),flush=True)
sys.stdin.readline()
print(json.dumps({'type':'question','question':{'id':'q1','text':'continue?'}}),flush=True)
sys.stdin.readline()
time.sleep(60)
''', encoding="utf-8")
    engine = WindowsUseEngine(_worker_script=script)
    engine.ask = lambda question: "确认\udcae"
    try:
        engine.prepare(*values(tmp_path))
        with pytest.raises(ExecutorError, match="UTF-8") as caught:
            engine.step()
        assert caught.value.code == "E_ANSWER"
        assert caught.value.detail == {"source": "answer", "type": "UnicodeEncodeError"}
        assert engine._process.poll() is None
        assert "管道" not in str(caught.value)
    finally:
        engine.stop("E_ANSWER")
    assert engine._process.poll() is not None and not engine._worker_temp.exists()


def test_worker_protocol_preserves_bad_diagnostic_as_json_escape_without_encode_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = io.BytesIO()
    output = io.TextIOWrapper(raw, encoding="utf-8", errors="strict")
    monkeypatch.setattr(windows_use_worker, "_OUTPUT", output)
    monkeypatch.setattr(windows_use_worker, "_SECRET", "unit-secret")
    value = {"type": "error", "message": "中文\udcae\U0001f527 unit-secret"}
    # This is the local failure previously swallowed as ValueError/closed pipe.
    with pytest.raises(UnicodeEncodeError):
        json.dumps(value, ensure_ascii=False).encode("utf-8")
    windows_use_worker._send(value)
    wire = raw.getvalue()
    assert wire.isascii() and b"\\udcae" in wire
    assert json.loads(wire)["message"] == "中文\udcae\U0001f527 [REDACTED]"
    assert b"unit-secret" not in wire


def test_error_detail_refreshes_exit_code_and_stderr_after_owned_stop(tmp_path: Path) -> None:
    script = tmp_path / "delayed-exit.py"
    script.write_text('''import json,sys,time
from pathlib import Path
c=json.loads(sys.stdin.readline())
print(json.dumps({'type':'ready','version':'0.8.1'}),flush=True)
sys.stdin.readline()
print(json.dumps({'type':'error','message':'later exit'}),flush=True)
while not (Path(c['workDirectory'])/'release').exists():
 time.sleep(0.01)
sys.stderr.write('final error token=' + c['apiKey'])
sys.stderr.flush()
raise SystemExit(41)
''', encoding="utf-8")
    engine = WindowsUseEngine(_worker_script=script)
    goal, tools, allow = values(tmp_path)
    try:
        engine.prepare(goal, tools, allow)
        with pytest.raises(ExecutorError, match="later exit") as caught:
            engine.step()
        published_error = caught.value.as_dict()
        assert published_error["detail"]["exitCode"] is None
        (Path(tools["workDirectory"]) / "release").write_text("exit", encoding="ascii")
        engine._process.wait(timeout=5)
    finally:
        engine.stop("E_ENGINE")
    assert published_error["detail"]["exitCode"] == 41
    assert published_error["detail"]["phase"] == "step"
    assert published_error["detail"]["stderr"] == "final error token=[REDACTED]"
    assert "unit-secret" not in json.dumps(published_error)
    assert not engine._reader.is_alive() and not engine._stderr_reader.is_alive()


def test_invalid_utf8_worker_stdout_is_reported_without_reader_traceback(tmp_path: Path) -> None:
    script = tmp_path / "bad-stdout.py"
    script.write_text('''import sys,time
sys.stdin.readline()
sys.stdout.buffer.write(b'\\xff\\n')
sys.stdout.buffer.flush()
time.sleep(60)
''', encoding="utf-8")
    engine = WindowsUseEngine(_worker_script=script)
    with pytest.raises(ExecutorError, match="协议读取失败") as caught:
        engine.prepare(*values(tmp_path))
    assert caught.value.detail["stdoutReadError"] == "UnicodeDecodeError"
    assert caught.value.detail["exitCode"] is not None
    assert not engine._reader.is_alive() and not engine._stderr_reader.is_alive()
