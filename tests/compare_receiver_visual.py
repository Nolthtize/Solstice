"""Compare rendered geometry and emit overlays; changed final copy is expected."""
import argparse
import json
from pathlib import Path

from PIL import Image, ImageChops, ImageStat


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    checks = []
    for page, keys in (("main", ("window", "sidebar", "main", "question", "answer", "submit")),
                       ("consent", ("window", "card", "warning", "accept"))):
        reference = json.loads((args.directory / (page + "-reference.json")).read_text(encoding="utf-8"))
        actual = json.loads((args.directory / (page + "-implemented.json")).read_text(encoding="utf-8"))
        differences = {key: {axis: actual[key][axis] - reference[key][axis]
                             for axis in ("x", "y", "width", "height")} for key in keys}
        maximum = max(abs(delta) for values in differences.values() for delta in values.values())
        source = Image.open(args.directory / (page + "-reference.png")).convert("RGB")
        target = Image.open(args.directory / (page + "-implemented.png")).convert("RGB")
        assert source.size == target.size == (3200, 2000)
        Image.blend(source, target, .5).save(args.directory / (page + "-overlay.png"))
        ImageChops.difference(source, target).save(args.directory / (page + "-difference.png"))
        delivered = Image.open(Path(__file__).resolve().parents[1] / "docs/mockups/29号-文案修订" / (page + ".png")).convert("RGB")
        Image.blend(delivered, target, .5).save(args.directory / (page + "-delivered-overlay.png"))
        delivery_diff = ImageChops.difference(delivered, source)
        checks.append({"page": page, "maximumGeometryDeltaLogicalPixels": maximum,
            "passed": maximum <= 2, "differences": differences,
            "pixelIdentityClaimed": False,
            "referenceHtmlEqualsDeliveredPng": delivery_diff.getbbox() is None,
            "referenceHtmlVsPngMeanAbsoluteRgb": ImageStat.Stat(delivery_diff).mean,
            "intentionalDifferences": ["docs/17 final text replaces old words in design HTML",
                "shortcut only in consent/stop tooltip", "runtime counters are factual; static preview is labelled",
                "consent background uses correctly positioned idle UI instead of original nested canvas offset"]})
    result = {"passed": all(item["passed"] for item in checks), "checks": checks}
    (args.directory / "comparison.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
