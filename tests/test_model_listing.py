import io
from urllib.error import HTTPError

from builder.backend.api import Api
from builder.backend.bridge import dispatch
from builder.backend import models


class Response:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size):
        return b'{"data":[{"id":"model-a"},{"id":"model-b"}]}'


def test_model_listing_uses_backend_bridge_and_bearer(api: Api, monkeypatch):
    class Opener:
        def open(self, request, timeout):
            assert request.full_url == "https://example.com/v1/models"
            assert request.get_header("Authorization") == "Bearer test-secret"
            return Response()
    monkeypatch.setattr(models, "build_opener", lambda *args: Opener())
    result = dispatch(api, {"id": 1, "method": "listModels", "args": [{
        "baseUrl": "https://example.com/v1", "apiKey": "test-secret"}]})
    assert result["result"] == {"ok": True, "data": {"models": [{"id": "model-a"}, {"id": "model-b"}]}}


def test_model_listing_does_not_expose_service_error_or_key(api: Api, monkeypatch):
    class Opener:
        def open(self, request, timeout):
            raise HTTPError(request.full_url, 401, "test-secret", {}, io.BytesIO(b"test-secret"))
    monkeypatch.setattr(models, "build_opener", lambda *args: Opener())
    result = api.listModels({"baseUrl": "https://example.com/v1", "apiKey": "test-secret"})
    assert not result["ok"] and result["error"]["code"] == "E_MODEL_AUTH"
    assert "test-secret" not in str(result)


def test_model_listing_rejects_embedded_credentials(api: Api):
    result = api.listModels({"baseUrl": "https://user:pass@example.com/v1", "apiKey": "test-secret"})
    assert not result["ok"]
