"""THROW-AWAY prototype (draft 09, R1): what calibration leaves of the error common to a pass, and how many passes orbits then need.

    python -B calibration.py <world folder> <hours of geometry> <cache.npz> [<hours to report> ...]
The first call makes the cache (4 processes); without hours to report it stops there. Different hours can run at the same time.
Linear error calculation around the truth, as limit.py: every pair right, point-mass Earth, ideal measurements made longer than the world by
two-body propagation. Reads truth: a calculation about the method, not part of it.

Error of a pass, a small rotation in the camera frame, per axis: `total`^2 = fixed^2 + warm^2 + random^2
  fixed   the same for all passes of a camera          can be calibrated
  warm    follows the orbit of the camera (sine and cosine of one revolution, as temperature would)   can be calibrated
  random  new in every pass                            cannot; only more passes help
The paper gives only the total (about 15 arcsec AFTER its temperature calibration). The split is an ASSUMPTION, so it is swept; fixed = warm.
Rulers: the observer satellites themselves, seen by each other, their positions known by GNSS to 10 m (3 sigma); and the targets,
whose orbits are estimated together with the cameras. Ruler "done before": the cameras were calibrated perfectly beforehand, only `random` is left. Assumed: an observer satellite looks like a 5 m sphere of albedo 0.27.
"""
from concurrent.futures import ProcessPoolExecutor
import copy
import json
import math
from pathlib import Path
import sys
import time

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from blocks.ideal_geometry import IdealGeometry, visible  # noqa: E402
from blocks.trajectory_reader import TrajectoryReader  # noqa: E402
from od import data, orbit, scoring  # noqa: E402
from tools.build_designed_world import MemoryTrajectory  # noqa: E402

FPS, WORLD_FPS, INDEPENDENT, TOTAL, GNSS_M, DRAWS = 1, 10, 10.6, 15., 10/3, 50
AS = orbit.ARCSEC


def long_trajectory(world, seconds):
    reader = TrajectoryReader(world/'native/trajectory.bin'); first = np.array(reader.states[0]); reader.close()
    knots = np.arange(0, seconds + 21, 10.); states = np.empty((len(knots), len(first), 6))
    for e, s in enumerate(first[:-2]):
        r, v, _ = orbit.propagate(np.repeat(s[None, :3], len(knots), 0), np.repeat(s[None, 3:], len(knots), 0), knots); states[:, e] = np.c_[r, v]
    states[:, -2:, :3] = first[-2:, :3] + knots[:, None, None]*first[-2:, 3:]; states[:, -2:, 3:] = first[-2:, 3:]
    return states


def sightings(scenario, states, first, end, seconds):
    """Rows (t, camera, object, range) a camera can see, one image per second."""
    geometry = IdealGeometry(dict(scenario, fps=FPS), MemoryTrajectory(states, 10.)); rows = []
    for t0 in range(first, end, 60):
        with np.errstate(divide='ignore', invalid='ignore'):
            z = geometry.evaluate(t0, 60, seconds*FPS)
        if z is not None:
            k = visible(z, geometry.cams); rows.append(np.c_[z['frame'][k]/FPS, z['observer'][k], z['instance_id'][k]])
    return np.concatenate(rows)


def segment(world, seconds, first, end):
    """Sightings of the targets and of the own satellites from `first` to `end` (s)."""
    world = Path(world); scenario = json.loads((world/'scenario.json').read_text(encoding='utf-8')); states = long_trajectory(world, seconds); M, N = len(scenario['observers']), len(scenario['objects'])
    s = copy.deepcopy(scenario); s['objects'] = [dict(instance_id=k + 1, size_m=5., albedo=.27) for k in range(M)]
    return sightings(scenario, states, first, end, seconds), sightings(s, np.concatenate([states[:, N:N + M], states[:, N:N + M], states[:, -2:]], 1), first, end, seconds)


def passes(rows):
    rows = rows[np.lexsort((rows[:, 0], rows[:, 1], rows[:, 2]))]
    new = np.r_[True, (np.diff(rows[:, 1]) != 0) | (np.diff(rows[:, 2]) != 0) | data.new_pass(np.diff(rows[:, 0]))]
    return np.split(rows, np.flatnonzero(new)[1:])


