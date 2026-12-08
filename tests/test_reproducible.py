"""Verify complete repeated builds, archive metadata and signed payloads."""
from pathlib import Path
import json
import os
import zipfile

from builder.backend.api import Api
from builder.backend.pack import verify_zip
from conftest import build_done


def test_reproducible(api: Api, draft: dict, tmp_path: Path) -> None:
    """The same normalized Draft builds identically despite source timestamp changes."""
    attachment = tmp_path / "note.txt"
    attachment.write_text("attachment\n", encoding="utf-8")
    draft["context"] = {"attachments": [{"name": "note.txt", "path": str(attachment)}]}
    draft = api.validate(draft)["data"]["normalized"]
    first = build_done(api, draft)
    first_bytes = Path(first["result"]["zipPath"]).read_bytes()
    os.utime(attachment, (1000000, 1000000))
    second = build_done(api, draft)
    assert first["orderId"] != second["orderId"]
    assert first["result"]["sha256"] == second["result"]["sha256"]
    assert Path(second["result"]["zipPath"]).read_bytes() == first_bytes
    verify_zip(Path(second["result"]["zipPath"]))
    with zipfile.ZipFile(second["result"]["zipPath"]) as archive:
        assert archive.namelist() == sorted(archive.namelist())
        assert all(info.date_time == (1980, 1, 1, 0, 0, 0) for info in archive.infolist())
        task_raw = archive.read("OneShot/config/task.pack.json")
        task = json.loads(task_raw)
        assert "apiKey" not in task["model"] and draft["model"]["apiKey"].encode() not in task_raw
        assert task["context"]["attachments"] == ["note.txt"]
        assert archive.read("OneShot/config/model.key").decode() == draft["model"]["apiKey"]
        covered = {x["path"] for x in json.loads(archive.read("OneShot/config/manifest.json"))["files"]}
        assert {"profile/default.json", "context/note.txt", "config/model.key", "pubkey.pem"} <= covered
    assert draft["model"]["apiKey"] not in json.dumps(api.status(first["orderId"]))
    assert draft["model"]["apiKey"] not in json.dumps(api.orders())
    assert len(Api(api._service.state_dir).orders()["data"]) == 2
