"""Copy a verified package closure for the existing restricted DSH adapter.

No package manager, model, user profile or upstream default profile is launched.
The source inventory and bundled Node are pinned to the reviewed desktop build.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import zipfile

from builder.backend.common import BackendError, files_under
from builder.executor.filesystem import io_path
from .build import PROJECT


DSH_VERSION = "0.2.1-rc.3"
NODE_VERSION = "24.21.0"
SOURCE_RUNTIME = PROJECT / ".runtime/dsh-executor/runtime"
SOURCE_WORKER = PROJECT / "builder/executor/adapters/dsh_worker.mjs"
FROZEN_PRIMARY = PROJECT / ".runtime/dsh-executor/primary-runtime"
INSTALLED_PRIMARY = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData/Local"))) / (
    "Programs/DeepSeek Harness/resources/runtime/primary-runtime")
# Prefer the reviewed snapshot shipped in the project. Otherwise a routine DSH
# app update changes a host-only provenance file and makes an otherwise frozen
# build non-reproducible.
SOURCE_PRIMARY = Path(os.environ.get(
    "ONESHOT_DSH_PRIMARY_RUNTIME",
    str(FROZEN_PRIMARY if (FROZEN_PRIMARY / "runtime.json").is_file() else INSTALLED_PRIMARY),
))
RUNTIME_MANIFEST_SHA256 = "e3f981845c123187e46fc99019f32f23ff383b5bd79cd3d080b65f32a31ce232"
PRIMARY_MANIFEST_SHA256 = "ad225df11defe4d80ad6fcc3f32abd142730cb976e0d013010d9e3eefa697da6"
NODE_SHA256 = "ba4e6d110e8c1592a1ecd390f6b05f3da124b13871a5be62b341a07a853c6c32"
NODE_LICENSE_SHA256 = "ed34dd8e3f0a78dbaf00d0444ce8e285b015b765379c2e17880455f70370f8e9"


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _plain(path: Path, root: Path | None = None, checked: set[Path] | None = None) -> None:
    """Reject redirecting components, including source/destination ancestors."""
    for item in (path, *path.parents):
        if checked is not None and item in checked:
            break
        if item.is_symlink() or (hasattr(item, "is_junction") and item.is_junction()):
            raise ValueError("DSH runtime paths cannot contain links: " + str(item))
        if checked is not None:
            checked.add(item)
        if root is not None and item == root:
            break


def _relative(name: str) -> Path:
    if not isinstance(name, str) or "\\" in name or ":" in name:
        raise ValueError("Invalid DSH inventory path")
    path = PurePosixPath(name)
    if path.is_absolute() or not path.parts or path.as_posix() != name or any(
            part in {".", ".."} or part.endswith((".", " ")) for part in path.parts):
        raise ValueError("Invalid DSH inventory path")
    return Path(*path.parts)


def _package_name(name: str) -> bool:
    return isinstance(name, str) and bool(re.fullmatch(r"(?:@[A-Za-z0-9._-]+/)?[A-Za-z0-9._-]+", name))


def _inventory(runtime: Path) -> tuple[dict, dict[str, dict]]:
    _plain(runtime)
    path = runtime / "desktop-runtime.json"
    _plain(path, runtime)
    raw = Path(io_path(path)).read_bytes()
    if _digest(raw) != RUNTIME_MANIFEST_SHA256:
        raise ValueError("DSH source inventory differs from the reviewed build")
    manifest = json.loads(raw)
    if (manifest.get("platform") != "win32" or manifest.get("arch") != "x64" or
            manifest.get("release", {}).get("version") != DSH_VERSION):
        raise ValueError("Unsupported DSH source platform or version")
    entries = {}
    folded = set()
    for item in manifest["files"]:
        name = item["path"]
        _relative(name)
        if name.casefold() in folded or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"]):
            raise ValueError("Invalid or duplicate DSH inventory entry")
        if type(item["bytes"]) is not int or item["bytes"] < 0:
            raise ValueError("Invalid DSH inventory file length")
        entries[name] = item
        folded.add(name.casefold())
    return manifest, entries


def _read_verified(runtime: Path, path: Path, inventory: dict[str, dict]) -> bytes:
    _plain(path, runtime)
    name = path.relative_to(runtime).as_posix()
    item = inventory.get(name)
    if item is None:
        raise ValueError("Selected file is absent from the DSH source inventory: " + name)
    raw = path.read_bytes()
    if len(raw) != item["bytes"] or _digest(raw) != item["sha256"]:
        raise ValueError("DSH source file differs from its inventory: " + name)
    return raw


def _resolve(runtime: Path, anchor: Path, name: str) -> Path | None:
    if not _package_name(name):
        raise ValueError("Invalid package dependency name")
    for parent in (anchor, *anchor.parents):
        if parent != runtime and runtime not in parent.parents:
            break
        candidate = parent / "node_modules" / name
        _plain(candidate, runtime)
        if (candidate / "package.json").is_file():
            return candidate
    return None


def _roots(worker: str) -> list[str]:
    mounted = {"@deepseek-ai/" + name for name in re.findall(r"(?:mount|load)\('([^']+)'", worker)}
    direct = set(re.findall(r"require\.resolve\('(@deepseek-ai/[^']+)'\)", worker))
    roots = mounted | direct
    if not roots or not {"@deepseek-ai/dsh-sdk-protocol", "@deepseek-ai/cordis"} <= roots:
        raise ValueError("Cannot discover the restricted DSH worker dependency roots")
    if not all(_package_name(name) for name in roots):
        raise ValueError("Invalid restricted DSH worker dependency")
    return sorted(roots)


def _plan(runtime: Path, worker: str, inventory: dict[str, dict]) -> dict:
    roots = _roots(worker)
    todo = [(runtime, name, "root") for name in roots]
    packages: dict[Path, dict] = {}
    absent = []
    while todo:
        anchor, name, kind = todo.pop()
        package = _resolve(runtime, anchor, name)
        if package is None:
            if kind in {"root", "dependencies"}:
                raise ValueError("Required DSH dependency is missing: " + name)
            absent.append({"name": name, "kind": kind, "from": anchor.relative_to(runtime).as_posix()})
            continue
        if package in packages:
            continue
        metadata = json.loads(_read_verified(runtime, package / "package.json", inventory))
        if metadata.get("name") != name:
            raise ValueError("DSH package name does not match its dependency path: " + name)
        if name.startswith("@deepseek-ai/dsh") and metadata.get("version") != DSH_VERSION:
            raise ValueError("DSH package version differs from the adapter: " + name)
        packages[package] = {"name": name, "version": metadata.get("version"),
            "path": package.relative_to(runtime).as_posix(), "license": metadata.get("license")}
        optional = metadata.get("optionalDependencies", {})
        # npm optionalDependencies override dependencies with the same name.
        for field in ("dependencies", "optionalDependencies", "peerDependencies"):
            for dependency in metadata.get(field, {}):
                if field != "dependencies" or dependency not in optional:
                    todo.append((package, dependency, field))
    selected = {runtime / "package.json"}
    checked: set[Path] = set()
    for package in packages:
        try:
            package_files = files_under(package)
        except BackendError:
            raise ValueError("DSH runtime package contains links or unsafe files") from None
        for path in package_files:
            _plain(path, runtime, checked)
            selected.add(path)
    # Check the complete selected set before writing any unverified payload.
    entries = []
    for path in sorted(selected):
        name = path.relative_to(runtime).as_posix()
        item = inventory.get(name)
        if item is None:
            raise ValueError("Unlisted file inside selected DSH package: " + name)
        entries.append(item)
    return {"roots": roots, "packages": sorted(packages.values(), key=lambda item: item["path"]),
            "files": entries, "absentOptionalOrPeer": sorted(absent, key=lambda item: (item["name"], item["from"]))}


def _copy_verified(source: Path, target: Path, expected: str, size: int | None = None,
                   checked: set[Path] | None = None) -> dict:
    _plain(source, checked=checked)
    _plain(target, checked=checked)
    Path(io_path(target.parent)).mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    total = 0
    with Path(io_path(source)).open("rb") as src, Path(io_path(target)).open("xb") as dst:
        for block in iter(lambda: src.read(1024 * 1024), b""):
            digest.update(block)
            total += len(block)
            dst.write(block)
    if digest.hexdigest() != expected or (size is not None and total != size):
        raise ValueError("DSH packaging input changed or failed verification: " + str(source))
    return {"sha256": expected, "sizeBytes": total}


def _probe(destination: Path, work: Path) -> dict:
    temporary = work / "probe-temp"
    temporary.mkdir()
    # Strip model/proxy/Node hooks from the host. The explicit probe composes
    # the actual SDK but never steps or invokes a model/desktop tool.
    permitted = {"SYSTEMROOT", "WINDIR", "COMSPEC", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE"}
    environment = {key: value for key, value in os.environ.items() if key.upper() in permitted}
    environment.update({"TEMP": str(temporary), "TMP": str(temporary),
                        "HOME": str(temporary), "USERPROFILE": str(temporary),
                        "APPDATA": str(temporary), "LOCALAPPDATA": str(temporary)})
    executable = destination / "node.exe"
    version = subprocess.run([str(executable), "--version"], cwd=work, env=environment,
                             capture_output=True, text=True, encoding="utf-8", timeout=15, check=True)
    if version.stdout.strip() != "v" + NODE_VERSION:
        raise ValueError("The selected Node executable has an unexpected version")
    result = subprocess.run([str(executable), str(destination / "dsh_worker.mjs"), "--probe",
        "--runtime-root", str(destination / "runtime")], cwd=work, env=environment,
        capture_output=True, text=True, encoding="utf-8", timeout=60)
    (work / "probe-stdout.txt").write_text(result.stdout, encoding="utf-8")
    (work / "probe-stderr.txt").write_text(result.stderr, encoding="utf-8")
    if result.returncode:
        raise RuntimeError("Isolated DSH dependency probe failed; inspect " + str(work / "probe-stderr.txt"))
    probe = json.loads(result.stdout)
    if not probe.get("ok") or probe.get("version") != DSH_VERSION:
        raise ValueError("DSH dependency probe did not confirm the actual SDK")
    if probe.get("sdk", {}).get("serverInfo", {}).get("name") != "deepseek-harness-sdk-runtime":
        raise ValueError("DSH dependency probe used an unexpected SDK")
    leftovers = [path.name for path in temporary.iterdir()]
    if leftovers:
        raise RuntimeError("DSH dependency probe left temporary files")
    return {"passed": True, "nodeVersion": version.stdout.strip(), "engine": "dsh",
            "modelCalled": False, "desktopActions": False, "sdk": probe.get("sdk"),
            "packages": probe.get("packages"), "temporaryCleaned": True}


def _size_audit(destination: Path, evidence: Path) -> dict:
    # Provenance contains these measurements, so exclude it to avoid a
    # self-referential byte count and make the ZIP match the audited payload.
    excluded = {"licenses/provenance.json"}
    files = sorted(path for path in files_under(destination)
                   if path.relative_to(destination).as_posix() not in excluded)
    longest = max((path.relative_to(destination).as_posix() for path in files),
                  key=lambda name: len(name.encode("utf-16-le")) // 2)
    archive = evidence / "selected-runtime.zip"
    with zipfile.ZipFile(archive, "x", zipfile.ZIP_DEFLATED, compresslevel=6) as output:
        for path in files:
            output.write(io_path(path), path.relative_to(destination).as_posix())
    return {"auditedPayloadBytes": sum(Path(io_path(path)).stat().st_size for path in files),
            "auditZipBytes": archive.stat().st_size,
            "auditExcludedPaths": sorted(excluded),
            "longestRelativePathUtf16Units": len(longest.encode("utf-16-le")) // 2,
            "longestRelativePath": longest,
            "deepPackageCopyValidated": False}


def copy_runtime(destination: Path, work: Path) -> dict:
    """Create destination/{node.exe,dsh_worker.mjs,runtime,licenses} once.

    `work/dsh-runtime` holds the full selected-file inventory and real probe
    diagnostics. Existing targets are never merged, deleted or overwritten.
    """
    destination, work = Path(destination).absolute(), Path(work).absolute()
    runtime, primary = SOURCE_RUNTIME.absolute(), SOURCE_PRIMARY.absolute()
    for path in (destination, work, runtime, primary, SOURCE_WORKER):
        _plain(path)
    if destination.exists():
        raise FileExistsError("DSH runtime destination already exists")
    evidence = work / "dsh-runtime"
    evidence.mkdir(parents=True, exist_ok=False)
    manifest, inventory = _inventory(runtime)
    primary_path = primary / "runtime.json"
    primary_raw = primary_path.read_bytes()
    if _digest(primary_raw) != PRIMARY_MANIFEST_SHA256:
        raise ValueError("Bundled Node provenance differs from the reviewed install")
    primary_manifest = json.loads(primary_raw)
    if primary_manifest.get("node") != NODE_VERSION or primary_manifest.get("desktopVersion") != DSH_VERSION:
        raise ValueError("Bundled Node runtime version differs from DSH")
    worker_raw = SOURCE_WORKER.read_bytes()
    plan = _plan(runtime, worker_raw.decode("utf-8"), inventory)
    _json(evidence / "selected-files.json", plan["files"])
    _json(evidence / "package-closure.json", {k: v for k, v in plan.items() if k != "files"})
    destination.mkdir(parents=True, exist_ok=False)
    licenses = destination / "licenses"
    licenses.mkdir()
    files = []
    # Recheck inputs for the copy phase; within the phase, each path component
    # needs only one check. Every copied file is still independently hashed.
    checked: set[Path] = set()
    for entry in plan["files"]:
        path = _relative(entry["path"])
        target = destination / "runtime" / path
        verified = _copy_verified(runtime / path, target, entry["sha256"], entry["bytes"], checked)
        files.append({"path": target.relative_to(destination).as_posix(), **verified})
    node = _copy_verified(primary / "dependencies/node/bin/node.exe", destination / "node.exe", NODE_SHA256)
    node_license = _copy_verified(primary / "dependencies/node/LICENSE", licenses / "Node-LICENSE.txt", NODE_LICENSE_SHA256)
    (destination / "dsh_worker.mjs").write_bytes(worker_raw)
    # Preserve upstream notices in-place within every complete selected package;
    # the extra inventory makes their location inspectable without flattening.
    license_files = [entry["path"] for entry in plan["files"] if any(
        marker in Path(entry["path"]).name.lower() for marker in ("license", "licence", "notice", "copying", "copyright"))]
    _json(licenses / "package-licenses.json", {"packages": plan["packages"], "files": license_files,
        "licenseTextsPreservedInRuntime": True, "formalDistributionReviewComplete": False})
    _copy_verified(runtime / "desktop-runtime.json", licenses / "desktop-runtime.source.json",
                   RUNTIME_MANIFEST_SHA256)
    (licenses / "Node-runtime.source.json").write_bytes(primary_raw)
    probe = _probe(destination, evidence)
    _json(evidence / "probe.json", probe)
    result = {"version": DSH_VERSION, "nodeVersion": NODE_VERSION, "sourceInventorySha256": RUNTIME_MANIFEST_SHA256,
        "sourceNodeRuntimeSha256": PRIMARY_MANIFEST_SHA256, "node": node, "nodeLicense": node_license,
        "workerSha256": _digest(worker_raw), "dependencyPackages": len(plan["packages"]),
        "runtimeFiles": len(plan["files"]), "runtimeBytes": sum(item["sizeBytes"] for item in files),
        "sourceRuntimeFiles": len(inventory), "sourceRuntimeBytes": sum(item["bytes"] for item in inventory.values()),
        "trimmedByPackageClosure": True, "copiedPackageFilesUnmodified": True,
        "containsUserState": False, "nativeApprovalUi": False, "probe": probe,
        "licenseInventory": "licenses/package-licenses.json", "formalDistributionReviewComplete": False}
    result.update(_size_audit(destination, evidence))
    _json(licenses / "provenance.json", result)
    _json(evidence / "provenance.json", result)
    return result
