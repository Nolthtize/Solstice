"""Fetch model identifiers without exposing credentials or following redirects."""
import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .common import BackendError


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def list_models(options: object) -> dict:
    if not isinstance(options, dict):
        raise BackendError("E_SCHEMA", "模型配置无效")
    url, key = options.get("baseUrl"), options.get("apiKey")
    if not isinstance(url, str) or not isinstance(key, str) or len(url) > 2048 or len(key) > 4096:
        raise BackendError("E_SCHEMA", "模型配置无效")
    try:
        parts = urlsplit(url.strip())
        if parts.scheme.lower() != "https" or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError()
        endpoint = url.rstrip("/") + "/models"
        headers = {"Accept": "application/json"}
        if key:
            headers["Authorization"] = "Bearer " + key
        with build_opener(_NoRedirect()).open(Request(endpoint, headers=headers), timeout=10) as response:
            data = response.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024:
            raise ValueError()
        payload = json.loads(data)
        entries = payload.get("data", []) if isinstance(payload, dict) else []
        if not isinstance(entries, list):
            raise ValueError()
        return {"models": [{"id": item["id"]} for item in entries[:1000]
                           if isinstance(item, dict) and isinstance(item.get("id"), str)
                           and 0 < len(item["id"]) <= 512]}
    except HTTPError as exc:
        raise BackendError("E_MODEL_AUTH" if exc.code in (401, 403) else "E_MODEL",
                           "API Key 无效" if exc.code in (401, 403) else "模型服务请求失败") from None
    except (ValueError, OSError, URLError, json.JSONDecodeError):
        raise BackendError("E_MODEL", "无法连接到这个地址") from None
