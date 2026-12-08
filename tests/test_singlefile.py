"""Single-file transport, safe native extraction and owned-process startup."""
from __future__ import annotations

import base64
import hashlib
import os
from pathlib import Path
import subprocess
import zipfile

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from builder.backend import singlefile
from builder.backend.common import BackendError, json_bytes
from builder.executor.filesystem import io_path

ROOT = Path(__file__).resolve().parents[1]
CSC = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")


def signed_zip(path: Path, payload: dict[str, bytes] | None = None) -> Path:
    files = dict(payload or {"OneShot.exe": b"MZ-test-only-not-executed"})
    files.setdefault("runtime/vcruntime140.dll", b"vc-runtime-test-fixture")
    files.setdefault("runtime/vcruntime140_1.dll", b"vc-runtime-test-fixture")
    files.setdefault("runtime/vc-runtime.json", b"{}\n")
    key = Ed25519PrivateKey.generate()
    files["pubkey.pem"] = key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    manifest = json_bytes({"files": [{"path": name, "sizeBytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest()} for name, raw in sorted(files.items())]})
    files["config/manifest.json"] = manifest
    files["config/signature.bin"] = key.sign(manifest)
    with zipfile.ZipFile(io_path(path), "w", zipfile.ZIP_DEFLATED) as archive:
        for name, raw in sorted(files.items()):
            entry = zipfile.ZipInfo("OneShot/" + name, (1980, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, raw)
    return path


def test_envelope_round_trip_is_deterministic_and_bounded(tmp_path: Path) -> None:
    payload = signed_zip(tmp_path / "payload.zip")
    stub = tmp_path / "stub.exe"
    stub.write_bytes(b"MZ-reviewed-fixture-stub")
    first = singlefile.make_executable(payload, tmp_path / "first.exe", stub)
    second = singlefile.make_executable(payload, tmp_path / "second.exe", stub)
    assert first["artifactFormat"] == "exe" and first["sha256"] == second["sha256"]
    assert Path(first["zipPath"]).read_bytes() == Path(second["zipPath"]).read_bytes()
    with singlefile.open_payload(Path(first["zipPath"])) as embedded:
        assert embedded.read() == payload.read_bytes() and embedded.read() == b""
        embedded.seek(0)
        with zipfile.ZipFile(embedded) as archive:
            assert archive.read("OneShot/OneShot.exe").startswith(b"MZ")
        with pytest.raises(ValueError):
            embedded.seek(embedded.length + 1)
    singlefile.verify_executable(Path(first["zipPath"]))


@pytest.mark.parametrize("damage", ["magic", "offset", "length", "digest", "payload", "truncated"])
def test_corrupted_envelope_never_reaches_zip_verification(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str) -> None:
    payload = signed_zip(tmp_path / "payload.zip")
    stub = tmp_path / "stub.exe"
    stub.write_bytes(b"MZ-fixture")
    target = tmp_path / "task.exe"
    singlefile.make_executable(payload, target, stub)
    data = bytearray(target.read_bytes())
    if damage == "truncated":
        data = data[:-1]
    elif damage == "payload":
        data[len(stub.read_bytes()) + 2] ^= 1
    else:
        location = {"magic": 0, "offset": 16, "length": 24, "digest": 32}[damage]
        data[-64 + location] ^= 1
    target.write_bytes(data)
    monkeypatch.setattr(singlefile.pack, "verify_zip", lambda _: pytest.fail("Unverified envelope reached ZIP verifier"))
    with pytest.raises(BackendError):
        singlefile.verify_executable(target)


def test_cancelled_pack_preserves_old_output_and_removes_partial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = signed_zip(tmp_path / "payload.zip")
    stub = tmp_path / "stub.exe"
    stub.write_bytes(b"MZ-fixture")
    target = tmp_path / "task.exe"
    target.write_bytes(b"previous-complete-file")
    checkpoints = 0
    def cancel() -> None:
        nonlocal checkpoints
        checkpoints += 1
        if checkpoints == 2:
            assert target.with_suffix(".exe.partial").exists()
            raise BackendError("E_CANCELLED", "cancelled")
    monkeypatch.setattr(singlefile, "checkpoint", cancel)
    with pytest.raises(BackendError) as error:
        singlefile.make_executable(payload, target, stub)
    assert error.value.code == "E_CANCELLED"
    assert target.read_bytes() == b"previous-complete-file"
    assert not target.with_suffix(".exe.partial").exists()


def test_wrong_signed_payload_is_rejected_before_publication(tmp_path: Path) -> None:
    payload = signed_zip(tmp_path / "payload.zip")
    with zipfile.ZipFile(payload, "a") as archive:
        archive.writestr("OneShot/unlisted", b"extra")
    stub = tmp_path / "stub.exe"
    stub.write_bytes(b"MZ-fixture")
    target = tmp_path / "task.exe"
    with pytest.raises(BackendError):
        singlefile.make_executable(payload, target, stub)
    assert not target.exists() and not target.with_suffix(".exe.partial").exists()


@pytest.fixture(scope="module")
def native_tools(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path, Path]:
    if os.name != "nt" or not CSC.is_file():
        pytest.skip("Native Windows csc integration")
    work = tmp_path_factory.mktemp("sfx-native")
    temporary = work / "compiler-temp"
    temporary.mkdir()
    environment = {key: value for key, value in os.environ.items() if key.upper() in {
        "SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "USERPROFILE", "LOCALAPPDATA", "APPDATA"}}
    environment.update(TEMP=str(temporary), TMP=str(temporary))
    fixture, launcher, safety = work / "fixture.exe", work / "launcher.exe", work / "safety.exe"
    references = ["/reference:" + name for name in ("System.dll", "System.Core.dll",
        "System.Windows.Forms.dll", "System.Drawing.dll", "System.IO.Compression.dll")]
    common = [str(CSC), "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
        "/warn:4", "/warnaserror+", "/codepage:65001", *references,
        "/win32manifest:" + str(ROOT / "builder/singlefile/app.manifest")]
    source = str(ROOT / "builder/singlefile/Launcher.cs")
    smoke = str(ROOT / "tests/SingleFileLauncherSmoke.cs")
    for output, main, sources in [(fixture, "OneShot.SingleFile.SingleFileFixture", [smoke]),
        (launcher, "OneShot.SingleFile.SingleFileLauncherRunSmoke", [source, smoke]),
        (safety, "OneShot.SingleFile.SingleFileLauncherSmoke", [source, smoke])]:
        # The fixture source contains the safety harness's Launcher references;
        # include production source but choose the harmless child entrypoint.
        if output == fixture:
            sources = [source, smoke]
        subprocess.run([*common, "/main:" + main, "/out:" + str(output), *sources],
            cwd=ROOT, env=environment, check=True, capture_output=True, timeout=45)
    return fixture, launcher, safety


def test_native_path_validation_cancellation_and_slice_stream(native_tools: tuple[Path, Path, Path], tmp_path: Path) -> None:
    _, _, safety = native_tools
    result = subprocess.run([str(safety), str(tmp_path)], cwd=tmp_path, timeout=45)
    assert result.returncode == 0
    assert (tmp_path / "launcher-safety.txt").read_text(encoding="utf-8") == "checks=11"
    assert not (tmp_path / "cancelled-extract").exists()


@pytest.mark.parametrize("exit_code", [0, 7])
def test_native_single_file_launches_with_unicode_arguments_and_cleans_owned_temp(
        native_tools: tuple[Path, Path, Path], tmp_path: Path, exit_code: int) -> None:
    fixture, launcher, _ = native_tools
    relative = "runtime/dependencies/" + "深目录-segment/" * 22 + "marker.txt"
    payload = signed_zip(tmp_path / "payload.zip", {"OneShot.exe": fixture.read_bytes(), relative: b"owned-deep-file"})
    # A deep source EXE and a different current directory must not select a
    # package or report from the launcher's current directory accidentally.
    remaining = 240 - len(str(tmp_path)) - len("/source-/中文有空格 /任务 单文件.exe")
    if remaining < 16:
        pytest.skip("The basetemp leaves no budget for CLR's own executable startup path below MAX_PATH")
    segment = min(45, remaining // 2)
    source = tmp_path / ("source-" + "x" * segment) / ("中文有空格 " + "y" * segment) / "任务 单文件.exe"
    io_path(source.parent).mkdir(parents=True)
    # Python packing paths use extended-length names on Windows without
    # changing the logical path forwarded to the child process.
    wrapped = singlefile.make_executable(payload, io_path(source), launcher)
    capture = tmp_path / "capture.txt"
    external_run = tmp_path / "persistent-runs"
    report = tmp_path / "reports"
    report.mkdir()
    environment = {key: value for key, value in os.environ.items() if key.upper() in {
        "SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP"}}
    environment["ONESHOT_SINGLEFILE_CAPTURE"] = str(capture)
    marker = '含 空格和引号 "中文" 以及尾斜线\\'
    result = subprocess.run([str(source), "--check-relative", relative.replace("/", os.sep),
        "--marker", marker, "--run-dir", str(external_run), "--output-dir", str(report),
        "--fixture-code", str(exit_code)], executable=str(source), cwd=tmp_path,
        env=environment, timeout=60)
    assert result.returncode == exit_code
    lines = [base64.b64decode(value).decode("utf-8") for value in capture.read_text(encoding="utf-8").splitlines()]
    extracted, current, original, private_temp, *arguments = lines
    assert Path(current) == Path(tmp_path)
    assert str(source).removeprefix("\\\\?\\") == original.removeprefix("\\\\?\\")
    assert arguments[arguments.index("--marker") + 1] == marker
    assert arguments[arguments.index("--run-dir") + 1] == str(external_run)
    assert arguments[arguments.index("--output-dir") + 1] == str(report)
    assert private_temp and not io_path(Path(private_temp)).exists()
    assert not io_path(Path(extracted).parent).exists()
    assert io_path(source).is_file() and wrapped["artifactFormat"] == "exe"
