"""Base metadata criteria, settings whitelisting, vault status and startup."""
from pathlib import Path
import json

import pytest

from builder.backend import sign
from builder.backend.api import Api
from builder.backend.bases import scan
from builder.backend.common import atomic_json
from conftest import wait_done


@pytest.mark.parametrize("damage", ["directory", "metadata", "json", "field", "edition", "entry"])
def test_missing_bases(api: Api, draft: dict, damage: str) -> None:
    """Each mandated unavailable-base condition is reflected by bases and bootstrap."""
    base = Path(api.getSettings()["data"]["basesDir"]) / "standard"
    metadata = base / "base.json"
    value = json.loads(metadata.read_text(encoding="utf-8"))
    if damage == "directory":
        base.rename(base.with_name("unused"))
    elif damage == "metadata":
        metadata.unlink()
    elif damage == "json":
        metadata.write_bytes(b"invalid json")
    elif damage == "entry":
        (base / "OneShot.exe").unlink()
    else:
        if damage == "field":
            value.pop("capabilities")
        else:
            value["edition"] = "full"
        atomic_json(metadata, value)
    found = api.bases()["data"]
    selected = next(item for item in found if item["edition"] == "standard")
    assert not selected["ok"] and selected["version"] == ""
    assert selected["path"] == str(base)
    assert api.bootstrap()["error"]["code"] == "E_BASE_MISSING"
    status = wait_done(api, api.build(draft)["data"]["orderId"])
    assert status["error"]["code"] == "E_BASE_MISSING"


def test_settings_and_bootstrap(api: Api, vault: dict) -> None:
    """Settings merge model defaults, reject secrets and compute signing status."""
    assert api.bootstrap()["ok"]
    assert api.getSettings()["data"]["signKeyStatus"] == "missing"
    sign.ensure_key()
    assert len(vault["key"]) == 32
    original = sign.fingerprint()
    sign.ensure_key()
    assert sign.fingerprint() == original
    assert api.saveSettings({"defaultModel": {"model": "new"}})["ok"]
    settings = api.saveSettings({"defaultModel": {"baseUrl": "https://default.example"},
                                 "signKeyStatus": "locked"})["data"]
    assert settings["defaultModel"]["model"] == "new"
    assert settings["signKeyStatus"] == "ready"
    assert not api.saveSettings({"defaultModel": {"apiKey": "should-not-persist"}})["ok"]
    saved = (api._service.state_dir / "settings.json").read_text(encoding="utf-8")
    assert "should-not-persist" not in saved and "signKeyStatus" not in saved
    vault["key"] = b"damaged"
    assert api.getSettings()["data"]["signKeyStatus"] == "locked"


def test_api_contract(api: Api) -> None:
    """Expose only contracted public methods; unknown orders never raise to JS."""
    expected = {"bootstrap", "validate", "build", "status", "cancel", "orders", "reveal",
                "openFolder", "pickFile", "pickFolder", "bases", "refreshBases",
                "getSettings", "saveSettings", "listModels"}
    assert {name for name in dir(api) if not name.startswith("_") and callable(getattr(api, name))} == expected
    for response in (api.status("unknown"), api.cancel("unknown"), api.pickFile("invalid"),
                     api.pickFolder(), api.reveal("not-present"), api.openFolder("not-present")):
        assert not response["ok"] and set(response["error"]) == {"code", "message", "detail"}


def test_explorer_operations_require_native_shell(api: Api, tmp_path: Path, monkeypatch) -> None:
    """Even valid paths must not launch a system app from frozen Python."""
    import os
    import subprocess

    def forbidden(*args, **kwargs):
        raise AssertionError("Explorer must be opened by the native shell")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(os, "startfile", forbidden, raising=False)
    target = tmp_path / "output.zip"
    target.write_bytes(b"test")
    for response in (api.reveal(str(target)), api.openFolder(str(tmp_path))):
        assert response["ok"] is False
        assert response["error"]["code"] == "E_IO"
        assert response["error"]["detail"] == {}
