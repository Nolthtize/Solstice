"""Pinned Windows-Use Agent adapter with a private, cancellable worker.

Every step() advances exactly one upstream model/tool round. The upstream
thought/call/result events stay together in engineEvents; ask_tool delegates
to the session's injected ask() without consuming an extra round.
"""
from __future__ import annotations

from copy import deepcopy
from collections.abc import Sequence
import codecs
import ctypes
import json
import os
from pathlib import Path
import queue
import signal
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable

from ..engine import Event
from ..errors import ExecutorError
from .security_context import allocator_context

WINDOWS_USE_VERSION = "0.8.1"
WINDOWS_USE_WHEEL_SHA256 = "378d189adb52ea3af572bde662c6e7cea8669b6dd34153bdd63f2316ae60a347"
_PROTOCOL = 1
_STDERR_LIMIT = 32 * 1024
_WORKER_TEMP_MAX = 120
_WORKER_TEMP_PREFIX = "wu-"


class _Job:
    """Kill-on-close Windows Job owns worker descendants, never unrelated PIDs."""

    def __init__(self, process: subprocess.Popen) -> None:
        self.handle = None
        if os.name != "nt":
            return
        from ctypes import wintypes

        class Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class IO(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in
                        ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                         "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class Extended(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", IO),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        self.dll = ctypes.WinDLL("kernel32", use_last_error=True)
        self.dll.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        self.dll.CreateJobObjectW.restype = wintypes.HANDLE
        self.dll.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        self.dll.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self.dll.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self.dll.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = self.dll.CreateJobObjectW(None, None)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            info = Extended()
            info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not self.dll.SetInformationJobObject(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
                raise ctypes.WinError(ctypes.get_last_error())
            if not self.dll.AssignProcessToJobObject(handle, int(process._handle)):
                raise ctypes.WinError(ctypes.get_last_error())
            self.handle = handle
        except BaseException:
            self.dll.CloseHandle(handle)
            raise

    def close(self, *, timeout: float = 5) -> None:
        if self.handle is not None:
            from ctypes import wintypes

            class Accounting(ctypes.Structure):
                _fields_ = [(name, ctypes.c_longlong) for name in
                            ("TotalUserTime", "TotalKernelTime", "ThisPeriodTotalUserTime", "ThisPeriodTotalKernelTime")] + [
                                (name, wintypes.DWORD) for name in ("TotalPageFaultCount", "TotalProcesses",
                                                                   "ActiveProcesses", "TotalTerminatedProcesses")]

            self.dll.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                           wintypes.DWORD, ctypes.c_void_p]
            handle = self.handle
            try:
                if not self.dll.TerminateJobObject(handle, 0):
                    raise ctypes.WinError(ctypes.get_last_error())
                deadline = time.monotonic() + timeout
                while True:
                    info = Accounting()
                    if not self.dll.QueryInformationJobObject(handle, 1, ctypes.byref(info), ctypes.sizeof(info), None):
                        raise ctypes.WinError(ctypes.get_last_error())
                    if info.ActiveProcesses == 0:
                        break
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Owned worker process tree did not exit")
                    time.sleep(0.01)
            finally:
                self.dll.CloseHandle(handle)
                self.handle = None


def _resume_primary_thread(process: subprocess.Popen) -> None:
    """Resume the unique suspended initial thread using documented Toolhelp APIs.

    subprocess.Popen closes its primary-thread handle. Before any user code
    executes there must be exactly one thread belonging to this new process;
    ambiguous/missing snapshots fail closed while it is still in the Job.
    """
    from ctypes import wintypes

    class ThreadEntry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ThreadID", wintypes.DWORD), ("th32OwnerProcessID", wintypes.DWORD),
                    ("tpBasePri", wintypes.LONG), ("tpDeltaPri", wintypes.LONG), ("dwFlags", wintypes.DWORD)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.Thread32First.argtypes = [wintypes.HANDLE, ctypes.POINTER(ThreadEntry)]
    kernel.Thread32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(ThreadEntry)]
    kernel.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenThread.restype = wintypes.HANDLE
    kernel.ResumeThread.argtypes = [wintypes.HANDLE]
    kernel.ResumeThread.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = kernel.CreateToolhelp32Snapshot(0x00000004, 0)  # TH32CS_SNAPTHREAD
    if snapshot == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = ThreadEntry()
        entry.dwSize = ctypes.sizeof(entry)
        found = []
        present = kernel.Thread32First(snapshot, ctypes.byref(entry))
        while present:
            if entry.th32OwnerProcessID == process.pid:
                found.append(entry.th32ThreadID)
            entry.dwSize = ctypes.sizeof(entry)
            present = kernel.Thread32Next(snapshot, ctypes.byref(entry))
        if len(found) != 1:
            raise RuntimeError("Expected one suspended worker primary thread")
        thread = kernel.OpenThread(0x0002, False, found[0])  # THREAD_SUSPEND_RESUME
        if not thread:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if kernel.ResumeThread(thread) != 1:
                raise RuntimeError("Worker initial thread was not suspended exactly once")
        finally:
            kernel.CloseHandle(thread)
    finally:
        kernel.CloseHandle(snapshot)


