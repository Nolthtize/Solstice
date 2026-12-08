"""Long installed payload paths retain the existing ZIP safety boundary."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
import zipfile

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from builder.executor import ExecutorError, TaskLoader
from builder.executor.filesystem import io_path
from builder.executor.package import extract_package


DEMO = Path(__file__).parent / "demo/orders/OneShot-standard-T-20261029-001.zip"
LONG_PAYLOAD = "runtime/dsh/runtime/node_modules/@scope/library/" + "segment/" * 12 + "中文.txt"


def make_long_signed_zip(path: Path) -> Path:
    """Add one tiny deep file and sign all original demo payloads afresh."""
    with zipfile.ZipFile(DEMO) as source:
        payloads = {entry.filename.removeprefix("OneShot/"): source.read(entry)
                    for entry in source.infolist() if not entry.is_dir() and
                    entry.filename not in {"OneShot/config/manifest.json", "OneShot/config/signature.bin"}}
    payloads[LONG_PAYLOAD] = "深目录仍须逐文件验签。".encode("utf-8")
    key = Ed25519PrivateKey.generate()
    payloads["pubkey.pem"] = key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    manifest = json.dumps({"files": [{"path": name, "sizeBytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest()} for name, raw in sorted(payloads.items())]},
        ensure_ascii=False, sort_keys=True).encode("utf-8")
    payloads["config/manifest.json"] = manifest
    payloads["config/signature.bin"] = key.sign(manifest)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as output:
        for name, raw in sorted(payloads.items()):
            output.writestr("OneShot/" + name, raw)
    return path


def test_extract_long_payload_returns_logical_root_and_loader_verifies(tmp_path: Path) -> None:
    source = make_long_signed_zip(tmp_path / "signed.zip")
    # A compact root plus a legitimate package-relative dependency path goes
    # beyond legacy MAX_PATH; neither the logical path nor manifest is changed.
    container = tmp_path / ("install-" + "x" * 90)
    io_path(container).mkdir()
    root = extract_package(source, container)
    payload = root / LONG_PAYLOAD
    assert len(str(payload).encode("utf-16-le")) // 2 > 260
    assert not str(root).startswith("\\\\?\\")
    assert io_path(payload).read_text(encoding="utf-8") == "深目录仍须逐文件验签。"
    loaded = TaskLoader().load(root)
    assert loaded.root == root.resolve() and loaded.task["edition"] == "standard"
    io_path(payload).write_bytes(b"tampered")
    with pytest.raises(ExecutorError) as error:
        TaskLoader().load(root)
    assert error.value.code == "E_PACK_TAMPERED"


@pytest.mark.parametrize("name", ["OneShot/../../escape", "OneShot/dir/CON", "OneShot/a/FILE", "OneShot/link"])
def test_deep_container_does_not_relax_zip_paths_aliases_or_links(tmp_path: Path, name: str) -> None:
    source = tmp_path / "unsafe.zip"
    container = tmp_path / ("deep-" + "y" * 90)
    io_path(container).mkdir()
    with zipfile.ZipFile(source, "w") as output:
        if name == "OneShot/a/FILE":
            output.writestr("OneShot/A/file", b"first")
        if name == "OneShot/link":
            entry = zipfile.ZipInfo(name)
            entry.external_attr = (stat.S_IFLNK | 0o777) << 16
            output.writestr(entry, "../../escape")
        else:
            output.writestr(name, b"invalid")
    with pytest.raises(ExecutorError) as error:
        extract_package(source, container)
    assert error.value.code == "E_PACK_INVALID"
    assert not (tmp_path / "escape").exists()
