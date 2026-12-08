"""Self-contained E1 reports, written atomically without copying package secrets."""
from __future__ import annotations

import csv
from html import escape
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
from typing import Any
import zipfile


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)


def _utf8(value: str) -> bytes:
    """Escape lone surrogates without losing external diagnostic text.

    Pipe/OS text can contain surrogateescape code points. JSON preserves them
    as reversible Unicode escapes; readable entries show the same escape
    explicitly. Valid Unicode, including Chinese and emoji, stays UTF-8.
    """
    return value.encode("utf-8", errors="backslashreplace")


def _text(value: Any) -> str:
    if value is None:
        return "—"
    return value if isinstance(value, str) else _json(value)


def _pre(value: Any) -> str:
    return "<pre>" + escape(_text(value)) + "</pre>"


def _table(rows: list[tuple[str, Any]]) -> str:
    return "<table><tbody>" + "".join(
        "<tr><th>" + escape(label) + "</th><td>" + escape(_text(value)) + "</td></tr>"
        for label, value in rows) + "</tbody></table>"


def _literal(value: Any) -> list[str]:
    """Keep untrusted multiline text literal in Markdown, including HTML."""
    return ["    " + line for line in _text(value).splitlines()]


def _collection_scope(evidence: dict) -> str:
    simulated = evidence.get("simulated", True)
    engine = evidence.get("engine", "fake")
    prefix = "E1 使用假引擎；" if simulated or engine in {"fake", "FakeEngine"} else "本次使用真实引擎；"
    return prefix + "未采集 Windows 系统事件日志或实际截图。data/events.csv 仅保留列头，shots/ 为空。未产生隔离文件，因此无 restore.ps1。"


def _reading_records(records: list[dict], source: str) -> list[dict]:
    """Keep the readable timeline small; raw archive entries retain all data."""
    result = []
    for record in records:
        item = dict(record)
        data = item.get("data")
        if isinstance(data, dict) and isinstance(data.get("engineEvents"), list):
            data = dict(data)
            data["engineEvents"] = {"count": len(data["engineEvents"]), "details": source}
            if isinstance(data.get("goal"), dict) and "objective" in data["goal"]:
                data["goal"] = {key: value for key, value in data["goal"].items() if key != "objective"}
                data["goal"]["objectiveDetails"] = "task.pack"
            item["data"] = data
        result.append(item)
    return result


def _reading_evidence(evidence: dict) -> dict:
    result = dict(evidence)
    if isinstance(result.get("events"), list):
        result["events"] = {"count": len(result["events"]), "details": "data/evidence.json"}
    return result


def _summary(session: dict, actions: list[dict], events: list[dict], evidence: dict) -> str:
    state = session.get("state", "unknown")
    conclusion = {"done": "已完成", "failed": "失败", "cancelled": "用户已中止"}.get(state, state)
    lines = ["# OneShot 执行报告", ""]
    for label, value in (("任务", session.get("taskId")), ("结论", conclusion),
                         ("原因", session.get("reason")), ("开始", session.get("startedAt")),
                         ("结束", session.get("finishedAt")), ("轮次", session.get("rounds"))):
        lines += _literal(label + "：" + _text(value))
    lines.append("")
    if session.get("summary") is not None:
        lines += ["## 执行结论", "", *_literal(session["summary"]), ""]
    for title, value in (("动作与结果", _reading_records(actions, "data/actions.json")),
                         ("会话时间线", _reading_records(events, "data/session.jsonl")),
                         ("清理", session.get("cleanup", {})),
                         ("系统环境", session.get("environment", {})),
                         ("证据元数据", _reading_evidence(evidence)), ("提示", session.get("warnings", []))):
        lines += ["## " + title, ""]
        # Indented plain text remains readable without allowing task text to
        # introduce active HTML or a code-fence terminator in Markdown viewers.
        lines += _literal(value)
        lines.append("")
    lines += ["## 采集范围", "", _collection_scope(evidence), ""]
    return "\n".join(lines)


