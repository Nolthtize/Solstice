"""Test the published UI and frozen backend with the same native shell sources."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

from builder.release.build import CSC, DLLS, PROJECT, verify_manifest


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("release", type=Path)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("--package", type=Path, help="Use an actual signed task ZIP or unpacked OneShot root")
    parser.add_argument("--complete-only", action="store_true", help="Run only the complete scenario with FakeEngine")
    args = parser.parse_args()
    release, workspace = args.release.resolve(), args.workspace.resolve()
    verify_manifest(release)
    manifest = json.loads((release / "release-manifest.json").read_bytes())
    for item in manifest["sources"]:
        if hashlib.sha256((PROJECT / item["path"]).read_bytes()).hexdigest() != item["sha256"]:
            raise RuntimeError("Source changed since this release: " + item["path"])
    application = workspace / "application"
    application.mkdir(parents=True, exist_ok=False)
    for name in DLLS:
        shutil.copyfile(release / name, application / name)
    shutil.copytree(release / "ui", application / "ui")
    (application / "runtime").mkdir()
    shutil.copyfile(release / "runtime/OneShotReceiverBackend.exe", application / "runtime/OneShotReceiverBackend.exe")
    for name in ("vcruntime140.dll", "vcruntime140_1.dll", "vc-runtime.json"):
        shutil.copyfile(release / "runtime" / name, application / "runtime" / name)
    if (release / "runtime/worker").is_dir():
        shutil.copytree(release / "runtime/worker", application / "runtime/worker")
    shutil.copytree(release / "runtime/webview2", application / "runtime/webview2")
    executable = application / "OneShotReceiverSmoke.exe"
    shutil.copyfile(release / "OneShot.exe.config", executable.with_suffix(".exe.config"))
    shell = PROJECT / "builder/receiver/shell"
    compiler_temp = workspace / "compiler-temp"
    compiler_temp.mkdir()
    # Legacy csc also writes intermediate files to TEMP/TMP. An inherited
    # unusable temp can surface as CS0016 against an otherwise writable /out.
    compiler_environment = {**os.environ, "TEMP": str(compiler_temp), "TMP": str(compiler_temp)}
    subprocess.run([str(CSC), "/nologo", "/target:exe", "/platform:x64", "/optimize+", "/warn:4",
        "/warnaserror+", "/codepage:65001", "/main:ReceiverSmoke", "/win32manifest:" + str(shell / "app.manifest"),
        "/out:" + str(executable), *["/reference:" + name for name in ("System.dll", "System.Core.dll",
        "System.Drawing.dll", "System.Windows.Forms.dll", "System.Web.Extensions.dll")],
        "/reference:" + str(application / DLLS[0]), "/reference:" + str(application / DLLS[1]),
        str(shell / "Program.cs"), str(shell / "BackendBridge.cs"), str(PROJECT / "tests/ReceiverSmoke.cs")],
        env=compiler_environment, check=True)
    command = [str(executable), str(PROJECT), str(workspace / "evidence")]
    if args.package is not None or args.complete_only:
        package = args.package.resolve() if args.package is not None else (
            PROJECT / "tests/demo/orders/OneShot-standard-T-20261029-001.zip")
        if not package.exists():
            raise FileNotFoundError(package)
        command.append(str(package))
    if args.complete_only:
        command.append("complete")
    result = subprocess.run(command,
        cwd=workspace, capture_output=True, text=True, encoding="utf-8", timeout=450 if args.complete_only else 150,
        env={**os.environ, "PYTHONPATH": ""})
    (workspace / "stdout.txt").write_text(result.stdout, encoding="utf-8")
    (workspace / "stderr.txt").write_text(result.stderr, encoding="utf-8")
    print(result.stdout, end="")
    if result.returncode:
        print(result.stderr)
        raise SystemExit(result.returncode)
    evidence = json.loads((workspace / "evidence/webview-smoke.json").read_bytes())
    expected = {"complete"} if args.complete_only else {"complete", "cancel", "emergency", "disconnect", "start-failed", "reject"}
    if (not evidence.get("passed") or evidence.get("consoleErrors") != 0
            or len(evidence["checks"]) != len(expected)
            or {item["scenario"] for item in evidence["checks"]} != expected):
        raise RuntimeError("Packaged receiver did not pass every scenario with a clean browser console")
    cleanup = evidence.get("cleanupChecks", [])
    if (len(cleanup) != len(expected) or {item["scenario"] for item in cleanup} != expected
            or any(not item.get("backendExited") or not item.get("profileRemoved") for item in cleanup)):
        raise RuntimeError("Packaged receiver did not verify backend and browser profile cleanup in every scenario")
    for item in evidence["checks"]:
        if not item.get("backendExecutable") or Path(item["backendExecutable"]) != application / "runtime/OneShotReceiverBackend.exe":
            raise RuntimeError("Packaged UI test accidentally used development Python")
        if not isinstance(item.get("previewElapsedMs"), int) or item["previewElapsedMs"] < 0:
            raise RuntimeError("Packaged UI test did not record preview timing")
        if item["scenario"] == "complete" and (
                not isinstance(item.get("startToRunningMs"), int) or item["startToRunningMs"] < 0):
            raise RuntimeError("Packaged UI test did not record start timing")
    print("PASS: release UI + frozen backend; development Python was not used by the application.")


if __name__ == "__main__":
    main()
