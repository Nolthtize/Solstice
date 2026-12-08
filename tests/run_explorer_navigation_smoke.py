"""Native Explorer routing regression; --real-explorer opens only owned dummy paths."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import zipfile

from builder.release.build import CSC, DLLS, PROJECT, verify_manifest
from builder.executor.adapters.windows_use import _spawn_owned
from builder.executor.filesystem import io_path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=Path)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("--real-explorer", action="store_true",
                        help="Also invoke Windows Shell on the new dummy ZIP; visual result needs separate observation")
    diagnostics = parser.add_mutually_exclusive_group()
    diagnostics.add_argument("--diagnostics-only", action="store_true", help="Only capture process/COM context and parse owned paths")
    diagnostics.add_argument("--diagnostics-open", action="store_true", help="Also capture staged Shell open HRESULTs for owned paths")
    diagnostics.add_argument("--diagnostics-launch", action="store_true", help="Try absolute system Explorer from this non-frozen test process")
    args = parser.parse_args()
    release, workspace = args.release.resolve(), args.workspace.resolve()
    if release.is_file() and release.suffix.lower() == ".zip":
        workspace.mkdir(parents=True, exist_ok=False)
        snapshot = workspace / "release-snapshot"
        snapshot.mkdir()
        with zipfile.ZipFile(release) as archive:
            names = archive.namelist()
            roots = {name.split("/")[0] for name in names}
            if len(roots) != 1 or not names or len(names) != len(set(names)):
                raise ValueError("Expected one release root with unique ZIP entries")
            for name in names:
                parts = name.split("/")
                if any(part in {"", ".", ".."} or ":" in part or "\\" in part for part in parts):
                    raise ValueError("Unsafe release archive path")
                entry = archive.getinfo(name)
                if (entry.external_attr >> 16) & 0o170000 == 0o120000:
                    raise ValueError("Release archive cannot contain links")
            archive.extractall(io_path(snapshot))
        release = snapshot / next(iter(roots))
    else:
        workspace.mkdir(parents=True, exist_ok=False)
    if not (release / "READY").is_file():
        raise ValueError("The maker release is not ready")
    verify_manifest(io_path(release))
    application = workspace / "application"
    output = application / "builder/shell/bin"
    output.mkdir(parents=True)
    shutil.copytree(release / "builder/ui", application / "builder/ui")
    (application / ".runtime").mkdir()
    backend = application / ".runtime/OneShotBackend.exe"
    shutil.copyfile(release / ".runtime/OneShotBackend.exe", backend)
    backend_hash = hashlib.sha256(backend.read_bytes()).hexdigest()
    if backend_hash != hashlib.sha256((release / ".runtime/OneShotBackend.exe").read_bytes()).hexdigest():
        raise ValueError("Copied backend differs from release")
    for name in DLLS:
        shutil.copyfile(release / "builder/shell/bin" / name, output / name)
    executable = output / "OneShotExplorerNavigationSmoke.exe"
    shutil.copyfile(release / "builder/shell/bin/OneShotShell.exe.config", executable.with_suffix(".exe.config"))
    state = workspace / "state"
    state.mkdir()
    # Navigation never builds a task. Avoid unrelated 8,000-file base scans;
    # startup's documented missing-base path still reads real frozen settings.
    navigation_bases = workspace / "empty-navigation-bases"
    navigation_bases.mkdir()
    (state / "settings.json").write_text(json.dumps({
        "defaultModel": {"baseUrl": "https://example.invalid/v1", "model": "test-only-no-live-model"},
        "defaultRecipient": "", "basesDir": str(navigation_bases), "outputDir": str(workspace / "orders")
    }, ensure_ascii=False), encoding="utf-8")
    shell = PROJECT / "builder/shell"
    temporary = workspace / "compiler-temp"
    temporary.mkdir()
    environment = {**os.environ, "TEMP": str(temporary), "TMP": str(temporary), "PYTHONPATH": ""}
    subprocess.run([str(CSC), "/nologo", "/target:exe", "/platform:x64", "/optimize+", "/warn:4", "/warnaserror+",
        "/codepage:65001", "/main:OneShot.ExplorerNavigationSmoke", "/win32manifest:" + str(shell / "app.manifest"),
        "/out:" + str(executable), *["/reference:" + name for name in (
            "System.dll", "System.Core.dll", "System.Drawing.dll", "System.Windows.Forms.dll", "System.Web.Extensions.dll")],
        "/reference:" + str(output / DLLS[0]), "/reference:" + str(output / DLLS[1]),
        "/resource:" + str(shell / "BridgeShim.js") + ",OneShot.BridgeShim.js",
        str(shell / "Program.cs"), str(shell / "BackendBridge.cs"), str(shell / "ShellApi.cs"),
        str(PROJECT / "tests/ExplorerNavigationSmoke.cs"), str(PROJECT / "tests/ExplorerDiagnostics.cs")], env=environment, check=True)
    command = [str(executable), str(workspace)]
    if args.real_explorer:
        command.append("--real-explorer")
    elif args.diagnostics_only:
        command.append("--diagnostics-only")
    elif args.diagnostics_open:
        command.append("--diagnostics-open")
    elif args.diagnostics_launch:
        command.append("--diagnostics-launch")
    process, job = _spawn_owned(command, cwd=workspace, env=environment,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8-sig")
    try:
        stdout, stderr = process.communicate(timeout=180)
    finally:
        job.close()
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
    (workspace / "stdout.txt").write_text(stdout, encoding="utf-8")
    (workspace / "stderr.txt").write_text(stderr, encoding="utf-8")
    print(stdout, end="")
    if process.returncode:
        print(stderr, end="")
        raise SystemExit(process.returncode)
    if args.diagnostics_only or args.diagnostics_open or args.diagnostics_launch:
        print("CAPTURED: test-only process/COM and staged Shell diagnostics.")
        return
    evidence_path = workspace / "explorer-navigation-smoke.json"
    evidence = json.loads(evidence_path.read_bytes())
    if not evidence["passed"] or evidence["consoleErrors"] or not evidence["backendExited"]:
        raise RuntimeError("Native Explorer routing regression failed")
    evidence.update(frozenBackendSha256=backend_hash, sourceCompiled=True,
                    release=str(release), publishedShellBinaryTested=False,
                    ordinaryUserTaskOpened=False, taskBasesScanned=False)
    evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("PASS: native navigation regression, unchanged published UI and frozen backend.")


if __name__ == "__main__":
    main()
