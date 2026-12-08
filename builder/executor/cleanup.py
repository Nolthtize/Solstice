"""Bounded cleanup of newly owned work and an optional managed installation.

The ownership marker lives in a fresh container, outside signed OneShot/.
MoveFileExW's deferred flag deletes at reboot; no elevation is attempted.
"""
from __future__ import annotations

import atexit
import ctypes
import json
import os
from pathlib import Path
import shutil
import stat
from typing import Callable
import uuid

from .errors import ExecutorError
from .filesystem import io_path, logical_path

MARKER = ".oneshot-executor-owner.json"


def _contains(parent: Path, child: Path) -> bool:
    return child == parent or parent in child.parents


def _check_entry(path: Path) -> os.stat_result:
    info = io_path(path).lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise ExecutorError("E_CLEANUP", "清理路径包含链接或目录联接，已保留现场", {"path": str(path)})
    return info


def _resolve(path: Path) -> Path:
    # Check lexical ancestors before resolve() can hide a junction/symlink.
    absolute = logical_path(path).expanduser().absolute()
    for candidate in [absolute, *absolute.parents]:
        try:
            _check_entry(candidate)
        except FileNotFoundError:
            continue
        except OSError:
            raise ExecutorError("E_CLEANUP", "无法检查清理路径", {"path": str(candidate)}) from None
    return logical_path(io_path(absolute).resolve())


def _no_links(root: Path) -> None:
    _resolve(root)
    _check_entry(root)

    def walk_error(error: OSError) -> None:
        raise error

    io_root = io_path(root)
    for directory, directories, files in os.walk(io_root, followlinks=False, onerror=walk_error):
        for name in directories + files:
            path = root / (Path(directory) / name).relative_to(io_root)
            info = _check_entry(path)
            if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                raise ExecutorError("E_CLEANUP", "清理目录包含非普通文件，已保留现场")


def _safe_directory(root: Path) -> None:
    protected = {Path.home().absolute().resolve(), Path.cwd().absolute().resolve(),
                 Path(__file__).resolve().parents[2]}
    if root == Path(root.anchor) or any(_contains(root, path) for path in protected):
        raise ExecutorError("E_CLEANUP", "拒绝清理项目、用户目录或其父目录", {"path": str(root)})


def _identity(root: Path) -> tuple[int, int]:
    info = _check_entry(root)
    if not stat.S_ISDIR(info.st_mode):
        raise ExecutorError("E_CLEANUP", "清理目标不是目录", {"path": str(root)})
    return info.st_dev, info.st_ino


def _verify_owner(root: Path, token: str | None) -> None:
    try:
        marker = root / MARKER
        info = _check_entry(marker)
        if not stat.S_ISREG(info.st_mode) or not token:
            raise ValueError("missing owner")
        value = json.loads(io_path(marker).read_text(encoding="utf-8"))
        if not isinstance(value, dict) or value.get("token") != token:
            raise ValueError("owner mismatch")
    except (OSError, ValueError, RecursionError):
        raise ExecutorError("E_CLEANUP", "安装目录没有本次会话的所有权标记，拒绝删除") from None


