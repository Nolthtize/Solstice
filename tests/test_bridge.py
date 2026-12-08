"""Native-shell JSON Lines contract, UTF-8 subprocess I/O and EOF cleanup."""
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
from threading import Event

import pytest

from builder.backend.api import Api
from builder.backend import assemble, hooks
from builder.backend.bridge import dispatch, serve
from builder.backend.common import PROJECT


@pytest.mark.parametrize("payload", [None, [], {"id": True, "method": "bases"},
    {"id": 1, "method": "__getattribute__", "args": ["_service"]},
    {"id": 2, "method": "getSettings", "args": {}},
    {"id": 3, "method": "_service"}])
def test_reject_non_contract_calls(api: Api, payload: object) -> None:
    response = dispatch(api, payload)
    assert not response["result"]["ok"]
    assert response["result"]["error"]["code"] == "E_SCHEMA"


def test_invalid_line_then_chinese_settings(api: Api) -> None:
    request = {"id": "中文请求", "method": "saveSettings", "args": [{
        "defaultRecipient": "测试接收人", "defaultModel": {"model": "中文模型"}}]}
    incoming = StringIO("{invalid json}\n" + json.dumps(request, ensure_ascii=False) + "\n")
    outgoing = StringIO()
    serve(api, incoming, outgoing, StringIO())
    invalid, saved = map(json.loads, outgoing.getvalue().splitlines())
    assert invalid["id"] is None and invalid["result"]["error"]["code"] == "E_SCHEMA"
    assert saved["id"] == "中文请求"
    assert saved["result"]["data"]["defaultRecipient"] == "测试接收人"


def test_stdout_is_only_protocol(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    original = api.getSettings

    def noisy() -> dict:
        print("diagnostic from an API dependency")
        return original()

    monkeypatch.setattr(api, "getSettings", noisy)
    outgoing, errors = StringIO(), StringIO()
    serve(api, StringIO('{"id":1,"method":"getSettings","args":[]}\n'), outgoing, errors)
    assert json.loads(outgoing.getvalue())["result"]["ok"]
    assert errors.getvalue() == "diagnostic from an API dependency\n"


def test_eof_cancels_active_build(api: Api, draft: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    entered = Event()
    original = assemble.copy_file

    def slow(source: Path, target: Path) -> None:
        entered.set()
        assert hooks.cancel_event.get().wait(3)
        original(source, target)

    # Wait for shutdown to signal cancellation while the build is inside a copy.
    monkeypatch.setattr(assemble, "copy_file", slow)
    order_id = api.build(draft)["data"]["orderId"]
    assert entered.wait(3)
    serve(api, StringIO(), StringIO(), StringIO())
    status = api.status(order_id)["data"]
    assert status["state"] == "cancelled"
    output = Path(api.getSettings()["data"]["outputDir"])
    assert not list(output.glob("*.zip"))
    assert not list((output / ".work").iterdir())


def test_subprocess_utf8_and_clean_eof(tmp_path: Path) -> None:
    requests = [
        {"id": 1, "method": "saveSettings", "args": [{"defaultRecipient": "中文接收人"}]},
        {"id": 2, "method": "getSettings", "args": []},
        {"id": 3, "method": "status", "args": ["unknown"]},
    ]
    result = subprocess.run([sys.executable, "-B", "-u", "-m", "builder.backend.bridge",
        "--state-dir", str(tmp_path / "中文 状态")], cwd=PROJECT,
        input="\n".join(json.dumps(item, ensure_ascii=False) for item in requests) + "\n",
        capture_output=True, encoding="utf-8", timeout=15)
    assert result.returncode == 0, result.stderr
    responses = list(map(json.loads, result.stdout.splitlines()))
    assert [item["id"] for item in responses] == [1, 2, 3]
    assert responses[1]["result"]["data"]["defaultRecipient"] == "中文接收人"
    assert responses[2]["result"]["error"]["code"] == "E_SCHEMA"
