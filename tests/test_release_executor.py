"""Lite prototype release scope, exact raw Agent data and readiness boundaries."""
import json
import hashlib
from pathlib import Path
import zipfile
from types import SimpleNamespace

import pytest

from builder.release import build_executor as release
from builder.release.build import reserve_output, verify_manifest


def upstream_fixture(tmp_path: Path) -> Path:
    site = tmp_path / "site"
    agent = site / "windows_use" / "agent"
    agent.mkdir(parents=True)
    (agent / "service.py").write_text("class Agent: pass\n", encoding="utf-8")
    (agent / "__pycache__").mkdir()
    (agent / "__pycache__" / "service.pyc").write_bytes(b"cached")
    metadata = site / "windows_use-0.8.1.dist-info"
    (metadata / "licenses").mkdir(parents=True)
    (metadata / "licenses" / "LICENSE").write_text("MIT License\nCopyright test", encoding="utf-8")
    (metadata / "METADATA").write_text("Name: windows-use\nVersion: 0.8.1\n", encoding="utf-8")
    (metadata / "WHEEL").write_text("Wheel-Version: 1.0\n", encoding="utf-8")
    (metadata / "direct_url.json").write_text('{"url":"file:///private/user/path"}', encoding="utf-8")
    return site


def official_fixture(site: Path, wheel: Path, monkeypatch) -> Path:
    with zipfile.ZipFile(wheel, "x") as archive:
        for path in site.rglob("*"):
            if path.is_file() and path.suffix not in {".pyc", ".json"}:
                archive.write(path, path.relative_to(site).as_posix())
    monkeypatch.setattr(release, "UPSTREAM_WHEEL_SHA256", hashlib.sha256(wheel.read_bytes()).hexdigest())
    return wheel


@pytest.mark.parametrize("computer_use", [False, True])
@pytest.mark.parametrize("host_prepare_only", [False, True])
def test_prepare_probe_uses_real_preparation_branch_but_never_invokes_or_reads_step(tmp_path: Path, monkeypatch,
        computer_use: bool, host_prepare_only: bool) -> None:
    from builder.executor.adapters import windows_use_worker as worker
    calls = []
    service = SimpleNamespace(Desktop=object())

    class Agent:
        def __init__(self, **kwargs):
            self.desktop = service.Desktop()
            self.context = SimpleNamespace()
            calls.append(kwargs)

        def invoke(self, task):
            pytest.fail("Prepare probe must never call the Agent/model")

    monkeypatch.setattr(worker, "_SECRET", "")
    monkeypatch.setattr(worker.logging, "disable", lambda *args: None)
    monkeypatch.setattr(worker, "import_upstream", lambda: {"Agent": Agent, "service": service,
        "ChatOpenAI": lambda **kwargs: kwargs, "Registry": lambda tools: tools,
        "messages": SimpleNamespace(SystemMessage=lambda **kwargs: kwargs)})
    monkeypatch.setattr(worker, "build_tools", lambda *args: [SimpleNamespace(name="done_tool")])
    class StepBoundary(Exception):
        pass

    def receive(kind):
        if host_prepare_only:
            pytest.fail("Prepare probe must never read a step")
        assert kind == "step"
        raise StepBoundary

    monkeypatch.setattr(worker, "_receive", receive)
    output = []
    monkeypatch.setattr(worker, "_send", output.append)
    original = service.Desktop
    config = {"protocol": 1, "apiKey": "TEST-ONLY", "workDirectory": str(tmp_path),
              "prepareOnly": True, "prepare_only": True,  # JSON cannot enable the host-only probe.
              "goal": {"maxRounds": 1}, "allow": {"computerUse": computer_use, "systemWrite": False,
              "irreversible": False}, "model": {"model": "prepare-probe", "baseUrl": "https://example.invalid/v1"}}
    if host_prepare_only:
        worker.run(config, prepare_only=True)
    else:
        with pytest.raises(StepBoundary):
            worker.run(config)
    assert len(calls) == 1 and calls[0]["use_accessibility"] is computer_use
    assert service.Desktop is original
    if host_prepare_only:
        assert output[0]["prepareOnly"] and output[0]["probeKind"] == "prepare"
        assert output[0]["uiExecuted"] is False and output[0]["modelCalled"] is False
    else:
        assert "prepareOnly" not in output[0] and "probeKind" not in output[0]


