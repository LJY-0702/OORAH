"""V2-04 M1 on the development part of the existing rendered images (needs Simulation/outputs, not CI).

Limits are the measured development results plus a small margin, so this catches regressions.
The held-out images are scored by hand with score_m1.py, never here.
"""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import score_m1  # noqa: E402


def main():
    p = argparse.ArgumentParser(); p.add_argument('--outputs', type=Path, default=None); p.add_argument('--report', type=Path)
    a = p.parse_args(); r = score_m1.run('development', a.outputs or score_m1.find_outputs())
    point = r['centroid'][0]; ok = True; print()

    def check(name, good, detail):
        nonlocal ok; ok &= bool(good); print(f"{'PASS' if good else 'FAIL'} {name} {detail}")

    check('image_count', r['images_total'] == 3600, r['images_total'])
    check('point_centroid', point[2] <= 0.50 and point[4] <= 1.35, f'median {point[2]} px, p99 {point[4]} px')
    bright = [x for x in r['detection_brightness'] if not x[0].startswith('1-')]
    check('point_detection', all(x[3] is None or x[3] >= 99.0 for x in bright), f'peaks of 7 and more: {[x[3] for x in bright]} %')
    off_seam = sum(x[2] - x[3] for x in r['images'])
    check('false_alarms', off_seam == 0, f'{off_seam} away from sky-cube seams, {sum(x[3] for x in r["images"])} on them')
    if a.report:
        a.report.write_text(json.dumps(r, indent=1), encoding='utf-8')
    print('M1 images:', 'all checks passed' if ok else 'FAILED'); return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
