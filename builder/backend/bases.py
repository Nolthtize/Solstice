"""Scan legacy bases and verify complete manifests for executable runtimes."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat

from .common import BackendError, EDITIONS, files_under, json_bytes, safe_name
from .hooks import checkpoint


_MANIFEST = "base-manifest.json"
_COMMON_FILES = frozenset({"OneShot.exe", "OneShot.exe.config",
    "Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll",
    "WebView2Loader.dll", "ui/index.html", "runtime/OneShotReceiverBackend.exe",
    "runtime/vcruntime140.dll", "runtime/vcruntime140_1.dll", "runtime/vc-runtime.json"})
_ENGINE_FILES = {
    "windows-use": frozenset({"runtime/worker/OneShotWindowsUseWorker.exe",
                              "runtime/worker/vcruntime140.dll", "runtime/worker/vcruntime140_1.dll",
                              "runtime/worker/vc-runtime.json"}),
    "dsh": frozenset({"runtime/dsh/node.exe", "runtime/dsh/dsh_worker.mjs",
                       "runtime/dsh/runtime/package.json"}),
}
_TASK_FILES = frozenset({"pubkey.pem", "config/task.pack.json", "config/model.key",
                          "config/manifest.json", "config/signature.bin"})
_BROWSER_FILES = frozenset({"runtime/webview2/msedgewebview2.exe",
                            "runtime/webview2/msedge.dll", "runtime/webview2/icudtl.dat"})


def _delivery(meta: dict) -> frozenset[str]:
    """New delivery bases must include the browser, never a download prompt."""
    if "delivery" not in meta:
        return frozenset()
    if meta["delivery"] != {"format": "single-exe-v1", "browserDirectory": "runtime/webview2"}:
        raise _missing()
    return _BROWSER_FILES


def _missing() -> BackendError:
    """Keep filesystem and malformed-metadata details out of scan responses."""
    return BackendError("E_BASE_MISSING", "基座缺失或损坏")


def _check_node(path: Path) -> os.stat_result:
    """Reject all reparse points, including linked base roots and data files."""
    info = os.lstat(_io_path(path))
    if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400
            or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode))):
        raise _missing()
    return info


def _relative(value: object) -> str:
    """Validate the manifest's portable POSIX relative path spelling."""
    if (not isinstance(value, str) or "\\" in value or ":" in value
            or not all(safe_name(part) for part in value.split("/"))):
        raise _missing()
    return value


def _io_path(path: Path | str) -> str:
    """Use Windows extended paths only for enumeration and file I/O."""
    value = os.path.abspath(os.fspath(path))
    if os.name != "nt" or value.startswith("\\\\?\\"):
        return value
    if value.startswith("\\\\"):
        return "\\\\?\\UNC\\" + value[2:]
    return "\\\\?\\" + value


def _logical_path(value: str) -> Path:
    if value.startswith("\\\\?\\UNC\\"):
        return Path("\\\\" + value[8:])
    if value.startswith("\\\\?\\"):
        return Path(value[4:])
    return Path(value)


def _inventory(directory: Path) -> dict[str, Path]:
    """List exact regular payload paths without following links or case aliases."""
    directory = Path(os.path.abspath(os.fspath(directory)))
    if not stat.S_ISDIR(_check_node(directory).st_mode):
        raise _missing()
    found: dict[str, Path] = {}
    folded: set[str] = set()
    def on_error(error: OSError) -> None:
        raise error
    for current, directories, files in os.walk(_io_path(directory), followlinks=False, onerror=on_error):
        checkpoint()
        for name in directories + files:
            path = _logical_path(current) / name
            relative = _relative(path.relative_to(directory).as_posix())
            if relative.casefold() in folded:
                raise _missing()
            folded.add(relative.casefold())
            if stat.S_ISREG(_check_node(path).st_mode):
                found[relative] = path
    return found


