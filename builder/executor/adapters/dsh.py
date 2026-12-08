"""Official DSH SDK adapter, with one core permit per real model step.

The worker composes pinned upstream services explicitly. No user profile,
ambient key or CLI plugin/config loads. The ask tool is OneShot core
forwarding; PowerShell is exposed only by an explicitly signed systemWrite
grant.
"""
from __future__ import annotations

from copy import deepcopy
import ctypes
import json
import os
from pathlib import Path
import queue
import shutil
import signal
import subprocess
import threading
import time
from typing import Any, Callable

from ..engine import Event
from ..errors import ExecutorError

DSH_VERSION = "0.2.1-rc.3"
DEFAULT_RUNTIME = Path(__file__).resolve().parents[3] / ".runtime/dsh-executor/runtime"


def _owned_spawn(command: list[str], **kwargs):
    # Shared implementation suspends on Windows until a kill-on-close job owns
    # the process. Imported lazily to keep the pinned SDK out of the core.
    from .windows_use import _spawn_owned
    return _spawn_owned(command, **kwargs)


class _NotepadDocument:
    """Only a process-owned classic Edit control; no menus/global input."""

    def __init__(self, environment: dict[str, str], work: Path) -> None:
        self.environment, self.work = environment, work
        self.process = self.job = None
        self.root = self.editor = 0
        self.stopped = threading.Event()
        self.lock = threading.Lock()
        self.stop_lock = threading.Lock()

    def _api(self):
        if os.name != "nt":
            raise ExecutorError("E_CAPABILITY", "Notepad bridge requires Windows")
        from ctypes import wintypes
        api = ctypes.WinDLL("user32", use_last_error=True)
        api.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        api.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        api.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        api.GetAncestor.restype = wintypes.HWND
        api.IsWindow.argtypes = [wintypes.HWND]
        api.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                            wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
        api.SendMessageTimeoutW.restype = wintypes.LPARAM
        return api

    @staticmethod
    def _class(api, hwnd: int) -> str:
        buffer = ctypes.create_unicode_buffer(128)
        api.GetClassNameW(hwnd, buffer, len(buffer))
        return buffer.value

    def _valid(self, api) -> None:
        from ctypes import wintypes
        if not self.process or self.process.poll() is not None or not self.editor or not api.IsWindow(self.editor):
            raise ExecutorError("E_CAPABILITY", "No owned classic Notepad document")
        pid = wintypes.DWORD()
        api.GetWindowThreadProcessId(self.editor, ctypes.byref(pid))
        if pid.value != self.process.pid or api.GetAncestor(self.editor, 2) != self.root or self._class(api, self.editor) != "Edit":
            raise ExecutorError("E_CAPABILITY", "Notepad editor ownership changed")

    def _message(self, api, message: int, wparam: int = 0, lparam: int = 0) -> int:
        self._valid(api)
        result = ctypes.c_size_t()
        if not api.SendMessageTimeoutW(self.editor, message, wparam, lparam, 0x0002, 2000, ctypes.byref(result)):
            raise ExecutorError("E_ENGINE", "Notepad editor message timed out")
        return result.value

    def _open(self, api) -> None:
        if self.process:
            self._valid(api)
            return
        from ctypes import wintypes
        executable = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/notepad.exe"
        with self.stop_lock:
            if self.stopped.is_set():
                raise ExecutorError("E_ENGINE_STOP", "Notepad bridge stopped")
            self.process, self.job = _owned_spawn([str(executable)], cwd=self.work, env=self.environment,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        api.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
        api.EnumChildWindows.argtypes = [wintypes.HWND, callback_type, wintypes.LPARAM]

        candidates = []

        @callback_type
        def child(hwnd, _):
            pid = wintypes.DWORD()
            api.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == self.process.pid and self._class(api, hwnd) == "Edit":
                candidates.append((api.GetAncestor(hwnd, 2), hwnd))
            return True

        @callback_type
        def window(hwnd, _):
            pid = wintypes.DWORD()
            api.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == self.process.pid and self._class(api, hwnd).lower() == "notepad":
                api.EnumChildWindows(hwnd, child, 0)
            return True

        until = time.monotonic() + 5
        while time.monotonic() < until and not self.stopped.is_set() and self.process.poll() is None:
            candidates.clear()
            api.EnumWindows(window, 0)
            if len(candidates) > 1:
                self.stop()
                raise ExecutorError("E_CAPABILITY", "Ambiguous Notepad editor binding; access refused")
            if len(candidates) == 1:
                self.root, self.editor = candidates[0]
                self._valid(api)
                return
            self.stopped.wait(0.05)
        self.stop()
        raise ExecutorError("E_CAPABILITY", "Classic Notepad Edit control unavailable; desktop access refused")

    def execute(self, params: dict) -> dict:
        if not isinstance(params, dict) or set(params) - {"mode", "text"}:
            raise ExecutorError("E_CAPABILITY", "Unsupported Notepad parameters")
        mode = params.get("mode")
        if mode not in {"open", "write", "read"}:
            raise ExecutorError("E_CAPABILITY", "Unsupported Notepad operation")
        text = params.get("text")
        if mode == "write" and (not isinstance(text, str) or "\0" in text or len(text.encode("utf-8")) > 1024 * 1024):
            raise ExecutorError("E_CAPABILITY", "Notepad text is invalid or too large")
        with self.lock:
            if self.stopped.is_set():
                raise ExecutorError("E_ENGINE_STOP", "Notepad bridge stopped")
            api = self._api()
            if mode == "open":
                self._open(api)
                return {"text": "Opened this task's owned classic Notepad document"}
            self._valid(api)
            if mode == "write":
                buffer = ctypes.create_unicode_buffer(text)
                if not self._message(api, 0x000C, 0, ctypes.addressof(buffer)):
                    raise ExecutorError("E_ENGINE", "Notepad rejected document text")
            length = self._message(api, 0x000E)
            if length > 1024 * 1024:
                raise ExecutorError("E_CAPABILITY", "Notepad document exceeds read limit")
            buffer = ctypes.create_unicode_buffer(length + 1)
            self._message(api, 0x000D, len(buffer), ctypes.addressof(buffer))
            return {"text": buffer.value}

    def stop(self) -> None:
        self.stopped.set()
        with self.stop_lock:
            if self.job:
                self.job.close()
            if self.process:
                try:
                    self.process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=3)


