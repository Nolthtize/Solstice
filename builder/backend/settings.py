"""Non-secret settings persistence; signing status is always computed."""
from copy import deepcopy
from pathlib import Path
from threading import RLock

from . import sign
from .common import BackendError, PROJECT, STATE, atomic_json, read_json


class SettingsStore:
    """Persist only the writable subset of Settings."""

    def __init__(self, path: Path = STATE / "settings.json") -> None:
        """Bind a store to a JSON file without writing on construction."""
        self.path, self._lock = path, RLock()

    def get(self) -> dict:
        """Return settings merged with defaults and live credential status."""
        with self._lock:
            data = {"defaultModel": {"baseUrl": "", "model": ""}, "defaultRecipient": "",
                    "outputDir": str(PROJECT / "orders"), "basesDir": str(PROJECT / "bases")}
            saved = read_json(self.path, {})
            self._validate(saved)
            data.update(saved)
            data.update(sign.key_status())
            return deepcopy(data)

    def save(self, patch: dict) -> dict:
        """Apply a partial patch, excluding read-only signing information."""
        with self._lock:
            self._validate(patch)
            data = self.get()
            model = {**data["defaultModel"], **patch.get("defaultModel", {})}
            data.update(patch)
            data["defaultModel"] = model
            for field in ("signKeyStatus", "signKeyFingerprint"):
                data.pop(field, None)
            atomic_json(self.path, data)
            return self.get()

    @staticmethod
    def _validate(patch: dict) -> None:
        if not isinstance(patch, dict) or set(patch) - {
                "defaultModel", "defaultRecipient", "outputDir", "basesDir",
                "signKeyStatus", "signKeyFingerprint"}:
            raise BackendError("E_SCHEMA", "设置字段无效")
        for key, value in patch.items():
            if key == "defaultModel":
                if (not isinstance(value, dict) or set(value) - {"baseUrl", "model"}
                        or any(not isinstance(v, str) for v in value.values())):
                    raise BackendError("E_SCHEMA", "默认模型字段无效")
            elif not isinstance(value, str):
                raise BackendError("E_SCHEMA", "设置字段必须是字符串", {"field": key})
