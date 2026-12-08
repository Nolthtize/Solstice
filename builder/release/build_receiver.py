"""Build a fresh receiver directory without modifying an accepted CLI release."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading
import time
import uuid
import zipfile

from .build import DLLS, PINNED, PROJECT, reserve_output, verify_manifest
from . import vc_runtime
from builder.backend.common import APP_VERSION, files_under
from builder.executor.filesystem import io_path


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def snapshot() -> list[dict]:
    sources = []
    for folder in ("builder/executor", "builder/receiver", "builder/backend"):
        for path in (PROJECT / folder).rglob("*"):
            if (path.is_file() and "bin" not in path.parts and "__pycache__" not in path.parts
                    and path.suffix in {".py", ".cs", ".cmd", ".manifest", ".config", ".html", ".css", ".js", ".json"}):
                sources.append(path)
    sources.extend(PROJECT / name for name in ("builder/release/receiver_entry.py",
        "builder/release/build_receiver.py", "builder/release/dsh_runtime.py",
        "builder/release/webview_runtime.py", "builder/release/vc_runtime.py",
        "builder/release/licenses/Microsoft-VC-Runtime-LICENSE.rtf",
        "builder/release/licenses/Microsoft-VC-Runtime-NOTICE.txt",
        "docs/17-UI文案定稿.md", "docs/18-接收端UI交付说明.md"))
    return [{"path": path.relative_to(PROJECT).as_posix(),
             "sha256": hashlib.sha256(path.read_bytes()).hexdigest()} for path in sorted(sources)]


def copy_worker(target: Path, accepted: Path) -> dict:
    """Copy only bytes authenticated by the existing release's inventory."""
    verify_manifest(accepted)
    manifest = json.loads((accepted / "release-manifest.json").read_bytes())
    selected = [entry for entry in manifest["files"]
                if entry["path"].startswith(("worker/", "licenses/"))]
    if not any(item["path"] == "worker/OneShotWindowsUseWorker.exe" for item in selected):
        raise ValueError("The reviewed worker is missing")
    for entry in selected:
        name = entry["path"]
        destination = target / ("runtime/" + name if name.startswith("worker/") else name)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(accepted / name, destination)
    return {"release": accepted.name, "manifestSha256": hashlib.sha256(
        (accepted / "release-manifest.json").read_bytes()).hexdigest(), "files": selected}


def freeze(target: Path, work: Path, edition: str = "lite") -> dict:
    versions = {name: version(name) for name in PINNED}
    if versions != PINNED:
        raise RuntimeError("Use .runtime/build-env and the pinned build dependencies")
    temporary = work / "compiler-temp"
    temporary.mkdir()
    environment = {**os.environ, "TEMP": str(temporary), "TMP": str(temporary),
                   "PYINSTALLER_CONFIG_DIR": str(work / "pyinstaller-cache")}
    subprocess.run([os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c",
        str(PROJECT / "builder/receiver/shell/build-shell.cmd")], cwd=PROJECT,
        env=environment, check=True)
    for name in ("OneShot.exe", "OneShot.exe.config", *DLLS):
        shutil.copyfile(PROJECT / "builder/receiver/shell/bin" / name, target / name)
    ui = target / "ui"
    ui.mkdir()
    for path in sorted((PROJECT / "builder/receiver/ui").iterdir()):
        if path.is_file() and path.suffix in {".html", ".css", ".js", ".json"}:
            shutil.copyfile(path, ui / path.name)
    if not (ui / "index.html").is_file() or not (ui / "copy.json").is_file():
        raise RuntimeError("Receiver UI assets are missing")
    excluded = ["--exclude-module", "builder.executor.adapters.dsh"] if edition == "lite" else []
    subprocess.run([sys.executable, "-B", "-m", "PyInstaller", "--onefile", "--console", "--noupx",
        "--name", "OneShotReceiverBackend", "--paths", str(PROJECT),
        "--distpath", str(target / "runtime"), "--workpath", str(work / "pyinstaller"),
        "--specpath", str(work), *excluded,
        str(PROJECT / "builder/release/receiver_entry.py")], cwd=PROJECT, env=environment, check=True)
    vc_runtime.copy_runtime(target / "runtime")
    return versions