class DSHEngine:
    def __init__(self, *, node_executable: Path | str | None = None, runtime_root: Path | str | None = None,
                 startup_timeout: float = 45, operation_timeout: float = 180, _test_local_endpoint: bool = False) -> None:
        self.node_executable = str(node_executable or shutil.which("node") or "node")
        self.runtime_root = Path(runtime_root or DEFAULT_RUNTIME).resolve()
        self.worker_script = Path(__file__).with_name("dsh_worker.mjs")
        self.startup_timeout, self.operation_timeout = startup_timeout, operation_timeout
        self._test_local_endpoint = _test_local_endpoint
        self.ask: Callable[[dict], str] = self._unbound_ask
        self._messages: queue.Queue = queue.Queue()
        self._process = self._job = self._reader = self._notepad = None
        self._stop = threading.Event()
        self._stop_lock, self._write_lock = threading.Lock(), threading.Lock()
        self._secret = ""
        self._next_id = 0
        self._replies: dict = {}
        self._event_seqs: set[int] = set()
        self._prepared = self._done = False
        self._evidence = {"engine": "dsh", "version": DSH_VERSION, "simulated": False,
                          "rounds": 0, "events": [], "changedFiles": [],
                          "approval": "OneShot custom ask forwards to the core; DSH native approval UI is not loaded"}

    @staticmethod
    def _unbound_ask(question: dict) -> str:
        raise ExecutorError("E_ENGINE", "Session core has not bound ask")

    def _redact(self, value: Any) -> Any:
        if isinstance(value, str):
            return value.replace(self._secret, "[REDACTED]") if self._secret else value
        if isinstance(value, dict):
            return {self._redact(str(key)): "[REDACTED]" if str(key).lower() in {"apikey", "api_key", "secret", "authorization"}
                    else self._redact(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._redact(item) for item in value]
        return value

    def _send(self, value: dict) -> None:
        with self._write_lock:
            if self._stop.is_set():
                raise ExecutorError("E_ENGINE_STOP", "DSH stopped")
            try:
                self._process.stdin.write(json.dumps(value, ensure_ascii=False) + "\n")
                self._process.stdin.flush()
            except (OSError, ValueError, AttributeError):
                raise ExecutorError("E_ENGINE", "DSH worker pipe closed") from None

    def _read(self) -> None:
        try:
            stream = self._process.stdout
            while True:
                line = stream.readline(4 * 1024 * 1024 + 1)
                if not line:
                    break
                if len(line) > 4 * 1024 * 1024:
                    raise ValueError("DSH frame too large")
                value = json.loads(line)
                if not isinstance(value, dict) or value.get("jsonrpc") != "2.0":
                    raise ValueError("Invalid DSH JSON-RPC frame")
                self._messages.put(value)
        except (ValueError, OSError) as exc:
            self._messages.put({"transportError": str(exc)})
        finally:
            self._messages.put({"eof": True})

    def _receive(self, timeout: float) -> dict:
        until = time.monotonic() + timeout
        while not self._stop.is_set():
            try:
                value = self._messages.get(timeout=min(0.05, max(0.001, until - time.monotonic())))
            except queue.Empty:
                if time.monotonic() >= until:
                    raise ExecutorError("E_ENGINE", "DSH worker response timed out")
                continue
            if value.get("transportError"):
                raise ExecutorError("E_ENGINE", self._redact(value["transportError"]))
            if value.get("eof"):
                raise ExecutorError("E_ENGINE", "DSH worker exited before responding")
            return value
        raise ExecutorError("E_ENGINE_STOP", "DSH stopped")

    def _request(self, method: str, params: dict, timeout: float) -> dict:
        self._next_id += 1
        request_id = self._next_id
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        while True:
            message = self._replies.pop(request_id, None) or self._receive(timeout)
            if "method" in message:
                name, data = message["method"], message.get("params", {})
                if "id" in message:
                    try:
                        if name != "oneshot.notepad" or self._notepad is None:
                            raise ExecutorError("E_CAPABILITY", "Worker requested an unavailable host capability")
                        result = self._notepad.execute(data)
                        self._send({"jsonrpc": "2.0", "id": message["id"], "result": self._redact(result)})
                    except Exception as exc:
                        self._send({"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32603, "message": self._redact(str(exc))}})
                elif name == "oneshot.question":
                    question = self._redact(data)
                    answer = self.ask(question)
                    if not isinstance(answer, str):
                        raise ExecutorError("E_ANSWER", "Answer must be plain text")
                    self._request("oneshot/answer", {"id": data["id"], "answer": answer}, timeout)
                elif name == "session.event":
                    event = data.get("event", {})
                    seq = event.get("seq")
                    if type(seq) is not int or not isinstance(event.get("type"), str):
                        raise ExecutorError("E_ENGINE", "Invalid DSH session event")
                    if seq not in self._event_seqs:
                        if len(self._event_seqs) >= 10000:
                            raise ExecutorError("E_ENGINE", "DSH event limit exceeded")
                        self._event_seqs.add(seq)
                        self._evidence["events"].append(self._redact({"kind": event["type"], "data": event.get("data"), "seq": seq}))
                elif name == "oneshot.output":
                    self._evidence["changedFiles"] = self._redact(data.get("changedFiles", []))
                elif name not in {"session.event", "session.status", "subagent.started", "subagent.finished"}:
                    raise ExecutorError("E_ENGINE", "Unknown DSH notification")
                continue
            if message.get("id") != request_id:
                if len(self._replies) >= 20:
                    raise ExecutorError("E_ENGINE", "Too many unmatched DSH replies")
                self._replies[message.get("id")] = message
                continue
            if "error" in message:
                text = self._redact(str(message["error"].get("message", "DSH worker error")))
                code = next((code for code in ("E_CAPABILITY", "E_ANSWER", "E_ENGINE_STOP", "MAX_ROUNDS") if code in text), "E_ENGINE")
                raise ExecutorError(code, text)
            if not isinstance(message.get("result"), dict):
                raise ExecutorError("E_ENGINE", "Invalid DSH result")
            return message["result"]

    def prepare(self, goal: dict, tools: dict, allow: dict) -> None:
        if self._process or self._prepared or self._stop.is_set():
            raise ExecutorError("E_ENGINE", "DSH adapter cannot prepare twice")
        if any(type(allow.get(key)) is not bool for key in ("computerUse", "systemWrite", "irreversible")) or allow["irreversible"]:
            raise ExecutorError("E_CAPABILITY", "DSH requires explicit non-irreversible capabilities")
        key = tools.get("apiKey", "")
        if not isinstance(key, str) or not key.strip():
            raise ExecutorError("E_ENGINE", "Task model credential required")
        self._secret = key.strip()
        model = tools.get("model")
        if not isinstance(model, dict) or not model.get("baseUrl") or not model.get("model"):
            raise ExecutorError("E_ENGINE", "Signed model route required")
        work = Path(tools["workDirectory"]).resolve()
        home = work / "dsh-home"
        home.mkdir(exist_ok=True)
        if home.is_symlink() or home.is_junction():
            raise ExecutorError("E_CAPABILITY", "Linked DSH home is forbidden")
        permitted = {"PATH", "SYSTEMROOT", "WINDIR", "PROGRAMFILES", "PROGRAMFILES(X86)", "PUBLIC",
                     "PROGRAMDATA", "HOMEDRIVE", "HOMEPATH", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE"}
        environment = {key: value for key, value in os.environ.items() if key.upper() in permitted}
        system_environment = {name: os.environ.get(name, "") for name in (
            "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PUBLIC", "PROGRAMDATA",
            "HOMEDRIVE", "HOMEPATH")}
        for name in ("DSH_HOME", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"):
            environment[name] = str(home)
        try:
            self._process, self._job = _owned_spawn([self.node_executable, str(self.worker_script.resolve()), "--runtime-root", str(self.runtime_root)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", cwd=work, env=environment,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            self._evidence["workerPid"] = self._process.pid
            if allow["computerUse"]:
                self._notepad = _NotepadDocument(environment, work)
            self._reader = threading.Thread(target=self._read, name="oneshot-dsh-jsonrpc", daemon=True)
            self._reader.start()
            result = self._request("oneshot/prepare", {"goal": goal, "allow": allow, "model": model, "apiKey": self._secret,
                "workDirectory": str(work), "context": tools.get("context", {}),
                "systemEnvironment": system_environment, "testLocalEndpoint": self._test_local_endpoint}, self.startup_timeout)
            if result.get("version") != DSH_VERSION or result.get("sdk", {}).get("serverInfo", {}).get("name") != "deepseek-harness-sdk-runtime":
                raise ExecutorError("E_ENGINE", "Unexpected official DSH SDK identity/version")
            self._evidence["runtime"] = self._redact(result)
            self._prepared = True
        except BaseException:
            self.stop("PREPARE_FAILED")
            raise

    def step(self) -> Event:
        if not self._prepared or self._done:
            raise ExecutorError("E_ENGINE", "DSH is unprepared or finished")
        result = self._request("oneshot/step", {}, self.operation_timeout)
        data = self._redact(result.get("data", {}))
        if not isinstance(data, dict) or type(result.get("done")) is not bool:
            raise ExecutorError("E_ENGINE", "Invalid DSH round result")
        self._evidence["rounds"] += 1
        self._evidence["changedFiles"] = data.get("changedFiles", self._evidence["changedFiles"])
        self._done = result["done"]
        return Event("done" if self._done else "tool", data)

    def answer(self, answer: str) -> None:
        raise ExecutorError("E_ANSWER", "DSH answers only through the injected core ask")

    def stop(self, reason: str) -> None:
        with self._stop_lock:
            self._evidence["stopReason"] = reason
            self._stop.set()
            if self._notepad:
                self._notepad.stop()
            if self._job:
                self._job.close()
            process = self._process
            if process:
                if os.name != "nt" and process.poll() is None:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
                for stream in (process.stdin, process.stdout):
                    if stream:
                        try:
                            stream.close()
                        except (OSError, ValueError):
                            pass
            if self._reader and self._reader is not threading.current_thread():
                self._reader.join(timeout=3)
            self._secret = ""

    def evidence(self) -> dict:
        return deepcopy(self._redact(self._evidence))