def _runtime(directory: Path, meta: dict, metadata_raw: bytes, expected_manifest: bytes | None) -> tuple[list[Path], bytes]:
    """Validate the runtime identity, complete inventory and every payload byte."""
    runtime = meta["runtime"]
    engine = "windows-use" if meta["edition"] == "lite" else "dsh" if meta["edition"] == "standard" else None
    if (not isinstance(runtime, dict) or set(runtime) != {"formatVersion", "engine", "manifest"}
            or type(runtime["formatVersion"]) is not int or runtime["formatVersion"] != 1
            or engine is None or runtime["engine"] != engine or runtime["manifest"] != _MANIFEST
            or meta.get("entry", "OneShot.exe") != "OneShot.exe" or not meta["version"]
            or "irreversible" in meta["capabilities"]
            or (meta["edition"] != "standard" and "system_write" in meta["capabilities"])):
        raise _missing()
    inventory = _inventory(directory)
    if not (_COMMON_FILES | _ENGINE_FILES[engine] | _delivery(meta) | {_MANIFEST, "base.json"}) <= inventory.keys():
        raise _missing()
    if _TASK_FILES & inventory.keys():
        raise _missing()
    with open(_io_path(inventory["OneShot.exe"]), "rb") as stream:
        if stream.read(2) != b"MZ":
            raise _missing()
    raw = Path(_io_path(inventory[_MANIFEST])).read_bytes()
    if expected_manifest is not None and raw != expected_manifest:
        raise _missing()
    manifest = json.loads(raw)
    if (not isinstance(manifest, dict) or set(manifest) != {"files"}
            or not isinstance(manifest["files"], list) or raw != json_bytes(manifest)):
        raise _missing()
    expected: dict[str, dict] = {}
    names: set[str] = set()
    for item in manifest["files"]:
        if not isinstance(item, dict) or set(item) != {"path", "sha256", "sizeBytes"}:
            raise _missing()
        name = _relative(item["path"])
        if (name == _MANIFEST or name.casefold() in names
                or not isinstance(item["sha256"], str) or re.fullmatch(r"[0-9a-f]{64}", item["sha256"]) is None
                or type(item["sizeBytes"]) is not int or item["sizeBytes"] < 0):
            raise _missing()
        names.add(name.casefold())
        expected[name] = item
    if set(expected) | {_MANIFEST} != set(inventory):
        raise _missing()
    for name, item in expected.items():
        digest, size = hashlib.sha256(), 0
        metadata = bytearray() if name == "base.json" else None
        with open(_io_path(inventory[name]), "rb") as stream:
            while chunk := stream.read(1024 * 1024):
                checkpoint()
                digest.update(chunk)
                size += len(chunk)
                if metadata is not None:
                    metadata.extend(chunk)
        if size != item["sizeBytes"] or digest.hexdigest() != item["sha256"]:
            raise _missing()
        if metadata is not None and metadata != metadata_raw:
            raise _missing()
    return [inventory[name] for name in sorted(inventory)], raw


def _metadata(directory: Path, edition: str) -> tuple[dict, bytes]:
    """Read only the small metadata and entry used by both catalogue and verify."""
    _check_node(directory)
    _check_node(directory / "base.json")
    metadata_raw = (directory / "base.json").read_bytes()
    meta = json.loads(metadata_raw.decode("utf-8"))
    entry = meta.get("entry", "OneShot.exe") if isinstance(meta, dict) else ""
    relative = PureWindowsPath(entry)
    if not (directory.is_dir() and isinstance(meta, dict)
            and all(key in meta for key in ("edition", "version", "capabilities"))
            and meta["edition"] == edition and isinstance(meta["version"], str)
            and isinstance(meta["capabilities"], list)
            and all(isinstance(x, str) for x in meta["capabilities"])
            and not relative.is_absolute() and not relative.drive and ".." not in relative.parts
            and (directory / entry).is_file()):
        raise _missing()
    return meta, metadata_raw


