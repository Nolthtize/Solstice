"""Copy a base snapshot and compile a Draft into signed package contents."""
from pathlib import Path
import hashlib

from . import bases
from .common import BackendError, files_under, json_bytes, safe_name
from .hooks import checkpoint
from .validate import capability_issues
from builder.executor.filesystem import io_path


def copy_file(source: Path, target: Path) -> None:
    """Copy in cancellable chunks without preserving nondeterministic metadata."""
    source_io = io_path(source)
    if source_io.is_symlink() or not source_io.is_file():
        raise BackendError("E_IO", "源文件不可读取", {"path": str(source)})
    io_path(target.parent).mkdir(parents=True, exist_ok=True)
    with source_io.open("rb") as reader, io_path(target).open("wb") as writer:
        while chunk := reader.read(1024 * 1024):
            checkpoint()
            writer.write(chunk)


def assemble(draft: dict, base_dir: Path, work_dir: Path) -> dict:
    """Assemble OneShot under work_dir and return its root and file list."""
    checkpoint("copying_base")
    verified = bases.verify(base_dir, draft["edition"])
    meta, paths, base_manifest = verified["meta"], verified["files"], verified["manifest"]
    issues = capability_issues(draft, meta)
    if issues:
        raise BackendError("E_CAPABILITY", "基座不支持任务所需能力", {"issues": issues})
    root = work_dir / "OneShot"
    root.mkdir(parents=True)
    for source in paths:
        copy_file(source, root / source.relative_to(base_dir))
    if base_manifest is not None:
        # Check the copy against the same inventory that was approved before
        # copying, rather than accepting a replacement base and new manifest.
        bases.verify(root, draft["edition"], expected_manifest=base_manifest)
    entry = meta.get("entry", "OneShot.exe")
    if entry != "OneShot.exe":
        copy_file(base_dir / entry, root / "OneShot.exe")
    checkpoint("writing_config")
    config = root / "config"
    config.mkdir(exist_ok=True)
    (root / "context").mkdir(exist_ok=True)
    attachments = draft["context"]["attachments"]
    for item in attachments:
        if not safe_name(item["name"]):
            raise BackendError("E_SCHEMA", "附件名称无效")
        copy_file(Path(item["path"]), root / "context" / item["name"])
    goal = {key: draft["goal"][key] for key in (
        "objective", "successCriteria", "deadlineMinutes")}
    if "maxRounds" in draft["goal"]:
        goal["maxRounds"] = draft["goal"]["maxRounds"]
    task = {"specVersion": 1, "taskId": draft["taskId"], "edition": draft["edition"],
            "baseVersion": meta["version"], "createdAt": draft["createdAt"],
            "goal": goal,
            "allow": {key: draft["allow"][key] for key in (
                "computerUse", "irreversible", "systemWrite")},
            "model": {key: draft["model"][key] for key in ("baseUrl", "model", "vision")},
            "diagnostics": {key: draft["diagnostics"][key] for key in ("enabled", "recipient")},
            "context": {"note": draft["context"]["note"],
                        "attachments": [item["name"] for item in attachments]}}
    (config / "task.pack.json").write_bytes(json_bytes(task))
    (config / "model.key").write_bytes(draft["model"]["apiKey"].encode("utf-8"))
    return {"root": root, "files": files_under(root)}


def generate_manifest(root: Path) -> bytes:
    """Cover every payload file, including the base, attachments and public key."""
    checkpoint("generating_manifest")
    entries = []
    for path in files_under(root):
        relative = path.relative_to(root).as_posix()
        if relative in ("config/manifest.json", "config/signature.bin"):
            continue
        digest = hashlib.sha256()
        path_io = io_path(path)
        with path_io.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                checkpoint()
                digest.update(chunk)
        entries.append({"path": relative, "sha256": digest.hexdigest(),
                        "sizeBytes": path_io.stat().st_size})
    raw = json_bytes({"files": entries})
    (root / "config" / "manifest.json").write_bytes(raw)
    return raw
