"""Bounded E1 cleanup; reboot scheduling is injected, never performed."""
import json
from pathlib import Path
from builder.executor.filesystem import io_path

import pytest

from builder.executor.cleanup import CleanupManager, MARKER
from builder.executor.errors import ExecutorError


def managed(tmp_path: Path, *, schedule_locked=None):
    container = tmp_path / "owned-install"
    container.mkdir()
    token = CleanupManager.claim_install(container)
    package = container / "OneShot"
    package.mkdir()
    (package / "OneShot.exe").write_bytes(b"fake executable")
    callbacks = []
    manager = CleanupManager(tmp_path / "work", tmp_path / "report.zip", install_dir=container,
                             install_token=token, register_exit=callbacks.append,
                             schedule_locked=schedule_locked)
    manager.prepare()
    (manager.work_dir / "output.txt").write_text("owned work", encoding="utf-8")
    manager.report_path.write_bytes(b"retained report")
    return manager, callbacks


def test_success_removes_work_defers_owned_install_and_preserves_report(tmp_path: Path) -> None:
    manager, callbacks = managed(tmp_path)
    result = manager.finish(success=True, engine_stopped=True)
    assert result["work"] == "removed"
    assert result["installation"] == "scheduled_after_exit"
    assert not manager.work_dir.exists()
    assert manager.install_dir.exists()
    assert len(callbacks) == 1
    assert manager.finish(True, True) == result
    assert len(callbacks) == 1
    callbacks[0]()
    assert not manager.install_dir.exists()
    assert manager.report_path.read_bytes() == b"retained report"


@pytest.mark.parametrize("success,stopped", [(False, True), (False, False), (True, False)])
def test_failure_cancel_or_live_engine_keeps_scene(tmp_path: Path, success: bool, stopped: bool) -> None:
    manager, callbacks = managed(tmp_path)
    result = manager.finish(success, stopped)
    assert result["preserveScene"]
    assert manager.work_dir.exists() and manager.install_dir.exists()
    assert callbacks == []
    assert manager.report_path.read_bytes() == b"retained report"


@pytest.mark.parametrize("root", [Path.cwd(), Path.home(), Path(Path.cwd().anchor)])
def test_protected_roots_rejected(tmp_path: Path, root: Path) -> None:
    with pytest.raises(ExecutorError) as caught:
        CleanupManager(root, tmp_path / "report.zip")
    assert caught.value.code == "E_CLEANUP"


def test_work_and_report_cannot_overlap(tmp_path: Path) -> None:
    with pytest.raises(ExecutorError, match="隔离"):
        CleanupManager(tmp_path / "work", tmp_path / "work" / "report.zip")


def test_populated_source_cannot_be_claimed_or_removed(tmp_path: Path) -> None:
    source = tmp_path / "user-package"
    source.mkdir()
    (source / "task.pack").write_bytes(b"original")
    with pytest.raises(ExecutorError, match="为空"):
        CleanupManager.claim_install(source)
    with pytest.raises(ExecutorError, match="所有权"):
        CleanupManager(tmp_path / "work", tmp_path / "report.zip", install_dir=source,
                       install_token="invented")
    assert (source / "task.pack").read_bytes() == b"original"
    assert not (source / MARKER).exists()


def test_existing_work_is_never_claimed(tmp_path: Path) -> None:
    existing = tmp_path / "work"
    existing.mkdir()
    original = existing / "user.txt"
    original.write_text("keep me", encoding="utf-8")
    manager = CleanupManager(existing, tmp_path / "report.zip")
    with pytest.raises(ExecutorError, match="新建"):
        manager.prepare()
    assert manager.finish(True, True)["work"] == "retain"
    assert original.read_text(encoding="utf-8") == "keep me"


@pytest.mark.parametrize("marker", ["broken JSON", "[]", '{"token":"other"}'])
def test_bad_owner_marker_has_stable_error(tmp_path: Path, marker: str) -> None:
    container = tmp_path / "install"
    container.mkdir()
    (container / MARKER).write_text(marker, encoding="utf-8")
    with pytest.raises(ExecutorError) as caught:
        CleanupManager(tmp_path / "work", tmp_path / "report.zip", install_dir=container,
                       install_token="expected")
    assert caught.value.code == "E_CLEANUP"


def test_changed_install_ownership_prevents_deletion_at_exit(tmp_path: Path) -> None:
    manager, callbacks = managed(tmp_path)
    manager.finish(True, True)
    (manager.install_dir / MARKER).write_text('{"token":"different"}', encoding="utf-8")
    callbacks[0]()
    assert (manager.install_dir / "OneShot" / "OneShot.exe").exists()
    fallback = json.loads(manager.report_path.with_suffix(".cleanup.json").read_text(encoding="utf-8"))
    assert fallback["reportPreserved"] == str(manager.report_path)
    assert fallback["manualCleanup"][0]["path"] == str(manager.install_dir)


