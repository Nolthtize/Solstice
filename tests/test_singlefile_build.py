"""The maker publishes only one EXE for complete production execution bases."""
from pathlib import Path

import pytest

from builder.backend.api import Api
from builder.backend import singlefile
from builder.executor.loader import TaskLoader
from builder.executor.package import extract_package
from conftest import wait_done
from test_runtime_bases import _base, _draft, _meta


@pytest.mark.parametrize("edition", ["lite", "standard"])
def test_formal_build_is_one_exe_with_embedded_signed_task(
        tmp_path: Path, vault: dict, draft: dict, monkeypatch: pytest.MonkeyPatch, edition: str) -> None:
    base = _base(tmp_path, edition)
    browser = base / "runtime/webview2"
    browser.mkdir()
    for name in ("msedgewebview2.exe", "msedge.dll", "icudtl.dat"):
        (browser / name).write_bytes(b"browser fixture; never executed")
    _meta(base, delivery={"format": "single-exe-v1", "browserDirectory": "runtime/webview2"})
    stub = tmp_path / "launcher-fixture.exe"
    stub.write_bytes(b"MZ-envelope-test-stub-never-executed")
    monkeypatch.setattr(singlefile, "launcher_path", lambda: stub)
    api = Api(tmp_path / "state")
    output = tmp_path / "orders"
    try:
        assert api.saveSettings({"basesDir": str(base.parent), "outputDir": str(output)})["ok"]
        request = api.build(_draft(draft, edition, computerUse=True))
        status = wait_done(api, request["data"]["orderId"])
        assert status["state"] == "done", status
        result = status["result"]
        artifact = Path(result["zipPath"])
        assert artifact.suffix == ".exe" and result["artifactFormat"] == "exe"
        assert [path for path in output.iterdir() if path.is_file()] == [artifact]
        assert not list(output.rglob("*.zip")) and not list(output.rglob("*.partial"))
        assert not list((output / ".work").iterdir())
        singlefile.verify_executable(artifact)
        container = tmp_path / "inspection"
        container.mkdir()
        root = extract_package(artifact, container)
        loaded = TaskLoader(capabilities=("computer_ui",)).load(root)
        assert loaded.task["edition"] == edition
        assert (root / "runtime/webview2/msedgewebview2.exe").is_file()
    finally:
        api._service.builds.shutdown()


def test_old_formal_base_cannot_silently_ship_external_browser_dependency(
        tmp_path: Path, vault: dict, draft: dict) -> None:
    base = _base(tmp_path, "standard")
    api = Api(tmp_path / "state")
    output = tmp_path / "orders"
    try:
        api.saveSettings({"basesDir": str(base.parent), "outputDir": str(output)})
        status = wait_done(api, api.build(_draft(draft, "standard"))["data"]["orderId"])
        assert status["state"] == "failed" and status["error"]["code"] == "E_BASE_MISSING"
        assert not vault
        assert not list(output.rglob("*.exe")) and not list(output.rglob("*.zip"))
    finally:
        api._service.builds.shutdown()


def test_production_maker_rejects_legacy_zip_only_base(
        api: Api, draft: dict, vault: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    from builder.backend import engine
    monkeypatch.setattr(engine.sys, "frozen", True, raising=False)
    status = wait_done(api, api.build(draft)["data"]["orderId"])
    assert status["state"] == "failed" and status["error"]["code"] == "E_BASE_MISSING"
    assert not vault and status["result"] is None
