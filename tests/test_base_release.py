"""Receiver-to-base and bundled-maker release boundaries, without build tools."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import zipfile

import pytest

from builder.backend import bases
from builder.backend.common import BackendError, json_bytes
from builder.release import build, build_bases


def _receiver(tmp_path: Path, edition: str) -> Path:
    """Create a complete but never executable receiver release fixture."""
    source = tmp_path / ("receiver-" + edition)
    files = {
        "OneShot.exe": b"MZ-receiver-fixture-never-executed",
        "OneShot.exe.config": b"<configuration/>",
        "Microsoft.Web.WebView2.Core.dll": b"core-fixture",
        "Microsoft.Web.WebView2.WinForms.dll": b"forms-fixture",
        "WebView2Loader.dll": b"loader-fixture",
        "ui/index.html": b"<!doctype html><title>receiver fixture</title>",
        "ui/app.js": b"'use strict';",
        "runtime/OneShotReceiverBackend.exe": b"backend-fixture",
        "runtime/vcruntime140.dll": b"vc-runtime-fixture",
        "runtime/vcruntime140_1.dll": b"vc-runtime-fixture",
        "runtime/vc-runtime.json": b"{}\n",
        "runtime/webview2/msedgewebview2.exe": b"browser-fixture-never-executed",
        "runtime/webview2/msedge.dll": b"browser-library-fixture",
        "runtime/webview2/icudtl.dat": b"browser-data-fixture",
        "README.txt": b"receiver fixture; not a product runtime",
        "licenses/NOTICE.txt": b"upstream license bytes\r\n",
    }
    if edition == "lite":
        files["runtime/worker/OneShotWindowsUseWorker.exe"] = b"worker-fixture"
        files["runtime/worker/vcruntime140.dll"] = b"vc-runtime-fixture"
        files["runtime/worker/vcruntime140_1.dll"] = b"vc-runtime-fixture"
        files["runtime/worker/vc-runtime.json"] = b"{}\n"
    else:
        files.update({"runtime/dsh/node.exe": b"node-fixture",
            "runtime/dsh/dsh_worker.mjs": b"// worker fixture",
            "runtime/dsh/runtime/package.json": b'{"name":"runtime-fixture"}'})
    for name, raw in files.items():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    _seal_receiver(source, edition)
    return source


def _seal_receiver(source: Path, edition: str, **metadata: object) -> None:
    entries = [{"path": path.relative_to(source).as_posix(),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "sizeBytes": path.stat().st_size}
               for path in sorted(source.rglob("*"))
               if path.is_file() and path.name not in {"release-manifest.json", "READY", "INCOMPLETE"}]
    (source / "release-manifest.json").write_bytes(json_bytes({"files": entries,
        "edition": edition, "containsTaskOrUserState": False,
        "webviewRuntime": {"version": "fixture-not-a-real-browser"}, **metadata}))
    (source / "READY").write_text("fixture verified\n", encoding="ascii")


def _formal_pair(tmp_path: Path) -> Path:
    target = tmp_path / "execution-bases"
    for edition in ("lite", "standard"):
        build_bases.create_base(_receiver(tmp_path, edition), target / edition, edition)
    return target


@pytest.mark.parametrize("edition,engine", [("lite", "windows-use"), ("standard", "dsh")])
def test_receiver_release_becomes_complete_task_free_base(tmp_path: Path, edition: str, engine: str) -> None:
    source = _receiver(tmp_path, edition)
    source_manifest = (source / "release-manifest.json").read_bytes()
    target = tmp_path / "bases" / edition
    info = build_bases.create_base(source, target, edition)
    verified = bases.verify(target, edition)
    assert set(verified) == {"meta", "files", "manifest"}
    assert verified["manifest"] == (target / "base-manifest.json").read_bytes()
    metadata = verified["meta"]
    assert metadata["entry"] == "OneShot.exe" and metadata["runtime"]["engine"] == engine
    assert metadata["sourceManifestSha256"] == hashlib.sha256(source_manifest).hexdigest()
    assert info["engine"] == engine and info["edition"] == edition
    expected = ["fs_read", "fs_write", "ask_user", "audit", "computer_ui"]
    if edition == "standard":
        expected.append("system_write")
    assert metadata["capabilities"] == expected
    covered = {item["path"] for item in json.loads(verified["manifest"])["files"]}
    actual = {path.relative_to(target).as_posix() for path in target.rglob("*") if path.is_file()}
    assert covered | {"base-manifest.json"} == actual
    assert {"base.json", "README.txt", "licenses/NOTICE.txt", "ui/app.js"} <= covered
    assert not {"READY", "INCOMPLETE", "release-manifest.json", "config/task.pack.json", "config/model.key"} & actual
    assert (target / "licenses/NOTICE.txt").read_bytes() == (source / "licenses/NOTICE.txt").read_bytes()


@pytest.mark.parametrize("condition", ["tamper", "not-ready", "wrong-edition", "contains-task", "full"])
def test_bad_receiver_release_cannot_be_promoted(tmp_path: Path, condition: str) -> None:
    source = _receiver(tmp_path, "lite")
    if condition == "tamper":
        (source / "ui/app.js").write_bytes(b"changed after release")
    elif condition == "not-ready":
        (source / "READY").unlink()
    elif condition == "wrong-edition":
        _seal_receiver(source, "standard")
    elif condition == "contains-task":
        _seal_receiver(source, "lite", containsTaskOrUserState=True)
    target = tmp_path / "bases/lite"
    with pytest.raises((ValueError, RuntimeError)):
        build_bases.create_base(source, target, "full" if condition == "full" else "lite")
    assert not target.exists()


@pytest.mark.parametrize("reserved", ["config/task.pack.json", "config/model.key", "pubkey.pem"])
def test_receiver_cannot_launder_task_files_into_base(tmp_path: Path, reserved: str) -> None:
    source = _receiver(tmp_path, "lite")
    path = source / reserved
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"must not enter a task-free base")
    _seal_receiver(source, "lite")
    target = tmp_path / "bases/lite"
    with pytest.raises(BackendError) as caught:
        build_bases.create_base(source, target, "lite")
    assert caught.value.code == "E_BASE_MISSING"
    assert not (target / "READY").exists()


def test_conversion_rejects_corruption_while_copying_verified_receiver(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = _receiver(tmp_path, "lite")
    original = build_bases.shutil.copyfile
    def corrupt(src: Path, dest: Path) -> object:
        result = original(src, dest)
        if Path(src).relative_to(source).as_posix() == "ui/app.js":
            Path(dest).write_bytes(b"copy changed after source verification")
        return result
    monkeypatch.setattr(build_bases.shutil, "copyfile", corrupt)
    with pytest.raises((BackendError, ValueError, RuntimeError)):
        build_bases.create_base(source, tmp_path / "bases/lite", "lite")


def test_conversion_pins_original_receiver_manifest_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = _receiver(tmp_path, "lite")
    original = build_bases.shutil.copyfile
    def replace_inventory(src: Path, dest: Path) -> object:
        result = original(src, dest)
        if Path(src).relative_to(source).as_posix() == "ui/app.js":
            manifest = source / "release-manifest.json"
            manifest.write_bytes(manifest.read_bytes() + b" ")
        return result
    monkeypatch.setattr(build_bases.shutil, "copyfile", replace_inventory)
    with pytest.raises((BackendError, ValueError, RuntimeError)):
        build_bases.create_base(source, tmp_path / "bases/lite", "lite")


def test_bundled_release_rejects_legacy_placeholder_bases(tmp_path: Path) -> None:
    source = tmp_path / "legacy-bases"
    for edition in ("lite", "standard"):
        base = source / edition
        base.mkdir(parents=True)
        (base / "OneShot.exe").write_bytes(b"fake placeholder, never executable")
        (base / "base.json").write_bytes(json_bytes({"edition": edition, "version": "placeholder",
            "capabilities": [], "entry": "OneShot.exe"}))
    assert all(item["ok"] for item in bases.scan(source)[:2])  # Legacy backend fixture contract.
    with pytest.raises(ValueError, match="runtime|formal|manifest|verified"):
        build_bases.copy_bases(source, tmp_path / "maker/bases")


@pytest.mark.parametrize("reseal", [False, True])
def test_bundled_copy_preserves_manifest_and_rechecks_copied_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reseal: bool) -> None:
    source = _formal_pair(tmp_path)
    target = tmp_path / "maker/bases"
    copied = build_bases.copy_bases(source, target)
    assert {item["edition"] for item in copied if item["ok"]} == {"lite", "standard"}
    for edition in ("lite", "standard"):
        assert bases.verify(target / edition, edition)["manifest"] == bases.verify(source / edition, edition)["manifest"]
    # Keep the corruption hook's normal-path assertions while production uses
    # extended-length paths for the deep DSH dependency tree.
    monkeypatch.setattr(build_bases, "io_path", lambda path: Path(path))
    original = build_bases.shutil.copytree
    def corrupt(src: Path, dest: Path, *args: object, **kwargs: object) -> object:
        result = original(src, dest, *args, **kwargs)
        if Path(src) == source / "lite":
            (Path(dest) / "ui/app.js").write_bytes(b"copy corrupted")
            if reseal:
                entries = [{"path": path.relative_to(dest).as_posix(),
                    "sizeBytes": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
                    for path in sorted(Path(dest).rglob("*"))
                    if path.is_file() and path.name != "base-manifest.json"]
                (Path(dest) / "base-manifest.json").write_bytes(json_bytes({"files": entries}))
                assert bases.verify(Path(dest), "lite")["manifest"] is not None
        return result
    monkeypatch.setattr(build_bases.shutil, "copytree", corrupt)
    with pytest.raises(BackendError) as caught:
        build_bases.copy_bases(source, tmp_path / "second-maker/bases")
    assert caught.value.code == "E_BASE_MISSING"


def test_base_archive_retains_dotted_release_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lite, standard = _receiver(tmp_path, "lite"), _receiver(tmp_path, "standard")
    monkeypatch.setattr(build_bases, "PROJECT", tmp_path)
    assert build_bases.main(["--lite", str(lite), "--standard", str(standard), "--name", "bases.test"]) == 0
    archive_path = tmp_path / "dist/bases.test.zip"
    assert archive_path.is_file() and not (tmp_path / "dist/bases.zip").exists()
    with zipfile.ZipFile(archive_path) as archive:
        assert archive.testzip() is None
        assert "bases.test/lite/base-manifest.json" in archive.namelist()
        assert "bases.test/standard/base-manifest.json" in archive.namelist()
        assert all(item.date_time == (1980, 1, 1, 0, 0, 0) for item in archive.infolist())


@pytest.mark.parametrize("name", ["READY", "INCOMPLETE", "release-manifest.json"])
def test_release_manifest_covers_nested_marker_names(tmp_path: Path, name: str) -> None:
    target, _ = build.reserve_output(tmp_path, "maker-nested")
    path = target / "bases/lite/licenses" / name
    path.parent.mkdir(parents=True)
    path.write_bytes(b"nested payload; only root release markers are exempt")
    archive_path = build.finalize_archive(target, {})
    relative = path.relative_to(target).as_posix()
    manifest = json.loads((target / "release-manifest.json").read_bytes())
    assert relative in {item["path"] for item in manifest["files"]}
    with zipfile.ZipFile(archive_path) as archive:
        assert archive.read("maker-nested/" + relative) == path.read_bytes()
    path.write_bytes(b"tampered nested payload")
    with pytest.raises(RuntimeError, match="verification"):
        build.verify_manifest(target)


def test_maker_release_routes_bundled_bases_and_covers_them_in_archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = _formal_pair(tmp_path)
    nested_marker = source / "lite/licenses/INCOMPLETE"
    nested_marker.write_bytes(b"nested dependency payload; must survive staging promotion")
    manifest_path = source / "lite/base-manifest.json"
    inventory = json.loads(manifest_path.read_bytes())
    inventory["files"].append({"path": "licenses/INCOMPLETE", "sizeBytes": nested_marker.stat().st_size,
        "sha256": hashlib.sha256(nested_marker.read_bytes()).hexdigest()})
    inventory["files"].sort(key=lambda item: item["path"])
    manifest_path.write_bytes(json_bytes(inventory))
    project = tmp_path / "maker-project"
    ui = project / "builder/ui"
    shell = project / "builder/shell"
    ui.mkdir(parents=True)
    shell.mkdir(parents=True)
    (ui / "index.html").write_bytes(b"<!doctype html><title>maker fixture</title>")
    # The release builder compiles BuilderLauncher.cs with the project's DPI
    # manifest, so a synthetic maker project must provide that input too.
    (shell / "app.manifest").write_bytes(
        (Path(__file__).parents[1] / "builder/shell/app.manifest").read_bytes())
    monkeypatch.setattr(build, "PROJECT", project)
    calls = []
    def shell(_project: Path, target: Path, *, prebuilt: bool) -> None:
        compiled = target / "builder/shell/bin"
        compiled.mkdir(parents=True)
        (compiled / "OneShotShell.exe").write_bytes(b"MZ-shell-fixture")
    def freeze(_project: Path, target: Path, work: Path) -> dict:
        (target / ".runtime").mkdir()
        (target / ".runtime/OneShotBackend.exe").write_bytes(b"MZ-backend-fixture")
        return {"pyinstaller": "test-fixture"}
    def smoke(target: Path, work: Path, *, bundled_bases: bool) -> dict:
        calls.append(bundled_bases)
        assert {item["edition"] for item in bases.scan(target / "bases") if item["ok"]} == {"lite", "standard"}
        return {"passed": True, "realProcessStarted": False}
    monkeypatch.setattr(build, "compile_shell", shell)
    monkeypatch.setattr(build, "freeze_backend", freeze)
    monkeypatch.setattr(build, "smoke_backend", smoke)
    from builder.release import webview_runtime
    def browser(target: Path) -> dict:
        target.mkdir(parents=True)
        (target / "msedgewebview2.exe").write_bytes(b"browser-copy-boundary-fixture")
        return {"version": "fixture"}
    monkeypatch.setattr(webview_runtime, "copy_runtime", browser)
    assert build.main(["--name", "maker.test", "--bases-directory", str(source)]) == 0
    assert calls == [True]
    target = project / "dist/maker.test"
    build.verify_manifest(target)
    manifest = json.loads((target / "release-manifest.json").read_bytes())
    assert manifest["containsBases"] is True and manifest["containsUserState"] is False
    covered = {item["path"] for item in manifest["files"]}
    assert "bases/lite/licenses/INCOMPLETE" in covered
    with zipfile.ZipFile(project / "dist/maker.test.zip") as archive:
        assert archive.testzip() is None
        for edition in ("lite", "standard"):
            verified = bases.verify(target / "bases" / edition, edition)
            for path in verified["files"]:
                name = path.relative_to(target).as_posix()
                assert name in covered and archive.read("maker.test/" + name) == path.read_bytes()
        assert not any("/full/" in name or name.endswith("/model.key") for name in archive.namelist())
