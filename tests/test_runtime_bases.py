"""Formal runtime inventories, copied snapshots and actual edition capabilities."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from threading import Event
import zipfile

import pytest

from builder.backend import assemble, bases, hooks, pack
from builder.backend.common import BackendError, files_under, json_bytes
from builder.backend.validate import capability_issues, validate
from builder.executor.filesystem import io_path


def _seal(base: Path) -> None:
    """Write an independent canonical fixture inventory covering every payload."""
    entries = [{"path": path.relative_to(base).as_posix(),
                "sha256": hashlib.sha256(io_path(path).read_bytes()).hexdigest(),
                "sizeBytes": io_path(path).stat().st_size}
               for path in files_under(base) if path.name != "base-manifest.json"]
    (base / "base-manifest.json").write_bytes(json_bytes({"files": entries}))


def _meta(base: Path, **patch: object) -> None:
    value = json.loads((base / "base.json").read_bytes())
    value.update(patch)
    (base / "base.json").write_bytes(json_bytes(value))
    _seal(base)


def _base(tmp_path: Path, edition: str = "lite") -> Path:
    base = tmp_path / "bases" / edition
    engine = "windows-use" if edition == "lite" else "dsh"
    payload = {
        "OneShot.exe": b"MZ-test-fixture-never-executed",
        "OneShot.exe.config": b"<configuration/>",
        "Microsoft.Web.WebView2.Core.dll": b"core",
        "Microsoft.Web.WebView2.WinForms.dll": b"forms",
        "WebView2Loader.dll": b"loader",
        "ui/index.html": b"<!doctype html><title>receiver</title>",
        "ui/app.js": b"'use strict';",
        "runtime/OneShotReceiverBackend.exe": b"backend-fixture",
        "runtime/vcruntime140.dll": b"vc-runtime-fixture",
        "runtime/vcruntime140_1.dll": b"vc-runtime-fixture",
        "runtime/vc-runtime.json": b"{}\n",
        "licenses/NOTICE.txt": b"runtime license fixture",
        "README.txt": b"receiver fixture; not a production release",
    }
    if engine == "windows-use":
        payload["runtime/worker/OneShotWindowsUseWorker.exe"] = b"worker-fixture"
        payload["runtime/worker/vcruntime140.dll"] = b"vc-runtime-fixture"
        payload["runtime/worker/vcruntime140_1.dll"] = b"vc-runtime-fixture"
        payload["runtime/worker/vc-runtime.json"] = b"{}\n"
    else:
        payload.update({"runtime/dsh/node.exe": b"node-fixture",
            "runtime/dsh/dsh_worker.mjs": b"// worker fixture",
            "runtime/dsh/runtime/package.json": b'{"name":"dsh-runtime-fixture"}'})
    for name, raw in payload.items():
        path = base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    (base / "base.json").write_bytes(json_bytes({"edition": edition, "version": "runtime-test-1",
        "capabilities": ["fs_read", "fs_write", "ask_user", "audit", "computer_ui"],
        "entry": "OneShot.exe", "runtime": {"formatVersion": 1, "engine": engine,
        "manifest": "base-manifest.json"}}))
    _seal(base)
    return base


def _draft(draft: dict, edition: str = "lite", **allow: bool) -> dict:
    value = deepcopy(draft)
    value.update(edition=edition, taskId="T-20261102-001", createdAt="2026-11-02T12:00:00+08:00")
    value["allow"] = allow
    issues, value = validate(value)
    assert not [item for item in issues if item["severity"] == "error"]
    return value


@pytest.mark.parametrize("edition", ["lite", "standard"])
def test_formal_runtime_copies_to_task_and_preserves_separate_manifest(tmp_path: Path, draft: dict, edition: str) -> None:
    base = _base(tmp_path, edition)
    info = next(item for item in bases.scan(base.parent) if item["edition"] == edition)
    assert info["ok"] and info["version"] == "runtime-test-1"
    assert info["sizeBytes"] == sum(p.stat().st_size for p in base.rglob("*") if p.is_file())
    assert set(info) == {"edition", "name", "version", "path", "sizeBytes", "ok", "capabilities"}
    snapshot = (base / "base-manifest.json").read_bytes()
    result = assemble.assemble(_draft(draft, edition, computerUse=True), base, tmp_path / "work")
    root = result["root"]
    assert (root / "base-manifest.json").read_bytes() == snapshot
    assert json.loads((root / "config/task.pack.json").read_bytes())["edition"] == edition
    assert (root / "licenses/NOTICE.txt").read_bytes() == (base / "licenses/NOTICE.txt").read_bytes()
    task_manifest = json.loads(assemble.generate_manifest(root))
    covered = {item["path"] for item in task_manifest["files"]}
    assert {"base-manifest.json", "base.json", "config/task.pack.json", "config/model.key", "ui/index.html"} <= covered


def test_extended_length_runtime_survives_copy_manifest_and_zip(tmp_path: Path, draft: dict) -> None:
    base = _base(tmp_path, "standard")
    segments = [("deep-" + str(index) + "-" + "y" * 48) for index in range(4)]
    relative = Path(*segments) / "payload.mjs"
    payload = base / relative
    io_path(payload.parent).mkdir(parents=True, exist_ok=True)
    io_path(payload).write_bytes(b"export const deep = true;\n")
    assert len(str(payload)) > 260
    _seal(base)

    result = assemble.assemble(_draft(draft, "standard"), base, tmp_path / "work")
    root = result["root"]
    assert io_path(root / relative).read_bytes() == b"export const deep = true;\n"
    covered = {item["path"] for item in json.loads(assemble.generate_manifest(root))["files"]}
    assert relative.as_posix() in covered

    archive_path = tmp_path / "task.zip"
    pack.make_zip(root, archive_path)
    with zipfile.ZipFile(archive_path) as archive:
        assert archive.read("OneShot/" + relative.as_posix()) == b"export const deep = true;\n"


@pytest.mark.parametrize("damage", ["tamper", "missing", "extra", "noncanonical", "invalid-pe",
    "engine-mismatch", "full", "unsupported-capability", "wrong-manifest-name", "runtime-null"])
def test_runtime_scan_rejects_damaged_payload_without_exposing_details(tmp_path: Path, damage: str) -> None:
    base = _base(tmp_path)
    if damage == "tamper":
        (base / "ui/app.js").write_bytes(b"tampered")
    elif damage == "missing":
        (base / "runtime/worker/OneShotWindowsUseWorker.exe").unlink()
        _seal(base)  # A self-consistent manifest still cannot omit the engine.
    elif damage == "extra":
        (base / "unlisted.txt").write_bytes(b"unexpected")
    elif damage == "noncanonical":
        with (base / "base-manifest.json").open("ab") as stream:
            stream.write(b" ")
    elif damage == "invalid-pe":
        (base / "OneShot.exe").write_bytes(b"fake non executable")
        _seal(base)
    elif damage == "full":
        full = base.with_name("full")
        base.rename(full)
        base = full
        _meta(base, edition="full")
    elif damage == "unsupported-capability":
        _meta(base, capabilities=["computer_ui", "system_write"])
    elif damage == "runtime-null":
        _meta(base, runtime=None)
    else:
        runtime = json.loads((base / "base.json").read_bytes())["runtime"]
        runtime["engine" if damage == "engine-mismatch" else "manifest"] = "dsh" if damage == "engine-mismatch" else "../outside.json"
        _meta(base, runtime=runtime)
    info = next(item for item in bases.scan(base.parent) if item["edition"] == base.name)
    assert not info["ok"] and info["version"] == "" and not info["capabilities"] and info["sizeBytes"] == 0
    assert set(info) == {"edition", "name", "version", "path", "sizeBytes", "ok", "capabilities"}
    with pytest.raises(BackendError) as caught:
        bases.verify(base, base.name)
    assert caught.value.code == "E_BASE_MISSING" and caught.value.detail == {}


@pytest.mark.parametrize("path", ["OneShot.exe.config", "Microsoft.Web.WebView2.Core.dll", "WebView2Loader.dll",
    "ui/index.html", "runtime/OneShotReceiverBackend.exe", "runtime/dsh/node.exe",
    "runtime/dsh/dsh_worker.mjs", "runtime/dsh/runtime/package.json",
    "runtime/vcruntime140.dll", "runtime/vcruntime140_1.dll", "runtime/vc-runtime.json"])
def test_standard_requires_complete_runtime_even_with_new_valid_manifest(tmp_path: Path, path: str) -> None:
    base = _base(tmp_path, "standard")
    (base / path).unlink()
    _seal(base)
    assert not next(item for item in bases.scan(base.parent) if item["edition"] == "standard")["ok"]


@pytest.mark.parametrize("path", ["runtime/worker/vcruntime140.dll", "runtime/worker/vcruntime140_1.dll",
    "runtime/worker/vc-runtime.json"])
def test_lite_worker_requires_app_local_vc_runtime(tmp_path: Path, path: str) -> None:
    base = _base(tmp_path, "lite")
    (base / path).unlink()
    _seal(base)
    assert not bases.scan(base.parent)[0]["ok"]


@pytest.mark.parametrize("reserved", ["config/task.pack.json", "config/model.key", "config/manifest.json", "pubkey.pem"])
def test_runtime_base_rejects_embedded_task_or_credentials(tmp_path: Path, reserved: str) -> None:
    base = _base(tmp_path)
    path = base / reserved
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b"unexpected-task-file")
    _seal(base)
    assert not bases.scan(base.parent)[0]["ok"]


@pytest.mark.parametrize("path", ["../outside", "ui\\app.js", "UI/app.js", "/absolute", "base-manifest.json"])
def test_runtime_manifest_rejects_unsafe_or_duplicate_names(tmp_path: Path, path: str) -> None:
    base = _base(tmp_path)
    manifest = json.loads((base / "base-manifest.json").read_bytes())
    manifest["files"].append({"path": path, "sizeBytes": 0, "sha256": "0" * 64})
    (base / "base-manifest.json").write_bytes(json_bytes(manifest))
    assert not bases.scan(base.parent)[0]["ok"]


@pytest.mark.parametrize("edition,switch,capabilities,allowed", [
    ("standard", "systemWrite", [], False), ("standard", "systemWrite", ["system_write"], True),
    ("lite", "systemWrite", ["system_write"], False),
    ("full", "irreversible", [], False), ("full", "irreversible", ["irreversible"], True),
    ("standard", "irreversible", ["irreversible"], False),
    ("lite", "computerUse", ["computer_ui"], True), ("standard", "computerUse", [], False),
])
def test_each_switch_requires_actual_capability_and_edition(draft: dict, edition: str, switch: str, capabilities: list[str], allowed: bool) -> None:
    issues = capability_issues(_draft(draft, edition, **{switch: True}), {"capabilities": capabilities})
    assert (not issues) == allowed
    if not allowed:
        assert issues[0]["field"] == "allow." + switch and issues[0]["code"] == "E_CAPABILITY"


def test_assemble_rechecks_capabilities_after_scan(tmp_path: Path, draft: dict) -> None:
    base = _base(tmp_path)
    assert bases.scan(base.parent)[0]["ok"]
    _meta(base, capabilities=["fs_read"])
    work = tmp_path / "work"
    with pytest.raises(BackendError) as caught:
        assemble.assemble(_draft(draft, computerUse=True), base, work)
    assert caught.value.code == "E_CAPABILITY" and not work.exists()


@pytest.mark.parametrize("replace_manifest", [False, True])
def test_assemble_rejects_payload_or_snapshot_change_during_copy(tmp_path: Path, draft: dict, monkeypatch: pytest.MonkeyPatch, replace_manifest: bool) -> None:
    base = _base(tmp_path)
    original_copy = assemble.copy_file
    def copy(source: Path, target: Path) -> None:
        original_copy(source, target)
        if replace_manifest and source.name == "OneShot.exe":
            _meta(base, version="different-valid-snapshot")
        elif not replace_manifest and source.relative_to(base).as_posix() == "ui/app.js":
            target.write_bytes(b"corrupted-copy")
    monkeypatch.setattr(assemble, "copy_file", copy)
    work = tmp_path / "work"
    with pytest.raises(BackendError) as caught:
        assemble.assemble(_draft(draft), base, work)
    assert caught.value.code == "E_BASE_MISSING"
    assert not (work / "OneShot/config/task.pack.json").exists()


def test_metadata_read_must_match_metadata_actually_hashed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base = _base(tmp_path)
    inventory = bases._inventory
    def replaced(directory: Path) -> dict[str, Path]:
        _meta(base, version="changed-after-metadata-read")
        return inventory(directory)
    monkeypatch.setattr(bases, "_inventory", replaced)
    with pytest.raises(BackendError) as caught:
        bases.verify(base, "lite")
    assert caught.value.code == "E_BASE_MISSING"


def test_runtime_scan_keeps_build_cancellation_semantics(tmp_path: Path) -> None:
    base = _base(tmp_path)
    event = Event()
    event.set()
    token = hooks.cancel_event.set(event)
    try:
        with pytest.raises(BackendError) as caught:
            bases.scan(base.parent)
        assert caught.value.code == "E_CANCELLED"
    finally:
        hooks.cancel_event.reset(token)


def test_legacy_test_base_without_runtime_marker_remains_compatible(api, draft: dict, tmp_path: Path) -> None:
    base = Path(api.getSettings()["data"]["basesDir"]) / "standard"
    assert bases.scan(base.parent)[1]["ok"]
    result = assemble.assemble(_draft(draft, "standard"), base, tmp_path / "legacy-work")
    assert (result["root"] / "OneShot.exe").read_bytes() == b"fake executable, never run"
