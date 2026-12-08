"""Background build lifecycle, process-wide exclusion, history and cleanup."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event, Lock, Thread
import os
import shutil
import sys

from . import assemble, bases, hooks, pack, sign, singlefile
from .common import BackendError, error_dict
from .orders import OrderStore
from builder.executor.filesystem import io_path

_process_build = Lock()
_id_lock = Lock()
_last_id = ""
TERMINAL = {"done", "failed", "cancelled"}


def _remove_work_tree(path: Path) -> None:
    """Remove an owned work tree through Windows extended-length paths."""
    shutil.rmtree(io_path(path))


def _order_id(previous: str = "") -> str:
    global _last_id
    with _id_lock:
        _last_id = max(_last_id, previous)
        now = datetime.now(timezone(timedelta(hours=8))).strftime("b_%Y%m%d_%H%M%S")
        if now <= _last_id:
            now = (datetime.strptime(_last_id, "b_%Y%m%d_%H%M%S") + timedelta(seconds=1)
                   ).strftime("b_%Y%m%d_%H%M%S")
        _last_id = now
        return now


class BuildManager:
    """Run at most one process-wide build and serve status from memory only."""

    def __init__(self, orders: OrderStore) -> None:
        """Create isolated status memory backed by a public history store."""
        self.orders = orders
        self._lock = Lock()
        self._commit_lock = Lock()
        self._committed: set[str] = set()
        self._states: dict[str, dict] = {}
        self._events: dict[str, Event] = {}
        self._threads: dict[str, Thread] = {}

    def submit(self, draft: dict, settings: dict, issues: list[dict]) -> dict:
        """Persist a queued order and immediately start its background worker."""
        if not _process_build.acquire(blocking=False):
            raise BackendError("E_BUSY", "已有构建正在进行")
        try:
            previous = max((x["orderId"] for x in self.orders.list_recent(1000000)), default="")
            order_id = _order_id(previous)
            record = {"orderId": order_id, "taskId": draft.get("taskId", ""),
                      "edition": draft.get("edition", ""),
                      "goal": draft.get("goal", {}).get("objective", ""),
                      "createdAt": draft.get("createdAt", ""), "zipPath": "",
                      "sha256": "", "sizeBytes": 0, "status": "queued"}
            self.orders.append(record)
            state = {"orderId": order_id, "state": "queued", "stepCode": "validating",
                     "percent": 0, "logs": [], "result": None, "error": None,
                     "cleanupWarning": None}
            event = Event()
            thread = Thread(target=self._run, args=(order_id, deepcopy(draft), settings,
                            issues, record, event), name=order_id, daemon=True)
            with self._lock:
                self._states[order_id], self._events[order_id] = state, event
                self._threads[order_id] = thread
            thread.start()
            return {"orderId": order_id}
        except Exception:
            _process_build.release()
            raise

    def status(self, order_id: str) -> dict:
        """Copy a status under a short lock without any filesystem access."""
        with self._lock:
            if order_id not in self._states:
                raise BackendError("E_SCHEMA", "未知订单", {"field": "orderId"})
            return deepcopy(self._states[order_id])

    def cancel(self, order_id: str) -> dict:
        """Signal cooperative cancellation without waiting for the worker."""
        with self._commit_lock, self._lock:
            if order_id not in self._states:
                raise BackendError("E_SCHEMA", "未知订单", {"field": "orderId"})
            active = self._states[order_id]["state"] not in TERMINAL and order_id not in self._committed
            if active:
                self._events[order_id].set()
            return {"cancelled": active}

    def shutdown(self) -> None:
        """Cancel all active workers and allow up to three seconds to stop."""
        import time
        with self._lock:
            for key, event in self._events.items():
                if self._states[key]["state"] not in TERMINAL:
                    event.set()
            threads = list(self._threads.values())
        deadline = time.monotonic() + 3
        for thread in threads:
            thread.join(max(0, deadline - time.monotonic()))

    def _update(self, order_id: str, **values: object) -> None:
        with self._lock:
            self._states[order_id].update(values)

    def _step(self, order_id: str, step: str) -> None:
        states = {"validating": ("validating", 5), "copying_base": ("assembling", 15),
                  "writing_config": ("assembling", 45), "generating_manifest": ("assembling", 55),
                  "signing": ("signing", 65), "packing": ("packing", 75),
                  "verifying": ("packing", 95)}
        state, percent = states[step]
        with self._lock:
            target = self._states[order_id]
            target.update(state=state, stepCode=step, percent=percent)
            target["logs"].append({"ts": datetime.now().strftime("%H:%M:%S"),
                                   "level": "info", "text": step})
            del target["logs"][:-500]

    def _run(self, order_id: str, draft: dict, settings: dict, issues: list[dict],
             record: dict, event: Event) -> None:
        work = Path(settings["outputDir"]).absolute() / ".work" / order_id
        cancel_token = hooks.cancel_event.set(event)
        progress_token = hooks.progress.set(lambda step: self._step(order_id, step))
        result, failure, cleanup_warning = None, None, None
        try:
            hooks.checkpoint("validating")
            errors = [issue for issue in issues if issue["severity"] == "error"]
            if errors:
                code = "E_CAPABILITY" if any(x["code"] == "E_CAPABILITY" for x in errors) else "E_SCHEMA"
                raise BackendError(code, "任务校验失败", {"issues": errors})
            base = next(item for item in bases.scan(Path(settings["basesDir"]))
                        if item["edition"] == draft["edition"])
            if not base["ok"]:
                raise BackendError("E_BASE_MISSING", "基座缺失或损坏", {"bases": [base]})
            formal = (Path(base["path"]) / "base-manifest.json").is_file()
            if getattr(sys, "frozen", False) and not formal:
                raise BackendError("E_BASE_MISSING", "正式制作端仅支持自带浏览器的完整单文件基座")
            if formal and not (Path(base["path"]) / "runtime/webview2/msedgewebview2.exe").is_file():
                raise BackendError("E_BASE_MISSING", "此基座未包含浏览器运行时，请导入新版完整基座")
            work.parent.mkdir(parents=True, exist_ok=True)
            # Source copy, internal ZIP and final EXE may coexist until commit.
            required = base["sizeBytes"] * (3 if formal else 1) + 50 * 1024 * 1024
            if shutil.disk_usage(work.parent).free < required:
                raise BackendError("E_DISK_SPACE", "磁盘空间不足", {"requiredBytes": required})
            try:
                sign.ensure_key()
            except Exception:
                raise BackendError("E_SIGN_KEY", "签名密钥不可用") from None
            assembled = assemble.assemble(draft, Path(base["path"]), work)
            root = assembled["root"]
            try:
                public = sign.public_key_pem()
            except Exception:
                raise BackendError("E_SIGN_KEY", "无法读取签名公钥") from None
            (root / "pubkey.pem").write_bytes(public)
            manifest = assemble.generate_manifest(root)
            hooks.checkpoint("signing")
            try:
                signature = sign.sign_manifest(manifest)
            except Exception:
                raise BackendError("E_SIGN_KEY", "清单签名失败") from None
            (root / "config" / "signature.bin").write_bytes(signature)
            hooks.checkpoint("packing")
            result = pack.make_zip(root, work / "output.zip")
            # Formal execution bases ship a self-contained EXE. The deterministic
            # ZIP is an internal signed payload, never a recipient-side step.
            if formal:
                result = singlefile.make_executable(Path(result["zipPath"]), work / "output.exe")
            else:
                pack.verify_zip(Path(result["zipPath"]))
            hooks.checkpoint()
            final = work.parent.parent / (draft["outputName"] + (".exe" if formal else ".zip"))
            # Serialize cancellation acceptance against the final commit.
            with self._commit_lock:
                hooks.checkpoint()
                record.update(result, zipPath=str(final), status="done")
                self.orders.append(record)
                os.replace(result["zipPath"], final)
                result["zipPath"] = str(final)
                with self._lock:
                    self._committed.add(order_id)
        except Exception as exc:
            key = draft.get("model", {}).get("apiKey", "")
            failure = error_dict(exc, key if isinstance(key, str) else "")
            result = None
        finally:
            try:
                if work.exists():
                    _remove_work_tree(work)
            except Exception as exc:
                if result is None:
                    failure = failure or error_dict(exc)
                else:
                    cleanup_warning = error_dict(exc)
            if failure:
                terminal = "cancelled" if failure["code"] == "E_CANCELLED" else "failed"
                record.update(zipPath="", sha256="", sizeBytes=0, status=terminal)
                try:
                    self.orders.append(record)
                except Exception:
                    pass
            else:
                terminal = "done"
            hooks.progress.reset(progress_token)
            hooks.cancel_event.reset(cancel_token)
            _process_build.release()
            warning_log = None if cleanup_warning is None else {
                "ts": datetime.now().strftime("%H:%M:%S"), "level": "warning",
                "text": "cleanup_failed"
            }
            with self._lock:
                if warning_log is not None:
                    self._states[order_id]["logs"].append(warning_log)
                self._states[order_id].update(
                    state=terminal,
                    percent=100 if result else self._states[order_id]["percent"],
                    result=result, error=failure, cleanupWarning=cleanup_warning)
