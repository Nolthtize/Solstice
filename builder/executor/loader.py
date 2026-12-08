"""Read and verify a signed, extracted task package without modifying it."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
from typing import Any, Iterable
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat, load_pem_public_key

from .errors import ExecutorError
from .filesystem import io_path


_EXCLUDED = frozenset({"config/manifest.json", "config/signature.bin"})
_DEVICES = frozenset({"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} |
                     {"COM" + str(n) for n in range(1, 10)} |
                     {"LPT" + str(n) for n in range(1, 10)} |
                     {"COM" + n for n in "¹²³"} | {"LPT" + n for n in "¹²³"})


@dataclass(frozen=True)
class LoadedTask:
    root: Path
    task: dict[str, Any]
    task_bytes: bytes
    secret: str = field(repr=False)
    capabilities: frozenset[str]
    manifest_bytes: bytes = field(default=b"", repr=False)


def _invalid(message: str, **detail: Any) -> ExecutorError:
    return ExecutorError("E_PACK_INVALID", message, detail)


def _safe_path(value: Any) -> str:
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        raise _invalid("任务包包含不安全的相对路径")
    parts = value.split("/")
    if (PurePosixPath(value).is_absolute() or any(
        not part or part in {".", ".."} or part[-1] in {".", " "} or
        any(ord(char) < 32 or char in '<>"|?*' for char in part) or
        part.split(".", 1)[0].upper() in _DEVICES for part in parts
    )):
        raise _invalid("任务包包含不安全的相对路径")
    return value


def _check_entry(path: Path) -> os.stat_result:
    info = io_path(path).lstat()
    # Junctions and any other reparse points are rejected as well as symlinks.
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise _invalid("任务包不允许符号链接或目录联接")
    if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
        raise _invalid("任务包包含非普通文件")
    return info


def _inventory(root: Path) -> dict[str, Path]:
    found: dict[str, Path] = {}
    names: set[str] = set()
    try:
        if not stat.S_ISDIR(_check_entry(root).st_mode):
            raise _invalid("任务包根路径必须是目录")
        def walk_error(error: OSError) -> None:
            raise error
        io_root = io_path(root)
        for directory, directories, files in os.walk(io_root, followlinks=False, onerror=walk_error):
            for name in directories + files:
                relative = _safe_path((Path(directory) / name).relative_to(io_root).as_posix())
                path = root.joinpath(*relative.split("/"))
                folded = relative.casefold()
                if folded in names:
                    raise _invalid("任务包存在大小写冲突的路径")
                names.add(folded)
                info = _check_entry(path)
                if stat.S_ISREG(info.st_mode):
                    found[relative] = path
    except OSError:
        raise _invalid("无法读取任务包目录") from None
    return found


def _read(path: Path, label: str, code: str = "E_PACK_INVALID") -> bytes:
    try:
        _check_entry(path)
        return io_path(path).read_bytes()
    except OSError:
        raise ExecutorError(code, "无法读取" + label) from None


def _json(raw: bytes, label: str) -> dict[str, Any]:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result
    def invalid_constant(value: str) -> None:
        raise ValueError(value)
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs,
                           parse_constant=invalid_constant)
        if not isinstance(value, dict):
            raise ValueError("object required")
        return value
    except (UnicodeError, ValueError, RecursionError):
        raise _invalid(label + "不是有效的 UTF-8 JSON 对象") from None


def _object(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _invalid(name + "必须是对象")
    return value


def _text(value: Any, name: str, *, maximum: int | None = None, empty: bool = False) -> str:
    if (not isinstance(value, str) or (not empty and not value.strip()) or
            (maximum is not None and len(value) > maximum)):
        raise _invalid(name + "不是有效文本")
    return value


def _boolean(value: Any, name: str) -> None:
    if type(value) is not bool:
        raise _invalid(name + "必须是布尔值")


def _integer(value: Any, name: str, minimum: int, maximum: int) -> None:
    if type(value) is not int or not minimum <= value <= maximum:
        raise _invalid(name + "超出允许范围")


def _validate_task(task: dict[str, Any], payload: set[str]) -> None:
    if not isinstance(task.get("taskId"), str) or not re.fullmatch(r"T-\d{8}-\d{3,}", task["taskId"]):
        raise _invalid("taskId 格式无效")
    _text(task.get("baseVersion"), "baseVersion")
    created = _text(task.get("createdAt"), "createdAt")
    try:
        if datetime.fromisoformat(created.replace("Z", "+00:00")).tzinfo is None:
            raise ValueError("timezone required")
    except ValueError:
        raise _invalid("createdAt 必须是带时区的 ISO 日期") from None
    goal = _object(task.get("goal"), "goal")
    _text(goal.get("objective"), "goal.objective", maximum=200)
    criteria = goal.get("successCriteria")
    if not isinstance(criteria, list) or not criteria:
        raise _invalid("goal.successCriteria 至少需要一条")
    for criterion in criteria:
        _text(criterion, "goal.successCriteria", maximum=100)
    if "maxRounds" in goal:
        _integer(goal.get("maxRounds"), "goal.maxRounds", 1, 1000)
    _integer(goal.get("deadlineMinutes"), "goal.deadlineMinutes", 5, 240)
    allow = _object(task.get("allow"), "allow")
    for name in ("computerUse", "irreversible", "systemWrite"):
        _boolean(allow.get(name), "allow." + name)
    model = _object(task.get("model"), "model")
    if "apiKey" in model:
        raise _invalid("model.apiKey 必须单独存放于 config/model.key")
    base_url = _text(model.get("baseUrl"), "model.baseUrl")
    try:
        parsed = urlsplit(base_url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("HTTPS URL required")
        parsed.port
    except ValueError:
        raise _invalid("model.baseUrl 必须是有效的 HTTPS 地址") from None
    _text(model.get("model"), "model.model")
    _boolean(model.get("vision"), "model.vision")
    diagnostics = _object(task.get("diagnostics"), "diagnostics")
    _boolean(diagnostics.get("enabled"), "diagnostics.enabled")
    _text(diagnostics.get("recipient"), "diagnostics.recipient", empty=not diagnostics["enabled"])
    context = _object(task.get("context"), "context")
    _text(context.get("note"), "context.note", empty=True)
    attachments = context.get("attachments")
    if not isinstance(attachments, list):
        raise _invalid("context.attachments 必须是文件名列表")
    seen: set[str] = set()
    for attachment in attachments:
        name = _safe_path(attachment)
        if "/" in name or name.casefold() in seen:
            raise _invalid("附件名必须唯一且不能包含目录")
        seen.add(name.casefold())
        if "context/" + name not in payload:
            raise ExecutorError("E_PACK_TAMPERED", "附件未包含在任务包中")


class TaskLoader:
    """Verify all payload bytes before making signed task settings available.

    Capabilities describe the running executor, never the package's base.json.
    A caller can optionally pin a trusted PEM public key. Without a pin the
    package's own key verifies integrity, as specified by docs/08.
    """

    def __init__(self, capabilities: Iterable[str] = (), edition: str | None = None,
                 trusted_public_key: bytes | None = None) -> None:
        self.capabilities = frozenset(capabilities)
        self.edition = edition
        self.trusted_public_key = trusted_public_key

    def load(self, root: Path) -> LoadedTask:
        root = Path(os.path.abspath(root))
        files = _inventory(root)
        task_raw = _read(root / "config" / "task.pack.json", "任务配置")
        task = _json(task_raw, "任务配置")
        manifest_raw = _read(root / "config" / "manifest.json", "任务清单")
        manifest = _json(manifest_raw, "任务清单")
        entries = manifest.get("files")
        if not isinstance(entries, list) or not entries:
            raise _invalid("任务清单 files 必须是非空列表")
        expected: set[str] = set()
        folded: set[str] = set()
        for entry in entries:
            if not isinstance(entry, dict):
                raise _invalid("任务清单文件项格式无效")
            name = _safe_path(entry.get("path"))
            if name in _EXCLUDED or name.casefold() in folded:
                raise _invalid("任务清单包含重复或保留路径")
            digest, size = entry.get("sha256"), entry.get("sizeBytes")
            if (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest) or
                    type(size) is not int or size < 0):
                raise _invalid("任务清单摘要或文件大小无效")
            expected.add(name)
            folded.add(name.casefold())
        if expected != set(files) - _EXCLUDED:
            raise ExecutorError("E_PACK_TAMPERED", "任务包文件与清单不一致")
        if not {"config/task.pack.json", "pubkey.pem"} <= expected:
            raise ExecutorError("E_PACK_TAMPERED", "任务清单缺少必要文件")
        verified: dict[str, bytes] = {}
        for entry in entries:
            name = entry["path"]
            digest, size = hashlib.sha256(), 0
            # These are the exact metadata bytes subsequently used by the
            # executor. Do not reopen them after verifying different bytes.
            capture = name in {"config/task.pack.json", "config/model.key", "pubkey.pem"}
            chunks: list[bytes] = []
            try:
                _check_entry(files[name])
                with io_path(files[name]).open("rb") as stream:
                    while chunk := stream.read(1024 * 1024):
                        digest.update(chunk)
                        size += len(chunk)
                        if capture:
                            chunks.append(chunk)
            except OSError:
                raise ExecutorError("E_PACK_TAMPERED", "无法校验任务包文件", {"path": name}) from None
            if size != entry["sizeBytes"] or digest.hexdigest() != entry["sha256"]:
                raise ExecutorError("E_PACK_TAMPERED", "任务包文件校验失败", {"path": name})
            if capture:
                verified[name] = b"".join(chunks)
        if verified["config/task.pack.json"] != task_raw:
            raise ExecutorError("E_PACK_TAMPERED", "校验期间任务配置发生变化")
        self._verify(verified["pubkey.pem"], _read(root / "config" / "signature.bin",
                     "任务签名", "E_PACK_UNTRUSTED"), manifest_raw)
        version = task.get("specVersion")
        if type(version) is not int:
            raise _invalid("specVersion 必须是整数")
        if version != 1:
            raise ExecutorError("E_PACK_VERSION", "不支持此任务包版本", {"specVersion": version})
        _validate_task(task, expected)
        self._check_capabilities(task)
        secret = ""
        if "config/model.key" in files:
            try:
                secret = verified["config/model.key"].decode("utf-8")
            except UnicodeError:
                raise _invalid("模型密钥不是有效 UTF-8 文本") from None
        return LoadedTask(root, task, task_raw, secret, self.capabilities, manifest_bytes=manifest_raw)

    def _verify(self, public_raw: bytes, signature: bytes, manifest_raw: bytes) -> None:
        try:
            public = load_pem_public_key(public_raw)
            if not isinstance(public, Ed25519PublicKey):
                raise ValueError("Ed25519 key required")
            if self.trusted_public_key is not None:
                trusted = load_pem_public_key(self.trusted_public_key)
                if not isinstance(trusted, Ed25519PublicKey) or public.public_bytes(
                    Encoding.Raw, PublicFormat.Raw
                ) != trusted.public_bytes(Encoding.Raw, PublicFormat.Raw):
                    raise ValueError("public key mismatch")
            public.verify(signature, manifest_raw)
        except (InvalidSignature, UnsupportedAlgorithm, ValueError, TypeError):
            raise ExecutorError("E_PACK_UNTRUSTED", "任务包签名或可信公钥校验失败") from None

    def _check_capabilities(self, task: dict[str, Any]) -> None:
        edition = task.get("edition")
        if edition not in {"lite", "standard"} or (self.edition is not None and edition != self.edition):
            raise ExecutorError("E_CAPABILITY", "当前执行器不支持此任务版本")
        allow = task["allow"]
        if allow["irreversible"]:
            raise ExecutorError("E_CAPABILITY", "执行器不支持不可逆操作")
        if allow["systemWrite"] and (edition != "standard" or "system_write" not in self.capabilities):
            raise ExecutorError("E_CAPABILITY", "当前执行器缺少 system_write 能力")
        if allow["computerUse"] and "computer_ui" not in self.capabilities:
            raise ExecutorError("E_CAPABILITY", "当前执行器缺少 computer_ui 能力")