def design(p, state0, camera0, cameras, period, epoch):
    """One pass: H (n, 2, 6) of the orbit at `epoch`, B (n, 2, 3) of a turn in the camera frame, C (n, 2, 9) of the camera's own error, range."""
    t, m = p[:, 0], int(p[0, 1]); n = len(t)
    x, _, phi = orbit.propagate(np.repeat(state0[None, :3], n, 0), np.repeat(state0[None, 3:], n, 0), t - epoch, stm=True)
    c, _, _ = orbit.propagate(np.repeat(camera0[None, :3], n, 0), np.repeat(camera0[None, 3:], n, 0), t)
    d = x - c; rho = np.linalg.norm(d, axis=1); u = d/rho[:, None]; E = np.stack(orbit.tangent_basis(u), 1)
    H = E @ phi[:, :3]/rho[:, None, None]*np.r_[np.full(3, 1e3), np.full(3, 1.)]
    B = np.cross(u[:, None], E) @ cameras.pose(t, np.full(n, m))[0]*AS                                     # per arcsec
    w = 2*math.pi*t/period; C = np.concatenate([B, B*np.sin(w)[:, None, None], B*np.cos(w)[:, None, None]], 2)
    return H, B, C, rho.mean()


def reduced(Z, B, common):
    """Information of one pass about the columns of Z, its own common turn (arcsec, per axis) eliminated."""
    s = INDEPENDENT*AS/math.sqrt(WORLD_FPS/FPS); dot = lambda a, b: np.einsum('nki,nkj->ij', a, b)/s**2
    zz = dot(Z, Z)
    if common == 0:
        return zz
    zb = dot(Z, B); return zz - zb @ np.linalg.solve(dot(B, B) + np.eye(3)/common**2, zb.T)


