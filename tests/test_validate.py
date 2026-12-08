"""Field, capability, warning, metadata and malformed-input coverage."""
from copy import deepcopy
from pathlib import Path

import pytest

from builder.backend.api import Api
from builder.backend.validate import validate


@pytest.mark.parametrize("field,value", [
    ("goal.objective", ""), ("goal.objective", "x" * 201),
    ("goal.successCriteria", []), ("goal.successCriteria", ["x" * 101]),
    ("goal.maxRounds", 0), ("goal.maxRounds", 1001), ("goal.maxRounds", True),
    ("goal.deadlineMinutes", 4), ("goal.deadlineMinutes", 241),
    ("model.baseUrl", "http://example.com"), ("model.apiKey", ""),
    ("model.model", ""), ("diagnostics.recipient", ""), ("edition", "unknown"),
    ("context.attachments", "invalid"), ("allow.systemWrite", "false"),
    ("outputName", "../escape"), ("taskId", "invalid"), ("createdAt", "invalid"),
])
def test_field_issues(draft: dict, field: str, value: object) -> None:
    """Every invalid field identifies its exact contract field path."""
    section, _, name = field.partition(".")
    if name:
        draft.setdefault(section, {})[name] = value
    else:
        draft[section] = value
    issues, _ = validate(draft)
    assert any(x["field"] == field and x["severity"] == "error" for x in issues)


def test_eight_hundred_rounds_is_allowed(draft: dict) -> None:
    draft["goal"]["maxRounds"] = 800
    issues, normalized = validate(draft)
    assert not [item for item in issues if item["severity"] == "error"]
    assert normalized["goal"]["maxRounds"] == 800


def test_new_draft_defaults_to_no_round_limit_and_thirty_minutes(draft: dict) -> None:
    draft["goal"].pop("maxRounds")
    draft["goal"].pop("deadlineMinutes")
    issues, normalized = validate(draft)
    assert not [item for item in issues if item["severity"] == "error"]
    assert "maxRounds" not in normalized["goal"]
    assert normalized["goal"]["deadlineMinutes"] == 30


@pytest.mark.parametrize("edition,switch", [
    ("standard", "irreversible"), ("lite", "irreversible"),
    ("lite", "systemWrite"), ("standard", "computerUse"),
])
def test_capabilities(api: Api, draft: dict, edition: str, switch: str) -> None:
    """Edition and actual base capabilities both restrict requested switches."""
    draft.update(edition=edition, allow={switch: True})
    response = api.validate(draft)
    assert response["ok"]
    assert any(x["code"] == "E_CAPABILITY" and x["field"] == "allow." + switch
               for x in response["data"]["issues"])


def test_warnings_and_defaults(api: Api, draft: dict, tmp_path: Path) -> None:
    """Attachment count/size and risky objectives warn without blocking."""
    attachment = tmp_path / "large.bin"
    with attachment.open("wb") as stream:
        stream.truncate(21 * 1024 * 1024)
    draft["goal"]["objective"] = "检查系统驱动"
    draft["context"] = {"attachments": [
        {"name": f"file-{i}.bin", "path": str(attachment)} for i in range(6)]}
    response = api.validate(draft)["data"]
    assert len(response["issues"]) == 8
    assert all(x["severity"] == "warning" for x in response["issues"])
    normalized = response["normalized"]
    assert normalized["allow"] == dict(computerUse=False, irreversible=False, systemWrite=False)
    assert "taskId" in draft and "createdAt" in draft
    assert api.validate(deepcopy(normalized))["data"]["normalized"] == normalized


def test_install_task_requires_explicit_system_write_permission(draft: dict) -> None:
    draft["goal"]["objective"] = "安装 QQ 并确认能够正常打开"
    draft.setdefault("allow", {})["computerUse"] = True
    issues, _ = validate(draft)
    capability = next(item for item in issues if item["field"] == "allow.systemWrite")
    assert capability["code"] == "E_CAPABILITY"
    draft["allow"]["systemWrite"] = True
    issues, _ = validate(draft)
    assert not any(item["field"] == "allow.systemWrite" for item in issues)


@pytest.mark.parametrize("malformed", [None, [], "text", {"model": []}, {"goal": None}])
def test_malformed(api: Api, malformed: object) -> None:
    """Bad bridge inputs always produce a JSON-compatible envelope."""
    response = api.validate(malformed)
    assert "ok" in response
    if response["ok"]:
        assert response["data"]["issues"]
    assert not api.build()["ok"]
