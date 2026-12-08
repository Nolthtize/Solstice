"""A single short model request using only a named signed package; no desktop."""
import argparse
import json
from pathlib import Path
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request

from .errors import ExecutorError
from .loader import TaskLoader
from .package import extract_package


def probe(package: Path) -> dict:
    with tempfile.TemporaryDirectory(prefix="oneshot-model-probe-") as temporary:
        package = package.resolve()
        root = package if package.is_dir() else extract_package(package, Path(temporary))
        loaded = TaskLoader(capabilities=("computer_ui",)).load(root)
        model, secret = loaded.task["model"], loaded.secret.strip()
        if not secret:
            raise ExecutorError("E_MODEL", "模型密钥为空")
        endpoint = model["baseUrl"].rstrip("/") + "/chat/completions"
        request = Request(endpoint, data=json.dumps({"model": model["model"],
            "messages": [{"role": "user", "content": "Reply with OK."}],
            "max_tokens": 8, "stream": False}).encode("utf-8"), headers={
                "Content-Type": "application/json", "Authorization": "Bearer " + secret}, method="POST")
        result = {"taskId": loaded.task["taskId"], "model": model["model"],
                  "endpoint": endpoint, "desktopAccessed": False, "passed": False}
        started = time.monotonic()
        try:
            # Provider redirects must not forward the task credential elsewhere.
            from urllib.request import HTTPRedirectHandler, build_opener

            class NoRedirect(HTTPRedirectHandler):
                def redirect_request(self, *args, **kwargs):
                    return None

            with build_opener(NoRedirect).open(request, timeout=35) as response:
                raw = response.read(1024 * 1024)
                payload = json.loads(raw)
                if not isinstance(payload, dict) or not isinstance(payload.get("choices"), list) or not payload["choices"]:
                    raise ValueError("Expected nonempty OpenAI-compatible choices")
                result.update(passed=True, httpStatus=response.status)
        except HTTPError as exc:
            # Provider error bodies can echo credentials with arbitrary JSON
            # escapes. Status is sufficient for this connectivity probe; keep
            # raw untrusted bodies out of local logs and chat output entirely.
            result.update(httpStatus=exc.code, errorType="HTTPError", error="Provider rejected model probe; response body omitted")
            exc.close()
        except (URLError, ValueError, OSError, RecursionError) as exc:
            result.update(errorType=type(exc).__name__, error=str(exc).replace(secret, "[REDACTED]"))
        result["elapsedSeconds"] = round(time.monotonic() - started, 3)
        return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="一次固定短请求验证签名任务的模型配置；不访问桌面")
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        result = probe(args.package)
    except (ExecutorError, OSError, ValueError, RecursionError) as exc:
        result = {"passed": False, "error": exc.as_dict() if isinstance(exc, ExecutorError) else type(exc).__name__}
    raw = json.dumps(result, ensure_ascii=True, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(raw, encoding="utf-8")
    print(raw, end="")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