def main(folder, hours, cache, *report):
    world = Path(folder); seconds = round(float(hours)*3600); scenario = json.loads((world/'scenario.json').read_text(encoding='utf-8')); clock = time.time()
    M, N = len(scenario['observers']), len(scenario['objects']); cache = Path(cache); states = long_trajectory(world, seconds)
    if cache.is_file():
        with np.load(cache) as z:
            targets, own = z['targets'], z['own']
    else:
        edges = list(range(0, seconds + 1, 7200))
        with ProcessPoolExecutor(4) as pool:
            targets, own = map(np.concatenate, zip(*pool.map(segment, *zip(*[(folder, seconds, a, b) for a, b in zip(edges, edges[1:])]))))
        np.savez(cache, targets=targets, own=own)
    print(f'geometry {time.time() - clock:.0f} s; rows: targets {len(targets)}, own satellites {len(own)}', flush=True)
    cameras = IdealGeometry(scenario, MemoryTrajectory(states, 10.)).cams; first = states[0]; limits = json.loads((Path(__file__).resolve().parents[2]/'contracts/od-scoring-default.json').read_text(encoding='utf-8'))['limits']
    period = 2*math.pi/math.sqrt(orbit.MU)*np.linalg.norm(first[N, :3])**1.5; index = {o['instance_id']: k for k, o in enumerate(scenario['objects'])}
    early = [int(p[0, 2]) for p in passes(targets[targets[:, 0] < 7200])]; ids = sorted(i for i in set(early) if early.count(i) >= 3); print(f'{len(ids)} objects with at least 3 passes in the first two hours', flush=True)
    by_count = {}
    for T in map(int, report):
        cut = T*3600; tp = [p for p in passes(targets[targets[:, 0] < cut]) if int(p[0, 2]) in set(ids)]; op = passes(own[own[:, 0] < cut])
        groups = {i: [p for p in tp if int(p[0, 2]) == i] for i in ids}; counts = {i: len(g) for i, g in groups.items()}; parts = {}
        for i, g in groups.items():
            begin, last = min(p[0, 0] for p in g), max(p[-1, 0] for p in g); epoch = (begin + last)/2
            r, v, _ = orbit.propagate(first[index[i], :3], first[index[i], 3:], epoch); x0 = np.r_[r[0], v[0]]
            parts[i] = (x0, epoch, last, [(int(p[0, 1]), design(p, x0, first[N + int(p[0, 1])], cameras, period, epoch)) for p in g])
        rulers = [(int(p[0, 1]), design(p, first[N + int(p[0, 2]) - 1], first[N + int(p[0, 1])], cameras, period, 0.)) for p in op]
        seen = np.bincount([m for m, _ in rulers], minlength=M); print(f'\n== {T} h: passes per object median {np.median(list(counts.values())):.0f}, own-satellite passes per camera median {np.median(seen):.0f}, cameras without any {np.sum(seen == 0)}', flush=True)
        for random in (0., 3., 5., 7.5, 10., 15.):
            own_error = math.sqrt((TOTAL**2 - random**2)/2)
            for rule in (('none',) if random == 15 else ('targets', 'targets+own', 'done before') if T == 2 else ('targets+own', 'done before')):
                calibrate = rule.startswith('targets')
                common = random; S = np.eye(9*M)/max(own_error, 1e-3)**2; small, cross = {}, {}
                for i, (_, _, _, g) in parts.items():
                    A, X = np.eye(6)*1e-6, np.zeros((6, 9*M))
                    for m, (H, B, C, _) in g:
                        J = reduced(np.concatenate([H, C], 2), B, common); at = slice(9*m, 9*m + 9)
                        A += J[:6, :6]; X[:, at] += J[:6, 6:]; S[at, at] += J[6:, 6:]
                    small[i], cross[i] = np.linalg.inv(A), X
                if calibrate:
                    for i in ids:
                        S -= cross[i].T @ small[i] @ cross[i]
                    if rule == 'targets+own':
                        for m, (H, B, C, rho) in rulers:
                            at = slice(9*m, 9*m + 9); S[at, at] += reduced(C, B, math.hypot(random, math.sqrt(2)*GNSS_M/rho/AS))
                    K = np.linalg.inv((S + S.T)/2); d = np.diag(K).reshape(M, 9); left = np.sqrt((d[:, :2] + (d[:, 3:5] + d[:, 6:8])/2).mean(1))
                rng = np.random.default_rng(7); good = {}
                for i, (x0, epoch, last, _) in parts.items():
                    P = small[i] + (small[i] @ cross[i] @ K @ cross[i].T @ small[i] if calibrate else 0); later = orbit.propagate(x0[:3], x0[3:], last + scoring.PREDICTION_S - epoch)[0][0]
                    e = rng.multivariate_normal(np.zeros(6), (P + P.T)/2, DRAWS, method='eigh')*np.r_[np.full(3, 1e3), np.full(3, 1.)]
                    x = [scoring._errors(dict(state=x0 + q, t_epoch_s=epoch, t_last_s=last), x0[:3], x0[3:], later) for q in e]
                    good[i] = np.mean([all(y[n] is not None and y[n] <= l for n, l in limits.items()) for y in x])
                    by_count.setdefault((rule, random), []).append((counts[i], good[i]))
                residual = f'camera error left: median {np.median(left):4.1f}, worst {left.max():4.1f}; per pass {math.hypot(np.median(left), random):4.1f} arcsec' if calibrate else f'per pass {common:4.1f} arcsec'
                print(f'random {random:4.1f} (fixed and warm {own_error:4.1f} each)  ruler {rule:12s} orbit pass {np.mean(list(good.values())):6.1%}   {residual}', flush=True)
    print('\n== orbit pass by number of passes, all lengths of time together')
    for (rule, random), x in by_count.items():
        if rule != 'targets':
            n, g = np.array(x).T; print(f'random {random:4.1f} ruler {rule:12s} ' + '  '.join(f'{a}-{b - 1}: {g[(n >= a) & (n < b)].mean():.0%} ({np.sum((n >= a) & (n < b))})' for a, b in ((3, 5), (5, 8), (8, 12), (12, 18), (18, 25), (25, 35), (35, 50), (50, 80), (80, 200)) if np.any((n >= a) & (n < b))))
    print(f'total {time.time() - clock:.0f} s')


if __name__ == '__main__':
    main(*sys.argv[1:])
