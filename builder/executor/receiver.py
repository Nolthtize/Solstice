"""Consent-gated UTF-8 JSONL transport for the receiving desktop shell.

No model, worker, run directory or report is created by preview(). ZIP preview
uses a short-lived owned extraction; execution is authorized only by start().
The package and engine are host-selected command-line arguments, never RPC data.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import queue
import shutil
import sys
import tempfile
import threading
from typing import Callable, TextIO
import uuid

from .cleanup import CleanupManager
from .engine import FakeEngine
from .errors import ExecutorError
from .filesystem import io_path
from .loader import LoadedTask, TaskLoader
from .package import extract_package
from .session import Session


PROJECT = Path(__file__).resolve().parents[2]
MAX_LINE = 1024 * 1024
METHODS = frozenset({"preview", "start", "answer", "pause", "resume", "cancel", "status", "shutdown"})


def _user_folder(kind: int, fallback: Path) -> Path:
    """Use redirected Windows known folders, without creating anything at preview."""
    if os.name == "nt":
        import ctypes
        buffer = ctypes.create_unicode_buffer(32768)
        if ctypes.windll.shell32.SHGetFolderPathW(None, kind, None, 0, buffer) == 0 and buffer.value:
            return Path(buffer.value)
    return fallback


def _default_run_directory() -> Path:
    # Persistent failure scenes must never live inside PyInstaller's _MEI or
    # the single-file launcher's disposable extraction directory.
    return _user_folder(0x1C, Path.home() / "AppData/Local") / "OneShot/receiver-runs"


def _default_report_directory() -> Path:
    return _user_folder(0x05, Path.home() / "Documents") / "OneShot"


def _fingerprint(loaded: LoadedTask) -> str:
    digest = hashlib.sha256(loaded.task_bytes)
    # These exact manifest bytes have already passed payload hashing and
    # signature verification. Reopening a path here would introduce a second,
    # unverified metadata snapshot between preview and consent.
    digest.update(loaded.manifest_bytes)
    return digest.hexdigest()


def _frozen_dsh_paths() -> tuple[Path, Path, Path]:
    """Resolve only host-bundled DSH files, without importing or launching it."""
    directory = Path(sys.executable).resolve().parent / "dsh"
    node = directory / "node.exe"
    worker = directory / "dsh_worker.mjs"
    runtime = directory / "runtime"
    required = (node, worker, runtime / "package.json")
    missing = [path.relative_to(directory).as_posix() for path in required if not path.is_file()]
    if missing:
        raise ExecutorError("E_ENGINE_DEPENDENCY", "标准版接收端缺少随包 DSH 运行文件，请重新导入标准版基座",
                            {"missing": ["dsh/" + name for name in missing]})
    return node, worker, runtime


class _ApprovedLoader(TaskLoader):
    """Pin every Session load to the bytes that the person consented to."""

    def __init__(self, fingerprint: str, *, capabilities: tuple[str, ...], edition: str | None) -> None:
        super().__init__(capabilities=capabilities, edition=edition)
        self.fingerprint = fingerprint

    def load(self, root: Path) -> LoadedTask:
        loaded = super().load(root)
        if _fingerprint(loaded) != self.fingerprint:
            raise ExecutorError("E_PACK_TAMPERED", "任务包在授权后发生变化，请重新打开并核对")
        return loaded


class Receiver:
    """One consent decision and one Session; all outgoing data is redacted."""

    def __init__(self, package: Path, *, engine: str = "auto", run_dir: Path,
                 output_dir: Path, temporary_dir: Path | None = None,
                 emit: Callable[[dict], None] | None = None,
                 engine_factory: Callable[[str], object] | None = None) -> None:
        if engine not in {"auto", "fake", "windows-use", "dsh"}:
            raise ValueError("unsupported engine")
        self.package = Path(package).resolve()
        self.engine_choice, self.run_dir, self.output_dir = engine, Path(run_dir).resolve(), Path(output_dir).resolve()
        self.temporary_dir = Path(temporary_dir).resolve() if temporary_dir is not None else None
        self.emit = emit or (lambda message: None)
        self.engine_factory = engine_factory or self._make_engine
        self._approved: str | None = None
        self._preview: dict | None = None
        self._secret = ""
        self._session: Session | None = None
        self._monitor: threading.Thread | None = None
        self._closed = False
        self._started = False
        self._final: dict | None = None
        self._preparation_scene: Path | None = None
        self._gate = threading.RLock()

    def _safe(self, value: object) -> object:
        if isinstance(value, str):
            return value.replace(self._secret, "[REDACTED]") if self._secret else value
        if isinstance(value, dict):
            return {str(key): "[REDACTED]" if str(key).lower() in {"apikey", "api_key", "secret", "authorization"}
                    else self._safe(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._safe(item) for item in value]
        return value

    def _send(self, event: str, data: dict) -> None:
        self.emit(self._safe({"event": event, "data": data}))

    def _loader(self, edition: str | None = None, *, approved: bool = False) -> TaskLoader:
        capabilities = () if self.engine_choice == "fake" else ("computer_ui", "system_write")
        if approved:
            assert self._approved is not None
            return _ApprovedLoader(self._approved, capabilities=capabilities, edition=edition)
        return TaskLoader(capabilities=capabilities, edition=edition)

    def _read_preview(self, root: Path) -> dict:
        loaded = self._loader().load(root)
        self._secret = loaded.secret.strip()
        selected = self.engine_choice
        if selected == "auto":
            selected = "windows-use" if loaded.task["edition"] == "lite" else "dsh"
        edition = "lite" if selected == "windows-use" else "standard" if selected == "dsh" else None
        if edition is not None and loaded.task["edition"] != edition:
            raise ExecutorError("E_CAPABILITY", "任务版本与所选执行引擎不匹配")
        if getattr(sys, "frozen", False) and selected == "dsh":
            _frozen_dsh_paths()
        self._approved = _fingerprint(loaded)
        goal = loaded.task["goal"]
        self._preview = {"taskId": loaded.task["taskId"], "objective": goal["objective"],
                         "successCriteria": list(goal["successCriteria"]), "maxRounds": goal.get("maxRounds"),
                         "deadlineMinutes": goal["deadlineMinutes"], "edition": loaded.task["edition"],
                         "engine": selected, "permissions": dict(loaded.task["allow"])}
        return deepcopy(self._safe(self._preview))

    def preview(self) -> dict:
        with self._gate:
            if self._closed or self._started:
                raise ExecutorError("E_SESSION", "会话已经开始或关闭")
            self._approved, self._preview = None, None
            if io_path(self.package).is_dir():
                return self._read_preview(self.package)
            with tempfile.TemporaryDirectory(prefix="os-preview-", dir=self.temporary_dir) as directory:
                root = extract_package(self.package, Path(directory))
                return self._read_preview(root)

    def _make_engine(self, selected: str) -> object:
        if selected == "fake":
            return FakeEngine(step_delay=0.35)
        if selected == "windows-use":
            from .adapters.windows_use import WindowsUseEngine
            if getattr(sys, "frozen", False):
                worker = Path(sys.executable).resolve().parent / "worker/OneShotWindowsUseWorker.exe"
                if not worker.is_file():
                    raise ExecutorError("E_ENGINE_DEPENDENCY", "缺少接收端的 Windows-Use worker")
                missing = [name for name in ("vcruntime140.dll", "vcruntime140_1.dll", "vc-runtime.json")
                           if not (worker.parent / name).is_file()]
                if missing:
                    raise ExecutorError("E_ENGINE_DEPENDENCY", "接收端缺少随包 VC++ 运行库，请重新取得完整程序",
                                        {"missing": ["worker/" + name for name in missing]})
                return WindowsUseEngine(worker_command=(str(worker),))
            interpreter = PROJECT / ".runtime/executor-env/Scripts/python.exe"
            if not interpreter.is_file():
                raise ExecutorError("E_ENGINE_DEPENDENCY", "缺少 Windows-Use 专用环境")
            return WindowsUseEngine(python_executable=interpreter)
        from .adapters.dsh import DSHEngine, DEFAULT_RUNTIME
        if getattr(sys, "frozen", False):
            node, worker, runtime = _frozen_dsh_paths()
            engine = DSHEngine(node_executable=node, runtime_root=runtime)
            engine.worker_script = worker
            return engine
        node = shutil.which("node")
        if node is None or not (DEFAULT_RUNTIME / "package.json").is_file():
            raise ExecutorError("E_ENGINE_DEPENDENCY", "缺少 DSH 专用 Node 或官方运行目录")
        return DSHEngine(node_executable=Path(node).resolve(), runtime_root=DEFAULT_RUNTIME)

    def start(self, report_path: str | None = None) -> dict:
        with self._gate:
            if self._closed or self._started or self._approved is None or self._preview is None:
                raise ExecutorError("E_CONSENT", "请先核对任务并同意开始；会话只能开始一次")
            if report_path is not None and (not isinstance(report_path, str) or not report_path.strip()):
                raise ExecutorError("E_SCHEMA", "报告路径必须是文本")
            report = Path(report_path).resolve() if report_path else self.output_dir / (
                "OneShot-report-" + self._preview["taskId"] + "-" + uuid.uuid4().hex[:8] + ".zip")
            if report.suffix.lower() != ".zip" or report == self.package or self.package in report.parents:
                raise ExecutorError("E_REPORT", "请选择任务包之外的 ZIP 报告保存位置")
            if io_path(report).exists():
                raise ExecutorError("E_REPORT", "报告位置已有文件，请保留原报告并使用新文件名")
            if io_path(self.package).is_dir() and (self.package == self.run_dir or self.package in self.run_dir.parents):
                raise ExecutorError("E_CLEANUP", "会话目录不能位于源任务包内")
            selected = self._preview["engine"]
            edition = "lite" if selected == "windows-use" else "standard" if selected == "dsh" else None
            loader = self._loader(edition, approved=True)
            run = self.run_dir / uuid.uuid4().hex
            io_path(run).mkdir(parents=True, exist_ok=False)
            self._preparation_scene = run
            install = run / "install"
            io_path(install).mkdir()
            token = CleanupManager.claim_install(install)
            if io_path(self.package).is_dir():
                root = install / "OneShot"
                # Keep logical paths in consent, reports and ownership checks;
                # only actual I/O uses the Windows extended-length spelling.
                shutil.copytree(io_path(self.package), io_path(root), symlinks=True)
            else:
                root = extract_package(self.package, install)
            loaded = loader.load(root)
            self._secret = loaded.secret.strip()
            # Do not even construct an adapter for an invalid or swapped task.
            engine = self.engine_factory(selected)
            cleanup = CleanupManager(run / "work", report, install_dir=install, install_token=token)
            self._session = Session(root, engine, work_dir=run / "work", report_path=report,
                cleanup=cleanup, loader=loader, on_event=lambda event: self._send("session", event))
            self._started = True
            self._session.start()
            self._monitor = threading.Thread(target=self._observe, name="oneshot-receiver-monitor")
            self._monitor.start()
            return self.status()

    def _observe(self) -> None:
        assert self._session is not None
        while True:
            self._send("status", self.status())
            try:
                result = self._session.wait(0.15)
                break
            except TimeoutError:
                continue
        with self._gate:
            self._final = result
        self._send("status", self.status())
        self._send("complete", result)

    def status(self) -> dict:
        with self._gate:
            if self._session is not None:
                status = self._session.status()
            else:
                status = {"state": "idle", "reason": None, "rounds": 0, "pendingQuestion": None,
                    "complete": False, "paused": False, "pauseRequested": False, "elapsedSeconds": 0.0}
            if self._preview:
                status.update({key: self._preview[key] for key in ("maxRounds", "deadlineMinutes")})
            return deepcopy(self._safe(status))

    def close(self) -> dict:
        with self._gate:
            self._closed = True
            session = self._session
        if session is not None:
            session.cancel()
            session.wait()
        if self._monitor is not None and self._monitor is not threading.current_thread():
            self._monitor.join()
        return {"closed": True}

    def call(self, method: str, params: dict) -> dict:
        allowed = {"start": {"reportPath"}, "answer": {"questionId", "text"}}
        if method not in METHODS or set(params) - allowed.get(method, set()):
            raise ExecutorError("E_SCHEMA", "未知接口或参数")
        if method == "preview":
            return self.preview()
        if method == "start":
            try:
                return self.start(params.get("reportPath"))
            except Exception as exc:
                error = exc if isinstance(exc, ExecutorError) else ExecutorError(
                    "E_SESSION", "接收端准备未完成，已保留现场", {"type": type(exc).__name__})
                if self._preparation_scene is not None:
                    error.detail.update({"preserveScene": True, "runDirectory": str(self._preparation_scene)})
                raise error from None
        if method == "status":
            return self.status()
        if method == "shutdown":
            return self.close()
        with self._gate:
            session = self._session
        if session is None:
            raise ExecutorError("E_CONSENT", "尚未同意开始")
        if method == "answer":
            answer = params.get("text")
            if not isinstance(answer, str) or not answer.strip():
                raise ExecutorError("E_ANSWER", "没收到你的回答，请再输入一次。")
            session.answer(params.get("questionId"), answer)
            return {"accepted": True}
        accepted = getattr(session, method)()
        return {"accepted": accepted, **self.status()}


def serve(receiver: Receiver, incoming: TextIO, outgoing: TextIO) -> None:
    write_lock = threading.Lock()
    disconnected = threading.Event()
    reader_stop = threading.Event()
    requests: queue.Queue = queue.Queue(maxsize=16)
    eof = object()

    def enqueue(value: object) -> None:
        while not reader_stop.is_set():
            try:
                requests.put(value, timeout=0.1)
                return
            except queue.Full:
                continue

    def read_requests() -> None:
        """Use raw pipe reads, without a BufferedReader lock at process exit.

        The input reader can remain blocked in the OS when the output pipe is
        lost. It is daemonized; the main loop still notices that loss, cancels
        and joins the Session. Raw os.read holds no Python stdio shutdown lock.
        """
        try:
            try:
                descriptor = incoming.fileno()
            except (AttributeError, OSError, ValueError):
                descriptor = None
            if descriptor is None:
                while not reader_stop.is_set():
                    line = incoming.readline(MAX_LINE + 1)
                    if not line:
                        break
                    if len(line) > MAX_LINE:
                        while line and not line.endswith("\n"):
                            line = incoming.readline(MAX_LINE + 1)
                        enqueue(ExecutorError("E_SCHEMA", "桥接请求过大"))
                    else:
                        enqueue(line)
            else:
                pending = b""
                oversized = False
                while not reader_stop.is_set():
                    chunk = os.read(descriptor, 4096)
                    if not chunk:
                        if pending or oversized:
                            enqueue(ExecutorError("E_SCHEMA", "桥接请求过大") if oversized else pending)
                        break
                    pending += chunk
                    while b"\n" in pending:
                        line, pending = pending.split(b"\n", 1)
                        enqueue(ExecutorError("E_SCHEMA", "桥接请求过大")
                                if oversized or len(line) > MAX_LINE else line)
                        oversized = False
                    if len(pending) > MAX_LINE:
                        pending, oversized = b"", True
        except (OSError, ValueError):
            pass
        finally:
            enqueue(eof)

    def send(value: dict) -> None:
        if disconnected.is_set():
            return
        try:
            # ASCII escapes preserve exact Unicode across console code pages
            # and keep unexpected surrogates out of the byte transport.
            line = json.dumps(value, ensure_ascii=True, allow_nan=False) + "\n"
            with write_lock:
                outgoing.write(line)
                outgoing.flush()
        except (OSError, UnicodeError):
            disconnected.set()
            if receiver._session is not None:
                receiver._session.cancel()

    receiver.emit = send
    reader = threading.Thread(target=read_requests, name="oneshot-receiver-input", daemon=True)
    reader.start()
    try:
        while not disconnected.is_set():
            try:
                line = requests.get(timeout=0.15)
            except queue.Empty:
                continue
            if line is eof:
                break
            request_id = None
            try:
                if isinstance(line, ExecutorError):
                    raise line
                if isinstance(line, bytes):
                    line = line.decode("utf-8", errors="strict")
                request = json.loads(line)
                if not isinstance(request, dict) or not isinstance(request.get("id"), str) or not 0 < len(request["id"]) <= 128:
                    raise ExecutorError("E_SCHEMA", "桥接请求编号无效")
                request_id = request["id"]
                method, params = request.get("method"), request.get("params", {})
                if not isinstance(method, str) or method not in METHODS or not isinstance(params, dict):
                    raise ExecutorError("E_SCHEMA", "未知接口或参数")
                data = receiver.call(method, params)
                send({"id": request_id, "ok": True, "data": data})
                if method == "shutdown":
                    break
            except ExecutorError as exc:
                send(receiver._safe({"id": request_id, "ok": False, "error": exc.as_dict()}))
            except (ValueError, TypeError, RecursionError, UnicodeError):
                send({"id": request_id, "ok": False, "error": {"code": "E_SCHEMA", "message": "桥接请求不是合法 UTF-8 JSON"}})
            except Exception as exc:
                # OS and dependency errors must not leak task content/secrets.
                send({"id": request_id, "ok": False, "error": {"code": "E_SESSION", "message": "接收端无法完成此操作",
                    "detail": {"type": type(exc).__name__}}})
    finally:
        reader_stop.set()
        receiver.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OneShot receiving desktop JSONL bridge")
    parser.add_argument("--package", required=True, type=Path)
    parser.add_argument("--engine", choices=("auto", "fake", "windows-use", "dsh"), default="auto")
    parser.add_argument("--run-dir", type=Path, default=_default_run_directory())
    parser.add_argument("--output-dir", type=Path, default=_default_report_directory())
    parser.add_argument("--temporary-dir", type=Path)
    args = parser.parse_args(argv)
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="strict")
    try:
        receiver = Receiver(args.package, engine=args.engine, run_dir=args.run_dir,
            output_dir=args.output_dir, temporary_dir=args.temporary_dir)
        serve(receiver, sys.stdin, sys.stdout)
        return 0
    except Exception as exc:
        print("OneShot receiver stopped: " + type(exc).__name__, file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
