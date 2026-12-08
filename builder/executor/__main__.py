"""Console executor runner, separate from the builder frontend."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import stat
import sys
import uuid

from .cleanup import CleanupManager
from .diagnostics import save_diagnostics
from .engine import FakeEngine
from .errors import ExecutorError
from .loader import _json
from .loader import TaskLoader
from .package import extract_package
from .report import ReportWriter
from .session import Session


def _read_answer(prompt: str) -> str:
    """Console Unicode or one strict UTF-8 pipe line, without surrogateescape.

    Decode a single byte line ourselves when redirected so a malformed answer
    cannot consume a following valid line in a TextIOWrapper decoder buffer.
    """
    print(prompt + " ", end="", flush=True)
    try:
        if sys.stdin.isatty():
            return input()
        stream = getattr(sys.stdin, "buffer", sys.stdin)
        line = stream.readline()
        if line in (b"", ""):
            raise EOFError
        if isinstance(line, bytes):
            line = line.decode("utf-8", errors="strict")
        else:
            line.encode("utf-8", errors="strict")
        if line.endswith("\n"):
            line = line[:-1]
        if line.endswith("\r"):
            line = line[:-1]
        return line
    except UnicodeError:
        raise ExecutorError("E_ANSWER", "回答编码无效，请用 UTF-8 重新提交；"
            "外部驱动器须向标准输入管道写入 UTF-8 字节") from None


def _preview_task_id(root: Path) -> str | None:
    """Read only a bounded, strict JSON preview for an untrusted report name.

    This does not validate the task or authorize execution; Session/TaskLoader
    remain the sole validation boundary. Invalid previews keep the fallback id.
    """
    path = root / "config" / "task.pack.json"
    maximum = 4 * 1024 * 1024
    try:
        for item in (root, root / "config", path):
            info = item.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                return None
        if not stat.S_ISREG(info.st_mode):
            return None
        with path.open("rb") as stream:
            raw = stream.read(maximum + 1)
        if len(raw) > maximum:
            return None
        # Bound parser nesting independently of the Python JSON decoder's
        # recursion behavior. Brackets inside escaped JSON strings do not count.
        depth, in_string, escaped = 0, False, False
        for char in raw:
            if in_string:
                if escaped:
                    escaped = False
                elif char == 92:
                    escaped = True
                elif char == 34:
                    in_string = False
            elif char == 34:
                in_string = True
            elif char in (91, 123):
                depth += 1
                if depth > 64:
                    return None
            elif char in (93, 125):
                depth -= 1
        candidate = _json(raw, "任务配置").get("taskId")
        if isinstance(candidate, str) and re.fullmatch(r"T-\d{8}-\d{3,}", candidate):
            return candidate
    except (OSError, ValueError, TypeError, RecursionError, ExecutorError):
        pass
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OneShot 执行器（默认假引擎；真实引擎须显式选择）")
    parser.add_argument("--package", required=True, type=Path, help="已解压的 OneShot 目录或制作端 ZIP")
    parser.add_argument("--output-dir", type=Path, default=Path(".runtime/executor/reports"))
    parser.add_argument("--run-dir", type=Path, default=Path(".runtime/executor/runs"))
    parser.add_argument("--answer", help="自动回复假引擎提问；省略时在控制台输入")
    parser.add_argument("--engine", choices=("fake", "windows-use", "dsh"), default="fake")
    parser.add_argument("--engine-python", type=Path, help="windows-use 专用 Python；默认 .runtime/executor-env")
    parser.add_argument("--engine-node", type=Path, help="DSH 专用 Node；默认 PATH 中的 node")
    parser.add_argument("--dsh-runtime", type=Path, help="DSH 官方运行目录；默认 .runtime/dsh-executor/runtime")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="strict")
    if args.answer is not None:
        try:
            args.answer.encode("utf-8", errors="strict")
        except UnicodeError:
            parser.error("--answer 必须是有效 Unicode 文本")
    run_root = args.run_dir.resolve() / uuid.uuid4().hex
    run_root.mkdir(parents=True, exist_ok=False)
    root = args.package.resolve()
    install, token = None, None
    task_id = "invalid-" + run_root.name[:8]
    try:
        if not root.is_dir():
            install = run_root / "install"
            install.mkdir()
            token = CleanupManager.claim_install(install)
            root = extract_package(root, install)
        task_id = _preview_task_id(root) or task_id
        report = args.output_dir.resolve() / ("OneShot-report-" + task_id + ".zip")
        cleanup = CleanupManager(run_root / "work", report, install_dir=install, install_token=token)
        if args.engine == "windows-use":
            from .adapters.windows_use import WindowsUseEngine
            if getattr(sys, "frozen", False) and args.engine_python is None:
                worker = Path(sys.executable).resolve().parent / "worker/OneShotWindowsUseWorker.exe"
                if not worker.is_file():
                    raise ExecutorError("E_ENGINE_DEPENDENCY", "缺少发布目录中的 worker/OneShotWindowsUseWorker.exe")
                missing = [name for name in ("vcruntime140.dll", "vcruntime140_1.dll", "vc-runtime.json")
                           if not (worker.parent / name).is_file()]
                if missing:
                    raise ExecutorError("E_ENGINE_DEPENDENCY", "发布目录缺少随包 VC++ 运行库",
                                        {"missing": ["worker/" + name for name in missing]})
                engine = WindowsUseEngine(worker_command=(str(worker),))
            else:
                interpreter = args.engine_python or Path(__file__).resolve().parents[2] / ".runtime/executor-env/Scripts/python.exe"
                if not interpreter.is_file():
                    raise ExecutorError("E_ENGINE_DEPENDENCY", "缺少 Windows-Use 专用环境，请先运行 adapters/setup-windows-use.cmd")
                engine = WindowsUseEngine(python_executable=interpreter.resolve())
            loader = TaskLoader(capabilities=("computer_ui",), edition="lite")
        elif args.engine == "dsh":
            if getattr(sys, "frozen", False):
                raise ExecutorError("E_ENGINE_DEPENDENCY", "本精简版 CLI 原型未捆绑 DSH，请使用源码入口")
            from .adapters.dsh import DSHEngine, DEFAULT_RUNTIME
            node = args.engine_node or shutil.which("node")
            runtime = (args.dsh_runtime or DEFAULT_RUNTIME).resolve()
            if node is None or not Path(node).is_file() or not (runtime / "package.json").is_file():
                raise ExecutorError("E_ENGINE_DEPENDENCY", "缺少 DSH 专用 Node 或官方运行目录")
            engine = DSHEngine(node_executable=Path(node).resolve(), runtime_root=runtime)
            loader = TaskLoader(capabilities=("computer_ui", "system_write"), edition="standard")
        else:
            engine, loader = FakeEngine(), TaskLoader()
        session = Session(root, engine, work_dir=run_root / "work", report_path=report, cleanup=cleanup, loader=loader)
        session.start()
        try:
            while True:
                try:
                    result = session.wait(0.05)
                    break
                except TimeoutError:
                    status = session.status()
                    question = status["pendingQuestion"]
                    if status["state"] == "waiting_user" and question is not None:
                        try:
                            answer = args.answer if args.answer is not None else _read_answer(question["text"])
                            session.answer(question["id"], answer)
                        except EOFError:
                            # Loss of the caller's input is a cancellation
                            # policy, not evidence that a person requested it.
                            session.cancel()
                        except ExecutorError as exc:
                            if exc.code != "E_ANSWER":
                                raise
                            print("[E_ANSWER] " + str(exc), file=sys.stderr, flush=True)
        except KeyboardInterrupt:
            session.cancel()
            result = session.wait()
        except Exception as exc:
            # A closed console is not a reason to leave the owned worker and
            # a non-daemon session thread waiting for an answer or deadline.
            session.cancel()
            result = session.wait()
            result["consoleError"] = {"type": type(exc).__name__}
        try:
            print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
        except (OSError, UnicodeError):
            return 1
        return 0 if result["state"] == "done" and result["reportError"] is None else 1
    except (ExecutorError, OSError) as exc:
        error = exc.as_dict() if isinstance(exc, ExecutorError) else {
            "code": "E_SESSION", "message": str(exc), "type": type(exc).__name__}
        report = args.output_dir.resolve() / ("OneShot-report-" + task_id + ".zip")
        result = {"taskId": None, "state": "failed", "reason": error["code"], "error": error,
                  "cleanup": {"preserveScene": True, "runDirectory": str(run_root)},
                  "warnings": ["已保留现场；把报告发给维修方"]}
        try:
            ReportWriter().write(report, task_bytes=None, session=result, actions=[], events=[], evidence={})
        except Exception as report_exc:
            report_error = {"code": "E_REPORT", "type": type(report_exc).__name__, "path": str(report)}
            try:
                diagnostics = save_diagnostics(report,
                    {"formatVersion": 1, "kind": "report-failure-diagnostics", "session": result,
                     "actions": [], "events": [], "evidence": {}, "reportError": report_error},
                    fallback_directory=run_root)
                report_error["diagnosticsPath"] = str(diagnostics)
            except Exception as diagnostic_exc:
                report_error["diagnosticsError"] = {"type": type(diagnostic_exc).__name__}
            result["reportError"] = report_error
        result["reportPath"] = str(report)
        try:
            print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
        except (OSError, UnicodeError):
            return 1
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
