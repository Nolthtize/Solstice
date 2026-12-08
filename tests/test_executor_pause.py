"""Real core step boundaries, answer release, cancellation and wall-clock limits."""
from pathlib import Path
import time

import pytest

from builder.executor import FakeEngine, Session
from builder.executor.package import extract_package


DEMO = Path(__file__).parent / "demo/orders/OneShot-standard-T-20261029-001.zip"


def wait_for(predicate, timeout=4):
    limit = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < limit
        time.sleep(0.005)


@pytest.fixture
def task(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    return extract_package(DEMO, source)


def test_pause_holds_next_step_and_resume_completes(task, tmp_path):
    engine = FakeEngine(step_delay=0.01)
    holder = {}

    def on_event(event):
        if event["kind"] == "thought":
            assert holder["session"].pause()

    session = Session(task, engine, work_dir=tmp_path / "work", report_path=tmp_path / "report.zip", on_event=on_event)
    holder["session"] = session
    session.start()
    try:
        wait_for(lambda: session.status()["paused"])
        assert session.status()["rounds"] == 1
        assert session.status()["pauseRequested"]
        time.sleep(0.08)
        assert engine.evidence()["steps"] == 1
        assert session.status()["elapsedSeconds"] > 0
        assert session.resume()
        wait_for(lambda: session.status()["state"] == "waiting_user")
        session.answer("confirm", "继续")
        assert session.wait(4)["state"] == "done"
        assert not session.status()["paused"]
        assert not session.pause()
    finally:
        session.cancel()
        session.wait(4)


def test_answer_is_not_released_to_engine_while_paused(task, tmp_path):
    engine = FakeEngine()
    session = Session(task, engine, work_dir=tmp_path / "work", report_path=tmp_path / "report.zip").start()
    try:
        wait_for(lambda: session.status()["state"] == "waiting_user")
        assert session.pause()
        session.answer("confirm", "中文回答 😀")
        wait_for(lambda: session.status()["paused"])
        assert session.status()["state"] == "running"
        assert engine.evidence()["answers"] == []
        assert session.status()["rounds"] == 3
        assert session.resume()
        assert session.wait(4)["state"] == "done"
        assert engine.evidence()["answers"] == ["中文回答 😀"]
    finally:
        session.cancel()
        session.wait(4)


@pytest.mark.parametrize("timeout", [False, True])
def test_paused_session_still_obeys_cancel_and_deadline(task, tmp_path, timeout):
    clock = [0.0]
    engine = FakeEngine()
    session = Session(task, engine, work_dir=tmp_path / "work", report_path=tmp_path / "report.zip",
                      monotonic=lambda: clock[0])
    session.on_event = lambda event: session.pause() if event["kind"] == "thought" else None
    session.start()
    try:
        wait_for(lambda: session.status()["paused"])
        if timeout:
            clock[0] = 24 * 60 * 60
        else:
            assert session.cancel()
        result = session.wait(4)
        assert result["reason"] == ("TIMEOUT" if timeout else "USER_CANCELLED")
        assert result["state"] == ("failed" if timeout else "cancelled")
        assert result["rounds"] == 1
        assert result["reportError"] is None
        assert result["cleanup"]["preserveScene"]
        assert not session.status()["paused"]
    finally:
        session.cancel()
        session.wait(4)
