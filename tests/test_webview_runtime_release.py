"""Complete fixed-browser payloads must not depend on a host-installed Edge."""
import hashlib
import json
from pathlib import Path

import pytest

from builder.release import webview_runtime as release


def _entry(name: str, raw: bytes) -> dict:
    return {"path": name, "sizeBytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def _write_lock(path: Path, value: dict, monkeypatch) -> bytes:
    raw = (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    path.write_bytes(raw)
    monkeypatch.setattr(release, "LOCK_SHA256", hashlib.sha256(raw).hexdigest())
    return raw


@pytest.fixture
def browser_inputs(tmp_path, monkeypatch):
    source = tmp_path / "official-expanded"
    source.mkdir()
    files = []
    for name in sorted(release._REQUIRED | {"Locales/en-US.pak", "WidevineCdm/LICENSE"}):
        raw = ("pinned official fixture: " + name).encode("utf-8")
        file = source.joinpath(*name.split("/"))
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(raw)
        files.append(_entry(name, raw))
    extras = {}
    for name in release._LICENSES:
        text = "完整许可 retained license " + name + "\n"
        entry = _entry(name, text.encode("utf-8"))
        entry.pop("path")
        extras[name] = {**entry, "text": text, "sourceUrl": "official-test-fixture"}
    lock = {"formatVersion": 1, "version": release.VERSION, "architecture": release.ARCHITECTURE,
            "cab": {"sha256": release.CAB_SHA256, "sourceUrl": "https://example.invalid/official-fixture.cab"},
            "cabSignature": {"status": "Valid"}, "browserSignature": {"status": "Valid"},
            "files": files, "extraFiles": extras}
    lock_path = tmp_path / "official.lock.json"
    monkeypatch.setattr(release, "LOCK_FILE", lock_path)
    monkeypatch.setattr(release, "SOURCE_RUNTIME", source)
    _write_lock(lock_path, lock, monkeypatch)
    return source, tmp_path / "output", lock, lock_path


def test_full_official_runtime_and_licenses_are_copied_and_independently_verified(browser_inputs):
    source, target, lock, lock_path = browser_inputs
    result = release.copy_runtime(target)
    assert result == release.verify_runtime(target)
    assert result["vendorFiles"] == len(lock["files"])
    assert result["files"] == len(lock["files"]) + len(lock["extraFiles"]) + 1
    assert result["sizeBytes"] == sum(path.stat().st_size for path in target.rglob("*") if path.is_file())
    assert result["requiresInstalledWebView2"] is False
    assert result["completeVendorRuntime"] and result["licenseTermsRetained"]
    assert result["distributionLicenseReviewed"] is False
    assert (target / release.MANIFEST_NAME).read_bytes() == lock_path.read_bytes()
    assert (target / "WidevineCdm/LICENSE").read_bytes() == (source / "WidevineCdm/LICENSE").read_bytes()
    for name, entry in lock["extraFiles"].items():
        assert (target / name).read_text(encoding="utf-8") == entry["text"]


@pytest.mark.parametrize("damage", ["tampered", "missing", "extra", "different-version-layout"])
def test_machine_runtime_or_damaged_source_cannot_enter_a_release(browser_inputs, damage):
    source, target, lock, lock_path = browser_inputs
    if damage == "tampered":
        (source / "msedge.dll").write_bytes(b"different browser bytes")
    elif damage == "missing":
        (source / "icudtl.dat").unlink()
    elif damage == "extra":
        (source / "model.key").write_bytes(b"must not ship machine state")
    else:
        (source / "msedgewebview2.exe").rename(source / "msedge.exe")
    with pytest.raises(ValueError, match="inventory|verification"):
        release.copy_runtime(target, source)
    assert not target.exists()


def test_existing_output_directory_is_not_merged_or_replaced(browser_inputs):
    source, target, _, _ = browser_inputs
    target.mkdir()
    keep = target / "keep.txt"
    keep.write_bytes(b"existing user file")
    with pytest.raises(FileExistsError):
        release.copy_runtime(target, source)
    assert keep.read_bytes() == b"existing user file"


@pytest.mark.parametrize("damage", ["browser", "license", "manifest", "extra"])
def test_packaged_runtime_is_reverified_against_the_pinned_lock(browser_inputs, damage):
    source, target, _, _ = browser_inputs
    release.copy_runtime(target, source)
    if damage == "browser":
        (target / "msedgewebview2.exe").write_bytes(b"tampered")
    elif damage == "license":
        (target / "licenses/Microsoft-WebView2-Fixed-LICENSE.txt").unlink()
    elif damage == "manifest":
        manifest = target / release.MANIFEST_NAME
        manifest.write_bytes(manifest.read_bytes() + b"\n")
    else:
        (target / "unexpected.txt").write_bytes(b"not an official file")
    with pytest.raises(ValueError, match="verification|inventory|pinned"):
        release.verify_runtime(target)


def test_source_lock_cannot_be_silently_recreated_after_tampering(browser_inputs):
    source, target, lock, lock_path = browser_inputs
    (source / "msedge.dll").write_bytes(b"replaced executable code")
    entry = next(item for item in lock["files"] if item["path"] == "msedge.dll")
    entry.update(_entry("msedge.dll", (source / "msedge.dll").read_bytes()))
    lock_path.write_text(json.dumps(lock), encoding="utf-8")
    with pytest.raises(ValueError, match="pinned official inventory"):
        release.copy_runtime(target, source)
    assert not target.exists()


@pytest.mark.parametrize("name", ["../outside", "/absolute", "folder\\file", "C:/outside", "folder//file"])
def test_untrusted_inventory_paths_are_rejected_before_copy(browser_inputs, monkeypatch, name):
    source, target, lock, lock_path = browser_inputs
    lock["files"].append(_entry(name, b"invalid"))
    _write_lock(lock_path, lock, monkeypatch)
    with pytest.raises(ValueError, match="Unsafe"):
        release.copy_runtime(target, source)
    assert not target.exists()


def test_case_aliases_are_rejected_before_copy(browser_inputs, monkeypatch):
    source, target, lock, lock_path = browser_inputs
    lock["files"].append(_entry("MSEDGE.DLL", b"alias"))
    _write_lock(lock_path, lock, monkeypatch)
    with pytest.raises(ValueError, match="duplicate"):
        release.copy_runtime(target, source)
    assert not target.exists()


def test_changed_bytes_during_copy_are_detected_in_destination(browser_inputs, monkeypatch):
    source, target, _, _ = browser_inputs
    copy = release.shutil.copyfile
    def mutate(src, dst):
        result = copy(src, dst)
        if Path(dst).name == "msedge.dll":
            Path(dst).write_bytes(b"changed during copy")
        return result
    monkeypatch.setattr(release.shutil, "copyfile", mutate)
    with pytest.raises(ValueError, match="failed verification"):
        release.copy_runtime(target, source)
    assert not (target / "READY").exists()