def _html(session: dict, actions: list[dict], events: list[dict], evidence: dict) -> str:
    state = session.get("state", "unknown")
    conclusion = {"done": "已完成", "failed": "失败", "cancelled": "用户已中止"}.get(state, state)
    rows = [("任务", session.get("taskId")), ("结论", conclusion),
            ("原因", session.get("reason")), ("开始", session.get("startedAt")),
            ("结束", session.get("finishedAt")), ("轮次", session.get("rounds"))]
    sections = [("执行结论", session.get("summary", conclusion)),
                ("动作与结果", _reading_records(actions, "data/actions.json")),
                ("会话时间线", _reading_records(events, "data/session.jsonl")),
                ("清理", session.get("cleanup", {})),
                ("系统环境", session.get("environment", {})),
                ("证据元数据", _reading_evidence(evidence)), ("提示", session.get("warnings", []))]
    return """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>OneShot 执行报告</title><style>
*{box-sizing:border-box}body{margin:0;background:#f5f7fa;color:#1f2329;font:14px/1.7 "Segoe UI","Microsoft YaHei",sans-serif}
main{max-width:1000px;margin:32px auto;padding:0 24px 32px}header,section{background:white;border:1px solid #dfe4eb;border-radius:8px;padding:20px 24px;margin-bottom:16px}
h1{font-size:25px;margin:0 0 16px}h2{font-size:18px;margin:0 0 12px}table{width:100%;border-collapse:collapse}th,td{text-align:left;vertical-align:top;padding:6px 10px;border-bottom:1px solid #edf0f4;white-space:pre-wrap;overflow-wrap:anywhere}
th{width:84px;color:#687180;font-weight:500}pre{margin:0;white-space:pre-wrap;overflow-wrap:anywhere;font:12px/1.7 Consolas,"Microsoft YaHei",monospace}.note{color:#687180}footer{font-size:12px;color:#687180}
</style></head><body><main><header><h1>OneShot 执行报告</h1>""" + _table(rows) + "</header>" + "".join(
        "<section><h2>" + escape(title) + "</h2>" + _pre(value) + "</section>"
        for title, value in sections) + '<section><h2>采集范围</h2><p class="note">' + escape(_collection_scope(evidence)) + """</p>
</section><footer>OneShot · 报告保留在用户指定位置；未包含 model.key 或签名私钥。</footer>
</main></body></html>"""


class ReportWriter:
    """Write only explicit structured data and the exact original TaskPack bytes.

    The session core must redact secret values before calling this boundary.
    Evidence is serialized as metadata; paths in it are never opened or copied.
    The caller chooses the destination outside its cleanup directories. An
    existing file at that exact destination is atomically replaced on success.
    """

    def write(self, destination: Path, *, task_bytes: bytes | None, session: dict,
              actions: list[dict], events: list[dict], evidence: dict) -> Path:
        destination = Path(destination).absolute()
        # Serialize before creating a partial file, so malformed report data
        # neither replaces an existing report nor leaves an incomplete archive.
        contents = {
            "index.html": _utf8(_html(session, actions, events, evidence)),
            "summary.md": _utf8(_summary(session, actions, events, evidence)),
            "data/actions.json": _utf8(_json(actions) + "\n"),
            "data/session.json": _utf8(_json(session) + "\n"),
            "data/session.jsonl": _utf8("".join(json.dumps(event, ensure_ascii=False,
                sort_keys=True, allow_nan=False) + "\n" for event in events)),
            "data/evidence.json": _utf8(_json(evidence) + "\n"),
        }
        csv_buffer = StringIO(newline="")
        csv.writer(csv_buffer, lineterminator="\n").writerow(
            ["time", "provider", "event_id", "level", "message"])
        contents["data/events.csv"] = _utf8(csv_buffer.getvalue())
        if task_bytes is not None:
            if not isinstance(task_bytes, bytes):
                raise TypeError("task_bytes must be bytes or None")
            contents["task.pack"] = task_bytes
        destination.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=destination.parent,
            prefix=destination.name + ".", suffix=".partial")
        try:
            with os.fdopen(descriptor, "wb") as stream:
                with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED,
                                     compresslevel=6, allowZip64=True) as archive:
                    for name, value in contents.items():
                        archive.writestr(name, value)
                    archive.writestr("shots/", b"")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
        finally:
            Path(temporary).unlink(missing_ok=True)
        return destination
