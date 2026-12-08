"""Runtime packaging verifies official bytes and preserves only dependency closure."""
import hashlib
import json
from pathlib import Path
import zipfile

import pytest

from builder.release import dsh_runtime as release


def put(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


@pytest.fixture
def runtime_inputs(tmp_path, monkeypatch):
    runtime = tmp_path / "source"
    primary = tmp_path / "primary"
    worker = tmp_path / "dsh_worker.mjs"
    worker.write_text("require.resolve('@deepseek-ai/cordis'); require.resolve('@deepseek-ai/dsh-sdk-protocol'); await mount('dsh-agent');", encoding="utf-8")
    put(runtime / "package.json", {"name": "source", "version": release.DSH_VERSION})
    for name, deps in (("@deepseek-ai/cordis", {}), ("@deepseek-ai/dsh-sdk-protocol", {}),
                       ("@deepseek-ai/dsh-agent", {"fixture-dependency": "1"}), ("fixture-dependency", {})):
        package = runtime / "node_modules" / name
        put(package / "package.json", {"name": name, "version": release.DSH_VERSION if name.startswith("@deepseek-ai/dsh") else "1",
            "license": "MIT", "dependencies": deps})
        (package / "index.js").write_text("export const result = true;", encoding="utf-8")
        (package / "LICENSE").write_text("retained original license", encoding="utf-8")
    put(runtime / "unrelated-user-state.json", {"never": "ship"})
    put(runtime / "desktop-runtime.json", {"platform": "win32", "arch": "x64",
        "release": {"version": release.DSH_VERSION}, "files": [{"path": path.relative_to(runtime).as_posix(),
        "bytes": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        for path in runtime.rglob("*") if path.is_file()]})
    put(primary / "runtime.json", {"node": release.NODE_VERSION, "desktopVersion": release.DSH_VERSION})
    (primary / "dependencies/node/bin").mkdir(parents=True)
    (primary / "dependencies/node/bin/node.exe").write_bytes(b"pinned fixture node")
    (primary / "dependencies/node/LICENSE").write_bytes(b"pinned fixture node license")
    for key, value in {"SOURCE_RUNTIME": runtime, "SOURCE_PRIMARY": primary, "SOURCE_WORKER": worker,
                       "RUNTIME_MANIFEST_SHA256": hashlib.sha256((runtime / "desktop-runtime.json").read_bytes()).hexdigest(),
                       "PRIMARY_MANIFEST_SHA256": hashlib.sha256((primary / "runtime.json").read_bytes()).hexdigest(),
                       "NODE_SHA256": hashlib.sha256((primary / "dependencies/node/bin/node.exe").read_bytes()).hexdigest(),
                       "NODE_LICENSE_SHA256": hashlib.sha256((primary / "dependencies/node/LICENSE").read_bytes()).hexdigest()}.items():
        monkeypatch.setattr(release, key, value)
    probes = []
    monkeypatch.setattr(release, "_probe", lambda destination, work: probes.append(destination) or {
        "passed": True, "modelCalled": False, "desktopActions": False})
    return runtime, primary, tmp_path / "target", tmp_path / "work", probes


def test_copy_closure_preserves_verified_packages_and_licenses(runtime_inputs):
    runtime, primary, target, work, probes = runtime_inputs
    result = release.copy_runtime(target, work)
    assert result["dependencyPackages"] == 4 and result["probe"]["passed"]
    assert result["trimmedByPackageClosure"] and result["auditZipBytes"] > 0
    assert result["longestRelativePathUtf16Units"] > 0
    assert result["auditExcludedPaths"] == ["licenses/provenance.json"]
    with zipfile.ZipFile(work / "dsh-runtime/selected-runtime.zip") as archive:
        assert "licenses/provenance.json" not in archive.namelist()
        assert sum(info.file_size for info in archive.infolist()) == result["auditedPayloadBytes"]
    assert (target / "node.exe").read_bytes() == (primary / "dependencies/node/bin/node.exe").read_bytes()
    assert (target / "runtime/node_modules/fixture-dependency/LICENSE").read_bytes() == (
        runtime / "node_modules/fixture-dependency/LICENSE").read_bytes()
    assert not (target / "runtime/unrelated-user-state.json").exists()
    assert probes == [target]
    assert (work / "dsh-runtime/selected-files.json").is_file()


@pytest.mark.parametrize("mutation", ["inventory", "package", "node"])
def test_tampered_packaging_inputs_are_rejected(runtime_inputs, mutation):
    runtime, primary, target, work, probes = runtime_inputs
    damaged = {"inventory": runtime / "desktop-runtime.json",
        "package": runtime / "node_modules/fixture-dependency/index.js",
        "node": primary / "dependencies/node/bin/node.exe"}[mutation]
    damaged.write_bytes(damaged.read_bytes() + b"tamper")
    with pytest.raises(ValueError, match="differs|verification"):
        release.copy_runtime(target, work)
    assert not probes


def test_unlisted_file_in_selected_package_cannot_enter_release(runtime_inputs):
    runtime, _, target, work, probes = runtime_inputs
    (runtime / "node_modules/fixture-dependency/model.key").write_bytes(b"unlisted credential")
    with pytest.raises(ValueError, match="Unlisted file"):
        release.copy_runtime(target, work)
    assert not target.exists() and not probes


def test_existing_destination_is_never_merged(runtime_inputs):
    _, _, target, work, probes = runtime_inputs
    target.mkdir()
    (target / "keep.txt").write_bytes(b"original")
    with pytest.raises(FileExistsError):
        release.copy_runtime(target, work)
    assert (target / "keep.txt").read_bytes() == b"original" and not probes


def test_runtime_package_links_are_rejected(runtime_inputs):
    runtime, _, target, work, probes = runtime_inputs
    original = runtime / "node_modules/fixture-dependency/index.js"
    try:
        original.with_name("redirect.js").symlink_to(original)
    except OSError:
        pytest.skip("Creating symlinks requires privileges on this Windows account")
    with pytest.raises(ValueError, match="links"):
        release.copy_runtime(target, work)
    assert not probes


def test_missing_required_dependency_fails_before_copy(runtime_inputs):
    runtime, _, target, work, probes = runtime_inputs
    package = runtime / "node_modules/fixture-dependency/package.json"
    package.unlink()
    with pytest.raises(ValueError, match="Required DSH dependency"):
        release.copy_runtime(target, work)
    assert not target.exists() and not probes
