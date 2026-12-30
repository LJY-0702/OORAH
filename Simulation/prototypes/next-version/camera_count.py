"""THROW-AWAY prototype (draft 09, A7): what 1, 3, 5 ... cameras can do, and how many images have a target in them.

    python -B camera_count.py <world folder> <cache.npz of calibration.py, 24 hours> <number of cameras> ...
Linear error calculation of calibration.py: every pair right, point-mass Earth, one orbit for the whole time, error of a pass 15 arcsec (random)
and 10.6 independent, estimated by the method. Cameras are drawn at random from the 50 of the world, 5 draws. The world was designed for 50
cameras, so its objects are easier to see than real ones. An object counts as solved with at least 3 passes and at least half of its error draws within all limits.
"""
import json
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))      # embedded Python ignores the script folder
import calibration as c  # noqa: E402
from od import orbit, scoring  # noqa: E402

HOURS, SAMPLES, PICKS = 24, 20, 5


def main(folder, cache, *numbers):
    world = Path(folder); scenario = json.loads((world/'scenario.json').read_text(encoding='utf-8')); M, N = len(scenario['observers']), len(scenario['objects']); rows = np.load(cache)['targets']
    limits = json.loads((Path(c.__file__).resolve().parents[2]/'contracts/od-scoring-default.json').read_text(encoding='utf-8'))['limits']
    busy = len(np.unique(rows[:, 0]*M + rows[:, 1])); print(f'camera seconds with a target in view: {busy} of {M*HOURS*3600} = {busy/(M*HOURS*3600):.2%}', flush=True)
    states = c.long_trajectory(world, HOURS*3600); first = states[0]; cameras = c.IdealGeometry(scenario, c.MemoryTrajectory(states, 10.)).cams; period = 2*np.pi/np.sqrt(orbit.MU)*np.linalg.norm(first[N, :3])**1.5
    index = {o['instance_id']: k for k, o in enumerate(scenario['objects'])}; everything = {}
    for p in c.passes(rows):
        everything.setdefault(int(p[0, 2]), []).append(p)
    info = {}                                   # object -> [(camera, first, last, information at t = 12 h)]
    for i, g in everything.items():
        r, v, _ = orbit.propagate(first[index[i], :3], first[index[i], 3:], HOURS*1800.); x0 = np.r_[r[0], v[0]]; items = []
        for p in g:
            H, B, _, _ = c.design(p, x0, first[N + int(p[0, 1])], cameras, period, HOURS*1800.); items.append((int(p[0, 1]), p[0, 0], p[-1, 0], c.reduced(H, B, c.TOTAL)))
        info[i] = (x0, items)
    rng = np.random.default_rng(7)
    for n in map(int, numbers):
        out = []
        for _ in range(1 if n >= M else PICKS):
            chosen = set(rng.choice(M, min(n, M), replace=False).tolist()); solved = seen = 0; counts = []
            for x0, items in info.values():
                mine = [x for x in items if x[0] in chosen]; seen += bool(mine)
                if len(mine) < 3:
                    continue
                counts.append(len(mine)); P = np.linalg.inv(sum(x[3] for x in mine) + np.eye(6)*1e-6); last = max(x[2] for x in mine); later = orbit.propagate(x0[:3], x0[3:], last + scoring.PREDICTION_S - HOURS*1800.)[0][0]
                e = rng.multivariate_normal(np.zeros(6), (P + P.T)/2, SAMPLES, method='eigh')*np.r_[np.full(3, 1e3), np.full(3, 1.)]
                x = [scoring._errors(dict(state=x0 + q, t_epoch_s=HOURS*1800., t_last_s=last), x0[:3], x0[3:], later) for q in e]
                solved += np.mean([all(y[k] is not None and y[k] <= l for k, l in limits.items()) for y in x]) >= .5
            out.append((seen, len(counts), solved, np.median(counts) if counts else 0))
        a = np.array(out, float); print(f'{n:3d} cameras: of {N} objects seen {a[:, 0].mean():5.1f}, at least 3 passes {a[:, 1].mean():5.1f} ({a[:, 1].min():.0f}-{a[:, 1].max():.0f}), orbit good {a[:, 2].mean():5.1f} ({a[:, 2].min():.0f}-{a[:, 2].max():.0f}), median passes {a[:, 3].mean():.0f}', flush=True)


if __name__ == '__main__':
    main(*sys.argv[1:])