def _spawn_owned(command: Sequence[str], *, cwd: Path | str, env: dict[str, str],
                 **popen_options: Any) -> tuple[subprocess.Popen, _Job]:
    """Start a host-owned process without a race before Job assignment.

    Shared with other adapters. On Windows the initial thread cannot execute
    or spawn descendants until assignment succeeds. On POSIX use a new session.
    Credentials remain the caller's responsibility and belong in private pipes.
    """
    options = dict(popen_options)
    if os.name == "nt":
        options["creationflags"] = options.get("creationflags", 0) | 0x00000004  # CREATE_SUSPENDED
    else:
        options["start_new_session"] = True
    process = subprocess.Popen(list(command), cwd=cwd, env=env, **options)
    job = None
    try:
        job = _Job(process)
        if os.name == "nt":
            _resume_primary_thread(process)
        return process, job
    except BaseException:
        if job is not None:
            try:
                job.close()
            except (OSError, TimeoutError):
                pass
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        for pipe in (process.stdin, process.stdout, process.stderr):
            if pipe is not None:
                pipe.close()
        raise


class WindowsUseEngine:
    """Run the reviewed real Agent, with no model credentials in argv or env.

    python_executable must point at the dedicated locked dependency environment.
    worker_command is a host-selected frozen worker command, never task input.
    The private worker_script override supports transport tests only; it never
    comes from a task package. No SDK is imported by this parent process.
    """

    def __init__(self, *, python_executable: Path | str | None = None,
                 worker_command: Sequence[str] | None = None,
                 startup_timeout: float = 45, operation_timeout: float = 180,
                 _worker_script: Path | None = None) -> None:
        if worker_command is not None and (isinstance(worker_command, (str, bytes)) or
                not worker_command or any(not isinstance(part, str) or not part or "\0" in part for part in worker_command)):
            raise ValueError("worker_command must be a nonempty sequence of command arguments")
        self.worker_command = tuple(worker_command) if worker_command is not None else None
        self.python_executable = str(python_executable or sys.executable)
        self.worker_script = _worker_script or Path(__file__).with_name("windows_use_worker.py")
        self.startup_timeout, self.operation_timeout = startup_timeout, operation_timeout
        self.ask: Callable[[dict], str] = self._unbound_ask
        self._messages: queue.Queue = queue.Queue()
        self._process: subprocess.Popen | None = None
        self._job: _Job | None = None
        self._reader: threading.Thread | None = None
        self._stderr_reader: threading.Thread | None = None
        self._stderr_lock = threading.Lock()
        self._stderr_tail = ""
        self._stderr_bytes = 0
        self._stderr_truncated = False
        self._stderr_read_error: str | None = None
        self._stdout_read_error: str | None = None
        self._worker_phase = "prepare"
        self._worker_errors: list[ExecutorError] = []
        self._stop = threading.Event()
        self._write_lock = threading.Lock()
        self._stop_lock = threading.Lock()
        self._secret = ""
        self._rounds = 0
        self._prepared = False
        self._done = False
        self._worker_temp: Path | None = None
        self._worker_temp_identity: tuple[int, int] | None = None
        self._worker_temp_root: Path | None = None
        self._worker_temp_root_identity: tuple[int, int] | None = None
        self._work_directory: Path | None = None
        self._evidence: dict = {"engine": "windows-use", "version": WINDOWS_USE_VERSION,
                                "simulated": False, "rounds": 0, "events": [], "changedFiles": []}

    @staticmethod
    def _unbound_ask(question: dict) -> str:
        raise ExecutorError("E_ENGINE", "会话核心尚未注入 ask")

    def _redact(self, value: Any) -> Any:
        if isinstance(value, str):
            return value.replace(self._secret, "[REDACTED]") if self._secret else value
        if isinstance(value, dict):
            return {self._redact(str(key)): "[REDACTED]" if str(key).lower() in {"apikey", "api_key", "secret", "authorization"}
                    else self._redact(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._redact(item) for item in value]
        return value

    def _send(self, message: dict) -> None:
        # ASCII JSON preserves all Unicode through JSON escapes. In particular,
        # a diagnostic containing an unpaired surrogate must not raise a local
        # UTF-8 encode error that looks like a dead worker pipe.
        line = json.dumps(message, ensure_ascii=True) + "\n"
        with self._write_lock:
            if self._stop.is_set():
                raise ExecutorError("E_ENGINE_STOP", "Windows-Use 已中止")
            try:
                assert self._process is not None and self._process.stdin is not None
                self._process.stdin.write(line)
                self._process.stdin.flush()
            except UnicodeError as exc:
                detail = self._worker_diagnostics()
                detail.update({"transportOperation": "write", "exceptionType": type(exc).__name__})
                raise self._worker_error("E_ENGINE", "Windows-Use 消息编码失败", detail=detail) from None
            except (OSError, ValueError, AssertionError) as exc:
                detail = self._worker_diagnostics(wait_for_exit=True)
                detail.update({"transportOperation": "write", "exceptionType": type(exc).__name__})
                raise self._worker_error("E_ENGINE", "Windows-Use 工作进程管道已关闭", detail=detail) from None

    def _worker_error(self, code: str, message: str, *, detail: dict | None = None,
                      wait_for_exit: bool = False) -> ExecutorError:
        error = ExecutorError(code, self._redact(message),
                              detail if detail is not None else self._worker_diagnostics(wait_for_exit=wait_for_exit))
        # A pipe can close before the outer onefile process and stderr reader
        # finish. Refresh the same error.detail dictionary after owned shutdown;
        # Session.as_dict retains that reference until it writes its report.
        self._worker_errors.append(error)
        return error

    def _append_stderr(self, text: str) -> None:
        # Raw diagnostics stay only in bounded private memory, never a log or
        # evidence. The overlap lets snapshots detect a key crossing the tail
        # boundary; redact the complete retained text when publishing it.
        with self._stderr_lock:
            combined = self._stderr_tail + text
            if len(combined) > _STDERR_LIMIT:
                self._stderr_truncated = True
            self._stderr_tail = combined[-(_STDERR_LIMIT + max(0, len(self._secret) - 1)):]

    def _read_stderr(self) -> None:
        assert self._process is not None and self._process.stderr is not None
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        try:
            while True:
                chunk = self._process.stderr.buffer.read1(4096)
                if not chunk:
                    break
                with self._stderr_lock:
                    self._stderr_bytes += len(chunk)
                self._append_stderr(decoder.decode(chunk))
        except (OSError, ValueError) as exc:
            # Exception messages may contain user paths or credentials; the
            # type alone diagnoses a pipe read failure without an environment dump.
            with self._stderr_lock:
                self._stderr_read_error = type(exc).__name__
        finally:
            self._append_stderr(decoder.decode(b"", final=True))

    def _worker_diagnostics(self, *, wait_for_exit: bool = False) -> dict:
        process = self._process
        if process is not None and wait_for_exit:
            try:
                process.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                pass
            reader = self._stderr_reader
            if reader is not None and reader is not threading.current_thread():
                reader.join(timeout=0.2)
        with self._stderr_lock:
            raw = self._stderr_tail
            cut = max(0, len(raw) - _STDERR_LIMIT)
            if cut and self._secret:
                search = max(0, cut - len(self._secret) + 1)
                while True:
                    start = raw.find(self._secret, search)
                    if start < 0 or start >= cut:
                        break
                    cut = max(cut, start + len(self._secret))
                    search = start + 1  # Include overlapping occurrences.
            safe = self._redact(raw[cut:])
            if self._secret:
                # A killed worker may leave only a key prefix in its last pipe
                # chunk. KMP finds the longest suffix matching that prefix in
                # linear time, including repeated/overlapping key patterns.
                prefix = [0] * len(self._secret)
                matched = 0
                for index in range(1, len(self._secret)):
                    while matched and self._secret[index] != self._secret[matched]:
                        matched = prefix[matched - 1]
                    if self._secret[index] == self._secret[matched]:
                        matched += 1
                    prefix[index] = matched
                matched = 0
                for character in safe:
                    while matched and character != self._secret[matched]:
                        matched = prefix[matched - 1]
                    if character == self._secret[matched]:
                        matched += 1
                    if matched == len(self._secret):
                        matched = prefix[matched - 1]
                if matched:
                    safe = safe[:-matched] + "[REDACTED]"
            detail = {"phase": self._worker_phase,
                      "exitCode": process.poll() if process is not None else None,
                      "stderr": safe[-_STDERR_LIMIT:], "stderrBytes": self._stderr_bytes,
                      "stderrTruncated": self._stderr_truncated}
            if self._stderr_read_error is not None:
                detail["stderrReadError"] = self._stderr_read_error
            if self._stdout_read_error is not None:
                detail["stdoutReadError"] = self._stdout_read_error
        detail = self._redact(detail)
        self._evidence["workerDiagnostics"] = detail
        return deepcopy(detail)

    def _read(self) -> None:
        assert self._process is not None and self._process.stdout is not None
        try:
            for line in self._process.stdout:
                if len(line) > 4 * 1024 * 1024:
                    self._messages.put({"type": "error", "code": "E_ENGINE", "message": "引擎消息过大"})
                    break
                try:
                    message = json.loads(line)
                    if not isinstance(message, dict):
                        raise ValueError("object required")
                    self._messages.put(message)
                except ValueError:
                    self._messages.put({"type": "error", "code": "E_ENGINE", "message": "引擎协议无效"})
                    break
        except (OSError, UnicodeError, ValueError) as exc:
            self._stdout_read_error = type(exc).__name__
            self._messages.put({"type": "error", "code": "E_ENGINE", "message": "引擎协议读取失败"})
        finally:
            self._messages.put({"type": "eof"})

    def _receive(self, timeout: float) -> dict:
        deadline = time.monotonic() + timeout
        while not self._stop.is_set():
            try:
                message = self._messages.get(timeout=min(0.05, max(0.001, deadline - time.monotonic())))
            except queue.Empty:
                if time.monotonic() >= deadline:
                    raise self._worker_error("E_ENGINE", "等待 Windows-Use 工作进程超时")
                continue
            if message.get("type") == "error":
                detail = self._worker_diagnostics(wait_for_exit=True)
                # Worker target metadata is separate from transport diagnostics;
                # never let it replace phase/exitCode/stderr from this process.
                worker_detail = message.get("detail")
                if isinstance(worker_detail, dict) and isinstance(worker_detail.get("uiTarget"), dict):
                    target = self._redact(worker_detail["uiTarget"])
                    detail["uiTarget"] = target
                    self._evidence["uiTargetError"] = target
                raise self._worker_error(message.get("code", "E_ENGINE"), message.get("message", "引擎失败"),
                                         detail=detail)
            if message.get("type") == "eof":
                raise self._worker_error("E_ENGINE", "Windows-Use 工作进程提前退出", wait_for_exit=True)
            return message
        raise ExecutorError("E_ENGINE_STOP", "Windows-Use 已中止")

    def prepare(self, goal: dict, tools: dict, allow: dict) -> None:
        if self._process is not None or self._prepared or self._stop.is_set():
            raise ExecutorError("E_ENGINE", "Windows-Use 适配器不能重复准备")
        if any(type(allow.get(key)) is not bool for key in ("computerUse", "systemWrite", "irreversible")):
            raise ExecutorError("E_CAPABILITY", "执行权限必须显式声明")
        if allow["systemWrite"] or allow["irreversible"]:
            raise ExecutorError("E_CAPABILITY", "Windows-Use 不支持系统写入或不可逆操作")
        model = tools.get("model", {})
        if not isinstance(model, dict) or not model.get("baseUrl") or not model.get("model"):
            raise ExecutorError("E_ENGINE", "缺少已签名模型设置")
        credential = tools.get("apiKey", "")
        self._secret = credential.strip() if isinstance(credential, str) else ""
        if not self._secret:
            raise ExecutorError("E_ENGINE", "缺少任务模型密钥")
        work_dir = Path(tools["workDirectory"]).resolve()
        self._work_directory = work_dir
        # Keep Windows/runtime search paths, never forward ambient provider
        # credentials or a developer's application configuration to the worker.
        permitted_environment = {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "APPDATA",
                                 "LOCALAPPDATA", "HOMEDRIVE", "HOMEPATH", "PROGRAMFILES", "PROGRAMFILES(X86)",
                                 "PROGRAMDATA", "ALLUSERSPROFILE", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE"}
        environment = {key: value for key, value in os.environ.items() if key.upper() in permitted_environment}
        environment["ANONYMIZED_TELEMETRY"] = "False"
        environment["PYTHON_DOTENV_DISABLED"] = "1"
        environment["PYTHONIOENCODING"] = "utf-8"
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        try:
            # Deep run/package paths exceed the onefile bootloader's MAX_PATH
            # budget on ordinary Windows installations. Use a short application
            # root and delete only this session's independently owned child.
            self._create_worker_temp()
            environment["TEMP"] = environment["TMP"] = str(self._worker_temp)
            self._evidence["workerTemporaryDirectory"] = str(self._worker_temp)
            command = list(self.worker_command) if self.worker_command is not None else [
                self.python_executable, "-B", "-u", str(self.worker_script.resolve())]
            self._process, self._job = _spawn_owned(command,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", cwd=work_dir, env=environment,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            self._evidence["workerPid"] = self._process.pid
            self._reader = threading.Thread(target=self._read, name="oneshot-windows-use-pipe", daemon=True)
            self._stderr_reader = threading.Thread(target=self._read_stderr, name="oneshot-windows-use-stderr", daemon=True)
            self._stderr_reader.start()
            self._reader.start()
            self._send({"type": "prepare", "protocol": _PROTOCOL, "goal": goal, "allow": allow,
                        "model": model, "apiKey": self._secret, "workDirectory": str(work_dir),
                        "context": tools.get("context", {})})
            message = self._receive(self.startup_timeout)
            if message.get("type") != "ready" or message.get("version") != WINDOWS_USE_VERSION:
                raise ExecutorError("E_ENGINE", "Windows-Use 版本或工作进程协议不匹配", self._worker_diagnostics())
            self._prepared = True
        except BaseException as exc:
            self.stop("PREPARE_FAILED")
            if isinstance(exc, ExecutorError):
                exc.detail.update(self._worker_diagnostics())
            raise

    def step(self) -> Event:
        if not self._prepared or self._done:
            raise ExecutorError("E_ENGINE", "Windows-Use 未准备或已结束")
        self._worker_phase = "step"
        self._send({"type": "step"})
        while True:
            message = self._receive(self.operation_timeout)
            if message.get("type") == "question":
                answer = self.ask(message["question"])
                if not isinstance(answer, str):
                    raise ExecutorError("E_ANSWER", "回答必须为纯文本")
                try:
                    answer.encode("utf-8")
                except UnicodeEncodeError:
                    # Do not send invalid Unicode into the SDK/model, and do
                    # not confuse a local answer encoding error with worker EOF.
                    raise ExecutorError("E_ANSWER", "回答含无效 Unicode，请按 UTF-8 发送纯文本",
                                        {"source": "answer", "type": "UnicodeEncodeError"}) from None
                self._send({"type": "answer", "id": message["question"]["id"], "answer": answer})
                continue
            if message.get("type") != "round":
                raise ExecutorError("E_ENGINE", "Windows-Use 返回了未知消息")
            self._rounds += 1
            data = self._redact(message.get("data", {}))
            if not isinstance(data, dict):
                raise ExecutorError("E_ENGINE", "Windows-Use 轮次数据无效")
            self._evidence["rounds"] = self._rounds
            self._evidence["events"].extend(data.get("engineEvents", []))
            self._evidence["changedFiles"] = data.get("changedFiles", self._evidence["changedFiles"])
            for name in ("uiTargetError", "notepadForeground"):
                if isinstance(data.get(name), dict):
                    self._evidence[name] = data[name]
            self._done = message.get("done") is True
            return Event("done" if self._done else "tool", data)

    def answer(self, answer: str) -> None:
        # ask_tool uses injected ask synchronously inside step; no second reply.
        raise ExecutorError("E_ANSWER", "Windows-Use 的问题只能通过会话核心 ask 回答")

    def stop(self, reason: str) -> None:
        with self._stop_lock:
            self._evidence["stopReason"] = reason
            self._stop.set()
            process = self._process
            failure = None
            # Normal completion lets the onefile child return and its outer
            # bootloader remove _MEI before the Job removes any remaining app.
            # Failed/cancelled work is interrupted immediately instead.
            if process is not None and self._done and reason == "COMPLETED" and process.poll() is None:
                try:
                    if process.stdin is not None:
                        process.stdin.close()
                    process.wait(timeout=5)
                    self._evidence["workerExit"] = "graceful"
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    self._evidence["workerExit"] = "forced_after_grace_period"
            if self._job is not None:
                try:
                    self._job.close()
                except (OSError, TimeoutError) as exc:
                    failure = exc
                finally:
                    self._job = None
            if process is not None:
                if process.poll() is None:
                    if os.name != "nt":
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    else:
                        process.kill()
                process.wait(timeout=5)
                readers = ((self._reader, process.stdout), (self._stderr_reader, process.stderr))
                for reader, _pipe in readers:
                    if reader is not None and reader is not threading.current_thread():
                        reader.join(timeout=2)
                        if reader.is_alive() and failure is None:
                            failure = TimeoutError("Owned worker pipe reader did not exit")
                # Closing a TextIOWrapper while another thread reads it can
                # block on its internal lock. Only close fully joined pipes.
                for reader, pipe in ((None, process.stdin), *readers):
                    if pipe is not None:
                        if reader is None or not reader.is_alive():
                            pipe.close()
                final_diagnostics = self._worker_diagnostics()
                for error in self._worker_errors:
                    phase = error.detail.get("phase", final_diagnostics["phase"])
                    error.detail.update(final_diagnostics)
                    error.detail["phase"] = phase
            if failure is None:
                self._clean_worker_temp()
            else:
                self._evidence["workerTemporaryCleanup"] = "retained_process_exit_unconfirmed"
                raise failure

    @staticmethod
    def _check_temp_ancestors(path: Path, *, allow_missing: bool = False) -> None:
        for candidate in [path, *path.parents]:
            try:
                info = candidate.lstat()
            except FileNotFoundError:
                if allow_missing:
                    continue
                raise
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise ValueError("Linked worker temporary path")

    def _worker_temp_candidates(self) -> list[Path]:
        base = os.environ.get("LOCALAPPDATA")
        if not base:
            base = str(Path.home() / ("AppData/Local" if os.name == "nt" else ".local/share"))
        candidates = [Path(base) / "OneShot" / "tmp"]
        if getattr(sys, "frozen", False):
            candidates.append(Path(sys.executable).parent / ".tmp")
        if self.worker_command:
            executable = Path(self.worker_command[0])
            if executable.is_absolute() and executable.suffix.lower() == ".exe":
                candidates.append(executable.parent / ".tmp")
        if not getattr(sys, "frozen", False):
            candidates.append(Path(__file__).resolve().parents[3] / ".runtime" / "executor-tmp")
        return list(dict.fromkeys(candidates))

    def _create_worker_temp(self) -> None:
        # Allocation is performed by this executor before spawning the worker;
        # diagnose this effective token rather than infer access from username.
        try:
            context = allocator_context()
        except Exception as exc:
            context = {"processRole": "executor", "processId": os.getpid(), "workerStarted": False,
                       "contextError": {"type": type(exc).__name__}}
        self._evidence["workerTemporaryAllocator"] = self._redact(context)
        attempts = []
        for candidate in self._worker_temp_candidates():
            root = Path(os.path.abspath(candidate))
            detail = {"temporaryRoot": self._redact(str(root))}
            # Windows counts UTF-16 code units, including non-BMP user names.
            candidate_length = len(str(root / (_WORKER_TEMP_PREFIX + "x" * 8)).encode("utf-16-le", errors="surrogatepass")) // 2
            if not candidate.is_absolute():
                attempts.append({**detail, "reason": "RELATIVE_PATH"})
                continue
            if os.name == "nt" and candidate_length > _WORKER_TEMP_MAX:
                attempts.append({**detail, "reason": "PATH_TOO_LONG", "pathLength": candidate_length,
                                 "maximumLength": _WORKER_TEMP_MAX})
                continue
            operation = "checkAncestors"
            try:
                self._check_temp_ancestors(root, allow_missing=True)
                operation = "createRoot"
                root.mkdir(parents=True, exist_ok=True)
                operation = "verifyRoot"
                self._check_temp_ancestors(root)
                info = root.stat()
                self._worker_temp_root = root
                self._worker_temp_root_identity = info.st_dev, info.st_ino
                operation = "createPrivateDirectory"
                self._worker_temp = Path(tempfile.mkdtemp(prefix=_WORKER_TEMP_PREFIX, dir=root))
                operation = "verifyPrivateDirectory"
                self._check_temp_ancestors(self._worker_temp)
                info = self._worker_temp.stat()
                self._worker_temp_identity = info.st_dev, info.st_ino
                attempts.append({**detail, "reason": "SELECTED", "pathLength": candidate_length})
                self._evidence["workerTemporaryRoot"] = self._redact(str(root))
                self._evidence["workerTemporaryAttempts"] = attempts
                return
            except (OSError, ValueError) as exc:
                attempts.append({**detail, "reason": type(exc).__name__, "operation": operation,
                                 "errno": getattr(exc, "errno", None), "winerror": getattr(exc, "winerror", None),
                                 "failurePath": self._redact(str(getattr(exc, "filename", None) or root))})
                if self._worker_temp is not None:
                    # A created child with an unconfirmed identity must stay
                    # visible to stop(), which will refuse unsafe removal.
                    break
                self._worker_temp_root = self._worker_temp_root_identity = None
        self._evidence["workerTemporaryAttempts"] = attempts
        raise ExecutorError("E_ENGINE", "没有可写且足够短的安全临时目录；请将应用放到可写的短路径",
                            {"phase": "prepare", "temporaryAttempts": attempts}) from None

    def _clean_worker_temp(self) -> None:
        """Remove only the exact mkdtemp container; refuse replacements/links."""
        root = self._worker_temp
        if root is None:
            return
        try:
            parent = self._worker_temp_root
            if parent is None or root.parent != parent or not root.name.startswith(_WORKER_TEMP_PREFIX):
                raise ValueError("Worker temporary boundary changed")
            self._check_temp_ancestors(parent)
            parent_info = parent.stat()
            if (parent_info.st_dev, parent_info.st_ino) != self._worker_temp_root_identity:
                raise ValueError("Worker temporary root was replaced")
            if not root.exists() and not root.is_symlink():
                self._evidence["workerTemporaryCleanup"] = "removed"
                return
            self._check_temp_ancestors(root)
            info = root.stat()
            if (info.st_dev, info.st_ino) != self._worker_temp_identity:
                raise ValueError("Worker temporary directory was replaced")
            for directory, directories, files in os.walk(root, followlinks=False):
                for name in directories + files:
                    info = (Path(directory) / name).lstat()
                    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                        raise ValueError("Linked entry in worker temporary directory")
            shutil.rmtree(root)
            self._evidence["workerTemporaryCleanup"] = "removed"
        except (OSError, ValueError) as exc:
            self._evidence["workerTemporaryCleanup"] = "retained"
            safe_path = self._redact(str(root))
            self._evidence.setdefault("warnings", []).append(
                "Worker temporary cleanup failed: " + type(exc).__name__ + ": " + safe_path)
            raise ExecutorError("E_ENGINE_STOP", "工作进程临时目录清理失败，已保留现场",
                                {"temporaryDirectory": safe_path, "type": type(exc).__name__}) from None

    def evidence(self) -> dict:
        if self._process is not None:
            self._worker_diagnostics()
        return deepcopy(self._redact(self._evidence))