def test_report_must_be_outside_owned_install(tmp_path: Path) -> None:
    container = tmp_path / "install"
    container.mkdir()
    token = CleanupManager.claim_install(container)
    with pytest.raises(ExecutorError, match="隔离"):
        CleanupManager(tmp_path / "work", container / "report.zip", install_dir=container,
                       install_token=token)


def test_locked_self_queues_children_before_parent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scheduled = []
    manager, callbacks = managed(tmp_path, schedule_locked=scheduled.append)
    locked = manager.install_dir / "OneShot" / "OneShot.exe"
    unlink = Path.unlink

    def fail_locked(path: Path, *args, **kwargs):
        if path == io_path(locked):
            raise PermissionError("simulated loaded executable")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_locked)
    manager.finish(True, True)
    callbacks[0]()
    assert scheduled == [locked, locked.parent, manager.install_dir]
    assert manager.report_path.read_bytes() == b"retained report"
    assert not manager.report_path.with_suffix(".cleanup.json").exists()


def test_deferred_permission_failure_writes_manual_cleanup_sidecar(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def denied(path: Path):
        raise PermissionError("simulated registry permission denied")

    manager, callbacks = managed(tmp_path, schedule_locked=denied)
    locked = manager.install_dir / "OneShot" / "OneShot.exe"
    unlink = Path.unlink

    def fail_locked(path: Path, *args, **kwargs):
        if path == io_path(locked):
            raise PermissionError("simulated loaded executable")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_locked)
    manager.finish(True, True)
    callbacks[0]()
    sidecar = json.loads(manager.report_path.with_suffix(".cleanup.json").read_text(encoding="utf-8"))
    assert [item["path"] for item in sidecar["manualCleanup"]] == [str(locked), str(locked.parent), str(manager.install_dir)]
    assert manager.report_path.read_bytes() == b"retained report"


def test_symlink_ancestor_and_work_contents_are_not_followed(tmp_path: Path) -> None:
    target = tmp_path / "outside"
    target.mkdir()
    original = target / "original.txt"
    original.write_text("keep me", encoding="utf-8")
    link = tmp_path / "link"
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links unavailable to current Windows account")
    with pytest.raises(ExecutorError, match="链接"):
        CleanupManager(link / "work", tmp_path / "report.zip")
    manager = CleanupManager(tmp_path / "work", tmp_path / "report.zip")
    manager.prepare()
    (manager.work_dir / "linked").symlink_to(target, target_is_directory=True)
    result = manager.finish(True, True)
    assert result["work"] == "retained"
    assert original.read_text(encoding="utf-8") == "keep me"


def test_registration_failure_does_not_abort_finished_session(tmp_path: Path) -> None:
    manager, _ = managed(tmp_path)

    def fail(callback):
        raise RuntimeError("exit registration unavailable")

    manager.register_exit = fail
    result = manager.finish(True, True)
    assert result["work"] == "removed" and result["installation"] == "retained"
    assert result["warnings"]
    assert manager.install_dir.exists()


def test_work_cleanup_failure_keeps_report_and_returns_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manager, callbacks = managed(tmp_path)

    def denied(path):
        raise PermissionError("simulated protected work file")

    monkeypatch.setattr("builder.executor.cleanup.shutil.rmtree", denied)
    result = manager.finish(True, True)
    assert result["work"] == "retained" and result["warnings"]
    assert manager.work_dir.exists()
    assert len(callbacks) == 1
    assert manager.report_path.read_bytes() == b"retained report"


def test_replaced_work_directory_is_not_deleted(tmp_path: Path) -> None:
    manager, _ = managed(tmp_path)
    manager.work_dir.rename(tmp_path / "original-work")
    manager.work_dir.mkdir()
    replacement = manager.work_dir / "unrelated.txt"
    replacement.write_bytes(b"unrelated")
    result = manager.finish(True, True)
    assert result["work"] == "retained" and result["warnings"]
    assert replacement.read_bytes() == b"unrelated"
    assert (tmp_path / "original-work" / "output.txt").exists()


def test_replaced_install_directory_is_not_deleted_even_with_copied_token(tmp_path: Path) -> None:
    manager, callbacks = managed(tmp_path)
    manager.finish(True, True)
    marker = (manager.install_dir / MARKER).read_bytes()
    manager.install_dir.rename(tmp_path / "original-install")
    manager.install_dir.mkdir()
    (manager.install_dir / MARKER).write_bytes(marker)
    replacement = manager.install_dir / "unrelated.txt"
    replacement.write_bytes(b"unrelated")
    callbacks[0]()
    assert replacement.read_bytes() == b"unrelated"
    assert (tmp_path / "original-install" / "OneShot" / "OneShot.exe").exists()
    assert manager.report_path.with_suffix(".cleanup.json").exists()
