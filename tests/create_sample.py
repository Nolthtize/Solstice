"""Create fake test assets for a real Windows-vault headless smoke run.

Run with tests/.venv/Scripts/python.exe tests/create_sample.py, then run
python -m builder.backend.main --headless --draft tests/demo/sample.json
--bases tests/demo/bases --out tests/demo/orders --state-dir tests/demo/state.
"""
from pathlib import Path
import json
import os


def main() -> None:
    """Create a harmless fake executable and random 3 MB payload under tests/demo."""
    root = Path(__file__).resolve().parent / "demo"
    base = root / "bases" / "standard"
    (base / "bases").mkdir(parents=True, exist_ok=True)
    (base / "OneShot.exe").write_bytes(b"fake base; not executable")
    payload = base / "bases" / "payload.bin"
    if not payload.exists():
        payload.write_bytes(os.urandom(3 * 1024 * 1024))
    values = {base / "base.json": {"edition": "standard", "version": "test-1",
        "builtAt": "2026-10-29T10:00:00+08:00", "entry": "OneShot.exe",
        "capabilities": ["shell", "fs_read"]}, root / "sample.json": {
        "edition": "standard", "goal": {"objective": "Test headless packaging",
        "successCriteria": ["The package verifies"]}, "model": {
        "baseUrl": "https://example.com/v1", "apiKey": "test-key-only", "model": "test"},
        "diagnostics": {"enabled": False}}}
    for path, value in values.items():
        if not path.exists():
            with path.open("w", encoding="utf-8", newline="\n") as stream:
                json.dump(value, stream, ensure_ascii=False, sort_keys=True, indent=2)
                stream.write("\n")
    print(root / "sample.json")


if __name__ == "__main__":
    main()
