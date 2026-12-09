"""Exercise real frozen maker -> signed ZIP -> frozen receiver core.

Usage: python -B tests/run_maker_receiver_link.py makerDir basesDir workspace
workspace must not already exist. Only FakeEngine is started; no real model,
desktop tool, window, WebView2 instance or real execution engine is started.
The maker uses the real Windows credential vault; signing is never mocked.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile

PROJECT = Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

from builder.executor import ExecutorError, TaskLoader
from builder.executor.adapters.windows_use import _spawn_owned
from builder.executor.filesystem import io_path, logical_path
from builder.executor.package import extract_package


OBJECTIVE = "联通自检，不调用模型"
TEST_KEY = "TEST-ONLY-NO-LIVE-MODEL"
BUILD_WAIT_SECONDS = 600


class Progress:
    """Durable safe milestones; a stopped test retains already-passed checks."""

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self.started = time.monotonic()
        self.value = {"formatVersion": 1, "editions": {}, "completed": False,
                      "modelCalled": False, "realEngineStarted": False, "desktopUsed": False}

    def mark(self, phase: str, edition: str | None = None, **fields: object) -> None:
        self.value.update(phase=phase, updatedAt=datetime.now(timezone.utc).isoformat(),
                          elapsedMs=round((time.monotonic() - self.started) * 1000))
        # Callers supply only public identifiers, status enums and test facts.
        permitted = {"taskId", "sha256", "sizeBytes", "attempt", "stepCode", "status", "elapsedMs",
                     "reproducible", "signatureVerified", "autoEngine", "noArgumentOptionsVerified",
                     "fakeSessionDone", "deepProbePassed", "workRemoved", "installRemovedAfterExit",
                     "previewElapsedMs", "startElapsedMs", "errorCode", "completed", "buildAttempts"}
        safe = {key: item for key, item in fields.items() if key in permitted and
                (type(item) in {bool, int, float} or isinstance(item, str) and len(item) <= 128)}
        if edition in {"lite", "standard"}:
            record = self.value["editions"].setdefault(edition, {})
            record.update(safe)
            record["phase"] = phase
            self.value["edition"] = edition
        else:
            self.value.update(safe)
        pending = self.workspace / "progress.json.partial"
        with pending.open("w", encoding="utf-8") as stream:
            json.dump(self.value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(pending, self.workspace / "progress.json")


class CheckFailure(Exception):
    def __init__(self, stage: str, code: str, detail: dict | None = None) -> None:
        super().__init__(stage + ": " + code)
        self.stage, self.code, self.detail = stage, code, detail or {}


def require(condition: object, stage: str, code: str = "CHECK_FAILED") -> None:
    if not condition:
        raise CheckFailure(stage, code)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class JsonProcess:
    """Bounded protocol waits; drain stderr without printing user payloads."""

    def __init__(self, command: list[str], *, cwd: Path, environment: dict[str, str]) -> None:
        self.process, self.job = _spawn_owned(command, cwd=cwd, env=environment,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="strict", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.messages: queue.Queue = queue.Queue()
        self.stderr_seen = False
        self.counter = 0
        self.buffer: list[object] = []
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.errors = threading.Thread(target=self._errors, daemon=True)
        self.reader.start()
        self.errors.start()

    def _read(self) -> None:
        try:
            for line in self.process.stdout:
                try:
                    self.messages.put(json.loads(line))
                except (ValueError, RecursionError):
                    self.messages.put(CheckFailure("protocol", "INVALID_STDOUT_JSON"))
        except (OSError, UnicodeError):
            self.messages.put(CheckFailure("protocol", "UNREADABLE_STDOUT"))
        finally:
            self.messages.put(None)

    def _errors(self) -> None:
        try:
            for line in self.process.stderr:
                if line.strip():
                    self.stderr_seen = True
        except (OSError, UnicodeError):
            self.stderr_seen = True

    def request(self, method: str, args: list | dict | None = None, *, receiver: bool = False,
                timeout: float = 180) -> dict:
        self.counter += 1
        identity = "r" + str(self.counter)
        request = {"id": identity, "method": method, "params" if receiver else "args":
                   ({} if receiver else []) if args is None else args}
        self.process.stdin.write(json.dumps(request, ensure_ascii=True) + "\n")
        self.process.stdin.flush()
        item = self._matching(lambda value: value.get("id") == identity, timeout=timeout, stage=method)
        return item if receiver else item["result"]

    def wait_event(self, predicate, *, timeout: float = 60) -> dict:
        return self._matching(predicate, timeout=timeout, stage="receiver-fake")

    def _matching(self, predicate, *, timeout: float, stage: str) -> dict:
        # Scan buffered messages only once: repeatedly re-queuing an unmatched
        # status event would starve the pipe containing the awaited response.
        for index, item in enumerate(self.buffer):
            if predicate(item):
                return self.buffer.pop(index)
        deadline = time.monotonic() + timeout
        while True:
            try:
                item = self.messages.get(timeout=max(0.001, deadline - time.monotonic()))
            except queue.Empty:
                raise CheckFailure(stage, "PROTOCOL_TIMEOUT") from None
            if item is None:
                raise CheckFailure(stage, "PROCESS_EOF", {"exitCode": self.process.poll()})
            if isinstance(item, Exception):
                raise item
            if predicate(item):
                return item
            self.buffer.append(item)
            require(len(self.buffer) <= 10000, stage, "TOO_MANY_PROTOCOL_MESSAGES")
            if time.monotonic() >= deadline:
                raise CheckFailure(stage, "PROTOCOL_TIMEOUT")

    def eof(self) -> int:
        if not self.process.stdin.closed:
            self.process.stdin.close()
        try:
            code = self.process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.job.close()
            if self.process.poll() is None:
                self.process.kill()
            self.process.wait(timeout=10)
            raise CheckFailure("shutdown", "PROCESS_DID_NOT_EXIT") from None
        self.reader.join(timeout=3)
        self.errors.join(timeout=3)
        return code

    def cleanup(self) -> None:
        try:
            if self.process.poll() is None:
                try:
                    self.eof()
                except Exception:
                    self.job.close()
                    if self.process.poll() is None:
                        self.process.kill()
                        self.process.wait(timeout=10)
        finally:
            # This Job contains only this invocation and its onefile children.
            self.job.close()


def successful(response: dict, stage: str) -> dict:
    if not response.get("ok"):
        error = response.get("error", {})
        detail = error.get("detail", {})
        safe = {key: detail[key] for key in ("winerror", "type") if key in detail}
        raise CheckFailure(stage, str(error.get("code", "API_ERROR")), safe)
    return response["data"]


def draft(edition: str) -> dict:
    return {"edition": edition,
        "goal": {"objective": OBJECTIVE, "successCriteria": ["任务包验签并显示正确目标，不执行任务"],
                 "maxRounds": 4, "deadlineMinutes": 5},
        "context": {"note": "仅验证制作与预览，不同意运行", "attachments": []},
        "model": {"baseUrl": "https://example.invalid/v1", "apiKey": TEST_KEY,
                  "model": "test-only-no-live-model", "vision": False},
        "allow": {"computerUse": False, "systemWrite": False, "irreversible": False},
        "diagnostics": {"enabled": False, "recipient": ""}}


def build(maker: JsonProcess, normalized: dict, output: Path, progress: Progress | None = None,
          attempt: int = 1) -> tuple[dict, dict]:
    started = time.monotonic()
    if progress:
        progress.mark("build-request", normalized["edition"], taskId=normalized["taskId"], attempt=attempt)
    response = successful(maker.request("build", [deepcopy(normalized)]), "build")
    deadline = time.monotonic() + BUILD_WAIT_SECONDS
    steps = []
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            # EOF only gives the production builder three seconds to clean up.
            # Request cooperative cancellation first and keep its pipe open so
            # a large copied base can be removed before process/Job teardown.
            cancelled = False
            empty_work = False
            try:
                successful(maker.request("cancel", [response["orderId"]], timeout=10), "cancel-timeout")
                cancel_deadline = time.monotonic() + 30
                while time.monotonic() < cancel_deadline:
                    status = successful(maker.request("status", [response["orderId"]],
                        timeout=min(5, max(.1, cancel_deadline - time.monotonic()))), "cancel-timeout-status")
                    work = output / ".work"
                    empty_work = not work.exists() or not list(work.iterdir())
                    if status.get("state") in {"done", "failed", "cancelled"} and empty_work:
                        cancelled = status.get("state") == "cancelled"
                        break
                    time.sleep(.2)
            except (CheckFailure, OSError):
                pass
            raise CheckFailure("build", "BUILD_TIMEOUT", {"waitSeconds": BUILD_WAIT_SECONDS,
                "cancelledAfterTimeout": cancelled, "partialWorkRemoved": empty_work, "steps": steps})
        status = successful(maker.request("status", [response["orderId"]], timeout=min(180, remaining)), "status")
        step = status.get("stepCode")
        # Public enums only: never persist build logs, the draft or task text.
        if step in {"validating", "copying_base", "writing_config", "generating_manifest", "signing", "packing", "verifying"}:
            if not steps or steps[-1]["stepCode"] != step:
                steps.append({"stepCode": step, "elapsedMs": round((time.monotonic() - started) * 1000)})
                if progress:
                    progress.mark("building", normalized["edition"], attempt=attempt, stepCode=step,
                                  status=status["state"], elapsedMs=steps[-1]["elapsedMs"])
        if status["state"] in {"done", "failed", "cancelled"}:
            if status["state"] != "done":
                error = status.get("error") or {}
                detail = error.get("detail") or {}
                raise CheckFailure("build", error.get("code", "BUILD_FAILED"),
                                   {key: detail[key] for key in ("winerror", "type") if key in detail})
            if progress:
                progress.mark("build-done", normalized["edition"], attempt=attempt, status="done",
                              elapsedMs=round((time.monotonic() - started) * 1000),
                              sha256=status["result"]["sha256"], sizeBytes=status["result"]["sizeBytes"])
            return status["result"], {"elapsedMs": round((time.monotonic() - started) * 1000),
                                       "steps": steps, "state": "done"}
        time.sleep(0.2)


def output_snapshot(directory: Path) -> set[str]:
    return {path.relative_to(directory).as_posix() for path in directory.rglob("*") if path.is_file()}


def check_capabilities(maker: JsonProcess, edition: str, output: Path) -> dict:
    observed = {}
    if edition == "standard":
        before = output_snapshot(output)
        allowed = draft(edition)
        allowed["allow"]["systemWrite"] = True
        data = successful(maker.request("validate", [allowed]), "validate-capability")
        require(not [issue for issue in data["issues"] if issue.get("severity") == "error"],
                "validate-capability", "STANDARD_SYSTEM_WRITE_REJECTED")
        require(output_snapshot(output) == before, "validate-capability", "VALIDATION_LEFT_ARTIFACTS")
        observed["systemWrite"] = "ALLOWED"
    for capability in (("systemWrite", "irreversible") if edition == "lite" else ("irreversible",)):
        before = output_snapshot(output)
        invalid = draft(edition)
        invalid["allow"][capability] = True
        data = successful(maker.request("validate", [invalid]), "validate-capability")
        issues = [item for item in data["issues"] if item.get("severity") == "error"]
        require(any(item.get("field") == "allow." + capability and item.get("code") == "E_CAPABILITY"
                    for item in issues), "validate-capability", "CAPABILITY_NOT_REJECTED")
        require(output_snapshot(output) == before, "validate-capability", "VALIDATION_LEFT_ARTIFACTS")
        observed[capability] = "E_CAPABILITY"
    return observed


def receiver_preview(root: Path, workspace: Path, edition: str, environment: dict[str, str]) -> dict:
    runs, reports = workspace / (edition + "-runs"), workspace / (edition + "-reports")
    backend = root / "runtime/OneShotReceiverBackend.exe"
    require(backend.is_file(), "receiver-preview", "MISSING_RECEIVER_BACKEND")
    process = JsonProcess([str(backend), "--package", str(root), "--engine", "auto",
        "--run-dir", str(runs), "--output-dir", str(reports), "--temporary-dir", environment["TEMP"]],
        cwd=root, environment=environment)
    try:
        preview_started = time.monotonic()
        preview = successful(process.request("preview", receiver=True), "receiver-preview")
        preview_elapsed = round((time.monotonic() - preview_started) * 1000)
        expected = "windows-use" if edition == "lite" else "dsh"
        require(preview.get("edition") == edition and preview.get("engine") == expected,
                "receiver-preview", "AUTO_ENGINE_MISMATCH")
        require(preview.get("objective") == OBJECTIVE, "receiver-preview", "OBJECTIVE_MISMATCH")
        require(not any(item.get("event") for item in process.buffer),
                "receiver-preview", "UNEXPECTED_EXECUTION_EVENT")
        require(not runs.exists() and not reports.exists(), "receiver-preview", "PREVIEW_LEFT_ARTIFACTS")
        code = process.eof()
        require(code == 0, "receiver-preview", "PREVIEW_EXIT_FAILED")
        require(not runs.exists() and not reports.exists(), "receiver-preview", "EOF_LEFT_ARTIFACTS")
        require(not process.stderr_seen, "receiver-preview", "PREVIEW_STDERR_NOT_EMPTY")
        return {"engine": expected, "objectiveMatches": True, "noExecution": True,
                "runDirectoryAbsent": True, "reportDirectoryAbsent": True, "exitCode": code,
                "previewElapsedMs": preview_elapsed}
    finally:
        process.cleanup()


def auto_options_probe(root: Path, workspace: Path) -> dict:
    """Load the shipped shell in a separate helper and exercise its no-arg parser.

    The helper is outside the signed payload and only invokes Options.Parse;
    it never creates a window, starts WebView2, or touches the backend.
    """
    csc = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")
    source = PROJECT / "tests/ReceiverAutoOptions.cs"
    output = workspace / (root.parent.name + "-options-probe.exe")
    temp = workspace / "options-compiler-temp"
    temp.mkdir(exist_ok=True)
    if not csc.is_file():
        raise CheckFailure("auto-options", "CSC_MISSING")
    env = {**os.environ, "TEMP": str(temp), "TMP": str(temp)}
    # Only this external parser-test process needs to load an assembly outside
    # its AppDomain.ApplicationBase. The shipped shell and machine policy are
    # untouched; this check does not validate ordinary GUI startup or trust.
    output.with_suffix(".exe.config").write_text(
        '<configuration><startup><supportedRuntime version="v4.0" sku=".NETFramework,Version=v4.8" />'
        '</startup><runtime><loadFromRemoteSources enabled="true" /></runtime></configuration>', encoding="utf-8")
    subprocess.run([str(csc), "/nologo", "/target:exe", "/platform:x64", "/out:" + str(output),
                    "/reference:System.dll", "/reference:System.Core.dll", str(source)],
                   cwd=PROJECT, env=env, check=True, capture_output=True)
    result = subprocess.run([str(output), str(root)], cwd=root, env=env,
                            capture_output=True, text=True, encoding="utf-8", timeout=30)
    if result.returncode != 0:
        safe = {"exitCode": result.returncode}
        try:
            diagnostic = json.loads(result.stderr)
            if diagnostic.get("step") in {"arguments", "CreateDomain", "CreateProbe", "CheckOptions"}:
                safe["step"] = diagnostic["step"]
            exceptions = diagnostic.get("exceptions", [])
            if isinstance(exceptions, list):
                safe["exceptions"] = [{key: entry[key] for key in ("type", "hresult") if
                    isinstance(entry.get(key), str) and len(entry[key]) <= 128}
                    for entry in exceptions[:8] if isinstance(entry, dict)]
        except (ValueError, AttributeError):
            pass
        raise CheckFailure("auto-options", "OPTIONS_PROBE_FAILED", safe)
    try:
        observed = json.loads(result.stdout)
    except (ValueError, TypeError) as error:
        raise CheckFailure("auto-options", "OPTIONS_PROBE_INVALID_JSON") from error
    require(observed.get("package") == str(root.resolve()) and observed.get("engine") == "auto",
            "auto-options", "OPTIONS_PARSE_MISMATCH")
    return {"package": str(root.resolve()), "engine": "auto", "externalAssembly": True,
            "externalTestConfig": True, "noWindow": True, "noBackend": True,
            "ordinaryGuiStartupValidated": False}


def utf16_units(path: Path | str) -> int:
    return len(str(path).encode("utf-16-le")) // 2


def deep_dsh_probe(installation: Path, workspace: Path, private_temp: Path) -> dict:
    """Load the actual deep-installed Node/SDK without model or tool steps."""
    destination = installation / "OneShot/runtime/dsh"
    allowed = {"SYSTEMROOT", "WINDIR", "COMSPEC", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE"}
    environment = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    probe_temp = Path(tempfile.mkdtemp(prefix="deep-dsh-", dir=private_temp))
    environment.update({"TEMP": str(probe_temp), "TMP": str(probe_temp),
                        "HOME": str(probe_temp), "USERPROFILE": str(probe_temp),
                        "APPDATA": str(probe_temp), "LOCALAPPDATA": str(probe_temp)})
    try:
        version = subprocess.run([str(destination / "node.exe"), "--version"], cwd=workspace, env=environment,
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", timeout=15)
        require(version.returncode == 0 and version.stdout.strip() == "v24.21.0",
                "deep-dsh-probe", "NODE_VERSION_MISMATCH")
        result = subprocess.run([str(destination / "node.exe"), str(destination / "dsh_worker.mjs"), "--probe",
            "--runtime-root", str(destination / "runtime")], cwd=workspace, env=environment,
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", timeout=60)
        if result.returncode:
            raise CheckFailure("deep-dsh-probe", "SDK_PROBE_FAILED", {"exitCode": result.returncode,
                                                                      "stderrPresent": bool(result.stderr.strip())})
        observed = json.loads(result.stdout)
        server = observed.get("sdk", {}).get("serverInfo", {})
        require(observed.get("ok") is True and observed.get("version") == "0.2.1-rc.3" and
                server.get("name") == "deepseek-harness-sdk-runtime", "deep-dsh-probe", "SDK_IDENTITY_MISMATCH")
        require(not list(probe_temp.iterdir()), "deep-dsh-probe", "PROBE_TEMP_NOT_EMPTY")
        return {"passed": True, "nodeVersion": version.stdout.strip(), "version": observed["version"],
                "sdkName": server["name"], "modelCalled": False, "desktopActions": False,
                "source": "deep-installed-payload", "temporaryCleaned": True}
    finally:
        # The probe owns this fresh directory; no host profile/temporary root
        # or signed installation is ever cleaned by the test helper itself.
        shutil.rmtree(probe_temp)


def receiver_fake(root: Path, workspace: Path, edition: str, environment: dict[str, str]) -> dict:
    """Run the signed package through the frozen core using FakeEngine only."""
    run_dir = workspace / (edition + "-fake-runs")
    if edition == "standard":
        # Match the accepted long-work case without depending on caller depth.
        # UUID + /work adds 38 units: a 160-unit root gives 198-unit work.
        suffix = 160 - utf16_units(run_dir) - 1
        require(suffix >= 1, "receiver-fake-path", "WORKSPACE_TOO_DEEP_FOR_LONG_PATH_CHECK")
        run_dir = run_dir / ("x" * suffix)
    report_dir = workspace / (edition + "-fake-reports")
    report = report_dir / "联通报告.zip"
    backend = root / "runtime/OneShotReceiverBackend.exe"
    process = JsonProcess([str(backend), "--package", str(root), "--engine", "fake",
                           "--run-dir", str(run_dir), "--output-dir", str(report_dir),
                           "--temporary-dir", environment["TEMP"]],
                          cwd=root, environment=environment)
    try:
        preview_started = time.monotonic()
        preview = successful(process.request("preview", receiver=True), "receiver-fake-preview")
        preview_elapsed = round((time.monotonic() - preview_started) * 1000)
        require(preview.get("engine") == "fake", "receiver-fake-preview", "FAKE_ENGINE_MISMATCH")
        start_started = time.monotonic()
        started = successful(process.request("start", {"reportPath": str(report)}, receiver=True), "receiver-fake-start")
        start_elapsed = round((time.monotonic() - start_started) * 1000)
        # Session.start schedules a background thread; its first transition
        # can legitimately happen after the start reply. The awaited question
        # below proves progress without relying on thread scheduling speed.
        require(started.get("state") in {"idle", "preparing", "running", "waiting_user"},
                "receiver-fake-start", "FAKE_NOT_STARTED")
        question = process.wait_event(lambda item: item.get("event") == "session" and
                                      item.get("data", {}).get("kind") == "question", timeout=60)
        question_id = question["data"]["data"]["id"]
        sessions = list(run_dir.iterdir())
        require(len(sessions) == 1 and sessions[0].is_dir(), "receiver-fake-path", "SESSION_DIRECTORY_MISMATCH")
        session_dir = sessions[0]
        install = session_dir / "install"
        work = session_dir / "work"
        require(install.is_dir() and work.is_dir(), "receiver-fake-path", "SESSION_SCENE_MISSING")
        # Enumerate through extended I/O paths too: ordinary Windows rglob /
        # is_file may silently omit deep files that the product now supports.
        # Evidence records only the original logical path spelling.
        payload_files = [logical_path(path) for path in io_path(install).rglob("*") if path.is_file()]
        require(bool(payload_files), "receiver-fake-path", "INSTALL_PAYLOAD_MISSING")
        longest = max(payload_files, key=utf16_units)
        longest_units = utf16_units(longest)
        work_units = utf16_units(work)
        if edition == "standard":
            require(utf16_units(run_dir) == 160 and work_units == 198 and longest_units > 260,
                    "receiver-fake-path", "LONG_PATH_NOT_EXERCISED")
        dsh_probe = deep_dsh_probe(install, workspace, Path(environment["TEMP"])) if edition == "standard" else None
        answer = "已核对，中文完全一致，继续完成。 😀"
        response = successful(process.request("answer", {"questionId": question_id, "text": answer}, receiver=True),
                              "receiver-fake-answer")
        require(response.get("accepted") is True, "receiver-fake-answer", "FAKE_ANSWER_REJECTED")
        complete = process.wait_event(lambda item: item.get("event") == "complete", timeout=60)["data"]
        require(complete.get("state") == "done" and complete.get("reportError") is None,
                "receiver-fake-complete", "FAKE_NOT_DONE")
        require(Path(report).is_file(), "receiver-fake-report", "REPORT_MISSING")
        with zipfile.ZipFile(report) as archive:
            require(archive.testzip() is None, "receiver-fake-report", "REPORT_CORRUPT")
            events = [json.loads(line) for line in archive.read("data/session.jsonl").splitlines()]
            answers = [event.get("data", {}).get("text") for event in events if event.get("kind") == "answer"]
            session = json.loads(archive.read("data/session.json"))
            evidence = json.loads(archive.read("data/evidence.json"))
            require(answers == [answer], "receiver-fake-report", "ANSWER_NOT_EXACT")
            require(session.get("state") == "done" and session.get("rounds") == 4,
                    "receiver-fake-report", "SESSION_MISMATCH")
            require(evidence.get("engine") == "fake" and evidence.get("simulated") is True and
                    evidence.get("workDirectoryUtf16Units") == work_units and evidence.get("rounds") == 4,
                    "receiver-fake-report", "EVIDENCE_MISMATCH")
        code = process.eof()
        require(code == 0 and not process.stderr_seen, "receiver-fake-shutdown", "FAKE_EXIT_FAILED")
        require(not work.exists() and not install.exists(), "receiver-fake-cleanup", "FAKE_SCENE_REMAINS")
        require(report.is_file() and complete.get("cleanup", {}).get("work") == "removed",
                "receiver-fake-cleanup", "FAKE_REPORT_OR_WORK_MISMATCH")
        return {"engine": "fake", "state": "done", "rounds": complete.get("rounds"),
                "answerExactMatch": True, "reportValid": True, "exitCode": code,
                "modelCalled": False, "desktopActions": False,
                "previewElapsedMs": preview_elapsed, "startElapsedMs": start_elapsed,
                "workDirectoryUtf16Units": work_units, "runDirectoryUtf16Units": utf16_units(run_dir),
                "longestInstallPath": str(longest), "longestInstallPathUtf16Units": longest_units,
                "deepDshDependencyProbe": dsh_probe,
                "workRemoved": True, "installRemovedAfterExit": True,
                "workCleanup": complete.get("cleanup", {}).get("work")}
    finally:
        process.cleanup()


def run(maker_dir: Path, bases_dir: Path, workspace: Path, evidence: dict, temporary: Path,
        progress: Progress | None = None, *, build_attempts: int = 2, editions: tuple[str, ...] = ("lite", "standard"),
        previous_source_validation: str | None = None) -> None:
    maker_exe = maker_dir / ".runtime/OneShotBackend.exe"
    require(maker_exe.is_file(), "startup", "MISSING_MAKER_BACKEND")
    require(bases_dir.is_dir(), "startup", "MISSING_BASES")
    environment = {**os.environ, "TEMP": str(temporary), "TMP": str(temporary),
                   "ANONYMIZED_TELEMETRY": "False", "PYTHON_DOTENV_DISABLED": "1"}
    output = workspace / "orders"
    maker = JsonProcess([str(maker_exe), "--state-dir", str(workspace / "state")],
                        cwd=maker_dir, environment=environment)
    try:
        successful(maker.request("saveSettings", [{"basesDir": str(bases_dir), "outputDir": str(output)}]), "saveSettings")
        bootstrap = successful(maker.request("bootstrap"), "bootstrap")
        availability = {item["edition"]: item["ok"] for item in bootstrap["bases"]}
        require(availability.get("lite") is True and availability.get("standard") is True,
                "bootstrap", "LITE_STANDARD_NOT_READY")
        require(availability.get("full") is False, "bootstrap", "FULL_MUST_REMAIN_DISABLED")
        evidence["fullDisabled"] = True
        evidence["baseAvailability"] = availability
        if progress:
            progress.mark("bases-verified", status="passed")
        for edition in editions:
            print(edition + ": validate/" + ("build/rebuild" if build_attempts == 2 else "build-once") +
                  "/signature/preview", flush=True)
            checked = successful(maker.request("validate", [draft(edition)]), "validate")
            require(not [issue for issue in checked["issues"] if issue.get("severity") == "error"],
                    "validate", "DRAFT_REJECTED")
            normalized = checked["normalized"]
            require(bool(normalized.get("taskId")) and bool(normalized.get("createdAt")), "validate", "IDENTITY_MISSING")
            if progress:
                progress.mark("draft-validated", edition, taskId=normalized["taskId"], status="passed")
            first, first_timing = build(maker, normalized, output, progress, attempt=1)
            path = Path(first["zipPath"]).resolve()
            require(path.is_file(), "build", "ZIP_MISSING")
            digest = sha256(path)
            require(first["sha256"] == digest and first["sizeBytes"] == path.stat().st_size, "build", "ZIP_METADATA_MISMATCH")
            attempts = [first_timing]
            if build_attempts == 2:
                second, second_timing = build(maker, normalized, output, progress, attempt=2)
                second_path = Path(second["zipPath"]).resolve()
                require(second_path == path and second["sha256"] == digest and sha256(second_path) == digest,
                        "reproducibility", "ZIP_NOT_REPRODUCIBLE")
                attempts.append(second_timing)
                if progress:
                    progress.mark("reproducible", edition, sha256=digest, reproducible=True, status="passed")
            elif progress:
                progress.mark("single-build-verified", edition, sha256=digest, reproducible=False,
                              buildAttempts=1, status="passed")
            work = output / ".work"
            require(not work.exists() or not list(work.iterdir()), "build", "BUILD_LEFT_PARTIAL_WORK")
            install = workspace / (edition + "-unpacked")
            install.mkdir()
            root = extract_package(path, install)
            loaded = TaskLoader(capabilities=("computer_ui",), edition=edition).load(root)
            require(loaded.task["goal"]["objective"] == OBJECTIVE, "signature", "OBJECTIVE_MISMATCH")
            if progress:
                progress.mark("signature-verified", edition, signatureVerified=True, status="passed")
            preview = receiver_preview(root, workspace, edition, environment)
            if progress:
                progress.mark("auto-preview-verified", edition, autoEngine=preview["engine"],
                              previewElapsedMs=preview["previewElapsedMs"], status="passed")
            automatic = auto_options_probe(root, workspace)
            if progress:
                progress.mark("no-argument-options-verified", edition, noArgumentOptionsVerified=True, status="passed")
            replay = receiver_fake(root, workspace, edition, environment)
            if progress:
                progress.mark("fake-session-verified", edition, fakeSessionDone=True,
                              deepProbePassed=bool(replay["deepDshDependencyProbe"] and replay["deepDshDependencyProbe"]["passed"]),
                              workRemoved=replay["workRemoved"], installRemovedAfterExit=replay["installRemovedAfterExit"],
                              startElapsedMs=replay["startElapsedMs"], status="passed")
            rejected = check_capabilities(maker, edition, output)
            item = {"zipPath": str(path), "sha256": digest, "sizeBytes": path.stat().st_size,
                    "reproducible": build_attempts == 2, "signatureVerified": True, "edition": edition,
                    "buildAttempts": attempts,
                    "previousSourceValidation": previous_source_validation,
                    "taskId": loaded.task["taskId"], "autoPreview": preview,
                    "noArgumentShellOptions": automatic, "frozenFakeSession": replay,
                    "capabilityRejections": rejected}
            evidence["editions"][edition] = item
            if edition == "lite":
                tamper = workspace / "tamper"
                shutil.copytree(root, tamper)
                target = tamper / "config/task.pack.json"
                target.write_bytes(target.read_bytes() + b" ")
                try:
                    TaskLoader(capabilities=("computer_ui",)).load(tamper)
                except ExecutorError as error:
                    require(error.code == "E_PACK_TAMPERED", "tamper", "WRONG_TAMPER_ERROR")
                else:
                    raise CheckFailure("tamper", "TAMPER_ACCEPTED")
                evidence["tamperRejected"] = "E_PACK_TAMPERED"
            print(edition + ": passed (FakeEngine only; no real engine/model/desktop)", flush=True)
            if progress:
                progress.mark("edition-complete", edition, status="passed")
        evidence["makerExitCode"] = maker.eof()
        require(evidence["makerExitCode"] == 0, "shutdown", "MAKER_EXIT_FAILED")
        evidence["makerStderrEmpty"] = not maker.stderr_seen
        require(evidence["makerStderrEmpty"], "shutdown", "MAKER_STDERR_NOT_EMPTY")
    finally:
        maker.cleanup()


def main() -> int:
    global BUILD_WAIT_SECONDS
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("makerDir", type=Path)
    parser.add_argument("basesDir", type=Path)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("--build-attempts", choices=(1, 2), type=int, default=2,
                        help="One verifies the final payload once; two also checks byte reproducibility")
    parser.add_argument("--build-timeout-seconds", type=int, default=1800,
                        help="Per-build wall-clock budget, including verification on external drives")
    parser.add_argument("--editions", default="lite,standard",
                        help="Comma-separated subset of lite and standard")
    parser.add_argument("--previous-source-validation", help="Evidence identifier only; never counts as this run's reproducibility")
    args = parser.parse_args()
    if args.build_timeout_seconds <= 0:
        parser.error("--build-timeout-seconds must be positive")
    BUILD_WAIT_SECONDS = args.build_timeout_seconds
    editions = tuple(args.editions.split(","))
    if not editions or any(edition not in {"lite", "standard"} for edition in editions):
        parser.error("--editions must be a comma-separated subset of lite,standard")
    workspace = args.workspace.resolve()
    workspace.mkdir(parents=True, exist_ok=False)
    progress = Progress(workspace)
    progress.mark("startup", status="running")
    evidence = {"formatVersion": 1, "startedAt": datetime.now(timezone.utc).isoformat(),
                "ok": False, "editions": {}, "modelCalled": False, "realEngineStarted": False,
                "engineScope": "fake-only", "desktopUsed": False}
    evidence["buildAttemptsPerEdition"] = args.build_attempts
    evidence["buildTimeoutSeconds"] = BUILD_WAIT_SECONDS
    evidence["selectedEditions"] = list(editions)
    evidence["previousSourceValidation"] = args.previous_source_validation
    temporary = None
    try:
        temp_root = PROJECT / ".tmp"
        temp_root.mkdir(exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix="mklink-", dir=temp_root)).resolve()
        require(len(str(temporary).encode("utf-16-le")) // 2 <= 120, "startup", "PRIVATE_TEMP_TOO_LONG")
        evidence["privateTemporaryDirectory"] = str(temporary)
        run(args.makerDir.resolve(), args.basesDir.resolve(), workspace, evidence, temporary, progress,
            build_attempts=args.build_attempts, editions=editions,
            previous_source_validation=args.previous_source_validation)
        evidence["ok"] = True
        return_code = 0
    except CheckFailure as error:
        evidence["error"] = {"stage": error.stage, "code": error.code, "detail": error.detail}
        print("failed: " + error.stage + " / " + error.code, flush=True)
        return_code = 1
    except Exception as error:
        evidence["error"] = {"stage": "unexpected", "type": type(error).__name__}
        print("failed: " + type(error).__name__, flush=True)
        return_code = 1
    finally:
        if temporary is not None:
            # Delete only the exact fresh directory created by this script.
            require(temporary.parent == (PROJECT / ".tmp").resolve() and temporary.name.startswith("mklink-"),
                    "cleanup", "UNOWNED_TEMP_PATH")
            try:
                shutil.rmtree(temporary)
                evidence["privateTemporaryDirectoryRemoved"] = not temporary.exists()
            except OSError:
                evidence["privateTemporaryDirectoryRemoved"] = False
                evidence["ok"] = False
                return_code = 1
        evidence["finishedAt"] = datetime.now(timezone.utc).isoformat()
        (workspace / "result.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        progress.mark("finished", status="passed" if evidence["ok"] else "failed", completed=True,
                      errorCode=evidence.get("error", {}).get("code", ""))
    print("result: " + str(workspace / "result.json"), flush=True)
    return return_code


if __name__ == "__main__":
    raise SystemExit(main())
