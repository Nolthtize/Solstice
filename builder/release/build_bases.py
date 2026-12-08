"""Convert verified receiver releases into task-free edition bases."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import zipfile

from builder.backend import bases
from builder.backend.common import APP_VERSION, files_under, json_bytes
from builder.executor.filesystem import io_path
from .build import PROJECT, reserve_output, verify_manifest


def create_base(source: Path, target: Path, edition: str) -> dict:
    if edition not in {"lite", "standard"}:
        raise ValueError("Only lite and standard execution bases are implemented")
    verify_manifest(source)
    manifest_bytes = (source / "release-manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    if manifest.get("edition") != edition or manifest.get("containsTaskOrUserState") is not False:
        raise ValueError("Receiver release does not match the selected edition")
    if not (source / "READY").is_file():
        raise ValueError("Receiver release is not ready")
    target.mkdir(parents=True, exist_ok=False)
    for entry in manifest["files"]:
        name = entry["path"]
        if Path(name).is_absolute() or ".." in Path(name).parts or "\\" in name:
            raise ValueError("Unsafe receiver inventory path")
        destination = target.joinpath(*name.split("/"))
        io_path(destination.parent).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(io_path(source / name), io_path(destination))
        raw = Path(io_path(destination)).read_bytes()
        if len(raw) != entry["sizeBytes"] or hashlib.sha256(raw).hexdigest() != entry["sha256"]:
            raise ValueError("Copied receiver file differs from its release inventory: " + name)
    if (source / "release-manifest.json").read_bytes() != manifest_bytes:
        raise ValueError("Receiver inventory changed while copying")
    engine = "windows-use" if edition == "lite" else "dsh"
    # A base's README is copied into every signed task. Describe both states
    # without carrying the standalone preview's "this package has no task" claim.
    (target / "README.txt").write_text(
        "OneShot 任务客户端\n\n"
        "正式交付是一个任务 EXE，直接双击即可；内部文件自动展开，无需用户解压。\n"
        "核对授权卡里的目标；同意后在同一窗口执行，报告 ZIP 自动保存。\n"
        "不同意会关闭窗口；报告保留，源任务目录不擅自删除。\n"
        "若本目录尚无任务配置，请先由制作端生成签名任务包，或用文件选择器打开已有签名包。\n\n"
        + ("精简版：随包 Windows-Use 运行时。\n" if edition == "lite" else
           "标准版：随包 Node 与 DSH 受限运行时，无需另装 Node/Python。\n")
        + "需要 Windows 10/11 x64、.NET Framework 4.8；新版基座已自带 Chromium/WebView2 与 VC++ 运行库，不要求另行安装。\n"
        "文件操作限本次工作输出区；桌面操作限本次绑定的经典记事本，不支持任意软件安装或系统修改。\n"
        "保持桌面解锁；执行期间不要用其他窗口覆盖会话记事本。\n"
        "停止前可确认；Ctrl+Alt+Q 可直接中止。报告和收尾完成后再关闭。\n"
        "依赖许可证随包保留；干净机器、真实模型 GUI 与正式分发许可仍需独立验收。\n",
        encoding="utf-8")
    version = "solstice-" + APP_VERSION + "-" + edition + ("-wu0.8.1" if edition == "lite" else "-dsh0.2.1-rc.3")
    capabilities = ["fs_read", "fs_write", "ask_user", "audit", "computer_ui"]
    if edition == "standard":
        capabilities.append("system_write")
    metadata = {"edition": edition, "version": version,
        "builtAt": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "capabilities": capabilities,
        "entry": "OneShot.exe",
        "runtime": {"formatVersion": 1, "engine": engine, "manifest": "base-manifest.json"},
        "sourceRelease": source.name, "sourceManifestSha256": hashlib.sha256(manifest_bytes).hexdigest()}
    if "webviewRuntime" in manifest:
        metadata["delivery"] = {"format": "single-exe-v1", "browserDirectory": "runtime/webview2"}
    if "vcRuntime" in manifest:
        metadata["vcRuntime"] = manifest["vcRuntime"]
    (target / "base.json").write_bytes(json_bytes(metadata))
    entries = [{"path": path.relative_to(target).as_posix(),
                "sizeBytes": os.stat(io_path(path)).st_size,
                "sha256": hashlib.sha256(Path(io_path(path)).read_bytes()).hexdigest()}
               for path in files_under(target)]
    (target / "base-manifest.json").write_bytes(json_bytes({"files": entries}))
    bases.verify(target, edition)
    return {"edition": edition, "engine": engine, "version": version, "files": len(entries),
            "sizeBytes": sum(os.stat(io_path(path)).st_size for path in files_under(target)),
            "sourceRelease": source.name}


def copy_bases(source: Path, target: Path, *, require_self_contained: bool = False) -> list[dict]:
    """Install both verified edition snapshots into a fresh maker distribution."""
    found = bases.scan(source)
    if any(not next(item for item in found if item["edition"] == edition)["ok"]
           for edition in ("lite", "standard")):
        raise ValueError("Both lite and standard runtime bases must be verified")
    if next(item for item in found if item["edition"] == "full")["ok"]:
        raise ValueError("Full execution is not part of this release")
    snapshots = {}
    for edition in ("lite", "standard"):
        verified = bases.verify(source / edition, edition)
        expected_engine = "windows-use" if edition == "lite" else "dsh"
        if (verified["manifest"] is None or
                verified["meta"].get("runtime", {}).get("engine") != expected_engine):
            raise ValueError("Portable makers require complete executable runtime bases")
        if require_self_contained and verified["meta"].get("delivery") != {
                "format": "single-exe-v1", "browserDirectory": "runtime/webview2"}:
            raise ValueError("Production makers require single-EXE bases with a bundled browser")
        snapshots[edition] = verified
    target.mkdir(parents=True, exist_ok=False)
    for edition in ("lite", "standard"):
        verified = snapshots[edition]
        shutil.copytree(io_path(source / edition), io_path(target / edition))
        # Verification checks the byte-pinned source inventory again after copy.
        bases.verify(target / edition, edition, expected_manifest=verified["manifest"])
    return bases.scan(target)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lite", type=Path, required=True)
    parser.add_argument("--standard", type=Path, required=True)
    parser.add_argument("--name", required=True)
    args = parser.parse_args(argv)
    target, work = reserve_output(PROJECT, args.name)
    editions = [create_base(args.lite.resolve(), target / "lite", "lite"),
                create_base(args.standard.resolve(), target / "standard", "standard")]
    (target / "README.txt").write_text(
        "OneShot 执行基座\n\n制作端设置里的基座目录选择本目录（含lite/standard两子目录）。\n"
        "精简版使用Windows-Use；标准版使用随包Node和DSH受限运行时；全能版暂不可用。\n"
        "基座不带任务或模型密钥，必须由制作端生成签名任务包。\n"
        "当前文件工具仅限工作输出区，桌面工具仅限本次经典记事本；不宣称任意软件安装或系统修改。\n"
        "系统写入/不可逆操作明确拒绝，DSH原生审批卡尚未接入。\n"
        "不要直接改基座文件；完整性校验会把篡改/缺失/额外文件标为不可用。\n", encoding="utf-8")
    entries = [{"path": p.relative_to(target).as_posix(),
                "sizeBytes": os.stat(io_path(p)).st_size,
                "sha256": hashlib.sha256(Path(io_path(p)).read_bytes()).hexdigest()}
               for p in files_under(target) if not
               (p.parent == target and p.name == "INCOMPLETE")]
    (target / "release-manifest.json").write_bytes(json_bytes({"formatVersion": 1,
        "product": "OneShot execution bases", "containsTaskOrUserState": False,
        "editions": editions, "files": entries}))
    verify_manifest(target)
    (target / "INCOMPLETE").unlink()
    (target / "READY").write_text("Both task-free edition bases verified.\n", encoding="ascii")
    archive = target.with_suffix(target.suffix + ".zip")
    with zipfile.ZipFile(archive, "x", zipfile.ZIP_DEFLATED, compresslevel=6) as output:
        for p in files_under(target):
            info = zipfile.ZipInfo(target.name + "/" + p.relative_to(target).as_posix(), (1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            output.writestr(info, Path(io_path(p)).read_bytes())
    print(json.dumps({"directory": str(target), "zip": str(archive), "editions": editions,
        "zipBytes": archive.stat().st_size, "sha256": hashlib.sha256(archive.read_bytes()).hexdigest()},
        ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
