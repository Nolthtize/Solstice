"""Cancellation, failure atomicity, process-wide exclusion and status latency."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
import time

import pytest

from builder.backend import assemble, engine, sign
from builder.backend.api import Api
from builder.executor.filesystem import io_path
from conftest import wait_done


def test_work_cleanup_handles_extended_length_paths(tmp_path: Path) -> None:
    work = tmp_path / "work"
    segments = [("deep-" + str(index) + "-" + "z" * 48) for index in range(4)]
    payload = work.joinpath(*segments, "payload.js")
    io_path(payload.parent).mkdir(parents=True, exist_ok=True)
    io_path(payload).write_bytes(b"cleanup fixture")
    assert len(str(payload)) > 260

    engine._remove_work_tree(work)
    assert not io_path(work).exists()


@pytest.mark.parametrize("cancel", [True, False])
def test_assembly_and_concurrent_status(api: Api, draft: dict, monkeypatch: pytest.MonkeyPatch,
                                      cancel: bool) -> None:
    """A paused real copy permits fast parallel polls, excludes builds, and cancels cleanly."""
    entered, release = Event(), Event()
    original = assemble.copy_file

    def blocked(source: Path, target: Path) -> None:
        """Pause at the first copy so concurrency checks cannot race completion."""
        entered.set()
        assert release.wait(5)
        original(source, target)

    monkeypatch.setattr(assemble, "copy_file", blocked)
    submitted = api.build(draft)
    assert submitted["ok"], submitted
    order_id = submitted["data"]["orderId"]
    try:
        assert entered.wait(5)
        other = Api(api._service.state_dir)
        assert other.build(draft)["error"]["code"] == "E_BUSY"
        started = time.perf_counter()
        with ThreadPoolExecutor(max_workers=8) as executor:
            statuses = list(executor.map(lambda _: api.status(order_id), range(64)))
        assert time.perf_counter() - started < 0.5
        assert all(x["ok"] and x["data"]["stepCode"] == "copying_base" for x in statuses)
        if cancel:
            assert api.cancel(order_id)["data"]["cancelled"]
    finally:
        release.set()
    final = wait_done(api, order_id)
    assert final["state"] == ("cancelled" if cancel else "done")
    output = Path(api.getSettings()["data"]["outputDir"])
    assert not list((output / ".work").iterdir())
    assert not list(output.rglob("*.partial"))
    if cancel:
        assert not list(output.glob("*.zip"))
        assert final["error"]["code"] == "E_CANCELLED"
    assert not api.cancel(order_id)["data"]["cancelled"]


def test_published_output_stays_done_if_cleanup_fails(api: Api, draft: dict,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    """Post-publish cleanup problems are warnings, not false build failures."""
    original = engine._remove_work_tree

    def deny_cleanup(_: Path) -> None:
        raise OSError(206, "synthetic extended-path cleanup failure")

    monkeypatch.setattr(engine, "_remove_work_tree", deny_cleanup)
    order_id = api.build(draft)["data"]["orderId"]
    status = wait_done(api, order_id)
    assert status["state"] == "done"
    assert status["error"] is None
    assert status["cleanupWarning"]["code"] == "E_IO"
    assert Path(status["result"]["zipPath"]).is_file()

    monkeypatch.setattr(engine, "_remove_work_tree", original)
    output = Path(api.getSettings()["data"]["outputDir"])
    original(output / ".work" / order_id)


def test_signing_failure(api: Api, draft: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """A signing error leaves neither ZIP nor partial nor work directory."""
    def fail(raw: bytes) -> bytes:
        """Simulate a failing vault or signing device."""
        raise RuntimeError("signing failed: " + draft["model"]["apiKey"])

    monkeypatch.setattr(sign, "sign_manifest", fail)
    order_id = api.build(draft)["data"]["orderId"]
    status = wait_done(api, order_id)
    assert status["state"] == "failed" and status["error"]["code"] == "E_SIGN_KEY"
    assert draft["model"]["apiKey"] not in str(status)
    output = Path(api.getSettings()["data"]["outputDir"])
    assert not list(output.rglob("*.zip")) and not list(output.rglob("*.partial"))
    assert not list((output / ".work").iterdir())


def test_disk_space(api: Api, draft: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """The preflight rejects insufficient free space before any signing or copy."""
    from collections import namedtuple
    from builder.backend import engine
    usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr(engine.shutil, "disk_usage", lambda _: usage(100, 99, 1))
    status = wait_done(api, api.build(draft)["data"]["orderId"])
    assert status["error"]["code"] == "E_DISK_SPACE"


def test_invalid_build(api: Api, draft: dict) -> None:
    """Worker validation reports schema errors without producing a payload."""
    draft["goal"]["objective"] = ""
    status = wait_done(api, api.build(draft)["data"]["orderId"])
    assert status["error"]["code"] == "E_SCHEMA"


def test_invalid_signature_preserves_output(api: Api, draft: dict,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """Invalid signature bytes cannot replace an already published package."""
    draft = api.validate(draft)["data"]["normalized"]
    output = Path(api.getSettings()["data"]["outputDir"])
    output.mkdir()
    existing = output / (draft["outputName"] + ".zip")
    existing.write_bytes(b"previous successful delivery")
    monkeypatch.setattr(sign, "sign_manifest", lambda _: b"invalid")
    status = wait_done(api, api.build(draft)["data"]["orderId"])
    assert status["state"] == "failed" and status["error"]["code"] == "E_SIGN_KEY"
    assert existing.read_bytes() == b"previous successful delivery"
    assert not list((output / ".work").iterdir())
