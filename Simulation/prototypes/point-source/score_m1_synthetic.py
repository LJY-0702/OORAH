"""Run the unchanged M1 on synthetic frames of the designed DEVELOPMENT worlds (V2-13). Scorer side: reads truth.

    python -B Simulation/prototypes/point-source/score_m1_synthetic.py --worlds <folder with designed-world-1..3>
        --hipparcos <hipparcos.fits> [--events 40] [--frames 10] [--sigma 0.7] [--star-limit 6] [--catalogue-limit 6] [--report out.json]

Events are drawn at random from all events (not by brightness); each gives consecutive frames from its middle.
Positions, attitude and Sun come from the same geometry code as the ideal layer, brightness from its apparent_mag.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import math
from pathlib import Path
import sys
import time
import numpy as np

HERE = Path(__file__).resolve().parent; ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT), str(HERE)]
import imaging  # noqa: E402
from blocks.ideal_geometry import IdealGeometry  # noqa: E402
from blocks.trajectory_reader import TrajectoryReader  # noqa: E402
from od import m1  # noqa: E402

FORBIDDEN_SEEDS = {101, 102, 103}  # acceptance worlds
MAG_BINS = [(-9, 4), (4, 6), (6, 7), (7, 8), (8, 9), (9, 10), (10, 11), (11, 99)]
COLUMNS = ('frame', 'observer', 'u_px', 'v_px')
READOUTS = {  # electrons per count, bits, sRGB curve, noise, pedestal
    '8-bit linear, clean': (20, 8, False, False, 0), '8-bit linear, noisy': (20, 8, False, True, 0),
    '8-bit sRGB, clean': (20, 8, True, False, 0),
    '16-bit linear, clean': (1, 16, False, False, 0), '16-bit linear, noisy': (1, 16, False, True, 100)}


def load(world):
    info = json.loads((world/'designed-world.json').read_text(encoding='utf-8'))
    if info['seed'] in FORBIDDEN_SEEDS:
        raise SystemExit('Acceptance seeds must not be used here')
    out = {k: [] for k in COLUMNS + ('instance_id', 'apparent_mag', 'range_m', 'size_m')}
    for t in sorted((world/'measurements/ideal').glob('truth-*.npz')):
        with np.load(t) as a, np.load(t.with_name(t.name.replace('truth', 'l1'))) as b:
            assert np.array_equal(a['measurement_id'], b['measurement_id'])
            for k in out:
                out[k].append(b[k] if k in COLUMNS else a[k])
    return {k: np.concatenate(v) for k, v in out.items()}


def star_catalogue(path, limit):
    """The project's own Hipparcos reader; J1991.25 directions, the same ones are drawn and given to M1."""
    from adapter.astronomy import read_hipparcos
    rows = read_hipparcos(path, limit); a, d = (np.radians([r[k] for r in rows]) for k in ('ra_deg', 'dec_deg'))
    return np.stack([np.cos(d)*np.cos(a), np.cos(d)*np.sin(a), np.sin(d)], 1), np.array([r['vmag'] for r in rows])


