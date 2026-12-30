"""THROW-AWAY prototype (V3-P1, #130): who sees whom in a development world made longer, with the flattening of the Earth.

    python -B world.py <world folder> <hours> <out.npz>
All objects and cameras of the world, moved from their states at t = 0 with point mass + J2 (j2.py). One row per second and target in view
(IdealGeometry: field, Earth, sunlight, brightness), 4 processes. Truth trajectory: every 60 s, 24 h longer than the sightings, to score predictions.
"""
from concurrent.futures import ProcessPoolExecutor
import json
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1]), str(HERE)]
import numpy as np  # noqa: E402
import j2  # noqa: E402
from blocks.ideal_geometry import IdealGeometry, visible  # noqa: E402
from blocks.trajectory_reader import TrajectoryReader  # noqa: E402
from tools.build_designed_world import MemoryTrajectory  # noqa: E402

FORBIDDEN = {101, 102, 103, 301, 302, 303, 501, 502, 503, 701, 702, 703}


def motion(first, seconds):
    """States (nodes, entities, 6) every 10 s; the last two entities, Sun and Moon, move straight on as in long_world.py."""
    n = seconds//10 + 3; out = np.empty((n, len(first), 6)); out[0] = first; r, v = first[:-2, :3].copy(), first[:-2, 3:].copy(); h = np.full(len(r), 10.)
    for k in range(1, n):
        r, v = j2._step(r, v, h, (2, 4)); out[k, :-2] = np.c_[r, v]
    out[:, -2:, :3] = first[-2:, :3] + 10.*np.arange(n)[:, None, None]*first[-2:, 3:]; out[:, -2:, 3:] = first[-2:, 3:]
    return out


def piece(job):
    scenario, states, begin, first, end, seconds = job; scenario = dict(scenario, fps=1); out = []; geometry = IdealGeometry(scenario, MemoryTrajectory(states, 10.))
    for t0 in range(first, end, 60):
        with np.errstate(divide='ignore', invalid='ignore'):
            z = geometry.evaluate(t0, 60, seconds)
        if z is not None:
            k = visible(z, geometry.cams); out.append(np.c_[z['frame'][k], z['observer'][k], z['instance_id'][k], z['ra_rad'][k], z['dec_rad'][k]])
    return np.concatenate(out) if out else np.empty((0, 5))


def main(world, hours, out):
    clock = time.time(); world = Path(world); seconds = round(float(hours)*3600); scenario = json.loads((world/'scenario.json').read_text(encoding='utf-8'))
    text = json.dumps({k: v for k, v in scenario.items() if k not in ('objects', 'observers')}); seeds = {v for k, v in scenario.items() if 'seed' in k}; print('seeds', seeds, text[:300])
    if seeds & FORBIDDEN:
        raise SystemExit('reserved seed')
    reader = TrajectoryReader(world/'native/trajectory.bin'); first = np.array(reader.states[0]); reader.close(); states = motion(first, seconds + 86400); print(f'motion {time.time() - clock:.0f} s', flush=True)
    M, N = len(scenario['observers']), len(scenario['objects']); near = states[:seconds//10 + 3]
    with ProcessPoolExecutor(4) as pool:
        rows = np.concatenate(list(pool.map(piece, [(scenario, near, 0, a, min(a + 7200, seconds), seconds) for a in range(0, seconds, 7200)])))
    index = {o['instance_id']: k for k, o in enumerate(scenario['objects'])}; who = np.array([index[int(i)] for i in rows[:, 2]])
    np.savez(out, t=rows[:, 0], camera=rows[:, 1].astype(int), who=who, ra=rows[:, 3], dec=rows[:, 4], cameras=near[:, N:N + M], truth=states[::6, :N], seconds=seconds, name=world.name)
    print(f'{N} objects, {M} cameras, {len(rows)} sightings, {time.time() - clock:.0f} s')


if __name__ == '__main__':
    main(*sys.argv[1:])
