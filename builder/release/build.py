"""Fresh-target Windows maker release: csc shell, static UI, onefile backend."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import uuid
import zipfile

from builder.backend.common import APP_VERSION, files_under
from builder.executor.filesystem import io_path
from . import vc_runtime


PROJECT = Path(__file__).resolve().parents[2]
CSC = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")
DLLS = ("Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll", "WebView2Loader.dll")
STATIC_EXTENSIONS = frozenset({".html", ".js", ".css", ".svg", ".png", ".jpg", ".jpeg", ".webp", ".ico", ".woff", ".woff2", ".ttf"})
PINNED = {"pyinstaller": "6.22.3", "cryptography": "50.0.2", "altgraph": "0.17.5",
          "cffi": "2.1.1", "packaging": "26.3", "pefile": "2024.8.26", "pycparser": "3.12",
          "pyinstaller-hooks-contrib": "2026.9", "pywin32-ctypes": "0.2.3", "setuptools": "84.2.1"}


def _json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def reserve_output(project: Path, name: str) -> tuple[Path, Path]:
    """Create only new directories below dist; never delete or merge releases."""
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", name) or
            name.endswith(".") or name.upper().split(".")[0] in
            {"CON", "PRN", "AUX", "NUL", *["COM" + str(i) for i in range(1, 10)], *["LPT" + str(i) for i in range(1, 10)]}):
        raise ValueError("Release name must be one portable directory name")
    dist = project.resolve() / "dist"
    if dist.is_symlink() or (hasattr(dist, "is_junction") and dist.is_junction()):
        raise ValueError("dist cannot be a link")
    dist.mkdir(exist_ok=True)
    build_parent = dist / "_build"
    if build_parent.is_symlink() or (hasattr(build_parent, "is_junction") and build_parent.is_junction()):
        raise ValueError("dist/_build cannot be a link")
    target, work = dist / name, dist / "_build" / name
    archive = dist / (name + ".zip")
    if any(path.exists() or path.is_symlink() for path in (target, work, archive)):
        raise FileExistsError("Release target already exists; choose a new --name")
    work.mkdir(parents=True, exist_ok=False)
    target.mkdir(exist_ok=False)
    (target / "INCOMPLETE").write_text("Build in progress or failed; not a release.\n", encoding="ascii")
    return target, work


def copy_ui(source: Path, destination: Path) -> None:
    """Copy only static frontend assets, never settings, logs or arbitrary data."""
    for path in files_under(source):
        if path.suffix.lower() in STATIC_EXTENSIONS:
            relative = path.relative_to(source)
            if any(part.startswith(".") for part in relative.parts):
                continue
            output = destination / relative
            io_path(output.parent).mkdir(parents=True, exist_ok=True)
            shutil.copyfile(io_path(path), io_path(output))
    if not (destination / "index.html").is_file():
        raise FileNotFoundError("UI index.html is required")


def compile_shell(project: Path, target: Path, *, prebuilt: bool = False) -> None:
    shell, webview = project / "builder" / "shell", project / ".runtime" / "webview2"
    output = target / "builder" / "shell" / "bin"
    output.mkdir(parents=True, exist_ok=True)
    for required in (CSC, *(webview / dll for dll in DLLS)):
        if not required.is_file():
            raise FileNotFoundError(required)
    # Use the same direct-csc command as development, then copy only its five
    # declared artifacts. Existing bin logs and WebView2 user data never ship.
    if not prebuilt:
        temporary = target / ".compiler-temp"
        temporary.mkdir()
        subprocess.run([os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", str(shell / "build-shell.cmd")],
                       cwd=project, check=True,
                       env={**os.environ, "TEMP": str(temporary), "TMP": str(temporary)})
    with (shell / "bin" / "OneShotShell.exe").open("rb") as stream:
        if stream.read(2) != b"MZ":
            raise RuntimeError("Compiled shell is not a Windows executable")
    for name in ("OneShotShell.exe", "OneShotShell.exe.config", *DLLS):
        shutil.copyfile(shell / "bin" / name, output / name)


def freeze_backend(project: Path, target: Path, work: Path) -> dict[str, str]:
    versions = {name: version(name) for name in PINNED}
    if versions != PINNED:
        raise RuntimeError("Build dependencies must match requirements-build.txt: " + str(versions))
    runtime = target / ".runtime"
    runtime.mkdir()
    temporary = work / "build-temp"
    temporary.mkdir(exist_ok=True)
    environment = {**os.environ, "TEMP": str(temporary), "TMP": str(temporary),
                   "PYINSTALLER_CONFIG_DIR": str(work / "pyinstaller-cache")}
    subprocess.run([os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c",
                    str(project / "builder/singlefile/build-launcher.cmd")],
                   cwd=project, check=True, env=environment)
    shutil.copyfile(project / ".runtime/OneShotLauncher.exe", runtime / "OneShotLauncher.exe")
    subprocess.run([sys.executable, "-B", "-m", "PyInstaller", "--onefile", "--console", "--noupx",
                    "--name", "OneShotBackend", "--paths", str(project),
                    "--distpath", str(runtime), "--workpath", str(work / "pyinstaller"),
                    "--specpath", str(work), str(project / "builder" / "release" / "backend_entry.py")],
                   cwd=project, check=True, env=environment)
    if not (runtime / "OneShotBackend.exe").is_file():
        raise RuntimeError("PyInstaller did not produce OneShotBackend.exe")
    vc_runtime.copy_runtime(runtime)
    vc_runtime.copy_license(runtime / "licenses")
    return versions


def smoke_backend(target: Path, work: Path, *, bundled_bases: bool = False) -> dict:
    """Exercise the actual frozen process from another cwd, without opening GUI."""
    state = work / "中文 自检状态"
    temporary = work / "backend-temp"
    temporary.mkdir(exist_ok=True)
    environment = {**os.environ, "TEMP": str(temporary), "TMP": str(temporary)}
    requests = [
        {"id": 1, "method": "saveSettings", "args": [{"defaultRecipient": "发布自检·中文"}]},
        {"id": 2, "method": "getSettings", "args": []},
        {"id": 3, "method": "bootstrap", "args": []},
        {"id": 4, "method": "status", "args": ["release-smoke-unknown"]},
    ]
    process = subprocess.Popen([str(target / ".runtime" / "OneShotBackend.exe"), "--state-dir", str(state)],
        cwd=work, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        encoding="utf-8", env=environment)
    try:
        loaded_runtime = vc_runtime.wait_for_loaded_runtime(process.pid, target / ".runtime")
        stdout, stderr = process.communicate(
            "\n".join(json.dumps(request, ensure_ascii=False) for request in requests) + "\n", timeout=45)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    responses = [json.loads(line) for line in stdout.splitlines()]
    if process.returncode != 0 or [item["id"] for item in responses] != [1, 2, 3, 4]:
        raise RuntimeError("Frozen backend JSONL smoke failed: " + stderr)
    settings = responses[1]["result"]["data"]
    bootstrap = responses[2]["result"]
    if bundled_bases:
        available = bootstrap.get("data", {}).get("bases", [])
        bases_match = bootstrap.get("ok") and {x["edition"] for x in available if x["ok"]} == {"lite", "standard"}
    else:
        bases_match = bootstrap.get("error", {}).get("code") == "E_BASE_MISSING"
    if not (responses[0]["result"]["ok"] and settings["defaultRecipient"] == "发布自检·中文" and
            Path(settings["outputDir"]) == target / "orders" and Path(settings["basesDir"]) == target / "bases" and
            bases_match and
            responses[3]["result"]["error"]["code"] == "E_SCHEMA" and (state / "settings.json").is_file()):
        raise RuntimeError("Frozen backend response or persistent paths did not match release contract")
    if (target / ".runtime" / "state").exists():
        raise RuntimeError("Smoke unexpectedly wrote local state into the release")
    result = {"passed": True, "exitCode": process.returncode, "responseIds": [1, 2, 3, 4],
              "utf8Settings": True, "pathsBesideExecutable": True, "missingBasesReported": not bundled_bases,
              "bundledBasesVerified": bundled_bases,
              "eofExited": True, "explicitWritableTemp": True,
              "guiStarted": False, "cleanMachineValidated": False}
    result["vcRuntime"] = {"bundled": vc_runtime.verify_runtime(target / ".runtime"),
                           "loaded": loaded_runtime}
    _json(work / "backend-smoke.json", result)
    return result


def write_package_docs(target: Path, *, bundled_bases: bool = False) -> None:
    launcher_source = Path(__file__).with_name("BuilderLauncher.cs")
    manifest = PROJECT / "builder" / "shell" / "app.manifest"
    subprocess.run(
        [
            str(CSC),
            "/nologo",
            "/target:winexe",
            "/platform:x64",
            "/optimize+",
            "/warn:4",
            "/warnaserror+",
            "/codepage:65001",
            "/out:" + str(target / "Solstice.exe"),
            "/win32manifest:" + str(manifest),
            "/reference:System.dll",
            "/reference:System.Core.dll",
            "/reference:System.Windows.Forms.dll",
            "/reference:System.Drawing.dll",
            str(launcher_source),
        ],
        cwd=str(PROJECT),
        check=True,
    )
    (target / "README.txt").write_text("Solstice Builder 便携制作端\n\n"
        "启动：双击 Solstice.exe。默认是真实制作模式。\n"
        "版本：V2.1。\n"
        "系统要求：Windows 10/11 x64、.NET Framework 4.8。随包包含固定版 Chromium/WebView2 与 VC++ 运行库，无需另行安装浏览器或 VC++ 运行时。\n\n"
        + ("本包已附带精简版与标准版基座，默认即可选择制作；全能版暂不可用。\n" if bundled_bases else
           "首次使用：在设置中选择已有的有效基座目录；本包不附带或覆盖 bases。\n")
        + "正式任务产物为单个 EXE；把该文件发给对方，双击自动显示授权卡，无需解压、选择任务、选择引擎或安装依赖。\n"
        "默认基座目录为本包的 bases；默认产物目录为 orders。设置和订单状态在 .runtime/state。\n"
        "签名私钥由当前 Windows 用户的凭据管理器保管，不随发布包分发。模型密钥由使用者填写。\n"
        "本包未复制开发机的设置、订单、模型密钥、签名私钥或 Python 开发环境。\n"
        "请解压到可写目录运行，不要直接在 ZIP 内运行。\n\n"
        "这是制作端的便携目录包；后端是独立 exe，不是整个产品的单文件。\n"
        "基座只开放已实现受限能力，系统写入和不可逆操作不可用；真实模型GUI及干净机器另行验收。\n",
        encoding="utf-8")


    (target / "README.txt").write_text(
        "Solstice 便携制作端\n\n"
        "启动：双击 Solstice.exe。\n"
        "版本：V2.1。\n"
        "系统要求：Windows 10/11 x64、.NET Framework 4.8。已随包附带固定版本 Chromium/WebView2 与 VC++ 运行库，无需另装浏览器或 VC++ 运行时。\n\n"
        + ("本包已附带精简版与标准版基座，默认即可制作；全能版暂不可用。\n" if bundled_bases else
           "首次使用：在设置中选择已有的有效基座目录；本包不附带或覆盖 bases。\n")
        + "正式任务产物为单个 EXE。发送给接收方后双击即可显示授权卡，无需解压、选择文件或安装 Python/Node。\n"
        "接收端自带匹配的 VC++ 运行库，不再依赖系统旧版 VCRUNTIME140.dll。\n"
        "默认基座目录为本包的 bases，默认产物目录为 orders，设置和订单状态保存在 .runtime/state。\n"
        "新任务默认不设置轮数上限，默认截止时间为 30 分钟。旧任务中显式声明的轮数上限仍兼容。\n"
        "标准版支持电脑操作、系统与软件安装、下载并校验签名安装包；不可逆操作仍不可用。\n"
        "签名私钥由当前 Windows 用户的凭据管理器保管，不随发布包分发。模型密钥由使用者填写。\n"
        "本包不复制开发机设置、订单、模型密钥、签名私钥或 Python 开发环境。\n"
        "请解压到可写目录运行，不要直接在 ZIP 内运行。\n",
        encoding="utf-8",
    )


def promote_release_tree(source: Path, target: Path) -> None:
    """Copy a scanned staging tree using extended paths throughout."""
    for path in files_under(source):
        relative = path.relative_to(source)
        if relative.parent == Path(".") and relative.name == "INCOMPLETE":
            continue
        output = target / relative
        io_path(output.parent).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(io_path(path), io_path(output))


def finalize_archive(target: Path, versions: dict[str, str]) -> Path:
    archive_path = target.with_suffix(target.suffix + ".zip")
    if archive_path.exists():
        raise FileExistsError(archive_path)
    entries = []
    for path in files_under(target):
        if path.parent == target and path.name in {"release-manifest.json", "INCOMPLETE", "READY"}:
            continue
        raw = Path(io_path(path)).read_bytes()
        entries.append({"path": path.relative_to(target).as_posix(), "sizeBytes": len(raw),
                        "sha256": hashlib.sha256(raw).hexdigest()})
    _json(target / "release-manifest.json", {"formatVersion": 1, "product": "Solstice Builder", "version": APP_VERSION,
        "platform": "windows-x64", "python": sys.version.split()[0], "buildDependencies": versions,
        "containsUserState": False, "containsBases": (target / "bases").is_dir(), "files": entries})
    verify_manifest(target)
    (target / "INCOMPLETE").unlink(missing_ok=True)
    (target / "READY").write_text("Manifest verified; portable maker build complete.\n", encoding="ascii")
    with zipfile.ZipFile(archive_path, "x", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in files_under(target):
            info = zipfile.ZipInfo(target.name + "/" + path.relative_to(target).as_posix(),
                                   date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, Path(io_path(path)).read_bytes())
    return archive_path


def verify_manifest(target: Path) -> None:
    """Only a byte-for-byte checked package can be promoted to READY."""
    manifest = json.loads((target / "release-manifest.json").read_bytes())
    expected = {entry["path"] for entry in manifest["files"]}
    actual = {path.relative_to(target).as_posix() for path in files_under(target)
              if not (path.parent == target and
                  path.name in {"release-manifest.json", "INCOMPLETE", "READY"})}
    if expected != actual:
        raise RuntimeError("Release file inventory differs from manifest")
    for entry in manifest["files"]:
        path = target.joinpath(*entry["path"].split("/"))
        raw = Path(io_path(path)).read_bytes()
        if len(raw) != entry["sizeBytes"] or hashlib.sha256(raw).hexdigest() != entry["sha256"]:
            raise RuntimeError("Release file failed verification: " + entry["path"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build a fresh portable OneShot maker directory under dist/")
    parser.add_argument("--name", default="OneShot-Builder-portable-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6])
    parser.add_argument("--shell-ready", action="store_true", help="Copy shell already compiled by build-release.cmd")
    parser.add_argument("--bases-directory", type=Path, help="Bundle verified lite/standard execution bases")
    args = parser.parse_args(argv)
    if os.name != "nt":
        parser.error("Windows x64 build host required")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    target, work = reserve_output(PROJECT, args.name)
    staging = work / "staging"
    staging.mkdir()
    (staging / "INCOMPLETE").write_text("Unverified build staging.\n", encoding="ascii")
    compile_shell(PROJECT, staging, prebuilt=args.shell_ready)
    copy_ui(PROJECT / "builder" / "ui", staging / "builder" / "ui")
    if args.bases_directory is not None:
        from .build_bases import copy_bases
        copy_bases(args.bases_directory.resolve(), staging / "bases", require_self_contained=True)
    versions = freeze_backend(PROJECT, staging, work)
    from .webview_runtime import copy_runtime
    copy_runtime(staging / "runtime/webview2")
    write_package_docs(staging, bundled_bases=args.bases_directory is not None)
    smoke = smoke_backend(staging, work, bundled_bases=args.bases_directory is not None)
    promote_release_tree(staging, target)
    archive = finalize_archive(target, versions)
    print(json.dumps({"directory": str(target), "zip": str(archive), "zipBytes": archive.stat().st_size,
        "directoryBytes": sum(os.stat(io_path(path)).st_size for path in files_under(target)),
        "smoke": smoke, "evidence": str(work / "backend-smoke.json")}, ensure_ascii=False, indent=2))
    return 0
