"""Compare frozen M2X RGB captures without mistaking a dark surface for absent geometry."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_runtime_pixels import read_png


def compare(root):
    frames = {}
    for name in ("baseline", "lumen-preview"):
        folder = root / name
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["status"] == "success" and manifest["mask_palette_exact"], name
        width, height, rgb = read_png(folder / "rgb_000000.png")
        mw, mh, mask = read_png(folder / "instance_000000.png")
        assert (width, height) == (mw, mh)
        target = [i for i, pixel in enumerate(mask) if pixel[0] == 1]
        assert target, "The target must remain present"
        frames[name] = dict(rgb=rgb, mask=mask, dimensions=(width, height),
                            target_pixels=len(target),
                            black_target_pixels=sum(max(rgb[i]) <= 2 for i in target),
                            rgb_sha256=hashlib.sha256((folder / "rgb_000000.png").read_bytes()).hexdigest(),
                            profile=manifest.get("rgb_lighting_profile"))
    before, after = frames["baseline"], frames["lumen-preview"]
    assert before["dimensions"] == after["dimensions"]
    assert before["mask"] == after["mask"], "Lighting must not alter target geometry or exact labels"
    changed = sum(a != b for a, b in zip(before["rgb"], after["rgb"]))
    assert changed, "Preview must actually affect RGB"
    return dict(evidence_label="project-validated", passed=True,
                scope="Shipping frozen M2X frame; checks geometry/labels and RGB change, not appearance acceptance or calibrated radiometry",
                mask_identical=True, changed_rgb_pixels=changed,
                frames={k: {field: value for field, value in v.items() if field not in ("rgb", "mask")}
                        for k, v in frames.items()},
                inference="Black RGB pixels with nonzero mask are rendered dark geometry. Fewer black pixels alone is not physical accuracy.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    report = compare(args.root)
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report))
