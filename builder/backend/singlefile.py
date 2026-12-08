"""Deterministic single-file envelopes around the existing signed task ZIP.

The footer digest detects damaged transport. It does not establish publisher
identity; the task manifest/signature checks remain a separate required step.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import io
import os
from pathlib import Path
import struct
import sys
from typing import BinaryIO, Iterator

from .common import BackendError, PROJECT
from .hooks import checkpoint
from . import pack

MAGIC = b"ONESHOT-SFX-V1\0\0"
FOOTER = struct.Struct("<16sQQ32s")
CHUNK = 1024 * 1024


class PayloadStream(io.RawIOBase):
    """A seekable view which cannot read into the stub or envelope footer."""

    def __init__(self, source: BinaryIO, offset: int, length: int) -> None:
        super().__init__()
        self.source, self.offset, self.length, self.position = source, offset, length, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.position

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        position = offset if whence == io.SEEK_SET else (
            self.position + offset if whence == io.SEEK_CUR else
            self.length + offset if whence == io.SEEK_END else -1)
        if position < 0 or position > self.length:
            raise ValueError("Seek outside executable payload")
        self.position = position
        return position

    def read(self, size: int = -1) -> bytes:
        self._checkClosed()
        remaining = self.length - self.position
        size = remaining if size is None or size < 0 else min(size, remaining)
        self.source.seek(self.offset + self.position)
        value = self.source.read(size)
        self.position += len(value)
        return value

    def readinto(self, buffer: bytearray) -> int:
        value = self.read(len(buffer))
        buffer[:len(value)] = value
        return len(value)


def _invalid() -> BackendError:
    return BackendError("E_IO", "单文件程序缺失、损坏或校验失败")


@contextmanager
def open_payload(path: Path) -> Iterator[PayloadStream]:
    """Open and checksum the bounded embedded ZIP; never execute the file."""
    try:
        with Path(path).open("rb") as source:
            source.seek(0, io.SEEK_END)
            size = source.tell()
            if size < FOOTER.size + 3:
                raise _invalid()
            source.seek(0)
            if source.read(2) != b"MZ":
                raise _invalid()
            source.seek(-FOOTER.size, io.SEEK_END)
            magic, offset, length, expected = FOOTER.unpack(source.read(FOOTER.size))
            if (magic != MAGIC or offset < 2 or length < 1 or
                    offset + length + FOOTER.size != size):
                raise _invalid()
            payload = PayloadStream(source, offset, length)
            digest = hashlib.sha256()
            while chunk := payload.read(CHUNK):
                checkpoint()
                digest.update(chunk)
            if payload.tell() != length or digest.digest() != expected:
                raise _invalid()
            payload.seek(0)
            yield payload
    except BackendError:
        raise
    except (OSError, ValueError, struct.error) as error:
        raise _invalid() from error


def verify_executable(path: Path) -> None:
    """Check envelope then the unchanged Ed25519 signed task ZIP contract."""
    with open_payload(path) as payload:
        pack.verify_zip(payload)


def launcher_path() -> Path:
    return (Path(sys.executable).resolve().parent / "OneShotLauncher.exe"
            if getattr(sys, "frozen", False) else PROJECT / ".runtime/OneShotLauncher.exe")


def make_executable(payload_zip: Path, out_path: Path, launcher: Path | None = None) -> dict:
    """Publish an EXE atomically, with cancellation checks and no sidecar files."""
    payload_zip, out_path = Path(payload_zip), Path(out_path).absolute()
    launcher = Path(launcher) if launcher is not None else launcher_path()
    if out_path == payload_zip.absolute() or out_path == launcher.absolute():
        raise BackendError("E_IO", "单文件输出不能覆盖输入")
    try:
        with launcher.open("rb") as stub:
            if stub.read(2) != b"MZ":
                raise _invalid()
    except OSError as error:
        raise BackendError("E_BASE_MISSING", "单文件启动器缺失，请重新导入完整制作端") from error
    # Source ZIP checks still run before wrapping; final verification also
    # catches a changed ZIP or stub/payload truncation during copying.
    pack.verify_zip(payload_zip)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    partial = out_path.with_suffix(out_path.suffix + ".partial")
    try:
        with partial.open("wb") as target:
            with launcher.open("rb") as stub:
                while chunk := stub.read(CHUNK):
                    checkpoint()
                    target.write(chunk)
            offset, digest, length = target.tell(), hashlib.sha256(), 0
            with payload_zip.open("rb") as source:
                while chunk := source.read(CHUNK):
                    checkpoint()
                    target.write(chunk)
                    digest.update(chunk)
                    length += len(chunk)
            target.write(FOOTER.pack(MAGIC, offset, length, digest.digest()))
            target.flush()
            os.fsync(target.fileno())
        verify_executable(partial)
        result = {"zipPath": str(out_path), "artifactFormat": "exe",
                  "sizeBytes": partial.stat().st_size, "sha256": pack.file_hash(partial)}
        checkpoint()
        os.replace(partial, out_path)
        return result
    finally:
        partial.unlink(missing_ok=True)
