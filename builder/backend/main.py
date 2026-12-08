"""Desktop entry point and a complete UI-independent build command."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import subprocess
import time

from .api import Api
from .common import BackendError, PROJECT, STATE, atomic_json, error_dict
from .engine import TERMINAL


def main(argv: list[str] | None = None) -> int:
    """Start the native desktop shell or build a draft headlessly."""
    parser = argparse.ArgumentParser(description="OneShot Builder")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--draft", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--bases", type=Path)
    parser.add_argument("--state-dir", type=Path, default=STATE)
    args = parser.parse_args(argv)
    api = Api(args.state_dir)
    draft: dict = {}
    try:
        patch = {}
        if args.out:
            patch["outputDir"] = str(args.out.absolute())
        if args.bases:
            patch["basesDir"] = str(args.bases.absolute())
        if patch:
            response = api.saveSettings(patch)
            if not response["ok"]:
                print(json.dumps(response, ensure_ascii=False))
                return 1
        if args.headless:
            if not args.draft:
                raise BackendError("E_SCHEMA", "无界面构建需要 --draft 参数")
            try:
                draft = json.loads(args.draft.read_text(encoding="utf-8-sig"))
            except (ValueError, UnicodeError):
                raise BackendError("E_SCHEMA", "Draft 文件不是合法的 UTF-8 JSON") from None
            checked = api.validate(draft)
            if not checked["ok"]:
                print(json.dumps(checked, ensure_ascii=False))
                return 1
            errors = [item for item in checked["data"]["issues"] if item["severity"] == "error"]
            if errors:
                code = "E_CAPABILITY" if any(x["code"] == "E_CAPABILITY" for x in errors) else "E_SCHEMA"
                raise BackendError(code, "任务校验失败", {"issues": errors})
            draft = checked["data"]["normalized"]
            atomic_json(args.draft, draft)
            submitted = api.build(draft)
            if not submitted["ok"]:
                print(json.dumps(submitted, ensure_ascii=False))
                return 1
            order_id = submitted["data"]["orderId"]
            while True:
                response = api.status(order_id)
                if not response["ok"]:
                    print(json.dumps(response, ensure_ascii=False))
                    return 1
                status = response["data"]
                if status["state"] in TERMINAL:
                    result = {"ok": True, "data": status["result"]} if status["state"] == "done" else {
                        "ok": False, "error": status["error"]}
                    print(json.dumps(result, ensure_ascii=False))
                    return 0 if result["ok"] else 1
                time.sleep(0.05)
        shell = PROJECT / "builder" / "shell" / "bin" / "OneShotShell.exe"
        if not shell.is_file():
            raise BackendError("E_IO", "请先运行 builder/shell/build-shell.cmd 编译桌面壳")
        return subprocess.run([str(shell), "--state-dir", str(args.state_dir.absolute())],
                              cwd=PROJECT, check=False).returncode
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        model = draft.get("model", {}) if isinstance(draft, dict) else {}
        secret = model.get("apiKey", "") if isinstance(model, dict) else ""
        print(json.dumps({"ok": False, "error": error_dict(exc, secret if isinstance(secret, str) else "")},
                         ensure_ascii=False))
        return 1
    finally:
        api._service.builds.shutdown()


if __name__ == "__main__":
    sys.exit(main())
