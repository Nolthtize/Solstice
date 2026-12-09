"""Published maker UI + native bridge + frozen backend, no model/desktop use."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

from builder.release.build import CSC, DLLS, PROJECT, verify_manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=Path)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("--visible", action="store_true",
                        help="Show the isolated test window for a scheduling comparison")
    parser.add_argument("--bases-directory", type=Path,
                        help="Explicit test fixture bases, never evidence for the final execution payload")
    parser.add_argument("--build-timeout-seconds", type=int, default=1800,
                        help="Per-build wall-clock budget, including external-drive verification")
    args = parser.parse_args()
    if not 0 < args.build_timeout_seconds <= 2147483:
        parser.error("--build-timeout-seconds must be between 1 and 2147483")
    release, workspace = args.release.resolve(), args.workspace.resolve()
    if not (release / "READY").is_file():
        raise ValueError("The maker release is not ready")
    verify_manifest(release)
    bases_directory = (args.bases_directory.resolve() if args.bases_directory is not None else release / "bases")
    if not bases_directory.is_dir():
        raise ValueError("The explicitly selected bases directory does not exist")
    workspace.mkdir(parents=True, exist_ok=False)
    application = workspace / "application"
    output = application / "builder/shell/bin"
    output.mkdir(parents=True)
    shutil.copytree(release / "builder/ui", application / "builder/ui")
    (application / ".runtime").mkdir()
    backend = application / ".runtime/OneShotBackend.exe"
    shutil.copyfile(release / ".runtime/OneShotBackend.exe", backend)
    shutil.copyfile(release / ".runtime/OneShotLauncher.exe", application / ".runtime/OneShotLauncher.exe")
    # Match the published backend's app-local runtime. Omitting these files
    # makes the production bridge correctly reject the incomplete test copy.
    for name in ("vcruntime140.dll", "vcruntime140_1.dll", "vc-runtime.json"):
        source = release / ".runtime" / name
        destination = application / ".runtime" / name
        shutil.copyfile(source, destination)
        if hashlib.sha256(destination.read_bytes()).digest() != hashlib.sha256(source.read_bytes()).digest():
            raise ValueError("Copied maker VC runtime differs from release: " + name)
    shutil.copytree(release / "runtime/webview2", application / "runtime/webview2")
    if hashlib.sha256(backend.read_bytes()).digest() != hashlib.sha256((release / ".runtime/OneShotBackend.exe").read_bytes()).digest():
        raise ValueError("Copied maker backend differs from release")
    for name in DLLS:
        shutil.copyfile(release / "builder/shell/bin" / name, output / name)
    executable = output / "OneShotMakerLinkedSmoke.exe"
    shutil.copyfile(release / "builder/shell/bin/OneShotShell.exe.config", executable.with_suffix(".exe.config"))
    state = workspace / "state"
    state.mkdir()
    (state / "settings.json").write_text(json.dumps({
        "defaultModel": {"baseUrl": "https://example.invalid/v1", "model": "test-only-no-live-model"},
        "defaultRecipient": "", "basesDir": str(bases_directory), "outputDir": str(workspace / "orders")
    }, ensure_ascii=False), encoding="utf-8")
    shell = PROJECT / "builder/shell"
    temporary = workspace / "compiler-temp"
    temporary.mkdir()
    environment = {**os.environ, "TEMP": str(temporary), "TMP": str(temporary), "PYTHONPATH": ""}
    environment["ONESHOT_SMOKE_EXPECTED_BASES"] = str(bases_directory)
    environment["ONESHOT_SMOKE_BUILD_TIMEOUT_SECONDS"] = str(args.build_timeout_seconds)
    subprocess.run([str(CSC), "/nologo", "/target:exe", "/platform:x64", "/optimize+", "/warn:4", "/warnaserror+",
        "/codepage:65001", "/main:OneShot.MakerLinkedSmoke", "/win32manifest:" + str(shell / "app.manifest"),
        "/out:" + str(executable), *["/reference:" + name for name in (
            "System.dll", "System.Core.dll", "System.Drawing.dll", "System.Windows.Forms.dll", "System.Web.Extensions.dll")],
        "/reference:" + str(output / DLLS[0]), "/reference:" + str(output / DLLS[1]),
        "/resource:" + str(shell / "BridgeShim.js") + ",OneShot.BridgeShim.js",
        str(shell / "Program.cs"), str(shell / "BackendBridge.cs"), str(shell / "ShellApi.cs"),
        str(PROJECT / "tests/MakerLinkedSmoke.cs")], env=environment, check=True)
    command = [str(executable), str(workspace)]
    if args.visible:
        command.append("--visible")
    # A fixed WebView2 root starts renderer subprocesses. Do not place the GUI
    # under the engine test Job, which is kill-on-close and can make Chromium's
    # renderer report LaunchFailed. Production SFX ownership is exercised by
    # its own native launcher test.
    process = subprocess.Popen(command, cwd=workspace, env=environment,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8-sig")
    try:
        stdout, stderr = process.communicate(timeout=2 * args.build_timeout_seconds + 900)
    finally:
        if process.poll() is None:
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            process.wait(timeout=10)
    (workspace / "stdout.txt").write_text(stdout, encoding="utf-8")
    (workspace / "stderr.txt").write_text(stderr, encoding="utf-8")
    print(stdout, end="")
    evidence_path = workspace / "webview-link-smoke.json"
    if evidence_path.is_file():
        evidence = json.loads(evidence_path.read_bytes())
        evidence.update(fixtureBases=args.bases_directory is not None,
                        notFinalExecutionPayload=args.bases_directory is not None,
                        basesDirectory=str(bases_directory), explicitBasesOverride=args.bases_directory is not None)
        evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if process.returncode:
        print(stderr, end="")
        raise SystemExit(process.returncode)
    evidence = json.loads(evidence_path.read_bytes())
    if (not evidence["passed"] or evidence["consoleErrors"] != 0 or not evidence["backendExited"] or
            {item["edition"] for item in evidence["checks"]} != {"lite", "standard"}):
        raise RuntimeError("Maker UI integration did not pass")
    print("PASS: published maker UI, two real signed ZIPs, zero console errors and frozen backend exit.")


if __name__ == "__main__":
    main()
