"""Ship a complete, byte-pinned Microsoft Fixed Version browser runtime.

These are the official redistributable CAB's files, not an installed Edge or
Evergreen directory. The source lock also preserves Microsoft's license and
the acquisition-time Authenticode evidence. No registry or ACL is changed here.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat

from builder.executor.filesystem import io_path


PROJECT = Path(__file__).resolve().parents[2]
VERSION = "156.0.4314.58"
ARCHITECTURE = "x64"
CAB_SHA256 = "857dcfd6f7035508a29645fa2978c3a6a841f220df77cc366d318894e19f4792"
LOCK_FILE = Path(__file__).with_name("webview2-fixed.lock.json")
LOCK_SHA256 = "a9271179e7dde005eea2fd63403242b3252adbb81be7fa232cc4f09b2642bcb8"
MANIFEST_NAME = "oneshot-webview2.json"
SOURCE_RUNTIME = PROJECT / ".runtime" / ("webview2-fixed-" + VERSION + "-x64") / "expanded" / (
    "Microsoft.WebView2.FixedVersionRuntime." + VERSION + ".x64")
_REQUIRED = frozenset({"msedgewebview2.exe", "msedge.dll", "icudtl.dat", "resources.pak",
                       "msedge_elf.dll", "show_third_party_software_licenses.bat"})
_LICENSES = frozenset({"licenses/Microsoft-WebView2-Fixed-LICENSE.txt",
                       "licenses/OneShot-WebView2-NOTICE.txt"})


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _regular(path: Path, *, directory: bool = False) -> None:
    value = path.lstat()
    if (stat.S_ISLNK(value.st_mode) or getattr(value, "st_file_attributes", 0) & 0x400
            or not (stat.S_ISDIR(value.st_mode) if directory else stat.S_ISREG(value.st_mode))):
        raise ValueError("WebView2 runtime cannot contain links, reparse points or special files")


def _name(value: object) -> str:
    if (not isinstance(value, str) or not value or "\\" in value or ":" in value
            or value.startswith("/") or str(PurePosixPath(value)) != value
            or any(part in {".", "..", ""} for part in value.split("/"))):
        raise ValueError("Unsafe WebView2 runtime manifest path")
    return value


def _lock(raw: bytes) -> dict:
    if hashlib.sha256(raw).hexdigest() != LOCK_SHA256:
        raise ValueError("WebView2 source lock differs from the pinned official inventory")
    lock = json.loads(raw)
    if (lock.get("formatVersion") != 1 or lock.get("version") != VERSION
            or lock.get("architecture") != ARCHITECTURE
            or lock.get("cab", {}).get("sha256") != CAB_SHA256
            or lock.get("cabSignature", {}).get("status") != "Valid"
            or lock.get("browserSignature", {}).get("status") != "Valid"
            or not isinstance(lock.get("files"), list)
            or not isinstance(lock.get("extraFiles"), dict)):
        raise ValueError("Invalid WebView2 runtime source identity")
    names: set[str] = set()
    folded: set[str] = set()
    for entry in lock["files"]:
        if not isinstance(entry, dict) or set(entry) != {"path", "sizeBytes", "sha256"}:
            raise ValueError("Invalid WebView2 runtime file entry")
        name = _name(entry["path"])
        if (name.casefold() in folded or name == MANIFEST_NAME
                or type(entry["sizeBytes"]) is not int or entry["sizeBytes"] < 0
                or not isinstance(entry["sha256"], str)
                or re.fullmatch("[0-9a-f]{64}", entry["sha256"]) is None):
            raise ValueError("Invalid or duplicate WebView2 runtime file entry")
        names.add(name)
        folded.add(name.casefold())
    if not _REQUIRED <= names or set(lock["extraFiles"]) != _LICENSES:
        raise ValueError("Required WebView2 browser or license files are missing")
    for name, entry in lock["extraFiles"].items():
        _name(name)
        if (name.casefold() in folded or not isinstance(entry, dict)
                or not isinstance(entry.get("text"), str)):
            raise ValueError("Invalid WebView2 distribution license entry")
        raw_text = entry["text"].encode("utf-8")
        if (len(raw_text) != entry.get("sizeBytes")
                or hashlib.sha256(raw_text).hexdigest() != entry.get("sha256")):
            raise ValueError("WebView2 distribution license failed verification")
        folded.add(name.casefold())
    return lock


def _inventory(root: Path) -> dict[str, Path]:
    _regular(root, directory=True)
    found: dict[str, Path] = {}
    folded: set[str] = set()
    def failed(error: OSError) -> None:
        raise error
    for current, directories, files in os.walk(root, followlinks=False, onerror=failed):
        for name in directories + files:
            path = Path(current) / name
            relative = _name(path.relative_to(root).as_posix())
            if relative.casefold() in folded:
                raise ValueError("Case alias in WebView2 runtime files")
            folded.add(relative.casefold())
            _regular(path, directory=name in directories)
            if name in files:
                found[relative] = path
    return found


def _verify_files(root: Path, lock: dict, *, packaged: bool) -> dict[str, Path]:
    expected = {entry["path"]: entry for entry in lock["files"]}
    if packaged:
        expected.update(lock["extraFiles"])
    found = _inventory(root)
    if set(found) != set(expected) | ({MANIFEST_NAME} if packaged else set()):
        raise ValueError("WebView2 runtime file inventory differs from the official lock")
    for name, entry in expected.items():
        path = found[name]
        if path.stat().st_size != entry["sizeBytes"] or _sha(path) != entry["sha256"]:
            raise ValueError("WebView2 runtime file failed verification: " + name)
    return found


def _result(lock: dict, raw: bytes) -> dict:
    browser = next(entry for entry in lock["files"] if entry["path"] == "msedgewebview2.exe")
    return {"version": VERSION, "architecture": ARCHITECTURE,
            "files": len(lock["files"]) + len(lock["extraFiles"]) + 1,
            "vendorFiles": len(lock["files"]),
            "sizeBytes": sum(entry["sizeBytes"] for entry in lock["files"])
                + sum(entry["sizeBytes"] for entry in lock["extraFiles"].values()) + len(raw),
            "sourceCabSha256": CAB_SHA256, "sourceUrl": lock["cab"]["sourceUrl"],
            "runtimeExecutableSha256": browser["sha256"],
            "sourceLockSha256": LOCK_SHA256, "completeVendorRuntime": True,
            "requiresInstalledWebView2": False,
            "licenseTermsRetained": True, "distributionLicenseReviewed": False}


def verify_runtime(directory: Path) -> dict:
    """Verify every byte and exact inventory of a packaged fixed runtime."""
    root = io_path(directory)
    _regular(root / MANIFEST_NAME)
    raw = (root / MANIFEST_NAME).read_bytes()
    lock = _lock(raw)
    _verify_files(root, lock, packaged=True)
    if (root / MANIFEST_NAME).read_bytes() != raw:
        raise ValueError("WebView2 runtime manifest changed during verification")
    return _result(lock, raw)


def copy_runtime(target: Path, source: Path | None = None) -> dict:
    """Copy only an untouched official fixed runtime into a new destination.

    source may point to a mirror of the pinned official CAB's expanded folder;
    it cannot be an arbitrary machine-installed runtime with a similar version.
    The source is fully verified before any destination directory is created.
    """
    destination = io_path(target)
    if destination.exists():
        raise FileExistsError("WebView2 destination already exists: " + str(target))
    raw = LOCK_FILE.read_bytes()
    lock = _lock(raw)
    origin = io_path(SOURCE_RUNTIME if source is None else source)
    found = _verify_files(origin, lock, packaged=False)
    destination.mkdir(parents=True, exist_ok=False)
    for entry in lock["files"]:
        name = entry["path"]
        output = destination.joinpath(*name.split("/"))
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(found[name], output)
    for name, entry in lock["extraFiles"].items():
        output = destination.joinpath(*name.split("/"))
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(entry["text"].encode("utf-8"))
    (destination / MANIFEST_NAME).write_bytes(raw)
    if LOCK_FILE.read_bytes() != raw:
        raise ValueError("WebView2 source lock changed during copy")
    return verify_runtime(destination)
