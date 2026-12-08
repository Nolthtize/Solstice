"""Run an unchanged production single EXE via the standalone Windows CDP driver.

Only the host-side compilation needs Python. The produced driver EXE can run
offline inside Windows Sandbox with just .NET Framework and the product EXE.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess


PROJECT = Path(__file__).resolve().parents[1]
CSC = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("--scenarios", default="complete,reject")
    parser.add_argument("--startup-ms", type=int, default=300000)
    parser.add_argument("--preview-ms", type=int, default=240000)
    parser.add_argument("--run-ms", type=int, default=240000)
    parser.add_argument("--compile-only", action="store_true",
                        help="Build the standalone driver for a later offline Sandbox run")
    args = parser.parse_args()
    source, workspace = args.executable.resolve(), args.workspace.resolve()
    if not source.is_file() or source.suffix.lower() != ".exe":
        parser.error("executable must be the final production single .exe")
    selected = args.scenarios.split(",")
    if any(value not in {"complete", "reject", "default-output"} for value in selected):
        parser.error("scenarios are complete, reject and optional default-output")
    if min(args.startup_ms, args.preview_ms, args.run_ms) <= 0:
        parser.error("stage budgets must be positive")
    workspace.mkdir(parents=True, exist_ok=False)
    driver_directory = workspace / "driver"
    driver_directory.mkdir()
    compiler_temporary = driver_directory / "compiler-temporary"
    compiler_temporary.mkdir()
    driver = driver_directory / "SingleFileReceiverAcceptance.exe"
    command = [str(CSC), "/nologo", "/target:exe", "/platform:x64", "/optimize+",
               "/warn:4", "/warnaserror+", "/codepage:65001", "/out:" + str(driver)]
    command += ["/reference:" + name for name in ("System.dll", "System.Core.dll", "System.Web.Extensions.dll",
        "System.Management.dll", "System.IO.Compression.dll")]
    command.append(str(PROJECT / "tests/SingleFileReceiverAcceptance.cs"))
    environment = {**os.environ, "TEMP": str(compiler_temporary), "TMP": str(compiler_temporary)}
    subprocess.run(command, env=environment, check=True, timeout=60)
    invocation = [str(driver), "--exe", str(source), "--workspace", str(workspace),
                  "--scenarios", args.scenarios, "--startup-ms", str(args.startup_ms),
                  "--preview-ms", str(args.preview_ms), "--run-ms", str(args.run_ms)]
    (workspace / "driver-command.json").write_text(json.dumps(invocation, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.compile_only:
        print(json.dumps({"compiled": True, "driver": str(driver), "command": invocation}, ensure_ascii=False))
        return
    total_budget = len(selected) * (args.startup_ms + args.preview_ms + 2 * args.run_ms + 90000) / 1000 + 120
    completed = subprocess.run(invocation, cwd=workspace, capture_output=True, timeout=total_budget)
    (workspace / "driver-stdout.txt").write_bytes(completed.stdout)
    (workspace / "driver-stderr.txt").write_bytes(completed.stderr)
    evidence_path = workspace / "singlefile-acceptance.json"
    evidence = json.loads(evidence_path.read_bytes()) if evidence_path.is_file() else None
    result = {"driverExitCode": completed.returncode, "evidence": str(evidence_path),
              "passed": completed.returncode == 0 and evidence is not None and evidence.get("passed") is True,
              "testHostHasPython": True, "standaloneDriverNeedsPython": False,
              "productionReceiverRecompiledOrReplaced": False}
    (workspace / "runner-result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