def pick(rows, events, frames, rng):
    """Random events (observer x object runs, gaps <= 10 frames): [(event, observer, first frame)]."""
    o = np.lexsort((rows['frame'], rows['instance_id'], rows['observer'])); f, m, i = (rows[k][o].astype(np.int64) for k in ('frame', 'observer', 'instance_id'))
    cut = np.flatnonzero(np.r_[True, (m[1:] != m[:-1]) | (i[1:] != i[:-1]) | (f[1:] - f[:-1] > 10)]); stop = np.r_[cut[1:], len(f)]
    long = np.flatnonzero(stop - cut >= frames + 2)
    chosen = rng.choice(long, min(events, len(long)), replace=False)
    return [(int(m[cut[k]]), int(i[cut[k]]), int(f[(cut[k] + stop[k])//2 - frames//2])) for k in sorted(chosen)]


_W = {}


def work(job):
    world, items, stars, mags, catalogue, sigma, seed, names = job; cam = dict(imaging.CAMERA, sigma_px=sigma)
    if world not in _W:
        s = json.loads((Path(world)/'scenario.json').read_text(encoding='utf-8')); c = s['observers'][0]['camera']
        for k in ('width', 'height', 'horizontal_fov_deg', 'exposure_s', 'aperture_m'):
            assert c[k] == cam[k], k
        _W[world] = IdealGeometry(s, TrajectoryReader(Path(world)/'native/trajectory.bin'))
    g = _W[world]; F = imaging.focal_px(cam); half = cam['exposure_s']/2; rows, alarms, cost = [], [], []
    index = {int(k): n for n, k in enumerate(g.ids)}
    noise = 3*math.sqrt(cam['read_e']**2 + imaging.sky_electrons(cam))  # of R+G+B, 16-bit counts (1 electron each)

    def view(directions, r):
        return m1.project(directions, r, F, F, 512, 512)

    for event, observer, frame, seen in items:
        t = frame/g.fps; t0 = time.perf_counter(); light = np.zeros((1024, 1024)); pose = []
        for x in (t - half, t, t + half):
            r, off = g.cams.pose(np.array([x]), np.array([observer])); p, _ = g.reader.sample(np.full(g.reader.n, x), np.arange(g.reader.n))
            pose.append((r[0], p, p[g.N + observer] + off[0]))
        r, p, c = pose[1]
        a, b = view(stars, pose[0][0]), view(stars, pose[2][0]); mid = view(stars, r)
        ok = np.flatnonzero((mid[2] > 0.5) & (abs(mid[0] - 512) < 520) & (abs(mid[1] - 512) < 520)); e = imaging.electrons(mags, cam)
        for k in ok:
            imaging.add_source(light, mid[0][k], mid[1][k], e[k], sigma, (b[0][k] - a[0][k], b[1][k] - a[1][k]))
        truth = []
        for target, mag, size, rng_m, uu, vv in seen:
            n = index[int(target)]; q = [view((P[n] - C)[None], R) for R, P, C in pose]
            u, v = q[1][0][0], q[1][1][0]; assert abs(u - uu) < 1e-3 and abs(v - vv) < 1e-3
            streak = (q[2][0][0] - q[0][0][0], q[2][1][0] - q[0][1][0]); sun = p[g.sun] - p[n]; sun = r.T @ (sun/np.linalg.norm(sun))
            imaging.add_source(light, u, v, float(imaging.electrons(mag, cam)), sigma, streak, size/rng_m*F, sun)
            truth.append((u, v, mag, target, math.hypot(*streak)))
        cost.append(time.perf_counter() - t0); rng = np.random.default_rng([seed, observer, frame]); noisy = imaging.expose(light, cam, rng)
        truth = np.array(truth)
        for j, name in enumerate(names):
            gain, bits, srgb, noise_on, pedestal = READOUTS[name]
            image = imaging.quantise(noisy if noise_on else light, gain, bits, srgb, pedestal)
            params = dict(threshold=int(round(5*noise))) if bits == 16 and noise_on else None  # existing M1 parameter, 5 sigma
            s = m1.detect(image, r, F, F, 512, 512, stars=catalogue, params=params); t_ = s['kind'] == m1.TARGET; used = np.zeros(len(t_), bool)
            for u, v, mag, target, streak in truth:
                d = np.where(t_, np.hypot(s['u'] - u, s['v'] - v), np.inf); near = d < 3; used |= near
                k = int(np.argmin(d)) if len(d) else -1; hit = k >= 0 and near[k]
                rows.append([j, event, observer, frame, target, mag, hit, *((s['u'][k] - u, s['v'][k] - v) if hit else (np.nan, np.nan)), streak])
            alarms.append([j, int((t_ & ~used).sum())])
    return rows, alarms, cost


def split(a):
    """Per axis, arcsec at the image centre (upper bound): total RMS, random, per-event bias RMS, overall bias."""
    scale = math.degrees(1/imaging.focal_px())*3600; h = a[a[:, 6] > 0]
    if len(h) < 5:
        return None
    e = h[:, 7:9]*scale; key = h[:, 1]*1e6 + h[:, 4]; within = dof = 0; means = []
    for k in np.unique(key):
        x = e[key == k]
        if len(x) >= 5:
            within += ((x - x.mean(0))**2).sum(); dof += 2*(len(x) - 1); means.append(x.mean(0))
    return dict(n=len(h), rms=round(float(np.sqrt((e**2).mean())), 1), random=round(math.sqrt(within/dof), 1) if dof else None,
                event_bias_rms=round(float(np.sqrt((np.array(means)**2).mean())), 1) if means else None,
                bias_uv=[round(float(x), 1) for x in e.mean(0)], p95=round(float(np.percentile(abs(e), 95)), 1))


def main():
    q = argparse.ArgumentParser(); q.add_argument('--worlds', type=Path, required=True); q.add_argument('--hipparcos', type=Path, required=True)
    q.add_argument('--seeds', default='1,2,3'); q.add_argument('--events', type=int, default=40); q.add_argument('--frames', type=int, default=10)
    q.add_argument('--sigma', type=float, default=imaging.CAMERA['sigma_px']); q.add_argument('--star-limit', type=float, default=6)
    q.add_argument('--catalogue-limit', type=float, default=6); q.add_argument('--readouts', default=','.join(map(str, range(len(READOUTS)))))
    q.add_argument('--noise-seed', type=int, default=13); q.add_argument('--workers', type=int, default=4); q.add_argument('--report', type=Path)
    a = q.parse_args(); names = [list(READOUTS)[int(k)] for k in a.readouts.split(',')]
    stars, mags = star_catalogue(a.hipparcos, a.star_limit); catalogue = stars[mags <= a.catalogue_limit]; jobs = []; number = 0
    for seed in map(int, a.seeds.split(',')):
        world = a.worlds/f'designed-world-{seed}'; rows = load(world); rng = np.random.default_rng([13, seed])
        order = np.lexsort((rows['frame'], rows['observer'])); key = (rows['observer'].astype(np.int64)*10**7 + rows['frame'])[order]
        for observer, _, first in pick(rows, a.events, a.frames, rng):
            items = []
            for f in range(first, first + a.frames):
                k = order[np.searchsorted(key, observer*10**7 + f):np.searchsorted(key, observer*10**7 + f, 'right')]
                items.append((number, observer, f, [tuple(float(rows[c][x]) for c in ('instance_id', 'apparent_mag', 'size_m', 'range_m', 'u_px', 'v_px')) for x in k]))
            jobs.append((str(world), items, stars, mags, catalogue, a.sigma, a.noise_seed, names)); number += 1
    with ProcessPoolExecutor(a.workers) as pool:
        out = list(pool.map(work, jobs))
    rows = np.array([r for o in out for r in o[0]]); alarms = np.array([r for o in out for r in o[1]]); cost = np.concatenate([o[2] for o in out])
    result = dict(args={k: str(v) for k, v in vars(a).items() if k not in ('worlds', 'hipparcos', 'report')}, camera=dict(imaging.CAMERA, sigma_px=a.sigma), frames=len(cost),
                  sky_electrons=round(imaging.sky_electrons(), 2), compose_ms_median=round(1000*float(np.median(cost)), 1), readouts={})
    print(f'{len(cost)} frames, {number} events, {len(stars)} stars drawn, {len(catalogue)} known to M1, compose {result["compose_ms_median"]} ms, sky {result["sky_electrons"]} e/px')
    for j, name in enumerate(names):
        x = rows[rows[:, 0] == j]; r = dict(all=split(x), false_alarms_per_frame=round(float(alarms[alarms[:, 0] == j, 1].mean()), 3), bins=[])
        print(f'\n{name}: false alarms/frame {r["false_alarms_per_frame"]}, detected {100*x[:, 6].mean():.1f} % of {len(x)}\n  all: {r["all"]}')
        for lo, hi in MAG_BINS:
            y = x[(x[:, 5] >= lo) & (x[:, 5] < hi)]
            if len(y):
                r['bins'].append(dict(mag=[lo, hi], targets=len(y), detected_pct=round(100*float(y[:, 6].mean()), 1), error=split(y))); print('  ', r['bins'][-1])
        r['detected_pct'] = round(100*float(x[:, 6].mean()), 1); result['readouts'][name] = r
    if a.report:
        a.report.write_text(json.dumps(result, indent=1), encoding='utf-8')


if __name__ == '__main__':
    main()
