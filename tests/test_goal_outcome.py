"""An engine-declared blocked goal is not a successful OneShot session."""
from __future__ import annotations

from pathlib import Path

from builder.executor import Event, FakeEngine, Session
from builder.executor.package import extract_package


def test_finish_with_unmet_goal_is_reported_as_failed(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    package = extract_package(
        Path(__file__).parent / "demo/orders/OneShot-standard-T-20261029-001.zip",
        source,
    )
    engine = FakeEngine([
        Event("done", {
            "summary": "Tooling was unavailable, so the requested application was not installed.",
            "success": False,
        }),
    ])
    result = Session(
        package,
        engine,
        work_dir=tmp_path / "work",
        report_path=tmp_path / "report.zip",
    ).run()
    assert result["state"] == "failed"
    assert result["reason"] == "GOAL_NOT_MET"
    assert result["error"]["code"] == "GOAL_NOT_MET"
    assert "not installed" in result["summary"]
    assert result["cleanup"]["preserveScene"] is True
