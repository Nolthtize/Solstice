"""Engine-independent E1 lifecycle, cooperative cancellation and plain-text Q&A."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import platform
import re
import stat
import threading
import time
from typing import Any, Callable

from .cleanup import CleanupManager
from .diagnostics import save_diagnostics
from .engine import EngineAdapter, Event
from .errors import ExecutorError
from .loader import LoadedTask, TaskLoader, _json
from .report import ReportWriter


TERMINAL = frozenset({"done", "failed", "cancelled"})
_TRANSITIONS = {
    "idle": {"preparing"}, "preparing": {"running", "finishing"},
    "running": {"waiting_user", "finishing"},
    "waiting_user": {"running", "finishing"}, "finishing": set(TERMINAL),
}


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class _Abort(Exception):
    def __init__(self, reason: str, state: str = "failed") -> None:
        self.reason, self.state = reason, state


class Session:
    """One task and one adapter, with no dependency on a UI or a real engine.

    run() blocks; start()/wait() provide the same lifecycle on a worker thread.
    Observers receive copied, redacted events and may call answer()/cancel().
    An adapter MUST make prepare/step/answer return promptly when stop is called.
    The watchdog calls stop from a separate thread; the core never deletes files
    while an adapter call is still active. No unsafe thread termination is used.
    """

    def __init__(self, task_root: Path, engine: EngineAdapter, *, work_dir: Path,
                 report_path: Path, loader: TaskLoader | None = None,
                 report_writer: ReportWriter | None = None,
                 cleanup: CleanupManager | None = None,
                 on_event: Callable[[dict], None] | None = None,
                 question_timeout_seconds: float = 600,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        if question_timeout_seconds <= 0:
            raise ValueError("question_timeout_seconds must be positive")
        self.task_root, self.engine = Path(task_root), engine
        self.loader, self.writer = loader or TaskLoader(), report_writer or ReportWriter()
        self.cleanup = cleanup or CleanupManager(Path(work_dir), Path(report_path))
        if (self.cleanup.work_dir != Path(work_dir).resolve() or
                self.cleanup.report_path != Path(report_path).resolve()):
            raise ValueError("cleanup paths must match the session paths")
        self.report_path = self.cleanup.report_path
        self.on_event, self.question_timeout_seconds = on_event, question_timeout_seconds
        self.clock = monotonic
        self._condition = threading.Condition(threading.RLock())
        self._stop_lock = threading.Lock()
        self._wake = threading.Event()
        self._watch_end = threading.Event()
        self._complete = threading.Event()
        self._thread: threading.Thread | None = None
        self._watcher: threading.Thread | None = None
        self._claimed = False
        self._engine_started = False
        self._stop_called = False
        self._stop_error: Exception | None = None
        self._abort: tuple[str, str] | None = None
        self._pause_requested = False
        self._paused = False
        self._pending: dict | None = None
        self._response: str | None = None
        self._loaded: LoadedTask | None = None
        self._task_bytes: bytes | None = None
        self._secret = ""
        self._deadline: float | None = None
        self._started_clock = 0.0
        self._finished_clock: float | None = None
        self._started_at: str | None = None
        self._finished_at: str | None = None
        self._state, self._reason = "idle", None
        self._rounds = 0
        self._events: list[dict] = []
        self._actions: list[dict] = []
        self._warnings: list[str] = []
        self._result: dict | None = None

    def _redact(self, value: Any) -> Any:
        if isinstance(value, str):
            return value.replace(self._secret, "[REDACTED]") if self._secret else value
        if isinstance(value, dict):
            return {self._redact(str(key)): ("[REDACTED]" if str(key).lower() in
                    {"apikey", "api_key", "secret", "authorization"} else self._redact(item))
                    for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._redact(item) for item in value]
        if value is None or type(value) in {bool, int, float}:
            return value
        return self._redact(str(value))

    def _emit(self, kind: str, data: dict) -> None:
        with self._condition:
            event = self._redact({"seq": len(self._events) + 1, "time": _utc(),
                                  "kind": kind, "data": data})
            self._events.append(event)
        if self.on_event is not None:
            try:
                self.on_event(deepcopy(event))
            except Exception as exc:
                with self._condition:
                    self._warnings.append("事件订阅回调失败: " + type(exc).__name__)

    def _transition(self, state: str) -> None:
        with self._condition:
            previous = self._state
            if state not in _TRANSITIONS.get(previous, set()):
                raise RuntimeError(f"Invalid session transition: {previous} -> {state}")
            self._state = state
            self._condition.notify_all()
        self._emit("state", {"from": previous, "state": state})

    def status(self) -> dict:
        with self._condition:
            return deepcopy(self._redact({"state": self._state, "reason": self._reason,
                "rounds": self._rounds, "pendingQuestion": self._pending,
                "reportPath": str(self.report_path), "complete": self._complete.is_set(),
                "paused": self._paused, "pauseRequested": self._pause_requested,
                "elapsedSeconds": max(0.0, (self._finished_clock if self._finished_clock is not None else self.clock()) - self._started_clock)
                    if self._started_at is not None else 0.0,
                "maxRounds": self._loaded.task["goal"].get("maxRounds") if self._loaded else None,
                "deadlineMinutes": self._loaded.task["goal"]["deadlineMinutes"] if self._loaded else None}))

    def pause(self) -> bool:
        """Pause at the next core step boundary; an active tool can finish.

        This does not suspend a worker or change the signed wall-clock deadline.
        A pending question remains answerable, but its answer is not released to
        the engine until resume() grants permission again.
        """
        with self._condition:
            if self._state not in {"preparing", "running", "waiting_user"} or self._abort or self._pause_requested:
                return False
            self._pause_requested = True
            self._condition.notify_all()
            self._emit("pause", {"requested": True, "paused": False})
        return True

    def resume(self) -> bool:
        with self._condition:
            if not self._pause_requested or self._state in TERMINAL or self._state == "finishing" or self._abort:
                return False
            self._pause_requested = self._paused = False
            self._condition.notify_all()
            self._emit("pause", {"requested": False, "paused": False})
        return True

    def _wait_if_paused(self) -> None:
        with self._condition:
            while self._pause_requested:
                self._check_abort()
                if not self._paused:
                    self._paused = True
                    self._emit("pause", {"requested": True, "paused": True})
                self._condition.wait(0.025)
            self._paused = False
        self._check_abort()

    def answer(self, question_id: str, answer: str) -> None:
        if not isinstance(answer, str) or not isinstance(question_id, str):
            raise ExecutorError("E_ANSWER", "回答必须是纯文本，且必须指定问题 id")
        try:
            answer.encode("utf-8")
        except UnicodeError:
            raise ExecutorError("E_ANSWER", "回答必须是有效 Unicode 文本；输入管道须使用 UTF-8") from None
        with self._condition:
            if (self._state != "waiting_user" or self._pending is None or
                    self._pending["id"] != question_id or self._response is not None or self._abort):
                raise ExecutorError("E_ANSWER", "此问题未挂起或已回答")
            self._response = answer
            self._condition.notify_all()

    def _persist_report(self, session: dict, evidence: dict) -> dict | None:
        """Keep diagnostics independent of ZIP/HTML rendering and cleanup."""
        try:
            safe_evidence = self._redact(evidence)
        except Exception as exc:
            # Broken adapter evidence must not recur in the emergency reporting
            # path. Actions/events were redacted before entering their buffers.
            safe_evidence = {"collectionError": {"type": type(exc).__name__}}
            session["warnings"].append("证据序列化失败: " + type(exc).__name__)
        # An adapter can still be waiting inside the last started step when it
        # is interrupted. Preserve its completed count separately, while every
        # report uses the core's started-step count for the round limit.
        if "rounds" in safe_evidence:
            safe_evidence["engineCompletedRounds"] = safe_evidence["rounds"]
        safe_evidence["rounds"] = session["rounds"]
        # Core-owned paths also belong in standalone engine evidence. Keep the
        # same metadata when evidence collection or ZIP reporting fails, and do
        # not let an adapter override the actual session workspace.
        work_directory = str(self.cleanup.work_dir)
        safe_evidence.update(self._redact({"workDirectory": work_directory,
            "workDirectoryUtf16Units": len(work_directory.encode("utf-16-le", errors="surrogatepass")) // 2}))
        payload = {"session": session, "actions": self._actions,
                   "events": self._events, "evidence": safe_evidence}
        try:
            self.writer.write(self.report_path, task_bytes=self._task_bytes, **payload)
            return None
        except Exception as exc:
            error = self._redact({"code": "E_REPORT", "message": str(exc),
                                 "type": type(exc).__name__, "path": str(self.report_path)})
        session["warnings"].append("报告生成失败，请检查保存路径: " + str(self.report_path))
        try:
            diagnostics = save_diagnostics(self.report_path,
                {"formatVersion": 1, "kind": "report-failure-diagnostics",
                 **payload, "reportError": error}, fallback_directory=self.cleanup.work_dir.parent)
            error["diagnosticsPath"] = str(diagnostics)
            session["warnings"].append("旁路诊断已保存: " + str(diagnostics))
        except Exception as exc:
            error["diagnosticsError"] = self._redact({"type": type(exc).__name__, "message": str(exc)})
            session["warnings"].append("旁路诊断也未能保存")
        return error

    def cancel(self) -> bool:
        with self._condition:
            if self._state in TERMINAL or self._state == "finishing" or self._abort:
                return False
            self._abort = ("USER_CANCELLED", "cancelled")
            self._condition.notify_all()
        self._wake.set()
        return True

    def _check_abort(self) -> None:
        with self._condition:
            if self._abort is None and self._deadline is not None and self.clock() >= self._deadline:
                self._abort = ("TIMEOUT", "failed")
                self._condition.notify_all()
                self._wake.set()
            abort = self._abort
        if abort:
            raise _Abort(*abort)

    def _stop_engine(self, reason: str) -> None:
        with self._stop_lock:
            if not self._engine_started or self._stop_called:
                return
            self._stop_called = True
            try:
                self.engine.stop(reason)
            except Exception as exc:
                self._stop_error = exc

    def _watch(self) -> None:
        while not self._watch_end.is_set():
            try:
                self._check_abort()
            except _Abort as abort:
                self._stop_engine(abort.reason)
                return
            self._wake.wait(0.025)
            self._wake.clear()

    def ask(self, question: dict) -> str:
        if (not isinstance(question, dict) or not isinstance(question.get("id"), str) or
                not question["id"].strip() or not isinstance(question.get("text"), str) or
                not question["text"].strip() or
                ("placeholder" in question and not isinstance(question["placeholder"], str))):
            raise ExecutorError("E_QUESTION", "问题必须包含文本 id、text 以及可选 placeholder")
        self._check_abort()
        with self._condition:
            if self._pending is not None or self._state != "running":
                raise ExecutorError("E_QUESTION", "同时只能挂起一个问题，且只能在运行中提问")
            self._pending = {key: question[key] for key in ("id", "text", "placeholder") if key in question}
            self._response = None
            question_deadline = self.clock() + self.question_timeout_seconds
        self._transition("waiting_user")
        self._emit("question", deepcopy(self._pending))
        try:
            with self._condition:
                while self._response is None:
                    self._check_abort()
                    remaining = question_deadline - self.clock()
                    if remaining <= 0:
                        break
                    self._condition.wait(min(remaining, 0.025))
                self._check_abort()
                answer = self._response
            self._emit("answer", {"id": question["id"], "status": "skipped" if answer is None else "answered",
                                  "text": "" if answer is None else answer})
            self._transition("running")
            self._wait_if_paused()
            return "" if answer is None else answer
        finally:
            with self._condition:
                self._pending, self._response = None, None

    def start(self) -> Session:
        with self._condition:
            if self._claimed:
                raise RuntimeError("A session can run only once")
            self._claimed = True
            self._thread = threading.Thread(target=self._execute, name="oneshot-session")
            self._thread.start()
        return self

    def run(self) -> dict:
        with self._condition:
            if self._claimed:
                raise RuntimeError("A session can run only once")
            self._claimed = True
        self._execute()
        return self.wait()

    def wait(self, timeout: float | None = None) -> dict:
        if not self._claimed:
            raise RuntimeError("Session has not started")
        if not self._complete.wait(timeout):
            raise TimeoutError("Session is still running")
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join()
        return deepcopy(self._result)

    def _capture_unverified_task(self) -> str | None:
        """Preserve readable original task bytes for failure reports, never a key file."""
        try:
            path = self.task_root / "config" / "task.pack.json"
            for item in (self.task_root, self.task_root / "config", path):
                info = item.lstat()
                if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                    return None
            if path.stat().st_size > 4 * 1024 * 1024:
                return None
            raw = path.read_bytes()
            task = _json(raw, "任务配置")

            def has_inline_credentials(value: Any) -> bool:
                if isinstance(value, dict):
                    return any(str(key).lower() in {"apikey", "api_key", "secret", "authorization"}
                               or has_inline_credentials(item) for key, item in value.items())
                if isinstance(value, list):
                    return any(has_inline_credentials(item) for item in value)
                return False

            if has_inline_credentials(task):
                return None
            self._task_bytes = raw
            task_id = task.get("taskId")
            return task_id if isinstance(task_id, str) and re.fullmatch(r"T-\d{8}-\d{3,}", task_id) else None
        except (OSError, ValueError, TypeError, RecursionError, ExecutorError):
            return None

    def _execute(self) -> None:
        # A malformed adapter payload or an unexpected finalization error must
        # still release waiters. Keep the scene and issue a minimal safe report.
        try:
            self._run_lifecycle()
        except Exception as exc:
            self._watch_end.set()
            self._wake.set()
            self._stop_engine("E_SESSION")
            if self._watcher is not None:
                self._watcher.join()
            self._state, self._reason = "failed", "E_SESSION"
            self._finished_at = _utc()
            self._finished_clock = self.clock()
            session = {"taskId": self._loaded.task["taskId"] if self._loaded else None,
                       "state": "failed", "reason": "E_SESSION", "rounds": self._rounds,
                       "startedAt": self._started_at, "finishedAt": self._finished_at,
                       "error": {"code": "E_SESSION", "type": type(exc).__name__,
                                 "message": self._redact(str(exc))},
                       "cleanup": {"preserveScene": True, "workDirectory": str(self.cleanup.work_dir)},
                       "warnings": ["收尾失败，已保留现场；把报告发给维修方"]}
            evidence = {}
            if self._engine_started:
                try:
                    evidence = self.engine.evidence()
                    if not isinstance(evidence, dict):
                        evidence = {}
                except Exception:
                    pass
            report_error = self._persist_report(session, evidence)
            self._result = {**session, "reportPath": str(self.report_path), "reportError": report_error}
        finally:
            self._complete.set()

    def _run_lifecycle(self) -> None:
        self._started_clock, self._started_at = self.clock(), _utc()
        final_state, reason, error, summary = "done", "COMPLETED", None, None
        watcher: threading.Thread | None = None
        task_id: str | None = None
        evidence: dict = {}
        try:
            self._transition("preparing")
            self._check_abort()
            loaded = self.loader.load(self.task_root)
            self._loaded, self._secret, self._task_bytes = loaded, loaded.secret.strip(), loaded.task_bytes
            task_id = loaded.task["taskId"]
            self._deadline = self._started_clock + loaded.task["goal"]["deadlineMinutes"] * 60
            self._check_abort()
            self.cleanup.prepare()
            self.engine.ask = self.ask
            watcher = threading.Thread(target=self._watch, name="oneshot-deadline")
            self._watcher = watcher
            self._engine_started = True
            watcher.start()
            self._check_abort()
            task = deepcopy(loaded.task)
            tools = {"workDirectory": str(self.cleanup.work_dir), "taskRoot": str(loaded.root),
                     "model": task["model"], "apiKey": loaded.secret,
                     "context": task["context"], "diagnostics": task["diagnostics"],
                     "capabilities": sorted(loaded.capabilities)}
            self.engine.prepare(task["goal"], tools, task["allow"])
            self._check_abort()
            self._transition("running")
            while True:
                self._check_abort()
                self._wait_if_paused()
                max_rounds = task["goal"].get("maxRounds")
                if max_rounds is not None and self._rounds >= max_rounds:
                    raise _Abort("MAX_ROUNDS")
                self._rounds += 1
                event = self.engine.step()
                self._check_abort()
                if not isinstance(event, Event) or not isinstance(event.data, dict):
                    raise ExecutorError("E_ENGINE", "引擎返回了无效事件")
                if event.kind not in {"thought", "tool", "question", "done"}:
                    raise ExecutorError("E_ENGINE", "引擎返回了未知事件类型")
                self._actions.append(self._redact({"round": self._rounds, "time": _utc(),
                                                  "kind": event.kind, "data": event.data}))
                if event.kind == "question":
                    self.engine.answer(self.ask(event.data))
                    self._check_abort()
                else:
                    self._emit(event.kind, event.data)
                self._check_abort()
                if event.kind == "done":
                    summary = event.data.get("summary")
                    if event.data.get("success") is False:
                        final_state = "failed"
                        reason = "GOAL_NOT_MET"
                        error = {"code": "GOAL_NOT_MET",
                                 "message": "执行已结束，但任务成功标准未全部满足"}
                    break
        except _Abort as abort:
            final_state, reason = abort.state, abort.reason
            error = {"code": reason, "message": "用户中止" if final_state == "cancelled" else "执行达到限制"}
        except ExecutorError as exc:
            final_state, reason, error = "failed", exc.code, exc.as_dict()
        except Exception as exc:
            final_state, reason = "failed", "E_ENGINE" if self._engine_started else "E_SESSION"
            error = {"code": reason, "message": str(exc), "type": type(exc).__name__}
        finally:
            # Freeze the outcome before reporting, then stop/rollback and join
            # the watchdog before any success cleanup can remove owned files.
            with self._condition:
                self._pause_requested = self._paused = False
                # A cooperative adapter commonly raises when stop interrupts
                # a blocked call. Preserve the timeout/cancel cause of that
                # interruption instead of misreporting an engine failure.
                if self._abort is not None and (self._engine_started or final_state == "done"):
                    reason, final_state = self._abort
                    error = {"code": reason, "message": "用户中止" if final_state == "cancelled" else "执行达到限制"}
                self._transition("finishing")
            self._watch_end.set()
            self._wake.set()
            self._stop_engine(reason)
            if watcher is not None:
                watcher.join()
            if self._stop_error is not None:
                final_state, reason = "failed", "E_ENGINE_STOP"
                error = {"code": reason, "message": str(self._stop_error),
                         "type": type(self._stop_error).__name__}
            if self._engine_started:
                try:
                    evidence = self.engine.evidence()
                    if not isinstance(evidence, dict):
                        raise TypeError("evidence must be an object")
                except Exception as exc:
                    evidence = {}
                    self._warnings.append("证据收集失败: " + type(exc).__name__)
            if self._loaded is None:
                task_id = self._capture_unverified_task()
            stopped = not self._engine_started or (self._stop_called and self._stop_error is None)
            try:
                cleanup_result = self.cleanup.finish(final_state == "done", stopped)
            except Exception as exc:
                cleanup_result = self.cleanup.plan(False, stopped)
                cleanup_result["warnings"] = ["清理失败，已保留现场: " + type(exc).__name__]
            self._warnings.extend(cleanup_result.get("warnings", []))
            if final_state != "done":
                self._warnings.append("已保留现场；把报告发给维修方")
            self._reason, self._finished_at = reason, _utc()
            self._finished_clock = self.clock()
            self._emit("outcome", {"state": final_state, "reason": reason, "error": error})
            self._transition(final_state)
            session = self._redact({"taskId": task_id, "state": final_state, "reason": reason,
                "error": error, "summary": summary, "startedAt": self._started_at,
                "finishedAt": self._finished_at, "rounds": self._rounds,
                "cleanup": cleanup_result, "warnings": self._warnings,
                "environment": {"system": platform.system(), "release": platform.release(),
                                "machine": platform.machine(), "python": platform.python_version()}})
            report_error = self._persist_report(session, evidence)
            self._result = {**session, "reportPath": str(self.report_path), "reportError": report_error}
