"""Independent fake bases and an in-memory vault for deterministic unit tests."""
from copy import deepcopy
from pathlib import Path
import os
import time
from collections.abc import Iterator

import pytest

from builder.backend import sign
from builder.backend.api import Api
from builder.backend.common import atomic_json
from builder.backend.engine import TERMINAL


@pytest.fixture
def vault(monkeypatch: pytest.MonkeyPatch) -> dict:
    """Replace only the OS vault boundary; exercise real Ed25519 operations."""
    memory: dict = {}
    monkeypatch.setattr(sign, "_read_secret", lambda: memory.get("key"))
    monkeypatch.setattr(sign, "_write_secret", lambda value: memory.update(key=value))
    return memory


@pytest.fixture
def draft() -> dict:
    """Return a valid draft with no generated identity yet."""
    return {"edition": "standard", "goal": {"objective": "Install an application",
            "successCriteria": ["The application opens"], "maxRounds": 20,
            "deadlineMinutes": 45}, "model": {"baseUrl": "https://example.com/v1",
            "apiKey": "sk-test-never-in-logs", "model": "test-model"},
            "diagnostics": {"enabled": True, "recipient": "test-recipient"}}


@pytest.fixture
def api(tmp_path: Path, vault: dict) -> Iterator[Api]:
    """Create a 3 MB fake base with metadata and an isolated application state."""
    base = tmp_path / "bases" / "standard"
    (base / "bases").mkdir(parents=True)
    (base / "OneShot.exe").write_bytes(b"fake executable, never run")
    (base / "bases" / "payload.bin").write_bytes(os.urandom(3 * 1024 * 1024))
    (base / "profile").mkdir()
    (base / "profile" / "default.json").write_text("{}\n", encoding="utf-8")
    atomic_json(base / "base.json", {"edition": "standard", "version": "test-1",
                "builtAt": "2026-10-29T10:00:00+08:00", "capabilities": ["shell", "fs_read"],
                "entry": "OneShot.exe"})
    result = Api(tmp_path / "state")
    assert result.saveSettings({"basesDir": str(base.parent),
                               "outputDir": str(tmp_path / "orders")})["ok"]
    yield result
    result._service.builds.shutdown()


def wait_done(api: Api, order_id: str) -> dict:
    """Wait for terminal state with a strict test timeout."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        status = api.status(order_id)
        assert status["ok"], status
        if status["data"]["state"] in TERMINAL:
            return status["data"]
        time.sleep(0.005)
    pytest.fail("Background build timed out")


def build_done(api: Api, draft: dict) -> dict:
    """Submit a draft and require a successful completed build."""
    response = api.build(deepcopy(draft))
    assert response["ok"], response
    status = wait_done(api, response["data"]["orderId"])
    assert status["state"] == "done", status
    return status
