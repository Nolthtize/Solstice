"""Portable-release boundaries, persistent frozen paths, and actual-build hooks."""
import hashlib
import json
from pathlib import Path
import runpy
import sys
import zipfile

import pytest

from builder.release import build
from builder.executor.filesystem import io_path


@pytest.mark.parametrize("name", ["../user", "C:/user", "nested/name", ".hidden", "CON", "NUL.txt", "bad."])
def test_release_target_cannot_escape_dist(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValueError):
        build.reserve_output(tmp_path, name)
    assert not (tmp_path / "dist").exists()


def test_release_never_merges_existing_target_or_bases(tmp_path: Path) -> None:
    bases = tmp_path / "bases" / "standard"
    bases.mkdir(parents=True)
    original = bases / "model.key"
    original.write_bytes(b"local secret not for release")
    target, work = build.reserve_output(tmp_path, "OneShot-test")
    (target / "keep.txt").write_bytes(b"existing release")
    with pytest.raises(FileExistsError):
        build.reserve_output(tmp_path, "OneShot-test")
    assert work.is_dir() and (target / "keep.txt").read_bytes() == b"existing release"
    assert original.read_bytes() == b"local secret not for release"
    assert not (target / "bases").exists()
    assert (target / "INCOMPLETE").is_file() and not (target / "READY").exists()


def test_only_static_ui_assets_are_packaged(tmp_path: Path) -> None:
    source = tmp_path / "ui"
    source.mkdir()
    for name, raw in {"index.html": b"real UI", "app.js": b"real script", "style.css": b"style",
                      "settings.json": b"private settings", "model.key": b"secret", "debug.log": b"logs",
                      ".hidden.js": b"do not ship"}.items():
        (source / name).write_bytes(raw)
    output = tmp_path / "release-ui"
    build.copy_ui(source, output)
    assert {path.name for path in output.iterdir()} == {"index.html", "app.js", "style.css"}
    assert (output / "app.js").read_bytes() == b"real script"


def test_frozen_paths_are_beside_backend_executable_not_extraction_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    executable = tmp_path / "portable" / ".runtime" / "OneShotBackend.exe"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))
    values = runpy.run_path(str(build.PROJECT / "builder/backend/common.py"))
    assert values["PROJECT"] == tmp_path / "portable"
    assert values["STATE"] == tmp_path / "portable" / ".runtime" / "state"


def test_development_paths_are_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(sys, "frozen", raising=False)
    common = build.PROJECT / "builder/backend/common.py"
    values = runpy.run_path(str(common))
    assert values["PROJECT"] == build.PROJECT
    assert values["STATE"] == common.parent / ".state"


def test_manifest_archive_and_launcher_contain_only_release_files(tmp_path: Path) -> None:
    target, _ = build.reserve_output(tmp_path, "OneShot-test")
    (target / ".runtime").mkdir()
    (target / ".runtime" / "OneShotBackend.exe").write_bytes(b"frozen backend")
    build.write_package_docs(target)
    archive_path = build.finalize_archive(target, {"pyinstaller": "6.22.3"})
    manifest = json.loads((target / "release-manifest.json").read_bytes())
    assert manifest["containsUserState"] is False and manifest["containsBases"] is False
    entry = next(item for item in manifest["files"] if item["path"] == ".runtime/OneShotBackend.exe")
    assert entry["sha256"] == hashlib.sha256(b"frozen backend").hexdigest()
    assert entry["sizeBytes"] == len(b"frozen backend")
    assert (target / "READY").is_file() and not (target / "INCOMPLETE").exists()
    assert (target / "Solstice.exe").is_file()
    assert not (target / "OneShot.cmd").exists()
    with zipfile.ZipFile(archive_path) as archive:
        assert archive.read("OneShot-test/.runtime/OneShotBackend.exe") == b"frozen backend"
        assert "OneShot-test/READY" in archive.namelist()
        assert "OneShot-test/INCOMPLETE" not in archive.namelist()
        assert all(info.date_time == (1980, 1, 1, 0, 0, 0) for info in archive.infolist())
        assert not any(".state" in name or "model.key" in name or "bases/" in name for name in archive.namelist())
    with pytest.raises(FileExistsError):
        build.finalize_archive(target, {})
    (target / ".runtime" / "OneShotBackend.exe").write_bytes(b"tampered")
    with pytest.raises(RuntimeError, match="verification"):
        build.verify_manifest(target)


def test_staging_and_archive_preserve_extended_length_payload(tmp_path: Path) -> None:
    source, _ = build.reserve_output(tmp_path, "OneShot-source")
    segments = [("deep-" + str(index) + "-" + "x" * 48) for index in range(4)]
    relative = Path(*segments) / "payload.js"
    payload = source / relative
    io_path(payload.parent).mkdir(parents=True, exist_ok=True)
    io_path(payload).write_bytes(b"extended-length payload")
    assert len(str(payload)) > 260

    promoted = tmp_path / "promoted"
    build.promote_release_tree(source, promoted)
    assert io_path(promoted / relative).read_bytes() == b"extended-length payload"
    assert not (promoted / "INCOMPLETE").exists()

    archive_path = build.finalize_archive(source, {})
    manifest = json.loads((source / "release-manifest.json").read_bytes())
    assert relative.as_posix() in {item["path"] for item in manifest["files"]}
    with zipfile.ZipFile(archive_path) as archive:
        assert archive.read("OneShot-source/" + relative.as_posix()) == b"extended-length payload"


def test_shell_packaging_copies_only_declared_artifacts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project, target = tmp_path / "source", tmp_path / "target"
    webview, compiled = project / ".runtime" / "webview2", project / "builder" / "shell" / "bin"
    webview.mkdir(parents=True)
    compiled.mkdir(parents=True)
    compiler = tmp_path / "csc.exe"
    compiler.write_bytes(b"compiler existence fixture")
    monkeypatch.setattr(build, "CSC", compiler)
    for name in build.DLLS:
        (webview / name).write_bytes(b"dependency")
        (compiled / name).write_bytes(b"compiled dependency")
    (compiled / "OneShotShell.exe").write_bytes(b"MZ-shell")
    (compiled / "OneShotShell.exe.config").write_bytes(b"shell config")
    (compiled / "OneShotShell.log").write_bytes(b"private local log")
    build.compile_shell(project, target, prebuilt=True)
    output = target / "builder" / "shell" / "bin"
    assert {path.name for path in output.iterdir()} == {"OneShotShell.exe", "OneShotShell.exe.config", *build.DLLS}
    assert (output / "OneShotShell.exe").read_bytes() == b"MZ-shell"
