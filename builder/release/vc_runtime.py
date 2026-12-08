"""Pinned app-local Microsoft VC++ runtime for frozen Python executables."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import time

from builder.executor.filesystem import io_path


VERSION = "14.51.36247.0"
ARCHITECTURE = "x64"
SOURCE = Path(sys.base_prefix)
SOURCE_URL = "https://www.python.org/downloads/release/python-3147/"
MANIFEST = "vc-runtime.json"
FILES = {
    "vcruntime140.dll": {
        "sizeBytes": 178616,
        "sha256": "d1f4225df2cd877dbf130d5668a021dce3f94118455ff5ec952061c30afc9ce7",
    },
    "vcruntime140_1.dll": {
        "sizeBytes": 50112,
        "sha256": "a7146c08f89fe5b04541ab507cdb59ff7b44534d4ba3c668a426c6450a03434e",
    },
}
LICENSE_NAME = "Microsoft-VC-Runtime-LICENSE.rtf"
LICENSE_SOURCE = Path(__file__).with_name("licenses") / LICENSE_NAME
LICENSE_SIZE = 9235
LICENSE_SHA256 = "8099dc3cf9502c335da829e5c755948a12e3e6de490eb492a99deb673d883d8b"


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(io_path(path)).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _plain(path: Path) -> None:
    if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
        raise ValueError("VC++ runtime paths cannot contain links: " + str(path))


def _verify_pe(path: Path, *, require_memcpy: bool) -> None:
    """Reject a wrong architecture or a runtime missing the reported entry point."""
    import pefile

    _plain(path)
    pe = pefile.PE(str(path), fast_load=True)
    try:
        if pe.FILE_HEADER.Machine != 0x8664:
            raise ValueError("VC++ runtime is not x64: " + path.name)
        if require_memcpy:
            pe.parse_data_directories(
                directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_EXPORT"]])
            exports = getattr(pe, "DIRECTORY_ENTRY_EXPORT", None)
            names = {item.name for item in exports.symbols if item.name} if exports else set()
            if b"memcpy" not in names:
                raise ValueError("Pinned vcruntime140.dll does not export memcpy")
    finally:
        pe.close()


def _source_files(source: Path | None = None) -> dict[str, Path]:
    root = Path(source if source is not None else SOURCE)
    _plain(root)
    found = {}
    for name, entry in FILES.items():
        path = root / name
        _plain(path)
        if not path.is_file() or path.stat().st_size != entry["sizeBytes"] or _sha(path) != entry["sha256"]:
            raise ValueError("Pinned Microsoft VC++ runtime file failed verification: " + name)
        _verify_pe(path, require_memcpy=name == "vcruntime140.dll")
        found[name] = path
    return found


def _manifest() -> dict:
    return {
        "formatVersion": 1,
        "product": "Microsoft Visual C++ Runtime",
        "version": VERSION,
        "architecture": ARCHITECTURE,
        "sourceUrl": SOURCE_URL,
        "source": "Microsoft-signed files bundled with the official CPython 3.14.7 Windows x64 installer",
        "files": [{"path": name, **entry} for name, entry in sorted(FILES.items())],
        "license": LICENSE_NAME,
    }


def copy_runtime(target: Path, source: Path | None = None) -> dict:
    """Install the two pinned DLLs beside an existing frozen executable."""
    found = _source_files(source)
    destination = Path(target)
    _plain(destination)
    destination.mkdir(parents=True, exist_ok=True)
    for name in (*FILES, MANIFEST):
        if (destination / name).exists():
            raise FileExistsError("VC++ runtime destination already exists: " + str(destination / name))
    for name, path in found.items():
        output = destination / name
        shutil.copyfile(io_path(path), io_path(output))
    (destination / MANIFEST).write_bytes(
        (json.dumps(_manifest(), ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    result = verify_runtime(destination)
    result["sourceDirectory"] = str(found["vcruntime140.dll"].parent)
    return result


def copy_license(target: Path) -> dict:
    """Preserve the upstream Microsoft license terms once per release."""
    _plain(LICENSE_SOURCE)
    if (not LICENSE_SOURCE.is_file() or LICENSE_SOURCE.stat().st_size != LICENSE_SIZE
            or _sha(LICENSE_SOURCE) != LICENSE_SHA256):
        raise ValueError("Pinned Microsoft VC++ runtime license failed verification")
    directory = Path(target)
    _plain(directory)
    directory.mkdir(parents=True, exist_ok=True)
    output = directory / LICENSE_NAME
    if output.exists():
        if output.stat().st_size != LICENSE_SIZE or _sha(output) != LICENSE_SHA256:
            raise ValueError("Existing Microsoft VC++ runtime license differs from the pinned terms")
    else:
        shutil.copyfile(LICENSE_SOURCE, output)
    return {"path": LICENSE_NAME, "sizeBytes": LICENSE_SIZE, "sha256": LICENSE_SHA256}


def verify_runtime(directory: Path) -> dict:
    """Verify the side-by-side runtime without rejecting neighbouring EXEs."""
    root = Path(directory)
    _plain(root)
    manifest_path = root / MANIFEST
    _plain(manifest_path)
    raw = manifest_path.read_bytes()
    manifest = json.loads(raw)
    if manifest != _manifest() or raw != (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"):
        raise ValueError("VC++ runtime manifest differs from the pinned inventory")
    for name, entry in FILES.items():
        path = root / name
        _plain(path)
        if not path.is_file() or path.stat().st_size != entry["sizeBytes"] or _sha(path) != entry["sha256"]:
            raise ValueError("Bundled VC++ runtime file failed verification: " + name)
        _verify_pe(path, require_memcpy=name == "vcruntime140.dll")
    return {
        "version": VERSION,
        "architecture": ARCHITECTURE,
        "files": len(FILES),
        "sizeBytes": sum(entry["sizeBytes"] for entry in FILES.values()) + len(raw),
        "requiresInstalledVCRuntime": False,
        "memcpyExportVerified": True,
        "sourceUrl": SOURCE_URL,
    }


def loaded_module_paths(process_id: int) -> list[str]:
    """Return loaded module paths for a live process owned by the build smoke."""
    if os.name != "nt":
        raise OSError("Loaded module inspection requires Windows")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    psapi.EnumProcessModules.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p),
        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    psapi.EnumProcessModules.restype = wintypes.BOOL
    psapi.GetModuleFileNameExW.argtypes = [wintypes.HANDLE, ctypes.c_void_p,
        wintypes.LPWSTR, wintypes.DWORD]
    psapi.GetModuleFileNameExW.restype = wintypes.DWORD
    handle = kernel32.OpenProcess(0x0400 | 0x0010, False, int(process_id))
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        needed = wintypes.DWORD()
        if not psapi.EnumProcessModules(handle, None, 0, ctypes.byref(needed)):
            raise ctypes.WinError(ctypes.get_last_error())
        count = max(1, needed.value // ctypes.sizeof(ctypes.c_void_p))
        modules = (ctypes.c_void_p * count)()
        if not psapi.EnumProcessModules(handle, modules, ctypes.sizeof(modules), ctypes.byref(needed)):
            raise ctypes.WinError(ctypes.get_last_error())
        paths = []
        for module in modules:
            buffer = ctypes.create_unicode_buffer(32768)
            length = psapi.GetModuleFileNameExW(handle, module, buffer, len(buffer))
            if length:
                paths.append(buffer.value)
        return paths
    finally:
        kernel32.CloseHandle(handle)


def process_tree_ids(root_pid: int) -> list[int]:
    """Include a onefile bootloader's child when inspecting loaded modules."""
    if os.name != "nt":
        raise OSError("Process tree inspection requires Windows")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class ProcessEntry(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snapshot == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    parents = {}
    try:
        entry = ProcessEntry()
        entry.dwSize = ctypes.sizeof(entry)
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            raise ctypes.WinError(ctypes.get_last_error())
        while True:
            parents[entry.th32ProcessID] = entry.th32ParentProcessID
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                break
    finally:
        kernel32.CloseHandle(snapshot)
    found = {int(root_pid)}
    changed = True
    while changed:
        changed = False
        for pid, parent in parents.items():
            if parent in found and pid not in found:
                found.add(pid)
                changed = True
    return sorted(found)


def verify_loaded_runtime(process_id: int, directory: Path) -> dict:
    """Prove Windows selected the app-local runtime instead of System32."""
    root = Path(directory).resolve()
    for pid in process_tree_ids(process_id):
        try:
            paths = loaded_module_paths(pid)
        except OSError:
            continue
        selected = {}
        for name in FILES:
            matches = [Path(path) for path in paths if Path(path).name.casefold() == name.casefold()]
            if len(matches) == 1 and matches[0].resolve() == (root / name).resolve():
                selected[name] = str(matches[0])
        if len(selected) == len(FILES):
            return {"processId": int(pid), "rootProcessId": int(process_id),
                    "loadedFromApplicationDirectory": True, "paths": selected}
    raise RuntimeError("No process in the owned tree loaded the bundled VC++ runtime from " + str(root))


def wait_for_loaded_runtime(process_id: int, directory: Path, timeout: float = 30.0) -> dict:
    """Wait for a onefile child to finish loading its native dependencies."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            return verify_loaded_runtime(process_id, directory)
        except (OSError, RuntimeError):
            time.sleep(0.1)
    raise TimeoutError("Timed out waiting for the bundled VC++ runtime to load")