def test_raw_upstream_metadata_never_includes_local_install_url_or_cache(tmp_path: Path, monkeypatch) -> None:
    site = upstream_fixture(tmp_path)
    wheel = official_fixture(site, tmp_path / "upstream.whl", monkeypatch)
    output = release.copy_upstream_data(site, tmp_path, wheel)
    assert (output / "windows_use/agent/service.py").read_bytes() == (site / "windows_use/agent/service.py").read_bytes()
    assert (output / "windows_use-0.8.1.dist-info/METADATA").is_file()
    assert (output / "windows_use-0.8.1.dist-info/licenses/LICENSE").is_file()
    assert not list(output.rglob("*.pyc")) and not list(output.rglob("direct_url.json"))


def test_source_snapshot_tracks_core_and_excludes_local_state(tmp_path: Path) -> None:
    core = tmp_path / "builder/executor"
    core.mkdir(parents=True)
    (core / "__main__.py").write_text("original", encoding="utf-8")
    adapter = core / "adapters"
    adapter.mkdir()
    (adapter / "dsh.py").write_text("in progress", encoding="utf-8")
    state = tmp_path / ".runtime"
    state.mkdir()
    (state / "model.key").write_text("not a build input", encoding="utf-8")
    before = release.source_snapshot(tmp_path)
    (adapter / "dsh.py").write_text("unrelated concurrent change", encoding="utf-8")
    (state / "model.key").write_text("changed local state", encoding="utf-8")
    assert release.source_snapshot(tmp_path) == before
    (core / "__main__.py").write_text("modified", encoding="utf-8")
    assert release.source_snapshot(tmp_path) != before
    assert [item["path"] for item in before] == ["builder/executor/__main__.py"]


def test_upstream_wheel_hash_and_installed_source_tamper_rejected(tmp_path: Path, monkeypatch) -> None:
    site = upstream_fixture(tmp_path)
    wheel = official_fixture(site, tmp_path / "upstream.whl", monkeypatch)
    original = wheel.read_bytes()
    wheel.write_bytes(original + b"changed")
    with pytest.raises(ValueError, match="wheel SHA256"):
        release.copy_upstream_data(site, tmp_path, wheel)
    wheel.write_bytes(original)
    (site / "windows_use/agent/service.py").write_text("modified", encoding="utf-8")
    with pytest.raises(ValueError, match="file SHA256"):
        release.copy_upstream_data(site, tmp_path, wheel)
    assert not (tmp_path / "upstream-data").exists()


def test_unreviewed_upstream_source_and_data_never_enter_release(tmp_path: Path, monkeypatch) -> None:
    site = upstream_fixture(tmp_path)
    wheel = official_fixture(site, tmp_path / "upstream.whl", monkeypatch)
    for filename in ("extra.py", "secret.json"):
        extra = site / "windows_use" / filename
        extra.write_text("unreviewed", encoding="utf-8")
        with pytest.raises(ValueError, match="source file list"):
            release.copy_upstream_data(site, tmp_path, wheel)
        extra.unlink()
    assert not (tmp_path / "upstream-data").exists()


