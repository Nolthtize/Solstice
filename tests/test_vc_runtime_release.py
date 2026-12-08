"""Pinned app-local VC++ runtime inventory and load-path verification."""
import hashlib
import json
import os
from pathlib import Path

import pytest

from builder.release import vc_runtime as release


def _entry(raw: bytes) -> dict:
    return {"sizeBytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


@pytest.fixture
def vc_inputs(tmp_path, monkeypatch):
    source = tmp_path / "official-python-runtime"
    source.mkdir()
    files = {}
    for name in ("vcruntime140.dll", "vcruntime140_1.dll"):
        raw = ("pinned Microsoft fixture: " + name).encode("ascii")
        (source / name).write_bytes(raw)
        files[name] = _entry(raw)
    license_raw = b"Microsoft Visual C++ Runtime license fixture\r\n"
    license_source = tmp_path / "Microsoft-VC-Runtime-LICENSE.rtf"
    license_source.write_bytes(license_raw)
    monkeypatch.setattr(release, "FILES", files)
    monkeypatch.setattr(release, "LICENSE_SOURCE", license_source)
    monkeypatch.setattr(release, "LICENSE_SIZE", len(license_raw))
    monkeypatch.setattr(release, "LICENSE_SHA256", hashlib.sha256(license_raw).hexdigest())
    monkeypatch.setattr(release, "_verify_pe", lambda path, require_memcpy: None)
    return source, tmp_path / "output", license_raw


def test_copy_installs_beside_existing_executable_and_verifies(vc_inputs):
    source, target, _ = vc_inputs
    target.mkdir()
    (target / "OneShotReceiverBackend.exe").write_bytes(b"MZ-fixture")
    result = release.copy_runtime(target, source)
    assert {key: value for key, value in result.items() if key != "sourceDirectory"} == release.verify_runtime(target)
    assert result["requiresInstalledVCRuntime"] is False
    assert result["memcpyExportVerified"] is True
    assert {path.name for path in target.iterdir()} == {
        "OneShotReceiverBackend.exe", *release.FILES, release.MANIFEST}
    assert json.loads((target / release.MANIFEST).read_bytes())["version"] == release.VERSION


@pytest.mark.parametrize("damage", ["tampered", "missing", "extra-source"])
def test_unverified_machine_runtime_cannot_enter_release(vc_inputs, damage):
    source, target, _ = vc_inputs
    if damage == "tampered":
        (source / "vcruntime140.dll").write_bytes(b"different runtime")
    elif damage == "missing":
        (source / "vcruntime140_1.dll").unlink()
    else:
        (source / "model.key").write_bytes(b"must not ship")
    if damage == "extra-source":
        release.copy_runtime(target, source)
        assert not (target / "model.key").exists()
        return
    with pytest.raises(ValueError, match="verification"):
        release.copy_runtime(target, source)
    assert not target.exists()


def test_existing_destination_is_not_merged_or_overwritten(vc_inputs):
    source, target, _ = vc_inputs
    target.mkdir()
    keep = target / "vcruntime140.dll"
    keep.write_bytes(b"existing user file")
    with pytest.raises(FileExistsError):
        release.copy_runtime(target, source)
    assert keep.read_bytes() == b"existing user file"


@pytest.mark.parametrize("damage", ["dll", "manifest"])
def test_packaged_runtime_is_reverified(vc_inputs, damage):
    source, target, _ = vc_inputs
    release.copy_runtime(target, source)
    if damage == "dll":
        (target / "vcruntime140.dll").write_bytes(b"tampered")
    else:
        (target / release.MANIFEST).write_bytes(b"{}\n")
    with pytest.raises(ValueError, match="verification|manifest"):
        release.verify_runtime(target)


def test_upstream_license_bytes_are_preserved(vc_inputs):
    _, target, raw = vc_inputs
    result = release.copy_license(target / "licenses")
    assert (target / "licenses" / release.LICENSE_NAME).read_bytes() == raw
    assert result["sha256"] == hashlib.sha256(raw).hexdigest()
    assert release.copy_license(target / "licenses") == result


def test_loaded_runtime_must_come_from_application_directory(vc_inputs, monkeypatch):
    source, target, _ = vc_inputs
    release.copy_runtime(target, source)
    monkeypatch.setattr(release, "process_tree_ids", lambda pid: [pid, pid + 1])
    monkeypatch.setattr(release, "loaded_module_paths", lambda pid: [
        str(target / "vcruntime140.dll"), str(target / "vcruntime140_1.dll")]
        if pid == 2 else [r"C:\Windows\System32\vcruntime140.dll"])
    result = release.verify_loaded_runtime(1, target)
    assert result["processId"] == 2 and result["loadedFromApplicationDirectory"] is True
    monkeypatch.setattr(release, "loaded_module_paths", lambda pid: [
        r"C:\Windows\System32\vcruntime140.dll", r"C:\Windows\System32\vcruntime140_1.dll"])
    with pytest.raises(RuntimeError, match=r"bundled VC\+\+ runtime"):
        release.verify_loaded_runtime(1, target)


@pytest.mark.skipif(os.name != "nt", reason="Windows process module inspection")
def test_live_process_module_inspection_returns_current_executable():
    paths = release.loaded_module_paths(os.getpid())
    assert any(Path(path).name.casefold() == "python.exe" for path in paths)
    assert os.getpid() in release.process_tree_ids(os.getpid())
