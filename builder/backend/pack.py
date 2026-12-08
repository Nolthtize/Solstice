"""Reproducible ZIP archives with atomic publication and payload verification."""
from pathlib import Path
import hashlib
import json
import os
import zipfile

from cryptography.hazmat.primitives.serialization import load_pem_public_key
from cryptography.exceptions import InvalidSignature

from .common import BackendError, files_under, json_bytes
from .hooks import checkpoint
from builder.executor.filesystem import io_path


def file_hash(path: Path) -> str:
    """Compute a streaming, cancellable SHA-256 digest."""
    digest = hashlib.sha256()
    with io_path(path).open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            checkpoint()
            digest.update(chunk)
    return digest.hexdigest()


def make_zip(root: Path, out_path: Path) -> dict:
    """Return zipPath/sha256/sizeBytes after deterministic atomic ZIP creation."""
    out_path = out_path.absolute()
    io_path(out_path.parent).mkdir(parents=True, exist_ok=True)
    partial = out_path.with_suffix(out_path.suffix + ".partial")
    try:
        with io_path(partial).open("wb") as stream:
            with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED,
                                 compresslevel=6, allowZip64=True) as archive:
                for path in files_under(root):
                    checkpoint()
                    info = zipfile.ZipInfo(root.name + "/" + path.relative_to(root).as_posix(),
                                           date_time=(1980, 1, 1, 0, 0, 0))
                    info.compress_type, info.create_system = zipfile.ZIP_DEFLATED, 3
                    info.external_attr = 0o100644 << 16
                    with io_path(path).open("rb") as reader, archive.open(
                            info, "w", force_zip64=True) as writer:
                        while chunk := reader.read(1024 * 1024):
                            checkpoint()
                            writer.write(chunk)
            stream.flush()
            os.fsync(stream.fileno())
        result = {"zipPath": str(out_path), "sha256": file_hash(partial),
                  "sizeBytes": io_path(partial).stat().st_size}
        checkpoint()
        os.replace(io_path(partial), io_path(out_path))
        return result
    finally:
        io_path(partial).unlink(missing_ok=True)


def verify_zip(path: Path) -> None:
    """Verify canonical manifest, Ed25519 signature, coverage and every digest."""
    checkpoint("verifying")
    with zipfile.ZipFile(path) as archive:
        prefix = "OneShot/"
        raw = archive.read(prefix + "config/manifest.json")
        manifest = json.loads(raw)
        if raw != json_bytes(manifest):
            raise BackendError("E_IO", "清单不是规范化 JSON")
        try:
            public = load_pem_public_key(archive.read(prefix + "pubkey.pem"))
            public.verify(archive.read(prefix + "config/signature.bin"), raw)
        except (InvalidSignature, ValueError, TypeError):
            raise BackendError("E_SIGN_KEY", "产物签名校验失败") from None
        expected = {prefix + x["path"] for x in manifest["files"]} | {
            prefix + "config/manifest.json", prefix + "config/signature.bin"}
        if expected != set(archive.namelist()):
            raise BackendError("E_IO", "压缩包文件与清单不一致")
        for item in manifest["files"]:
            digest, size = hashlib.sha256(), 0
            with archive.open(prefix + item["path"]) as stream:
                while chunk := stream.read(1024 * 1024):
                    checkpoint()
                    digest.update(chunk)
                    size += len(chunk)
            if digest.hexdigest() != item["sha256"] or size != item["sizeBytes"]:
                raise BackendError("E_IO", "产物校验失败", {"path": item["path"]})
