"""Executor verification against the actual demo package and adversarial inputs."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import zipfile

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from builder.executor import loader as loader_module
from builder.executor.errors import ExecutorError
from builder.executor.loader import TaskLoader


DEMO = Path(__file__).parent / "demo" / "orders" / "OneShot-standard-T-20261029-001.zip"


@pytest.fixture
def package(tmp_path: Path) -> Path:
    with zipfile.ZipFile(DEMO) as archive:
        archive.extractall(tmp_path / "extracted")
    return tmp_path / "extracted" / "OneShot"


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True,
                               indent=2) + "\n", encoding="utf-8")


def sign_package(root: Path, key: Ed25519PrivateKey | None = None) -> bytes:
    key = key or Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    (root / "pubkey.pem").write_bytes(public)
    entries = []
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        if path.is_file() and name not in {"config/manifest.json", "config/signature.bin"}:
            raw = path.read_bytes()
            entries.append({"path": name, "sha256": hashlib.sha256(raw).hexdigest(),
                            "sizeBytes": len(raw)})
    manifest = root / "config" / "manifest.json"
    write_json(manifest, {"files": entries})
    (root / "config" / "signature.bin").write_bytes(key.sign(manifest.read_bytes()))
    return public


def change_task(root: Path, section: str, name: str, value: object) -> None:
    path = root / "config" / "task.pack.json"
    task = json.loads(path.read_bytes())
    target = task[section] if section else task
    target[name] = value
    write_json(path, task)
    sign_package(root)


def assert_error(root: Path, code: str, **kwargs: object) -> ExecutorError:
    with pytest.raises(ExecutorError) as error:
        TaskLoader(**kwargs).load(root)
    assert error.value.code == code, error.value.as_dict()
    return error.value


def test_actual_demo_load_is_readonly_and_secret_not_in_repr(package: Path) -> None:
    before = {p.relative_to(package): p.read_bytes() for p in package.rglob("*") if p.is_file()}
    loaded = TaskLoader().load(package)
    assert loaded.root == package.absolute()
    assert loaded.task["taskId"] == "T-20261029-001"
    assert loaded.task["goal"]["objective"] == "Test headless packaging"
    assert loaded.task_bytes == before[Path("config/task.pack.json")]
    assert loaded.secret == "test-key-only"
    assert loaded.secret not in repr(loaded)
    assert loaded.capabilities == frozenset()
    assert {p.relative_to(package): p.read_bytes() for p in package.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize("raw", [b"{", b"[]", b"{\"goal\":NaN}", b"{\"goal\":1,\"goal\":2}", b"\xff"])
def test_invalid_task_json(package: Path, raw: bytes) -> None:
    (package / "config" / "task.pack.json").write_bytes(raw)
    assert_error(package, "E_PACK_INVALID")


@pytest.mark.parametrize("mutation", ["replace", "delete", "extra", "size"])
def test_payload_integrity(package: Path, mutation: str) -> None:
    payload = package / "bases" / "payload.bin"
    if mutation == "replace":
        raw = bytearray(payload.read_bytes())
        raw[0] ^= 1
        payload.write_bytes(raw)
    elif mutation == "delete":
        payload.unlink()
    elif mutation == "extra":
        (package / "unlisted.txt").write_text("not signed", encoding="utf-8")
    else:
        with payload.open("ab") as stream:
            stream.write(b"extra")
    assert_error(package, "E_PACK_TAMPERED")


@pytest.mark.parametrize("mutation", ["corrupt", "short", "delete"])
def test_signature_failure(package: Path, mutation: str) -> None:
    signature = package / "config" / "signature.bin"
    if mutation == "delete":
        signature.unlink()
    elif mutation == "short":
        signature.write_bytes(b"x")
    else:
        raw = bytearray(signature.read_bytes())
        raw[0] ^= 1
        signature.write_bytes(raw)
    assert_error(package, "E_PACK_UNTRUSTED")


def test_version_gate_after_signature(package: Path) -> None:
    change_task(package, "", "specVersion", 99)
    assert_error(package, "E_PACK_VERSION")


def test_loader_accepts_eight_hundred_rounds(package: Path) -> None:
    change_task(package, "goal", "maxRounds", 800)
    loaded = TaskLoader().load(package)
    assert loaded.task["goal"]["maxRounds"] == 800


def test_loader_accepts_task_without_round_limit(package: Path) -> None:
    path = package / "config" / "task.pack.json"
    task = json.loads(path.read_bytes())
    task["goal"].pop("maxRounds")
    write_json(path, task)
    sign_package(package)
    loaded = TaskLoader().load(package)
    assert "maxRounds" not in loaded.task["goal"]


@pytest.mark.parametrize(("section", "name", "value"), [
    ("", "specVersion", True), ("", "taskId", "../../report"),
    ("goal", "objective", ""), ("goal", "objective", "x" * 201),
    ("goal", "successCriteria", []), ("goal", "successCriteria", ["x" * 101]),
    ("goal", "maxRounds", 0), ("goal", "maxRounds", 1001), ("goal", "maxRounds", True),
    ("goal", "deadlineMinutes", 241), ("goal", "deadlineMinutes", 0.01),
    ("allow", "computerUse", "false"), ("model", "baseUrl", "http://example.com"),
    ("model", "baseUrl", "https://user:secret@example.com"),
    ("model", "baseUrl", "https://example.com:bad"),
    ("model", "apiKey", "must-not-be-inline"), ("model", "model", ""),
    ("model", "vision", 1), ("diagnostics", "enabled", "yes"),
    ("context", "attachments", ["../outside.txt"]),
])
def test_signed_task_schema(package: Path, section: str, name: str, value: object) -> None:
    change_task(package, section, name, value)
    assert_error(package, "E_PACK_INVALID")


def test_attachment_names_cannot_differ_only_by_case(package: Path) -> None:
    (package / "context").mkdir(exist_ok=True)
    (package / "context" / "file.txt").write_text("signed attachment", encoding="utf-8")
    change_task(package, "context", "attachments", ["file.txt", "FILE.TXT"])
    assert_error(package, "E_PACK_INVALID")


@pytest.mark.parametrize("raw", [b"{", b"[]", b'{"files":[]}', b'{"files":[{}]}'])
def test_invalid_manifest_json_or_schema(package: Path, raw: bytes) -> None:
    (package / "config" / "manifest.json").write_bytes(raw)
    assert_error(package, "E_PACK_INVALID")


def test_irreversible_task_remains_outside_weak_boundary(package: Path) -> None:
    change_task(package, "allow", "irreversible", True)
    assert_error(package, "E_CAPABILITY", capabilities={"computer_ui", "system_write", "irreversible"})


def test_standard_system_write_requires_executor_capability(package: Path) -> None:
    change_task(package, "allow", "systemWrite", True)
    assert_error(package, "E_CAPABILITY", capabilities={"computer_ui"})
    loaded = TaskLoader(capabilities={"computer_ui", "system_write"}, edition="standard").load(package)
    assert loaded.task["allow"]["systemWrite"] is True


def test_lite_cannot_request_system_write(package: Path) -> None:
    change_task(package, "", "edition", "lite")
    change_task(package, "allow", "systemWrite", True)
    assert_error(package, "E_CAPABILITY", capabilities={"computer_ui", "system_write"}, edition="lite")


@pytest.mark.parametrize("edition", ["full", "unknown"])
def test_unsupported_edition(package: Path, edition: str) -> None:
    change_task(package, "", "edition", edition)
    assert_error(package, "E_CAPABILITY")


def test_expected_edition_must_match(package: Path) -> None:
    assert_error(package, "E_CAPABILITY", edition="lite")


def test_capability_is_executor_owned(package: Path) -> None:
    change_task(package, "allow", "computerUse", True)
    base = json.loads((package / "base.json").read_bytes())
    base["capabilities"] = ["computer_ui"]
    write_json(package / "base.json", base)
    sign_package(package)
    assert_error(package, "E_CAPABILITY")
    loaded = TaskLoader(capabilities={"computer_ui"}, edition="standard").load(package)
    assert loaded.capabilities == frozenset({"computer_ui"})


def test_optional_publisher_pin(package: Path) -> None:
    public = (package / "pubkey.pem").read_bytes()
    assert TaskLoader(trusted_public_key=public).load(package).task["edition"] == "standard"
    unrelated = Ed25519PrivateKey.generate().public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    assert_error(package, "E_PACK_UNTRUSTED", trusted_public_key=unrelated)
    assert_error(package, "E_PACK_UNTRUSTED", trusted_public_key=b"invalid PEM")


@pytest.mark.parametrize("name", ["../outside", "/absolute", "C:/outside", "config\\file",
                                  "config/a:stream", "config/NUL.txt", "config/end.",
                                  "config/COM1", "config//file", "config/./file"])
def test_manifest_rejects_unsafe_paths(package: Path, name: str) -> None:
    path = package / "config" / "manifest.json"
    manifest = json.loads(path.read_bytes())
    manifest["files"][0]["path"] = name
    write_json(path, manifest)
    assert_error(package, "E_PACK_INVALID")


def test_manifest_rejects_case_duplicate(package: Path) -> None:
    path = package / "config" / "manifest.json"
    manifest = json.loads(path.read_bytes())
    extra = dict(manifest["files"][0])
    extra["path"] = extra["path"].upper()
    manifest["files"].append(extra)
    write_json(path, manifest)
    assert_error(package, "E_PACK_INVALID")


def test_declared_attachment_must_exist(package: Path) -> None:
    change_task(package, "context", "attachments", ["missing.txt"])
    assert_error(package, "E_PACK_TAMPERED")


def test_non_utf8_model_secret(package: Path) -> None:
    (package / "config" / "model.key").write_bytes(b"\xff")
    sign_package(package)
    assert_error(package, "E_PACK_INVALID")


def test_links_are_not_followed(package: Path, tmp_path: Path) -> None:
    outside = tmp_path / "private.txt"
    outside.write_text("private", encoding="utf-8")
    try:
        (package / "link.txt").symlink_to(outside)
    except OSError:
        pytest.skip("Windows account cannot create symbolic links")
    assert_error(package, "E_PACK_INVALID")


def test_task_bytes_cannot_change_between_parse_and_verification(package: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    original = loader_module._read

    def race(path: Path, label: str, code: str = "E_PACK_INVALID") -> bytes:
        raw = original(path, label, code)
        if path.name == "task.pack.json":
            change_task(package, "goal", "objective", "Changed during validation")
        return raw

    monkeypatch.setattr(loader_module, "_read", race)
    assert_error(package, "E_PACK_TAMPERED")


def test_verified_secret_is_not_reopened_after_signature(package: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    original = TaskLoader._verify

    def race(self: TaskLoader, public: bytes, signature: bytes, manifest: bytes) -> None:
        original(self, public, signature, manifest)
        (package / "config" / "model.key").write_text("unverified-secret", encoding="utf-8")

    monkeypatch.setattr(TaskLoader, "_verify", race)
    assert TaskLoader().load(package).secret == "test-key-only"
