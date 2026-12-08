"""Generate receiver copy assets from the sole reviewed docs/17 JSON block."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Verify generated assets without changing them")
    args = parser.parse_args()
    folder = Path(__file__).resolve().parent
    project = folder.parents[2]
    candidates = list((project / "docs").glob("17-UI*.md"))
    if len(candidates) != 1:
        raise SystemExit("Expected one docs/17-UI*.md copy source")
    match = re.search(r"```json\s*(.*?)\s*```", candidates[0].read_text(encoding="utf-8"), re.S)
    if match is None:
        raise SystemExit("The reviewed JSON block was not found")
    copy = json.loads(match.group(1))
    if not isinstance(copy, dict):
        raise SystemExit("Copy source must be an object")
    raw = json.dumps(copy, ensure_ascii=False, indent=2) + "\n"
    assets = {"copy.json": raw, "copy.js": "/* Generated from docs/17 JSON. Do not hand-edit. */\n"
              + "window.OneShotReceiverCopy = Object.freeze(" + raw.rstrip() + ");\n"}
    for name, contents in assets.items():
        path = folder / name
        if args.check:
            if not path.is_file() or path.read_text(encoding="utf-8") != contents:
                raise SystemExit("Generated copy differs from reviewed source: " + name)
        else:
            path.write_text(contents, encoding="utf-8")
    print("Receiver copy: " + str(len(copy)) + " reviewed keys verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
