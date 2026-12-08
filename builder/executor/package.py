"""Bounded ZIP input for the E1 CLI; executable payloads are never launched."""
from pathlib import Path
from contextlib import ExitStack
import shutil
import stat
import zipfile

from .errors import ExecutorError
from .filesystem import io_path
from .loader import _safe_path


def extract_package(source: Path, container: Path) -> Path:
    """Extract OneShot/ only into a fresh, caller-owned installation container.

    The ownership marker belongs beside OneShot/, outside the signed payload.
    On failure leave the partial scene for diagnosis; do not delete user input.
    """
    root = Path(container) / "OneShot"
    if io_path(root).exists():
        raise ExecutorError("E_PACK_INVALID", "解包目标必须是新建目录")
    try:
        with ExitStack() as stack:
            source_path = io_path(Path(source))
            with source_path.open("rb") as reader:
                executable = reader.read(2) == b"MZ"
            if executable:
                from builder.backend.singlefile import open_payload
                from builder.backend.common import BackendError
                try:
                    payload = stack.enter_context(open_payload(source_path))
                except BackendError as error:
                    raise ExecutorError("E_PACK_INVALID", "单文件任务封装已损坏") from error
            else:
                payload = source_path
            archive = stack.enter_context(zipfile.ZipFile(payload))
            entries = archive.infolist()
            if not entries or len(entries) > 10000:
                raise ExecutorError("E_PACK_INVALID", "任务包为空或条目过多")
            names = set()
            total = 0
            for entry in entries:
                name = _safe_path(entry.filename[:-1] if entry.is_dir() else entry.filename)
                if name != "OneShot" and not name.startswith("OneShot/"):
                    raise ExecutorError("E_PACK_INVALID", "任务包必须只有 OneShot/ 根目录")
                if name == "OneShot" and not entry.is_dir():
                    raise ExecutorError("E_PACK_INVALID", "OneShot 必须是目录")
                mode = entry.external_attr >> 16
                if (stat.S_ISLNK(mode) or (stat.S_IFMT(mode) not in {0, stat.S_IFREG, stat.S_IFDIR}) or
                        entry.flag_bits & 1 or name.casefold() in names):
                    raise ExecutorError("E_PACK_INVALID", "任务包存在链接、重复路径或加密文件")
                names.add(name.casefold())
                total += entry.file_size
                if entry.file_size > 512 * 1024 * 1024 or total > 2 * 1024 * 1024 * 1024:
                    raise ExecutorError("E_PACK_INVALID", "任务包超过解压大小限制")
            io_path(root).mkdir(parents=False)
            for entry in entries:
                destination = Path(container).joinpath(*entry.filename.rstrip("/").split("/"))
                if entry.is_dir():
                    io_path(destination).mkdir(parents=True, exist_ok=True)
                else:
                    io_path(destination.parent).mkdir(parents=True, exist_ok=True)
                    with archive.open(entry) as reader, io_path(destination).open("xb") as writer:
                        shutil.copyfileobj(reader, writer, length=1024 * 1024)
        return root
    except ExecutorError:
        raise
    except (OSError, ValueError, RuntimeError, EOFError, zipfile.BadZipFile, NotImplementedError) as exc:
        raise ExecutorError("E_PACK_INVALID", "任务包无法安全解压", {"type": type(exc).__name__}) from None
