"""Draft normalization and all validation rules from task spec section 5."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from pathlib import Path
import re

from .common import EDITIONS, safe_name


def validate(draft: dict) -> tuple[list[dict], dict]:
    """Return field issues and default-completed Draft, without external I/O."""
    issues: list[dict] = []

    def issue(field: str, message: str, code: str = "E_SCHEMA",
              severity: str = "error") -> None:
        issues.append({"field": field, "code": code, "message": message, "severity": severity})

    if not isinstance(draft, dict):
        issue("draft", "任务必须是对象")
        return issues, {}
    data = deepcopy(draft)
    defaults = {"goal": {"objective": "", "successCriteria": [],
                         "deadlineMinutes": 30},
                "context": {"note": "", "attachments": []},
                "model": {"baseUrl": "", "apiKey": "", "model": "", "vision": False},
                "allow": {"computerUse": False, "irreversible": False, "systemWrite": False},
                "diagnostics": {"enabled": True, "recipient": ""}}
    for section, values in defaults.items():
        if section in data and not isinstance(data[section], dict):
            issue(section, "字段必须是对象")
            data[section] = {}
        data[section] = {**values, **data.get(section, {})}
    data.setdefault("edition", "standard")
    for field, limit in (("objective", 200),):
        value = data["goal"][field]
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            issue("goal." + field, "目标必须为非空文本且不超过 200 字")
    criteria = data["goal"]["successCriteria"]
    if not isinstance(criteria, list) or not criteria or any(
            not isinstance(x, str) or not x.strip() or len(x) > 100 for x in criteria):
        issue("goal.successCriteria", "至少填写一条成功标准，每条不超过 100 字")
    if "maxRounds" in data["goal"]:
        value = data["goal"]["maxRounds"]
        if type(value) is not int or not 1 <= value <= 1000:
            issue("goal.maxRounds", "invalid maxRounds")
    for field, low, high in (("deadlineMinutes", 5, 240),):
        value = data["goal"][field]
        if type(value) is not int or not low <= value <= high:
            issue("goal." + field, "数值超出允许范围")
    for field in ("baseUrl", "apiKey", "model"):
        value = data["model"][field]
        if not isinstance(value, str) or not value.strip() or (
                field == "baseUrl" and not value.startswith("https://")):
            issue("model." + field, "模型配置不能为空，地址必须以 https:// 开头")
    for section, keys in (("allow", ("computerUse", "irreversible", "systemWrite")),
                          ("model", ("vision",)), ("diagnostics", ("enabled",))):
        for field in keys:
            if type(data[section][field]) is not bool:
                issue(section + "." + field, "字段必须是布尔值")
    recipient = data["diagnostics"]["recipient"]
    if not isinstance(recipient, str) or (data["diagnostics"]["enabled"] and not recipient.strip()):
        issue("diagnostics.recipient", "开启诊断时必须填写接收方式")
    if data["edition"] not in EDITIONS:
        issue("edition", "未知版本")
    if not isinstance(data["context"]["note"], str):
        issue("context.note", "备注必须是文本")
    attachments = data["context"]["attachments"]
    if not isinstance(attachments, list):
        issue("context.attachments", "附件必须是数组")
    else:
        if len(attachments) > 5:
            issue("context.attachments", "附件数量超过 5 个", severity="warning")
        names: set[str] = set()
        for index, item in enumerate(attachments):
            field = f"context.attachments.{index}"
            if not isinstance(item, dict) or not safe_name(item.get("name")):
                issue(field + ".name", "附件名称无效")
                continue
            if item["name"].casefold() in names:
                issue(field + ".name", "附件名称重复")
            names.add(item["name"].casefold())
            if not isinstance(item.get("path"), str) or not item["path"]:
                issue(field + ".path", "附件路径无效")
                continue
            try:
                if Path(item["path"]).stat().st_size > 20 * 1024 * 1024:
                    issue(field, "单个附件超过 20 MB", severity="warning")
            except OSError:
                issue(field + ".path", "附件文件不可读取", code="E_IO")
    objective = data["goal"]["objective"]
    if isinstance(objective, str) and any(word in objective for word in (
            "驱动", "系统", "分区", "格式化")) and not data["allow"]["irreversible"]:
        issue("goal.objective", "目标可能需要不可逆操作权限", severity="warning")
    if (isinstance(objective, str) and any(word in objective for word in (
            "安装", "下载并运行", "运行安装程序")) and not data["allow"]["systemWrite"]):
        issue("allow.systemWrite", "安装或运行外部程序需要勾选「系统与软件安装」权限",
              code="E_CAPABILITY")
    for field in ("taskId", "createdAt"):
        if field in data:
            try:
                if field == "taskId":
                    assert isinstance(data[field], str) and re.fullmatch(r"T-\d{8}-\d{3,}", data[field])
                else:
                    assert datetime.fromisoformat(data[field]).utcoffset() is not None
            except (AssertionError, ValueError, TypeError):
                issue(field, "任务标识或创建时间格式无效")
    if "outputName" in data and not safe_name(data["outputName"]):
        issue("outputName", "输出名称无效")
    return issues, data


def capability_issues(draft: dict, base: dict) -> list[dict]:
    """Check switches against edition limits and the selected base capabilities."""
    issues = []
    allow, edition = draft["allow"], draft["edition"]
    capabilities = base["capabilities"]
    for field, conflict in (
        ("irreversible", edition != "full" or "irreversible" not in capabilities),
        ("systemWrite", edition == "lite" or "system_write" not in capabilities),
        ("computerUse", "computer_ui" not in capabilities),
    ):
        if allow[field] and conflict:
            issues.append({"field": "allow." + field, "code": "E_CAPABILITY",
                           "message": "基座不支持此能力", "severity": "error"})
    return issues
