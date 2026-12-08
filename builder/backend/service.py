"""Application services independent of the native desktop transport."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import RLock
import hashlib

from . import bases, validate
from .common import APP_VERSION, BackendError, STATE, atomic_json, json_bytes, read_json
from .engine import BuildManager
from .orders import OrderStore
from .settings import SettingsStore

_identities_lock = RLock()


class Service:
    """Coordinate settings, stable draft identities, desktop services and builds."""

    def __init__(self, state_dir: Path = STATE) -> None:
        """Configure state stores; importing or constructing does not create keys."""
        self.state_dir = state_dir
        self.settings = SettingsStore(state_dir / "settings.json")
        self.history = OrderStore(state_dir / "orders.json")
        self.builds = BuildManager(self.history)

    def bootstrap(self) -> dict:
        """Return startup data or the required missing-base error envelope payload."""
        settings = self.settings.get()
        available = bases.scan(Path(settings["basesDir"]), metadata_only=True)
        if not any(base["ok"] for base in available):
            raise BackendError("E_BASE_MISSING", "未找到可用基座", {"bases": available})
        return {"app": {"version": APP_VERSION}, "bases": available,
                "settings": settings, "orders": self.history.list_recent()}

    def validate(self, draft: dict) -> dict:
        """Validate fields and capabilities, completing stable order metadata."""
        settings = self.settings.get()
        supplied = deepcopy(draft)
        if isinstance(supplied, dict):
            for section, defaults in (("model", settings["defaultModel"]),
                                      ("diagnostics", {"recipient": settings["defaultRecipient"]})):
                if section not in supplied or isinstance(supplied[section], dict):
                    supplied[section] = {**defaults, **supplied.get(section, {})}
        issues, normalized = validate.validate(supplied)
        if normalized:
            selected = next((base for base in bases.scan(Path(settings["basesDir"]), metadata_only=True)
                             if base["edition"] == normalized["edition"]), None)
            if selected:
                issues.extend(validate.capability_issues(normalized, selected))
            if not any(issue["severity"] == "error" for issue in issues):
                self._identity(normalized)
                normalized.setdefault("outputName", f'Solstice-{normalized["edition"]}-{normalized["taskId"]}')
                draft.update(taskId=normalized["taskId"], createdAt=normalized["createdAt"])
        return {"issues": issues, "normalized": normalized}

    def build(self, draft: dict) -> dict:
        """Normalize a draft then queue its actual build on a worker thread."""
        result = self.validate(draft)
        return self.builds.submit(result["normalized"], self.settings.get(), result["issues"])

    def bases(self) -> list[dict]:
        """Rescan the configured bases directory."""
        return bases.scan(Path(self.settings.get()["basesDir"]), metadata_only=True)

    def open_path(self, path: str, select: bool = False) -> dict:
        """Keep validation; Explorer operations belong to the native shell.

        Frozen Python changes the process DLL search directory. Never launch a
        system application from this process or change that global directory
        while a build thread may be loading its own dependencies.
        """
        if not isinstance(path, str) or not Path(path).exists():
            raise BackendError("E_IO", "路径不存在")
        raise BackendError("E_IO", "打开文件夹和选中文件需要从 Solstice 桌面界面调用")

    def pick(self, kind: str | None = None) -> dict:
        """Preserve API validation; interactive pickers belong to the native shell."""
        if kind not in (None, "image", "text", "any"):
            raise BackendError("E_SCHEMA", "未知文件类型", {"field": "kind"})
        raise BackendError("E_IO", "文件选择需要从 Solstice 桌面界面调用")

    def _identity(self, draft: dict) -> None:
        if draft.get("taskId") and draft.get("createdAt"):
            return
        with _identities_lock:
            path = self.state_dir / "identities.json"
            saved = read_json(path, {"counter": {}, "drafts": {}, "tasks": {}})
            nonsecret = deepcopy(draft)
            nonsecret["model"].pop("apiKey", None)
            digest = hashlib.sha256(json_bytes(nonsecret)).hexdigest()
            identity = saved["drafts"].get(digest)
            now = datetime.now(timezone(timedelta(hours=8)))
            if identity is None:
                day = now.strftime("%Y%m%d")
                count = saved["counter"].get(day, 0) + 1
                saved["counter"][day] = count
                task_id = draft.get("taskId") or f"T-{day}-{count:03d}"
                created = draft.get("createdAt") or saved["tasks"].get(task_id) or now.isoformat(timespec="seconds")
                identity = {"taskId": task_id, "createdAt": created}
                saved["tasks"][task_id] = created
                saved["drafts"][digest] = identity
                atomic_json(path, saved)
            for key, value in identity.items():
                draft.setdefault(key, value)