class CleanupManager:
    """Delete only new work and an explicitly marked installation container.

    Engine stop/rollback must finish first. Failure/cancellation/live engine
    preserve both directories. Deferred scheduling is injectable for tests.
    """

    def __init__(self, work_dir: Path, report_path: Path, *, install_dir: Path | None = None,
                 install_token: str | None = None,
                 register_exit: Callable[[Callable[[], None]], object] = atexit.register,
                 schedule_locked: Callable[[Path], None] | None = None) -> None:
        self.work_dir, self.report_path = _resolve(work_dir), _resolve(report_path)
        self.install_dir = _resolve(install_dir) if install_dir is not None else None
        self.install_token = install_token
        self.register_exit = register_exit
        self.schedule_locked = schedule_locked or self._windows_schedule
        self._claimed = False
        self._work_identity: tuple[int, int] | None = None
        self._install_identity: tuple[int, int] | None = None
        self._finished: dict | None = None
        _safe_directory(self.work_dir)
        if _contains(self.work_dir, self.report_path) or _contains(self.report_path, self.work_dir):
            raise ExecutorError("E_CLEANUP", "报告与待清理工作目录必须相互隔离")
        if self.install_dir is not None:
            _safe_directory(self.install_dir)
            if (_contains(self.install_dir, self.work_dir) or _contains(self.work_dir, self.install_dir)
                    or _contains(self.install_dir, self.report_path) or _contains(self.report_path, self.install_dir)):
                raise ExecutorError("E_CLEANUP", "安装、工作、报告目录必须相互隔离")
            _verify_owner(self.install_dir, install_token)
            self._install_identity = _identity(self.install_dir)

    @staticmethod
    def claim_install(install_dir: Path) -> str:
        """Mark a newly created empty container before extracting OneShot/.

        A populated source/package directory cannot be claimed. The marker
        never belongs inside the signed payload passed to TaskLoader.
        """
        install_dir = _resolve(install_dir)
        _safe_directory(install_dir)
        try:
            _identity(install_dir)
            if any(io_path(install_dir).iterdir()):
                raise ExecutorError("E_CLEANUP", "只能接管新建且为空的安装容器")
            token = uuid.uuid4().hex
            with io_path(install_dir / MARKER).open("x", encoding="utf-8") as stream:
                json.dump({"token": token}, stream)
            return token
        except OSError:
            raise ExecutorError("E_CLEANUP", "无法标记安装容器所有权") from None

    def prepare(self) -> None:
        if self._claimed:
            raise ExecutorError("E_CLEANUP", "工作目录已由本次会话创建")
        _resolve(self.work_dir)
        try:
            io_path(self.work_dir).mkdir(parents=True, exist_ok=False)
            self._work_identity = _identity(self.work_dir)
            self._claimed = True
        except OSError:
            raise ExecutorError("E_CLEANUP", "工作目录必须是本次会话新建的目录") from None

    def plan(self, success: bool, engine_stopped: bool) -> dict:
        return {"workDirectory": str(self.work_dir), "installDirectory": str(self.install_dir) if self.install_dir else None,
                "reportPath": str(self.report_path), "preserveScene": not success or not engine_stopped,
                "work": "remove" if success and engine_stopped and self._claimed else "retain",
                "installation": "delete_after_exit" if success and engine_stopped and self.install_dir else "retain"}

    def finish(self, success: bool, engine_stopped: bool) -> dict:
        if self._finished is not None:
            return dict(self._finished)
        result = self.plan(success, engine_stopped)
        result["warnings"] = []
        if not success or not engine_stopped:
            self._finished = result
            return dict(result)
        if self._claimed:
            try:
                _no_links(self.work_dir)
                if _identity(self.work_dir) != self._work_identity:
                    raise ExecutorError("E_CLEANUP", "工作目录已被替换，拒绝删除")
                shutil.rmtree(io_path(self.work_dir))
                result["work"] = "removed"
            except (OSError, ExecutorError) as exc:
                result["work"] = "retained"
                result["warnings"].append("工作目录清理失败: " + type(exc).__name__)
        if self.install_dir is not None:
            try:
                self.register_exit(self._delete_install_after_exit)
                result["installation"] = "scheduled_after_exit"
            except Exception as exc:
                result["installation"] = "retained"
                result["warnings"].append("安装目录清理登记失败: " + type(exc).__name__)
        self._finished = result
        return dict(result)

    def _fallback(self, failures: list[dict]) -> None:
        try:
            _resolve(self.report_path)
            sidecar = self.report_path.with_suffix(".cleanup.json")
            _resolve(sidecar)
            io_path(self.report_path.parent).mkdir(parents=True, exist_ok=True)
            io_path(sidecar).write_text(json.dumps(
                {"manualCleanup": failures, "reportPreserved": str(self.report_path),
                 "note": "PendingFileRenameOperations 在重启时删除；权限不足时请手动清理列出的安装目录。"},
                ensure_ascii=False, indent=2), encoding="utf-8")
        except (OSError, ExecutorError):
            # Cleanup diagnostics must never prevent process exit.
            pass

    def _delete_install_after_exit(self) -> None:
        root = self.install_dir
        if root is None:
            return
        try:
            if not io_path(root).exists():
                return
            _safe_directory(root)
            _no_links(root)
            _verify_owner(root, self.install_token)
            if _identity(root) != self._install_identity:
                raise ExecutorError("E_CLEANUP", "安装目录已被替换，拒绝删除")
            # Child-first ordering matters to Windows' reboot-delete queue too.
            # Keep paths handed to safety checks, deferred scheduling and
            # diagnostics logical; only the actual directory I/O is extended.
            io_root = io_path(root)
            files = sorted((root / path.relative_to(io_root) for path in io_root.rglob("*")),
                           key=lambda path: len(path.parts), reverse=True)
            pending = []
            for path in [*files, root]:
                try:
                    native = io_path(path)
                    native.rmdir() if native.is_dir() else native.unlink()
                except OSError:
                    pending.append(path)
            failed = []
            for path in pending:
                try:
                    _resolve(path)
                    self.schedule_locked(path)
                except (OSError, ExecutorError) as exc:
                    failed.append({"path": str(path), "reason": type(exc).__name__})
            if failed:
                self._fallback(failed)
        except (OSError, ValueError, RecursionError, ExecutorError) as exc:
            self._fallback([{"path": str(root), "reason": type(exc).__name__}])

    @staticmethod
    def _windows_schedule(path: Path) -> None:
        if os.name != "nt":
            raise OSError("Deferred reboot deletion requires Windows")
        dll = ctypes.WinDLL("kernel32", use_last_error=True)
        dll.MoveFileExW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]
        dll.MoveFileExW.restype = ctypes.c_int
        if not dll.MoveFileExW(str(io_path(path)), None, 0x4):
            raise ctypes.WinError(ctypes.get_last_error())