def verify(directory: Path, edition: str, *, expected_manifest: bytes | None = None) -> dict:
    """Return validated metadata, inventory and optional formal manifest bytes.

    expected_manifest pins a copied formal base to the source snapshot; it is
    never the task manifest generated later by the packaging pipeline.
    """
    try:
        meta, metadata_raw = _metadata(directory, edition)
        if "runtime" in meta:
            paths, raw = _runtime(directory, meta, metadata_raw, expected_manifest)
            return {"meta": meta, "files": paths, "manifest": raw}
        if expected_manifest is not None:
            raise _missing()
        return {"meta": meta, "files": files_under(directory), "manifest": None}
    except BackendError as error:
        if error.code == "E_CANCELLED":
            raise
        raise _missing() from None
    except (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError, RecursionError):
        raise _missing() from None


def _catalogue(directory: Path, edition: str) -> tuple[dict, int]:
    """Inspect availability without walking/hashing payloads on the IPC thread.

    The result is for displaying choices and preliminary field validation only.
    Builds still perform scan/verify in their cancellable background worker,
    then verify the source and copied manifest again before signing anything.
    """
    meta, metadata_raw = _metadata(directory, edition)
    entry = meta.get("entry", "OneShot.exe")
    required = {"base.json", entry}
    size = len(metadata_raw)
    if "runtime" in meta:
        runtime = meta["runtime"]
        engine = "windows-use" if edition == "lite" else "dsh" if edition == "standard" else None
        if (not isinstance(runtime, dict) or set(runtime) != {"formatVersion", "engine", "manifest"}
                or type(runtime["formatVersion"]) is not int or runtime["formatVersion"] != 1
                or engine is None or runtime["engine"] != engine or runtime["manifest"] != _MANIFEST
                or entry != "OneShot.exe" or not meta["version"]
                or "irreversible" in meta["capabilities"]
                or (meta["edition"] != "standard" and "system_write" in meta["capabilities"])):
            raise _missing()
        required |= _COMMON_FILES | _ENGINE_FILES[engine] | _delivery(meta) | {_MANIFEST}
        for reserved in _TASK_FILES:
            if (directory / reserved).exists():
                raise _missing()
    # A fixed number of paths is inspected; no runtime subtree is enumerated.
    for name in required:
        target = directory / name
        for parent in target.relative_to(directory).parents:
            _check_node(directory / parent)
        if not stat.S_ISREG(_check_node(target).st_mode):
            raise _missing()
    if "runtime" in meta:
        with (directory / entry).open("rb") as stream:
            if stream.read(2) != b"MZ":
                raise _missing()
        raw = (directory / _MANIFEST).read_bytes()
        manifest = json.loads(raw)
        if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list):
            raise _missing()
        sizes = [item.get("sizeBytes") if isinstance(item, dict) else None for item in manifest["files"]]
        if any(type(value) is not int or value < 0 for value in sizes):
            raise _missing()
        size = len(raw) + sum(sizes)
    else:
        size += (directory / entry).stat().st_size
    return meta, size


def scan(bases_dir: Path, *, metadata_only: bool = False) -> list[dict]:
    """Return all editions with unusable bases redacted to empty public fields."""
    result = []
    for edition in EDITIONS:
        directory = (bases_dir / edition).absolute()
        info = {"edition": edition, "name": edition, "version": "", "path": str(directory),
                "sizeBytes": 0, "ok": False, "capabilities": []}
        try:
            if metadata_only:
                meta, size = _catalogue(directory, edition)
            else:
                verified = verify(directory, edition)
                meta, paths = verified["meta"], verified["files"]
                size = sum(os.stat(_io_path(path)).st_size for path in paths)
            info.update(version=meta["version"], capabilities=meta["capabilities"],
                        sizeBytes=size, ok=True)
        except BackendError as error:
            if error.code == "E_CANCELLED":
                raise
        except (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError, RecursionError):
            pass
        result.append(info)
    return result
