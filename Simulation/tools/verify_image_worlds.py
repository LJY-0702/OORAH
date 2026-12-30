"""V2-05: the image chain on a real designed world, reduced: the first hour, noisy images at half the default rate but at most one per second, the world's own camera. About 5 to 10 minutes.

    python -B Simulation/tools/verify_image_worlds.py [--world <designed world 1, 2 or 3>] [--stars <cache.npz>] [--output <new folder>]

Needs a development world (build_designed_world.py --seed 1) and, when the star cache is missing, hipparcos.fits, de440s.bsp and jplephem.
Every limit is a property of the chain, not a score to reach: 07 is judged on the full two hours.
"""
import argparse
from pathlib import Path
import json
import sys
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from od import detections  # noqa: E402
from tools import run_image_chain  # noqa: E402

FAILED = []


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}", flush=True)
    if not ok:
        FAILED.append(name)


def main():
    out = ROOT / 'outputs'; found = [p for p in (out / 'designed-world-1', out / 'designed-world-1-tail') if (p / 'scenario.json').is_file()]
    ap = argparse.ArgumentParser(); ap.add_argument('--world', type=Path, default=found[0] if found else None); ap.add_argument('--stars', type=Path, default=out / 'stars-v12.npz')
    ap.add_argument('--output', type=Path, default=out / f'verify-image-worlds-{time.strftime("%Y%m%dT%H%M%S")}'); ap.add_argument('--workers', type=int, default=5); a = ap.parse_args()
    if a.world is None:
        raise SystemExit('No designed world here: run build_designed_world.py --seed 1, or give --world')
    fps = json.loads((a.world / 'scenario.json').read_text(encoding='utf-8'))['fps']
    code = run_image_chain.main([str(x) for x in ('--world', a.world, '--output', a.output, '--stars', a.stars, '--noise', 'noisy', '--every', max(2 * run_image_chain.default_every(fps), round(fps)), '--to-hour', 1,
                                                  '--target-free', 10, 60, '--workers', a.workers)])
    check('chain_runs', code == 0)
    if code:
        return
    judge(json.loads((a.output / 'noisy/od/losses.json').read_text(encoding='utf-8')))
    z, _ = detections.read(a.output / 'noisy/detections.npz'); check('sigma_differs_by_spot', len(np.unique(z.sigma)) > 0.9 * len(z.t))
    size = sum(p.stat().st_size for p in a.output.rglob('*') if p.is_file()); check('small_on_disk', size < 60e6, f'{size / 1e6:.1f} MB')


def judge(r):
    """Checks of one loss table. verify_image_chain.py also calls it, with broken tables."""
    m, bright = r['m1'], r['subsets'][-1]
    check('stated_sigma_fits_the_errors', 0.7 < m['pull'] < 1.5, f'pull {m["pull"]:.2f}')
    check('false_alarms_reach_m2', 0.05 < m['false_alarms_per_target_free_image'] < 0.6, f'{m["false_alarms_per_target_free_image"]:.3f} per target-free image')
    check('m2_makes_no_objects_of_them', r['tracklets']['false_in_target_free'] == 0 and r['tracklets']['false'] <= 0.02 * r['tracklets']['total'], f'{r["tracklets"]["false"]} false of {r["tracklets"]["total"]}')
    check('m2_loses_few_passes', r['passes']['stages']['M2'] <= 0.02 * r['passes']['total'], f'{r["passes"]["stages"]["M2"]} of {r["passes"]["total"]}')
    precision = [s['pair_precision'] for s in (r['subsets'][0], bright)]; check('pairs_right', all(x is not None and x >= 0.95 for x in precision), f'all {precision[0]}, bright {precision[1]}')      # None: M4 joined nothing
    check('bright_objects_not_lost_by_software', bright['eligible'] > 0 and not any(bright['lost'][s] for s in ('M1', 'M2', 'M3', 'M4')), f'{bright["found"]}/{bright["eligible"]} brighter than V {bright["brighter_than"]:g}, lost {bright["lost"]}')
    check('losses_add_up', sum(r['objects']['stages'].values()) + r['objects']['passed'] == r['objects']['eligible'])


if __name__ == '__main__':
    main()
    print(f'{"FAILED: " + ", ".join(FAILED) if FAILED else "ALL PASSED"}')
    raise SystemExit(bool(FAILED))
