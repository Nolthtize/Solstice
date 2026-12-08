"""Prototype a portable lite executor and its real, isolated Windows-Use worker.

Read dependencies from the locked executor environment; never mutate it. The
core and worker are separate onefile programs. Packaging tests only replay the
fake demo and run the upstream dependency/schema probe: no UI or model calls.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
from importlib.metadata import distributions, version
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import uuid
import zipfile

from .build import PROJECT, PINNED, reserve_output, verify_manifest
from . import vc_runtime
from builder.backend.common import APP_VERSION


UPSTREAM_WHEEL = PROJECT / ".runtime/executor-research/windows-use/windows_use-0.8.1-py3-none-any.whl"
UPSTREAM_WHEEL_SHA256 = "378d189adb52ea3af572bde662c6e7cea8669b6dd34153bdd63f2316ae60a347"
LITE_EXCLUDED_SOURCES = {"builder/executor/adapters/dsh.py", "builder/executor/adapters/dsh_worker.py"}


WORKER_IMPORTS = (
    "rich.console", "requests", "win32api", "win32con", "win32gui", "win32process", "pywintypes",
    "fuzzywuzzy.process", "Levenshtein", "markdownify", "PIL.Image", "PIL.ImageDraw",
    "PIL.ImageFont", "PIL.ImageGrab", "psutil", "comtypes.client", "comtypes.gen", "tabulate",
    "dotenv", "posthog", "uuid_extensions", "openai", "pydantic", "pydantic_core",
)


def _write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def source_snapshot(project: Path) -> list[dict[str, str]]:
    paths = {path for directory in ("builder/executor", "builder/backend")
             for path in (project / directory).rglob("*.py")}
    paths.update(project / relative for relative in ("builder/__init__.py", "builder/release/build.py",
        "builder/release/build_executor.py", "builder/release/executor_entry.py",
        "builder/release/vc_runtime.py", "builder/release/licenses/Microsoft-VC-Runtime-LICENSE.rtf",
        "builder/release/licenses/Microsoft-VC-Runtime-NOTICE.txt",
        "builder/executor/adapters/requirements-runtime.txt"))
    return [{"path": path.relative_to(project).as_posix(), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
            for path in sorted(paths) if path.is_file() and path.relative_to(project).as_posix() not in LITE_EXCLUDED_SOURCES]


def _normalized_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def inspect_runtime(site: Path, requirements: Path | None = None) -> dict[str, str]:
    if not site.is_dir() or site.is_symlink() or (hasattr(site, "is_junction") and site.is_junction()):
        raise ValueError("A plain locked executor site-packages directory is required")
    runtime = {item.metadata["Name"]: item.version for item in distributions(path=[str(site)])
               if item.metadata.get("Name") and item.metadata["Name"].lower() != "pip"}
    if runtime.get("windows-use") != "0.8.1":
        raise ValueError("Executor runtime must contain windows-use==0.8.1")
    if requirements is not None:
        locked = {}
        for line in requirements.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            match = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s]+)(?:\s|$)", line)
            if match is None:
                raise ValueError("Executor runtime lock must use exact version pins")
            name = _normalized_name(match[1])
            if name in locked:
                raise ValueError("Executor runtime lock contains duplicate distribution names")
            locked[name] = match[2]
        actual = {_normalized_name(name): number for name, number in runtime.items()}
        if actual != locked:
            raise ValueError("Executor runtime distributions do not match the reviewed lock")
    return runtime


def copy_upstream_data(site: Path, work: Path, wheel: Path | None = None) -> Path:
    """Retain source package data without importing eager optional SDK loaders.

    Agent modules are loaded by the reviewed worker's import_upstream() from
    this exact package tree. Excluding windows_use from the frozen module graph
    prevents unrelated providers and broad tools being eagerly analyzed.
    """
    wheel = UPSTREAM_WHEEL if wheel is None else wheel
    if (not wheel.is_file() or wheel.is_symlink() or
            (hasattr(wheel, "is_junction") and wheel.is_junction()) or
            hashlib.sha256(wheel.read_bytes()).hexdigest() != UPSTREAM_WHEEL_SHA256):
        raise ValueError("Official reviewed Windows-Use wheel SHA256 verification failed")
    source = site / "windows_use"
    if not source.is_dir() or source.is_symlink() or (hasattr(source, "is_junction") and source.is_junction()):
        raise ValueError("Upstream package must be a plain directory")
    extensions = {".py", ".md", ".txt", ".json"}
    with zipfile.ZipFile(wheel) as archive:
        approved = {}
        for name in archive.namelist():
            relative = Path(name)
            if (relative.parts[0] == "windows_use" and relative.suffix.lower() in extensions or
                    relative.parts[0] == "windows_use-0.8.1.dist-info" and
                    (relative.name in {"METADATA", "WHEEL"} or "licenses" in relative.parts)):
                approved[name] = archive.read(name)
        installed = set()
        for path in source.rglob("*"):
            if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
                raise ValueError("Upstream package cannot contain links")
            if path.is_file() and path.suffix.lower() in extensions and "__pycache__" not in path.parts:
                installed.add(path.relative_to(site).as_posix())
        if installed != {name for name in approved if name.startswith("windows_use/")}:
            raise ValueError("Installed Windows-Use source file list differs from the reviewed wheel")
        for name, raw in approved.items():
            path = site / name
            if (not path.is_file() or path.is_symlink() or
                    (hasattr(path, "is_junction") and path.is_junction()) or
                    hashlib.sha256(path.read_bytes()).digest() != hashlib.sha256(raw).digest()):
                raise ValueError("Installed Windows-Use file SHA256 differs from the reviewed wheel: " + name)
    output = work / "upstream-data"
    output.mkdir()
    for name, raw in approved.items():
        destination = output / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(raw)
    if not (output / "windows_use" / "agent" / "service.py").is_file():
        raise ValueError("Agent source data is missing")
    return output


def freeze(project: Path, staging: Path, work: Path, site: Path) -> dict[str, str]:
    build_versions = {name: version(name) for name in PINNED}
    if build_versions != PINNED:
        raise RuntimeError("Use the pinned release build environment")
    data = copy_upstream_data(site, work)
    temporary = work / "build-temp"
    temporary.mkdir()
    environment = {**os.environ, "TEMP": str(temporary), "TMP": str(temporary),
                   "PYINSTALLER_CONFIG_DIR": str(work / "pyinstaller-cache")}
    common = [sys.executable, "-B", "-m", "PyInstaller", "--onefile", "--console", "--noupx",
              "--paths", str(project), "--workpath", str(work / "pyinstaller"), "--specpath", str(work)]
    subprocess.run([*common, "--name", "OneShotExecutor", "--distpath", str(staging),
                    "--exclude-module", "builder.executor.adapters.dsh",
                    "--exclude-module", "builder.executor.adapters.dsh_worker",
                    str(project / "builder/release/executor_entry.py")], cwd=project, env=environment, check=True)
    worker = [*common, "--name", "OneShotWindowsUseWorker", "--distpath", str(staging / "worker"),
              "--paths", str(site), "--paths", str(site / "win32"), "--paths", str(site / "win32/lib"),
              "--paths", str(site / "Pythonwin"), "--add-data", str(data) + os.pathsep + ".",
              "--exclude-module", "windows_use"]
    for module in WORKER_IMPORTS:
        worker.extend(["--hidden-import", module])
    worker.append(str(project / "builder/executor/adapters/windows_use_worker.py"))
    subprocess.run(worker, cwd=project, env=environment, check=True)
    vc_runtime.copy_runtime(staging)
    vc_runtime.copy_runtime(staging / "worker")
    return build_versions


def copy_licenses(site: Path, target: Path) -> None:
    """Keep Windows-Use MIT and dependency license notices in the directory."""
    output = target / "licenses"
    output.mkdir()
    for distribution in distributions(path=[str(site)]):
        name = distribution.metadata.get("Name", "unknown")
        if name.lower() == "pip":
            continue
        for relative in distribution.files or ():
            parts = tuple(part.lower() for part in relative.parts)
            if "licenses" not in parts and not relative.name.lower().startswith(("license", "copying", "notice")):
                continue
            source = Path(distribution.locate_file(relative))
            if not source.is_file():
                continue
            destination = output / name / Path(*relative.parts[-3:])
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
    mit = site / "windows_use-0.8.1.dist-info" / "licenses" / "LICENSE"
    if not mit.is_file():
        raise RuntimeError("Windows-Use MIT license is required")
    shutil.copyfile(mit, output / "Windows-Use-MIT.txt")


def smoke(staging: Path, work: Path, project: Path) -> dict:
    temporary = work / "smoke-temp"
    temporary.mkdir(exist_ok=True)
    environment = {**os.environ, "TEMP": str(temporary), "TMP": str(temporary),
                   "ANONYMIZED_TELEMETRY": "False", "PYTHON_DOTENV_DISABLED": "1"}
    probe_process = subprocess.Popen([str(staging / "worker/OneShotWindowsUseWorker.exe"), "--probe"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment, cwd=work)
    try:
        worker_runtime = vc_runtime.wait_for_loaded_runtime(probe_process.pid, staging / "worker")
        probe_stdout, probe_stderr = probe_process.communicate(timeout=75)
    finally:
        if probe_process.poll() is None:
            probe_process.kill()
            probe_process.wait()
    probe_stdout = probe_stdout.decode("utf-8")
    probe_stderr = probe_stderr.decode("utf-8")
    payload = json.loads(probe_stdout)
    if (probe_process.returncode != 0 or payload.get("type") != "ready" or payload.get("version") != "0.8.1" or
            payload.get("uiExecuted") is not False or payload.get("modelCalled") is not False):
        raise RuntimeError("Frozen real worker probe failed: " + json.dumps(payload) + "; stderr=" + probe_stderr)
    long_cwd = work / "prepare-probe"
    long_cwd = long_cwd / ("w" * max(1, 198 - len(str(long_cwd)) - 1))
    long_cwd.mkdir(parents=True)
    prepared = []
    for computer_use in (False, True):
        check = subprocess.run([str(staging / "worker/OneShotWindowsUseWorker.exe"), "--prepare-probe",
                               "--computer-use", str(computer_use).lower()],
                               capture_output=True, encoding="utf-8", timeout=75, env=environment, cwd=long_cwd)
        try:
            response = json.loads(check.stdout)
        except ValueError:
            response = {"stdout": check.stdout, "stderr": check.stderr, "exitCode": check.returncode}
        if (check.returncode != 0 or response.get("type") != "ready" or response.get("probeKind") != "prepare" or
                response.get("prepareOnly") is not True or response.get("computerUse") is not computer_use or
                response.get("uiExecuted") is not False or response.get("modelCalled") is not False):
            raise RuntimeError("Frozen real worker prepare probe failed: " + json.dumps(response))
        prepared.append({"computerUse": computer_use, "cwdLength": len(str(long_cwd)),
                         "temporaryPathLength": len(str(temporary)), "result": response, "exitCode": check.returncode})
    if list(long_cwd.iterdir()):
        raise RuntimeError("Prepare probe left its owned work directory behind")
    demo = project / "tests/demo/orders/OneShot-standard-T-20261029-001.zip"
    replay = subprocess.run([str(staging / "OneShotExecutor.exe"), "--package", str(demo),
        "--answer", "继续", "--run-dir", str(work / "demo-runs"), "--output-dir", str(work / "demo-reports")],
        capture_output=True, encoding="utf-8", timeout=30, env=environment, cwd=work)
    session = json.loads(replay.stdout)
    if replay.returncode != 0 or session["state"] != "done" or session["rounds"] != 4:
        raise RuntimeError("Frozen core demo replay failed")
    # The --answer argument bypasses stdin. Exercise actual frozen pipe input:
    # PyInstaller can otherwise retain the machine's GBK/surrogateescape stdin
    # even when its stdout and the driver's writer are already UTF-8.
    interactive = []
    answer = "已核对，中文一致，继续完成。 😀"
    for mode, prefix in (("utf8", b""), ("invalidThenUtf8", "错误编码\n".encode("cp936"))):
        check = subprocess.run([str(staging / "OneShotExecutor.exe"), "--package", str(demo),
            "--run-dir", str(work / (mode + "-runs")), "--output-dir", str(work / (mode + "-reports"))],
            input=prefix + (answer + "\n").encode("utf-8"), capture_output=True,
            timeout=30, env=environment, cwd=work)
        stdout, stderr = check.stdout.decode("utf-8"), check.stderr.decode("utf-8")
        result = json.loads(stdout[stdout.index("{"):])
        if check.returncode != 0 or result["state"] != "done" or result["reportError"] is not None:
            raise RuntimeError("Frozen core interactive UTF-8 replay failed: " + mode)
        with zipfile.ZipFile(result["reportPath"]) as archive:
            events = [json.loads(line) for line in archive.read("data/session.jsonl").splitlines()]
        replies = [event["data"]["text"] for event in events if event["kind"] == "answer"]
        if replies != [answer] or ("[E_ANSWER]" in stderr) != bool(prefix):
            raise RuntimeError("Frozen core interactive answer was changed or invalid input was not rejected")
        interactive.append({"input": mode, "exitCode": check.returncode, "state": result["state"],
                            "answerExactMatch": True, "invalidLineRejected": bool(prefix),
                            "reportPath": result["reportPath"], "reportError": result["reportError"]})
    # Closing input is the CLI cancellation policy when it next asks for a
    # reply. Test real frozen stdin EOF rather than supplying --answer.
    aborted = subprocess.run([str(staging / "OneShotExecutor.exe"), "--package", str(demo),
        "--run-dir", str(work / "eof-runs"), "--output-dir", str(work / "eof-reports")],
        input=b"", capture_output=True, timeout=30, env=environment, cwd=work)
    stdout = aborted.stdout.decode("utf-8")
    cancelled = json.loads(stdout[stdout.index("{"):])
    if (aborted.returncode != 1 or cancelled["state"] != "cancelled" or
            cancelled["reason"] != "USER_CANCELLED" or cancelled["reportError"] is not None or
            not cancelled["cleanup"]["preserveScene"]):
        raise RuntimeError("Frozen core stdin EOF cancellation failed")
    with zipfile.ZipFile(cancelled["reportPath"]) as archive:
        events = [json.loads(line) for line in archive.read("data/session.jsonl").splitlines()]
        saved_session = json.loads(archive.read("data/session.json"))
        evidence = json.loads(archive.read("data/evidence.json"))
    if (any(event["kind"] == "answer" for event in events) or
            not any(event["kind"] == "question" for event in events) or
            cancelled["rounds"] != saved_session["rounds"] or cancelled["rounds"] != evidence["rounds"] or
            not Path(cancelled["cleanup"]["workDirectory"]).is_dir() or
            not Path(cancelled["cleanup"]["installDirectory"]).is_dir()):
        raise RuntimeError("Frozen core cancelled report or scene is inconsistent")
    result = {"workerProbe": payload, "workerPrepareProbes": prepared,
              "vcRuntime": {"core": vc_runtime.verify_runtime(staging),
                            "worker": vc_runtime.verify_runtime(staging / "worker"),
                            "workerLoaded": worker_runtime},
              "coreReplay": {"state": session["state"], "rounds": session["rounds"],
              "reportPath": session["reportPath"]}, "coreInteractiveReplays": interactive,
              "coreEofCancellation": {"exitCode": aborted.returncode, "state": cancelled["state"],
                  "reason": cancelled["reason"], "rounds": cancelled["rounds"], "reportRoundsMatch": True,
                  "answerEvents": 0, "preserveScene": True, "reportPath": cancelled["reportPath"],
                  "reportError": cancelled["reportError"]},
              "desktopAccessed": False, "modelCalled": False,
              "cleanMachineValidated": False, "workerCommandIntegrated": True}
    _write_json(work / "executor-smoke.json", result)
    return result


def write_readme(target: Path) -> None:
    (target / "README.txt").write_text("OneShot Lite 执行端 CLI 打包原型\n\n"
        "OneShotExecutor.exe --package <签名任务包.zip> --answer 继续 运行默认假引擎。\n"
        "worker/OneShotWindowsUseWorker.exe --probe 验证真实 Agent/工具 schema 依赖；不访问桌面或模型。\n"
        "worker/OneShotWindowsUseWorker.exe --prepare-probe --computer-use true 完整构造真实 Agent 后退出，\n"
        "只用 TEST-ONLY 配置，不接收 step、不调用模型或工具；false 参数可检查无桌面权限的准备路径。\n"
        "本包不附任务包、模型密钥、本机状态或签名私钥；所有任务仍须完整加载验签。\n"
        "显式选择 --engine windows-use 时，核心自动发现同级 worker/OneShotWindowsUseWorker.exe。\n"
        "不要用 --engine-python 把 worker exe 当 Python；默认引擎仍为 fake。\n"
        "交互式管道回答须写入 UTF-8 字节；无效编码会报 E_ANSWER 并允许重新提交。\n"
        "等待回答时 stdin EOF（包括输入管道意外关闭）按 USER_CANCELLED 中止；不代表用户主动操作。\n"
        "中止退出码为 1，保留报告及 work/install 现场；终止自有 worker 与应用并清理私有 TEMP。\n"
        "报告 rounds 为核心已开始 step 数；engineCompletedRounds 为引擎已返回的完整轮数（若提供）。\n"
        "ZIP 报告失败时尝试保存脱敏旁路 JSON，路径见 reportError.diagnosticsPath。\n"
        "精简 CLI 原型不附带 DSH 适配器或运行时，显式选择 dsh 会明确拒绝。\n"
        "当前未接执行端 UI、未做真实桌面/模型/干净机器验收，不是完成的双击执行产品。\n"
        "系统要求：Windows x64，可写运行目录与可写 TEMP。仅支持已审查的经典记事本 E2 白名单。\n"
        "V2.1 起随包附带 VC++ 运行库，无需安装 Visual C++ 2015-2022 运行库。\n"
        "运行时桌面须解锁且可交互；执行期间不要让其他窗口覆盖本次会话记事本。\n"
        "绑定后恢复窗口并最多 3 次请求置前，核验实际前台根；失败报告 NOTEPAD_FOREGROUND_FAILED。\n"
        "后续点位仍逐次校验；其他窗口遮挡与菜单/标题栏/对话框分别诊断，拒绝越界输入。\n"
        "Windows-Use 0.8.1 本体采用 MIT；第三方依赖各自许可保存在 licenses/，勿移除。\n"
        "本原型实际包含 fuzzywuzzy 0.18.0（GPLv2）和 Levenshtein 0.27.5（GPL-2.0-or-later）代码，\n"
        "由上游桌面服务的 fuzzy matching 导入，非仅 metadata；依赖并非全部 MIT。\n", encoding="utf-8")


def finalize(target: Path, runtime: dict[str, str], build_versions: dict[str, str],
             snapshot: list[dict[str, str]] | None = None) -> Path:
    files = []
    for path in sorted(target.rglob("*")):
        if path.is_file() and path.name not in {"INCOMPLETE", "READY", "release-manifest.json"}:
            raw = path.read_bytes()
            files.append({"path": path.relative_to(target).as_posix(), "sizeBytes": len(raw),
                          "sha256": hashlib.sha256(raw).hexdigest()})
    total = sum(item["sizeBytes"] for item in files)
    _write_json(target / "release-manifest.json", {"formatVersion": 1, "product": "Solstice Lite CLI", "version": APP_VERSION,
        "platform": "windows-x64", "python": sys.version.split()[0], "runtimeDependencies": runtime,
        "buildDependencies": build_versions, "files": files,
        "sourceSnapshot": snapshot or [],
        "upstreamWheelSha256": UPSTREAM_WHEEL_SHA256,
        "credentialAuditPerformed": False,
        "buildInputExclusions": ["task packages", "model keys", "signing keys", "local runtime state"],
        "directoryPayloadBytes": total, "targetBytes": 80_000_000, "withinSizeTarget": total <= 80_000_000,
        "workerCommandIntegrated": True, "cleanMachineValidated": False,
        "licenseNotices": [
            {"distribution": name, "license": license_name, "codeIncluded": True}
            for name, license_name in (("windows-use", "MIT"), ("fuzzywuzzy", "GPLv2"),
                                       ("Levenshtein", "GPL-2.0-or-later"))
            if _normalized_name(name) in {_normalized_name(item) for item in runtime}
        ]})
    verify_manifest(target)
    (target / "INCOMPLETE").unlink()
    (target / "READY").write_text("Prototype files and probes verified; desktop/UI acceptance pending.\n", encoding="ascii")
    archive_path = target.with_suffix(target.suffix + ".zip")
    with zipfile.ZipFile(archive_path, "x", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(target.rglob("*")):
            if path.is_file():
                info = zipfile.ZipInfo(target.name + "/" + path.relative_to(target).as_posix(), (1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, path.read_bytes())
    return archive_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build portable lite CLI + real Windows-Use worker; no UI/model run")
    parser.add_argument("--name", default="OneShot-Lite-prototype-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6])
    parser.add_argument("--runtime-site", type=Path, default=PROJECT / ".runtime/executor-env/Lib/site-packages")
    args = parser.parse_args(argv)
    if os.name != "nt":
        parser.error("Windows x64 build host required")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    site = args.runtime_site.resolve()
    runtime = inspect_runtime(site, PROJECT / "builder/executor/adapters/requirements-runtime.txt")
    target, work = reserve_output(PROJECT, args.name)
    staging = work / "staging"
    staging.mkdir()
    (staging / "INCOMPLETE").write_text("Unverified prototype staging.\n", encoding="ascii")
    snapshot = source_snapshot(PROJECT)
    _write_json(work / "source-snapshot.json", snapshot)
    build_versions = freeze(PROJECT, staging, work, site)
    if source_snapshot(PROJECT) != snapshot:
        raise RuntimeError("Executor build sources changed during freezing; output remains INCOMPLETE")
    copy_licenses(site, staging)
    vc_runtime.copy_license(staging / "licenses")
    write_readme(staging)
    evidence = smoke(staging, work, PROJECT)
    for path in staging.rglob("*"):
        if path.is_file() and path.name != "INCOMPLETE":
            output = target / path.relative_to(staging)
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, output)
    archive = finalize(target, runtime, build_versions, snapshot)
    total = sum(path.stat().st_size for path in target.rglob("*") if path.is_file())
    print(json.dumps({"directory": str(target), "zip": str(archive), "directoryBytes": total,
        "zipBytes": archive.stat().st_size, "targetBytes": 80_000_000, "withinSizeTarget": total <= 80_000_000,
        "evidence": str(work / "executor-smoke.json"), "probe": evidence["workerProbe"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
