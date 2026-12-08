"""Actual Windows long-path I/O, signature verification and bounded cleanup."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import uuid
import zipfile

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from builder.executor.cleanup import CleanupManager
from builder.executor.errors import ExecutorError
from builder.executor.filesystem import io_path, logical_path
from builder.executor.loader import TaskLoader


DEMO = Path(__file__).parent / "demo/orders/OneShot-standard-T-20261029-001.zip"


def units(path: Path | str) -> int:
    return len(str(path).encode("utf-16-le")) // 2


def deep_file(root: Path, name: str) -> Path:
    path = root / "runtime/node_modules"
    while units(path / name) <= 300:
        path /= "nested-dependency-" + "x" * 20
    return path / name


def signed_package(root: Path) -> None:
    io_path(root).mkdir(parents=True)
    with zipfile.ZipFile(DEMO) as archive:
        for entry in archive.infolist():
            destination = root / entry.filename.removeprefix("OneShot/")
            if entry.is_dir():
                io_path(destination).mkdir(parents=True, exist_ok=True)
            else:
                io_path(destination.parent).mkdir(parents=True, exist_ok=True)
                io_path(destination).write_bytes(archive.read(entry))
    for name in ("first.js", "second.js"):
        path = deep_file(root, name)
        io_path(path.parent).mkdir(parents=True, exist_ok=True)
        io_path(path).write_bytes(("export const name = '" + name + "';\n").encode("ascii"))
    key = Ed25519PrivateKey.generate()
    io_path(root / "pubkey.pem").write_bytes(key.public_key().public_bytes(
        Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))
    entries = []
    native = io_path(root)
    for path in sorted(native.rglob("*")):
        name = path.relative_to(native).as_posix()
        if path.is_file() and name not in {"config/manifest.json", "config/signature.bin"}:
            raw = path.read_bytes()
            entries.append({"path": name, "sha256": hashlib.sha256(raw).hexdigest(), "sizeBytes": len(raw)})
    manifest = json.dumps({"files": entries}, sort_keys=True, ensure_ascii=False).encode("utf-8")
    io_path(root / "config/manifest.json").write_bytes(manifest)
    io_path(root / "config/signature.bin").write_bytes(key.sign(manifest))


def test_io_path_is_lexical_and_preserves_logical_spelling(tmp_path: Path) -> None:
    original = tmp_path / "not-created" / "child.txt"
    native = io_path(original)
    assert not original.parent.exists()
    assert logical_path(native) == original
    assert io_path(native) == native
    if os.name == "nt":
        assert str(native).startswith("\\\\?\\")
        assert str(io_path(Path(r"\\server\share\folder\file"))) == r"\\?\UNC\server\share\folder\file"
    else:
        assert native == original


def test_real_signed_long_payload_loads_and_owned_cleanup_preserves_report(tmp_path: Path) -> None:
    # A 160-unit run root plus UUID/work recreates work=198. If a caller gives
    # pytest a deeper root, keep testing longer paths rather than skipping.
    run = tmp_path / "runs"
    if units(run) < 160:
        run /= "r" * (159 - units(run))
    session = run / uuid.uuid4().hex
    install = session / "install"
    work = session / "work"
    io_path(install).mkdir(parents=True)
    token = CleanupManager.claim_install(install)
    root = install / "OneShot"
    signed_package(root)
    payload = deep_file(root, "first.js")
    assert units(payload) > 300
    loaded = TaskLoader().load(root)
    assert loaded.root == root.absolute()
    assert not str(loaded.root).startswith("\\\\?\\")
    assert loaded.task["taskId"] == "T-20261029-001"
    callbacks = []
    report = tmp_path / "retained-report.zip"
    manager = CleanupManager(work, report, install_dir=install, install_token=token,
                             register_exit=callbacks.append)
    manager.prepare()
    work_file = deep_file(work, "owned-result.txt")
    io_path(work_file.parent).mkdir(parents=True)
    io_path(work_file).write_bytes(b"owned output")
    with zipfile.ZipFile(io_path(report), "x") as archive:
        archive.writestr("summary.md", "retained actual ZIP")
    result = manager.finish(success=True, engine_stopped=True)
    assert result["work"] == "removed" and result["warnings"] == []
    assert result["workDirectory"] == str(work)
    assert manager.work_dir == work and manager.install_dir == install
    if units(run) == 160:
        assert units(manager.work_dir) == 198
    assert not io_path(work).exists()
    assert len(callbacks) == 1
    callbacks[0]()
    assert not io_path(install).exists()
    assert not report.with_suffix(".cleanup.json").exists()
    with zipfile.ZipFile(io_path(report)) as archive:
        assert archive.testzip() is None
        assert archive.read("summary.md") == b"retained actual ZIP"


def test_tampered_long_payload_is_rejected(tmp_path: Path) -> None:
    root = tmp_path / "OneShot"
    signed_package(root)
    path = deep_file(root, "second.js")
    io_path(path).write_bytes(b"tampered after signing")
    with pytest.raises(ExecutorError) as caught:
        TaskLoader().load(root)
    assert caught.value.code == "E_PACK_TAMPERED"
    shutil.rmtree(io_path(root))


def test_long_link_still_blocks_owned_cleanup(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    original = outside / "original.txt"
    original.write_bytes(b"preserve outside")
    manager = CleanupManager(tmp_path / "owned-work", tmp_path / "report.zip")
    manager.prepare()
    link = deep_file(manager.work_dir, "external-link")
    io_path(link.parent).mkdir(parents=True)
    try:
        io_path(link).symlink_to(outside, target_is_directory=True)
    except OSError:
        shutil.rmtree(io_path(manager.work_dir))
        pytest.skip("symbolic links unavailable to current Windows account")
    try:
        result = manager.finish(success=True, engine_stopped=True)
        assert result["work"] == "retained" and result["warnings"]
        assert original.read_bytes() == b"preserve outside"
    finally:
        io_path(link).unlink()
        shutil.rmtree(io_path(manager.work_dir))