def smoke(target: Path, work: Path) -> dict:
    """Exercise the frozen transport, actual core, UTF-8 answer and final ZIP."""
    temporary = work / "smoke-temp"
    temporary.mkdir()
    environment = {**os.environ, "TEMP": str(temporary), "TMP": str(temporary)}
    command = [str(target / "runtime/OneShotReceiverBackend.exe"), "--engine", "fake",
        "--package", str(PROJECT / "tests/demo/orders/OneShot-standard-T-20261029-001.zip"),
        "--run-dir", str(work / "runs"), "--output-dir", str(work / "reports")]
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, cwd=work, env=environment)
    messages: queue.Queue = queue.Queue()
    def read() -> None:
        for line in process.stdout:
            try:
                messages.put(json.loads(line))
            except ValueError:
                messages.put({"invalidJson": True})
        messages.put({"eof": True})
    threading.Thread(target=read, daemon=True).start()
    def send(number: str, method: str, params: dict | None = None) -> None:
        process.stdin.write((json.dumps({"id": number, "method": method,
            "params": params or {}}, ensure_ascii=False) + "\n").encode("utf-8"))
        process.stdin.flush()
    def until(predicate, seconds: float = 40) -> dict:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            message = messages.get(timeout=max(.01, deadline - time.monotonic()))
            if "invalidJson" in message or "eof" in message:
                raise RuntimeError("Frozen receiver transport ended unexpectedly")
            if predicate(message):
                return message
        raise TimeoutError("Frozen receiver smoke timed out")
    try:
        send("preview", "preview")
        preview = until(lambda value: value.get("id") == "preview")
        if not preview.get("ok") or (work / "runs").exists() or (work / "reports").exists():
            raise RuntimeError("Preview failed or created execution files before consent")
        loaded_runtime = vc_runtime.wait_for_loaded_runtime(process.pid, target / "runtime")
        send("start", "start")
        started = until(lambda value: value.get("id") == "start")
        if not started.get("ok"):
            raise RuntimeError("Frozen receiver start failed")
        question = until(lambda value: value.get("event") == "session" and value["data"].get("kind") == "question")
        identifier = question["data"]["data"]["id"]
        send("blank", "answer", {"questionId": identifier, "text": "  "})
        rejected = until(lambda value: value.get("id") == "blank")
        if rejected.get("ok"):
            raise RuntimeError("Receiver accepted an empty answer")
        answer = "已核对，中文完全一致，继续完成。 😀"
        send("answer", "answer", {"questionId": identifier, "text": answer})
        complete = until(lambda value: value.get("event") == "complete")["data"]
        if complete["state"] != "done" or complete["reportError"] is not None or complete["rounds"] != 4:
            raise RuntimeError("Frozen receiver did not complete the real session core")
        with zipfile.ZipFile(complete["reportPath"]) as archive:
            events = [json.loads(line) for line in archive.read("data/session.jsonl").splitlines()]
            replies = [event["data"]["text"] for event in events if event["kind"] == "answer"]
            if replies != [answer]:
                raise RuntimeError("Frozen receiver changed the UTF-8 answer")
        process.stdin.close()
        process.wait(timeout=30)
        if process.returncode != 0 or process.stderr.read():
            raise RuntimeError("Frozen receiver did not shut down cleanly")
        result = {"passed": True, "previewCreatedRunOrReport": False, "emptyAnswerRejected": True,
            "answerExactMatch": True, "state": complete["state"], "rounds": complete["rounds"],
            "reportError": complete["reportError"], "reportPath": complete["reportPath"], "exitCode": process.returncode,
            "engine": "fake", "modelCalled": False, "desktopActions": False, "cleanMachineValidated": False}
        result["vcRuntime"] = {"bundled": vc_runtime.verify_runtime(target / "runtime"),
                               "loaded": loaded_runtime}
        write_json(work / "receiver-smoke.json", result)
        return result
    finally:
        if process.poll() is None:
            process.stdin.close()
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build a new portable receiver UI preview")
    parser.add_argument("--name", default="OneShot-Receiver-preview-" + datetime.now().strftime("%Y%m%d-") + uuid.uuid4().hex[:6])
    parser.add_argument("--worker-release", type=Path,
        default=PROJECT / "dist/OneShot-Lite-prototype-20261101-h")
    parser.add_argument("--edition", choices=("lite", "standard"), default="lite")
    args = parser.parse_args(argv)
    if os.name != "nt":
        parser.error("A Windows build host is required")
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    target, work = reserve_output(PROJECT, args.name)
    sources = snapshot()
    versions = freeze(target, work, args.edition)
    if args.edition == "lite":
        provenance = copy_worker(target, args.worker_release.resolve())
        vc_runtime.copy_runtime(target / "runtime/worker")
    else:
        from .dsh_runtime import copy_runtime
        provenance = copy_runtime(target / "runtime/dsh", work)
    vc_license = vc_runtime.copy_license(target / "licenses")
    from .webview_runtime import copy_runtime
    browser_provenance = copy_runtime(target / "runtime/webview2")
    evidence = smoke(target, work)
    if snapshot() != sources:
        raise RuntimeError("Source changed during the build; output remains INCOMPLETE")
    (target / "README.txt").write_text(
        "OneShot 接收端 UI 预览版\n\n"
        "双击 OneShot.exe，选择对方发来的任务 ZIP；确认目标后点「同意，开始」。\n"
        "也可运行 OneShot.exe --package <任务ZIP或已解压OneShot目录>。\n"
        "随包已有 config/task.pack.json 时自动读取本目录。\n"
        "同意后直接运行，报告自动保存；不同意直接退出，临时浏览器资料清理。\n"
        + ("本包为精简版，捆绑Windows-Use，不包含DSH。\n" if args.edition == "lite" else
           "本包为标准版，捆绑独立Node与DSH受限运行时，不依赖主机Node/Python。\n")
        + "默认按签名任务版本选择真实引擎。\n"
        "只有显式 --engine fake 才回放假引擎；本包不含任务、模型密钥或验收数据。\n\n"
        "系统要求：Windows 10/11 x64、.NET Framework 4.8。已包含固定版 Chromium/WebView2 与 VC++ 运行库，不依赖系统预装浏览器或 Visual C++ 运行时。\n"
        "这是接收端整合预览，干净机器与真实桌面UI端到端验收待完成。\n"
        "当前真实桌面UI端到端验收须独立进行；已有CLI验收不能自动覆盖新包。\n"
        "暂停在当前引擎调用结束后生效；暂停不会延长任务时间上限。\n"
        "Ctrl+Alt+Q直接停止，普通停止按钮先确认；中止后等待报告与收尾再退出。\n"
        "产品自动截图、系统事件采集、运行中EXE自删除仍待后续实现。\n"
        "截图计数显示实际值，不把验收截图当产品截图。报告自动保存至任务文件旁或用户文档目录。\n"
        "任务源包和启动目录不擅自删除；只清理本次自有工作/解包目录。\n"
        "对应引擎及依赖许可证随包保留；正式分发许可方案尚待完成。\n",
        encoding="utf-8")
    files = [{"path": path.relative_to(target).as_posix(),
              "sizeBytes": os.stat(io_path(path)).st_size,
              "sha256": hashlib.sha256(Path(io_path(path)).read_bytes()).hexdigest()}
             for path in files_under(target) if path.name != "INCOMPLETE"]
    write_json(target / "release-manifest.json", {"formatVersion": 1, "product": "Solstice Receiver", "version": APP_VERSION,
        "platform": "windows-x64", "buildDependencies": versions, "files": files,
        "sources": sources, "edition": args.edition,
        "workerProvenance": provenance, "webviewRuntime": browser_provenance,
        "vcRuntime": {"backend": vc_runtime.verify_runtime(target / "runtime"),
                      "worker": vc_runtime.verify_runtime(target / "runtime/worker") if args.edition == "lite" else None,
                      "license": vc_license},
        "containsTaskOrUserState": False,
        "validation": {"frozenCoreSmoke": True, "cleanMachine": False, "realDesktopUi": False}})
    verify_manifest(target)
    (target / "INCOMPLETE").unlink()
    (target / "READY").write_text("Files and frozen core checked; UI/desktop acceptance status is in external evidence.\n", encoding="ascii")
    archive_path = target.with_name(target.name + ".zip")
    with zipfile.ZipFile(archive_path, "x", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in files_under(target):
            archive.write(io_path(path), target.name + "/" + path.relative_to(target).as_posix())
    print(json.dumps({"exe": str(target / "OneShot.exe"), "zip": str(archive_path),
        "zipBytes": archive_path.stat().st_size, "sha256": hashlib.sha256(archive_path.read_bytes()).hexdigest(),
        "smoke": evidence}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
