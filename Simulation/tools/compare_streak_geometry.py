"""Length and direction of streaks against the independent geometry of V2-16 (tools/verify_image_geometry.py), for every sighting of the worlds.

    python -B Simulation/tools/compare_streak_geometry.py --worlds <folder with designed-world-1..3> [--geometry <path of verify_image_geometry.py>]

Needs V2-16; without it this tool stops with exit code 2. Exit code 1: the ends of a streak differ by more than 0.5 px, in length or in direction (issue 70). Development seeds only.
"""
import argparse
import copy
import importlib.util
import math
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapter import streaks  # noqa: E402
from tools.streak_conditions import CAMERAS, World, camera  # noqa: E402

LIMIT_PX = 0.5


def difference(du, dv, start, end):
    """Largest distance (px) between the streak vectors (du, dv) and end - start: covers length and direction at once; infinite when one is not a number."""
    off = np.hypot(du - (end[0] - start[0]), dv - (end[1] - start[1])); return float(off.max()) if np.isfinite(off).all() else math.inf


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); a.add_argument('--worlds', type=Path, required=True); a.add_argument('--seeds', type=int, nargs='+', default=[1, 2, 3]); a.add_argument('--geometry', type=Path, default=Path(__file__).with_name('verify_image_geometry.py')); a = a.parse_args()
    if not a.geometry.is_file():
        print(f'{a.geometry} is missing: V2-16 is not merged here'); return 2
    import tools; tools.__path__.append(str(a.geometry.resolve().parent))  # its own helper module lies beside it
    spec = importlib.util.spec_from_file_location('independent_geometry', a.geometry); other = importlib.util.module_from_spec(spec); spec.loader.exec_module(other); worst = 0.0
    for seed in a.seeds:
        w = World(a.worlds/f'designed-world-{seed}'); ok = (w.t > .5) & (w.t < w.reader.duration - .5); t, m, n = w.t[ok], w.observer[ok], w.target[ok]
        for name in CAMERAS:
            p, q = camera(name); s = copy.deepcopy(w.scenario); h = p['exposure_s']/2
            for o in s['observers']:
                o['camera'].update({k: p[k] for k in ('width', 'height', 'horizontal_fov_deg')})
            theory = other.Theory(s, w.reader.path); (u0, v0, *_), (u1, v1, *_) = theory.view(t - h, m, n), theory.view(t + h, m, n); length = np.hypot(u1 - u0, v1 - v0)
            du, dv = streaks.Paths(w.geometry, q.f, (q.width, q.height)).streak(t, m, n, p['exposure_s']); off = difference(du, dv, (u0, v0), (u1, v1)); turn = np.degrees(np.abs((np.arctan2(dv, du) - np.arctan2(v1 - v0, u1 - u0) + math.pi) % (2*math.pi) - math.pi))[length > 1]
            worst = max(worst, off); print(f'world {seed}, {name}: {len(t)} sightings, streak vectors differ by at most {off:.1e} px, direction (streaks over 1 px) by {turn.max(initial=0):.1e} deg', flush=True)
    print(('PASS' if worst <= LIMIT_PX else 'FAIL') + f' streak geometry: largest difference {worst:.1e} px, limit {LIMIT_PX} px'); return 0 if worst <= LIMIT_PX else 1


if __name__ == '__main__':
    sys.exit(main())
