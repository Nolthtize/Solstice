"""Production C# policies for self-contained browser and minimal recipient steps."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
CSC = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")


@pytest.mark.skipif(os.name != "nt", reason="Production WinForms policies use the Windows csc runtime")
@pytest.mark.parametrize("role", ["maker", "receiver"])
def test_native_deployment_policy(tmp_path: Path, role: str) -> None:
    shell = ROOT / "builder" / ("receiver/shell" if role == "receiver" else "shell")
    executable = tmp_path / "NativeDeploymentChecks.exe"
    webview = ROOT / ".runtime/webview2"
    for name in ("Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll", "WebView2Loader.dll"):
        shutil.copyfile(webview / name, tmp_path / name)
    sources = [shell / "Program.cs", shell / "BackendBridge.cs"]
    if role == "maker":
        sources.append(shell / "ShellApi.cs")
    command = [str(CSC), "/nologo", "/target:exe", "/platform:x64", "/warn:4", "/warnaserror+",
               "/codepage:65001", "/main:NativeDeploymentChecks", "/out:" + str(executable)]
    if role == "receiver":
        command.append("/define:RECEIVER")
    else:
        command.append("/resource:" + str(shell / "BridgeShim.js") + ",OneShot.BridgeShim.js")
    command += ["/reference:" + name for name in ("System.dll", "System.Core.dll", "System.Drawing.dll",
        "System.Windows.Forms.dll", "System.Web.Extensions.dll")]
    command += ["/reference:" + str(webview / name) for name in (
        "Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll")]
    command += [str(path) for path in [*sources, ROOT / "tests/NativeDeploymentChecks.cs"]]
    environment = {**os.environ, "TEMP": str(tmp_path), "TMP": str(tmp_path)}
    compiled = subprocess.run(command, env=environment, capture_output=True, timeout=45)
    assert compiled.returncode == 0, compiled.stdout.decode("utf-8", "replace") + compiled.stderr.decode("utf-8", "replace")
    completed = subprocess.run([str(executable), str(tmp_path / "fixtures")],
        env=environment, capture_output=True, timeout=45)
    assert completed.returncode == 0, completed.stdout.decode("utf-8", "replace") + completed.stderr.decode("utf-8", "replace")
    assert b"PASS " + role.encode("ascii") in completed.stdout
