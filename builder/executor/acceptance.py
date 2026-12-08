"""Create a tiny signed Notepad acceptance task, never execute a source order.

Credentials may be copied only from an explicitly named, successfully verified
model package. The model endpoint is preserved. No secret is printed or put in
argv, environment, metadata or a signing-private-key file.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import uuid
import zipfile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from .errors import ExecutorError
from .loader import TaskLoader
from .package import extract_package


def _json_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def build_acceptance(destination: Path, *, model_package: Path | None = None,
                     max_rounds: int = 12, mode: str = "notepad", ask_user: bool = False,
                     engine: str = "windows-use") -> dict:
    destination = Path(destination).resolve()
    if destination.exists():
        raise ExecutorError("E_PACK_INVALID", "验收输出目录已存在，请使用全新目录")
    if not 1 <= max_rounds <= 1000:
        raise ValueError("max_rounds must be 1..1000")
    if mode not in {"notepad", "workspace"}:
        raise ValueError("mode must be notepad or workspace")
    if engine not in {"windows-use", "dsh"}:
        raise ValueError("engine must be windows-use or dsh")
    destination.parent.mkdir(parents=True, exist_ok=True)
    # This extraction is temporary input inspection, not an executable install.
    # TemporaryDirectory owns only its freshly created bounded container.
    with tempfile.TemporaryDirectory(prefix="oneshot-model-source-", dir=destination.parent) as temporary:
        source = None
        if model_package is not None:
            path = Path(model_package).resolve()
            root = path if path.is_dir() else extract_package(path, Path(temporary))
            source = TaskLoader(capabilities=("computer_ui",)).load(root)
        stamp = datetime.now(timezone.utc)
        identifier = f"T-{stamp:%Y%m%d}-901"
        milestone = "E2" if engine == "windows-use" else "E3"
        marker = f"OneShot {milestone} 中文验收 {stamp:%Y-%m-%d %H:%M:%S} UTC {uuid.uuid4().hex[:8]}"
        model = source.task["model"] if source else {
            "baseUrl": "https://example.invalid/v1", "model": "not-configured", "vision": False}
        secret = source.secret if source else "TEST-ONLY-NO-LIVE-MODEL"
        if source and (not secret.strip() or model["baseUrl"].startswith("https://example.")):
            raise ExecutorError("E_PACK_INVALID", "指定模型包没有可用于真实验收的模型设置")
        objective = "只打开本次新建的记事本，输入「" + marker + "」，然后用 ask_tool 请验收员观察并确认，最后报告实际结果。"
        criteria = ["仅操作本次启动的记事本，编辑区包含指定中文标记", "结束前通过 ask_tool 等待验收员确认；不保存或改动现有用户文件"]
        if mode == "workspace":
            objective = "用 workspace_file_tool 在会话输出区创建 acceptance.txt，内容为「" + marker + "」，读回核对后完成。不得访问桌面或其他文件。"
            criteria = ["path 参数必须正好为 acceptance.txt；工具已限定到 output 目录，不要再加 output/ 前缀",
                        "会话 output/acceptance.txt 包含指定标记", "通过 workspace_file_tool 读回核对，不访问桌面或其他文件"]
            if ask_user:
                objective = "第一步必须通过 ask_tool 询问用户是否继续；收到回复再执行。" + objective
                criteria.insert(0, "在文件操作前通过 ask_tool 询问用户")
        if engine == "dsh":
            objective = objective.replace("workspace_file_tool", "workspace_file").replace("ask_tool", "ask")
            criteria = [item.replace("workspace_file_tool", "workspace_file").replace("ask_tool", "ask") for item in criteria]
            if mode == "notepad":
                objective = "使用 notepad_document 工具（open/write/read）完成以下任务：" + objective
            objective += "满足标准后必须调用 finish_goal 并给出实际结果摘要。"
        edition = "lite" if engine == "windows-use" else "standard"
        base_version = "windows-use-0.8.1-e2" if engine == "windows-use" else "dsh-0.2.1-rc.3-e3"
        task = {"specVersion": 1, "taskId": identifier, "edition": edition, "baseVersion": base_version,
                "createdAt": stamp.isoformat(), "goal": {"objective": objective,
                "successCriteria": criteria,
                "maxRounds": max_rounds, "deadlineMinutes": 5},
                "allow": {"computerUse": mode == "notepad", "systemWrite": False, "irreversible": False},
                "model": model, "context": {"note": f"此为专用 {milestone} 验收；不得执行模型来源包中的原任务。", "attachments": []},
                "diagnostics": {"enabled": False, "recipient": ""}}
        destination.mkdir()
        root = destination / "OneShot"
        (root / "config").mkdir(parents=True)
        (root / "context").mkdir()
        task_bytes = _json_bytes(task)
        (root / "config/task.pack.json").write_bytes(task_bytes)
        (root / "config/model.key").write_text(secret, encoding="utf-8")
        key = Ed25519PrivateKey.generate()
        (root / "pubkey.pem").write_bytes(key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))
        entries = []
        for path in sorted(root.rglob("*")):
            if path.is_file():
                raw = path.read_bytes()
                entries.append({"path": path.relative_to(root).as_posix(), "sha256": hashlib.sha256(raw).hexdigest(), "sizeBytes": len(raw)})
        manifest = _json_bytes({"files": entries})
        (root / "config/manifest.json").write_bytes(manifest)
        (root / "config/signature.bin").write_bytes(key.sign(manifest))
        archive_path = destination / ("OneShot-" + milestone + "-" + mode + ".zip")
        with zipfile.ZipFile(archive_path, "x", zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(root.rglob("*")):
                if path.is_file():
                    archive.write(path, "OneShot/" + path.relative_to(root).as_posix())
        TaskLoader(capabilities=("computer_ui",), edition=edition).load(root)
        # One credential-bearing copy is sufficient. Retain only the signed ZIP.
        shutil.rmtree(root)
        metadata = {"taskId": identifier, "package": str(archive_path), "marker": marker,
                    "liveModelConfigured": source is not None, "engine": engine, "mode": mode, "askUser": ask_user, "maxRounds": max_rounds,
                    "deadlineMinutes": 5, "taskSha256": hashlib.sha256(task_bytes).hexdigest(),
                    "packageSha256": hashlib.sha256(archive_path.read_bytes()).hexdigest(),
                    "note": "验收包含模型密钥，不要公开分享；源码签名私钥仅在内存，不落盘。"}
        (destination / "acceptance.json").write_bytes(_json_bytes(metadata))
        return metadata


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成记事本专用签名验收包，不执行任何桌面动作")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--model-package", type=Path, help="明确指定只借用模型配置的已签名包；不执行其原任务")
    parser.add_argument("--max-rounds", type=int, default=12)
    parser.add_argument("--mode", choices=("notepad", "workspace"), default="notepad")
    parser.add_argument("--ask-user", action="store_true", help="workspace 验收先通过核心询问用户")
    parser.add_argument("--engine", choices=("windows-use", "dsh"), default="windows-use")
    args = parser.parse_args(argv)
    try:
        result = build_acceptance(args.output_dir, model_package=args.model_package, max_rounds=args.max_rounds,
                                  mode=args.mode, ask_user=args.ask_user, engine=args.engine)
        print(json.dumps(result, ensure_ascii=True, indent=2))
        return 0
    except (ExecutorError, OSError, ValueError) as exc:
        error = exc.as_dict() if isinstance(exc, ExecutorError) else {"code": "E_PACK_INVALID", "type": type(exc).__name__}
        print(json.dumps({"error": error}, ensure_ascii=True))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
