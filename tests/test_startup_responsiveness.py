"""Catalogue requests stay responsive while builds retain full verification."""
from pathlib import Path
from threading import Event

import pytest

from builder.backend import bases, sign
from builder.backend.api import Api
from builder.backend.bridge import dispatch
from conftest import wait_done
from test_runtime_bases import _base, _draft


@pytest.fixture
def runtime_api(tmp_path: Path, vault: dict):
    """Use small sealed runtime payloads, never development or user bases."""
    roots = {edition: _base(tmp_path / "runtime-fixtures", edition)
             for edition in ("lite", "standard")}
    api = Api(tmp_path / "state")
    output = tmp_path / "orders"
    assert api.saveSettings({"basesDir": str(roots["lite"].parent),
                             "outputDir": str(output)})["ok"]
    try:
        yield api, roots, output
    finally:
        api._service.builds.shutdown()


def test_catalogue_requests_do_not_enumerate_or_verify_payloads(
        runtime_api, draft: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """Opening choices and validating fields must not enter full runtime I/O."""
    api, roots, _ = runtime_api

    def forbidden(*args, **kwargs):
        raise AssertionError("Full payload verification reached the request thread")

    monkeypatch.setattr(bases, "verify", forbidden)
    monkeypatch.setattr(bases, "_inventory", forbidden)
    bootstrap = api.bootstrap()
    assert bootstrap["ok"], bootstrap
    availability = {item["edition"]: item["ok"] for item in bootstrap["data"]["bases"]}
    assert availability == {"lite": True, "standard": True, "full": False}
    listed = api.bases()
    assert listed["ok"]
    for item in listed["data"]:
        if item["edition"] in roots:
            assert item["ok"] and item["sizeBytes"] > 0
    checked = api.validate(_draft(draft, "standard"))
    assert checked["ok"]
    assert not [issue for issue in checked["data"]["issues"] if issue["severity"] == "error"]


@pytest.mark.parametrize("edition", ["lite", "standard"])
def test_catalogue_availability_cannot_authorize_tampered_build(
        runtime_api, draft: dict, vault: dict, monkeypatch: pytest.MonkeyPatch,
        edition: str) -> None:
    """A cheap catalogue is never a substitute for worker hash verification."""
    api, roots, output = runtime_api
    payload = roots[edition] / "ui/app.js"
    payload.write_bytes(b"altered after the formal manifest was sealed")
    shown = api.bootstrap()
    assert shown["ok"]
    assert next(item for item in shown["data"]["bases"] if item["edition"] == edition)["ok"]

    def no_key_for_invalid_payload():
        raise AssertionError("A tampered runtime must fail before signing-key creation")

    monkeypatch.setattr(sign, "ensure_key", no_key_for_invalid_payload)
    submitted = api.build(_draft(draft, edition))
    assert submitted["ok"], submitted
    final = wait_done(api, submitted["data"]["orderId"])
    assert final["state"] == "failed"
    assert final["error"]["code"] == "E_BASE_MISSING"
    assert final["result"] is None
    assert not list(output.rglob("*.zip"))
    assert not list(output.rglob("*.partial"))
    assert not vault


def test_strict_worker_verification_does_not_block_control_requests(
        runtime_api, draft: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """A held verification gate leaves request dispatch and cancellation usable."""
    api, _, output = runtime_api
    entered, release = Event(), Event()
    original_verify = bases.verify

    def held_verify(directory: Path, edition: str, **kwargs):
        if edition == "standard":
            entered.set()
            assert release.wait(10), "Verification test gate was not released"
        return original_verify(directory, edition, **kwargs)

    monkeypatch.setattr(bases, "verify", held_verify)
    submitted = dispatch(api, {"id": "build", "method": "build", "args": [_draft(draft, "standard")]})
    assert submitted["result"]["ok"], submitted
    order_id = submitted["result"]["data"]["orderId"]
    try:
        assert entered.wait(10), "Background strict verification did not start"
        # These follow the same dispatch entry as the serial JSONL transport.
        # No wall-clock threshold is needed: the worker remains held throughout.
        for method, args in (("getSettings", []), ("orders", [20]),
                             ("status", [order_id]), ("cancel", [order_id])):
            response = dispatch(api, {"id": method, "method": method, "args": args})
            assert response["id"] == method and response["result"]["ok"], response
            assert not release.is_set()
            if method == "status":
                assert response["result"]["data"]["stepCode"] == "validating"
            elif method == "cancel":
                assert response["result"]["data"]["cancelled"]
    finally:
        release.set()
    final = wait_done(api, order_id)
    assert final["state"] == "cancelled"
    assert final["error"]["code"] == "E_CANCELLED"
    assert not list(output.rglob("*.zip"))
