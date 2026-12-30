"""Score an M4 method on a designed world (tools/build_designed_world.py) with the unchanged m4_bench.

    python score_designed_world.py prepare --world <DIR>                    # once per world and noise; caches M2+M3
    python score_designed_world.py score   --world <DIR> --method m4_x

Only points m4_bench at another world; the scoring rules, limits and targets stay m4_bench's.
Results go to <DIR>/bench. Acceptance worlds (seeds 101-103) are scored once, after the method is fixed (08 section 4).
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # embedded Python ignores the script folder
import json

import m4_bench as b

o = b.o


def cases(world, noises, seeds):
    manifest = json.loads((world / 'designed-world.json').read_text(encoding='utf-8'))
    if manifest['status'] != 'passed':
        raise SystemExit(f'{world} does not meet the design conditions')
    reader = o.TrajectoryReader(world / 'native' / 'trajectory.bin')
    truth_s = reader.duration
    reader.close()
    if truth_s < manifest['spec']['conditions']['duration_s'] + 3 * 3600:
        raise SystemExit(f'{world}: true orbits end at {truth_s:.0f} s, but scoring needs 3 h after the observations; build it again')
    hours = manifest['spec']['conditions']['duration_s'] / 3600
    hours = int(hours) if hours == int(hours) else hours
    return {f'w{manifest["seed"]}-{n:g}-{s}': (0, hours, n, s) for n in noises for s in seeds}


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('action', choices=['prepare', 'score'])
    ap.add_argument('--world', type=Path, required=True)
    ap.add_argument('--method', default='m4_baseline')
    ap.add_argument('--noise-arcsec', type=float, nargs='*', default=[10.0])
    ap.add_argument('--noise-seed', type=int, nargs='*', default=[42, 43], help='at least two, 08 section 4')
    a = ap.parse_args()
    world = a.world.resolve()
    o.DEFAULT_SCENARIO = world / 'scenario.json'
    o.DEFAULT_TRAJECTORY = world / 'native' / 'trajectory.bin'
    o.DEFAULT_IDEAL_DIR = world / 'measurements' / 'ideal'
    b.BENCH = world / 'bench'
    chosen = cases(world, a.noise_arcsec, a.noise_seed)
    b.prepare(chosen) if a.action == 'prepare' else b.score(a.method, chosen)