def test_runtime_version_gate_is_readonly(tmp_path: Path) -> None:
    site = upstream_fixture(tmp_path)
    assert release.inspect_runtime(site) == {"windows-use": "0.8.1"}
    metadata = site / "windows_use-0.8.1.dist-info/METADATA"
    metadata.write_text("Name: windows-use\nVersion: 0.8.2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="0.8.1"):
        release.inspect_runtime(site)
    assert metadata.read_text(encoding="utf-8").endswith("0.8.2\n")


def test_runtime_exact_lock_rejects_missing_extra_and_changed_distributions(tmp_path: Path) -> None:
    site = upstream_fixture(tmp_path)
    lock = tmp_path / "requirements.txt"
    lock.write_text("# reviewed runtime\nwindows_use==0.8.1 --hash=sha256:abc\n", encoding="utf-8")
    assert release.inspect_runtime(site, lock) == {"windows-use": "0.8.1"}
    for content in ("windows-use==0.8.2\n", "windows-use==0.8.1\nextra==1.0\n"):
        lock.write_text(content, encoding="utf-8")
        with pytest.raises(ValueError, match="reviewed lock"):
            release.inspect_runtime(site, lock)
    extra = site / "extra-1.0.dist-info"
    extra.mkdir()
    (extra / "METADATA").write_text("Name: extra\nVersion: 1.0\n", encoding="utf-8")
    lock.write_text("windows-use==0.8.1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="reviewed lock"):
        release.inspect_runtime(site, lock)


def test_windows_use_mit_must_be_preserved(tmp_path: Path) -> None:
    site, target = upstream_fixture(tmp_path), tmp_path / "target"
    target.mkdir()
    release.copy_licenses(site, target)
    assert (target / "licenses/Windows-Use-MIT.txt").read_text(encoding="utf-8").startswith("MIT License")


def test_gpl_dependency_license_files_preserve_original_bytes(tmp_path: Path) -> None:
    site, target = upstream_fixture(tmp_path), tmp_path / "target"
    target.mkdir()
    originals = {}
    for name, number in (("fuzzywuzzy", "0.18.0"), ("Levenshtein", "0.27.5")):
        metadata = site / (name + "-" + number + ".dist-info")
        metadata.mkdir()
        (metadata / "METADATA").write_text("Name: " + name + "\nVersion: " + number + "\n", encoding="utf-8")
        relative = metadata.name + "/LICENSE.txt"
        originals[name] = raw = b"Original GPL notice\r\nCopyright upstream\r\n"
        (metadata / "LICENSE.txt").write_bytes(raw)
        (metadata / "RECORD").write_text(relative + ",,\n", encoding="utf-8")
    release.copy_licenses(site, target)
    for name, original in originals.items():
        assert next((target / "licenses" / name).rglob("LICENSE.txt")).read_bytes() == original


def test_prototype_inventory_ready_and_explicit_acceptance_boundaries(tmp_path: Path) -> None:
    target, _ = reserve_output(tmp_path, "OneShot-Lite-test")
    (target / "worker").mkdir()
    (target / "OneShotExecutor.exe").write_bytes(b"core executable")
    (target / "worker/OneShotWindowsUseWorker.exe").write_bytes(b"worker executable")
    release.write_readme(target)
    archive = release.finalize(target, {"windows-use": "0.8.1", "fuzzywuzzy": "0.18.0",
        "Levenshtein": "0.27.5"}, {"pyinstaller": "6.22.3"})
    verify_manifest(target)
    metadata = json.loads((target / "release-manifest.json").read_bytes())
    assert metadata["workerCommandIntegrated"] is True and metadata["cleanMachineValidated"] is False
    assert {item["distribution"]: item["license"] for item in metadata["licenseNotices"]} == {
        "windows-use": "MIT", "fuzzywuzzy": "GPLv2", "Levenshtein": "GPL-2.0-or-later"}
    assert all(item["codeIncluded"] for item in metadata["licenseNotices"])
    readme = (target / "README.txt").read_text(encoding="utf-8")
    assert "默认引擎仍为 fake" in readme and "依赖并非全部 MIT" in readme
    assert metadata["withinSizeTarget"] and metadata["credentialAuditPerformed"] is False
    assert "containsCredentials" not in metadata
    assert "task packages" in metadata["buildInputExclusions"]
    assert (target / "READY").is_file() and not (target / "INCOMPLETE").exists()
    with zipfile.ZipFile(archive) as package:
        assert "OneShot-Lite-test/worker/OneShotWindowsUseWorker.exe" in package.namelist()
        assert "OneShot-Lite-test/READY" in package.namelist()
        assert not any("model.key" in name or "INCOMPLETE" in name for name in package.namelist())
    (target / "OneShotExecutor.exe").write_bytes(b"tampered")
    with pytest.raises(RuntimeError, match="verification"):
        verify_manifest(target)
