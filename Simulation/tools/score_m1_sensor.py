"""Score M1 on linear sensor images (V2-13). Scorer side: reads truth.

Two sources of images, the same scoring:
  synthetic   frames of the designed development worlds, composed by adapter/sensor_scene.py without Unreal. For these
              worlds this is the complete image: no target or body is wide enough for Unreal to draw.
      python -B Simulation/tools/score_m1_sensor.py --worlds <folder with designed-world-1..3> --side development --stars <cache.npz>
  a run       the sensor/ images that a rendered run stored
      python -B Simulation/tools/score_m1_sensor.py --run <run> [--detections out.npz]

--dim 0 1 2 repeats the synthetic frames with every target that much fainter, to measure the detection limit on targets.

The star cache is written on first use from the Hipparcos file (--hipparcos, --kernel; needs jplephem).
Split and noise seeds: tools/m1_sensor_split_2.json. The sealed seeds of the acceptance and show worlds are refused.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import math
from pathlib import Path
import sys
import time
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapter import sensor_model, sensor_scene  # noqa: E402
from blocks.ideal_geometry import R_EARTH_M  # noqa: E402
from od import m1  # noqa: E402

SPLIT = Path(__file__).with_name('m1_sensor_split_2.json'); FORBIDDEN_SEEDS = {101, 102, 103, 301, 302, 303}       # acceptance and show worlds
MAG_BINS = [(-99, 4), (4, 6), (6, 7), (7, 8), (8, 9), (9, 10), (10, 11), (11, 99)]
MATCH_PX = 3.0; BODY_MARGIN_RAD = 0.002
_SCENES = {}


def seed_of(world, release=None):
    """Seed of a world. A sealed one only with the release record of its lab job."""
    seed = json.loads((Path(world)/'scenario.json').read_text(encoding='utf-8')).get('seed')
    if seed in FORBIDDEN_SEEDS:
        from tools.release import check_seed        # decides only whether to start, so it is not among the recorded programs
        check_seed(seed, release)
    return seed


def pick(world, first, stop, count, frames, seed):
    """Random events: [(observer, first frame)] of `frames` consecutive frames around the middle of each."""
    parts = []
    for t in sorted((Path(world)/'measurements/ideal').glob('truth-*.npz')):
        with np.load(t) as a, np.load(t.with_name(t.name.replace('truth', 'l1'))) as b:
            keep = (b['frame'] >= first) & (b['frame'] < stop); parts.append((b['observer'][keep].astype(np.int64), a['instance_id'][keep].astype(np.int64), b['frame'][keep].astype(np.int64)))
    o, i, f = (np.concatenate(x) for x in zip(*parts)); order = np.lexsort((f, i, o)); o, i, f = o[order], i[order], f[order]
    cut = np.flatnonzero(np.r_[True, (o[1:] != o[:-1]) | (i[1:] != i[:-1]) | (f[1:] - f[:-1] > 10)]); stop = np.r_[cut[1:], len(f)]
    long = np.flatnonzero(stop - cut >= frames + 2); chosen = np.random.default_rng(seed).choice(long, min(count, len(long)), replace=False)
    return [(int(o[cut[k]]), int(f[(cut[k] + stop[k])//2 - frames//2])) for k in sorted(chosen)]


def bodies_at(scene, observer, frame):
    g = scene.geo; t = frame/scene.fps; r, off = g.cams.pose(np.array([t]), np.array([observer])); p, _ = scene.reader.sample(np.full(scene.count, t), np.arange(scene.count))
    c = p[g.N + observer] + off[0]
    return r[0], [m1.known_body(np.zeros(3), R_EARTH_M + sensor_scene.ATMOSPHERE_M, c), m1.known_body(p[g.sun + 1], sensor_scene.MOON_M, c, BODY_MARGIN_RAD),
                  m1.known_body(p[g.sun], sensor_scene.SUN_M, c, BODY_MARGIN_RAD)]


def spots_of(q, image, r, **known):
    """M1 with the calibration of this camera (adapter.sensor_model.Sensor), the way every caller must pass it."""
    return m1.detect_sensor(image, r, q.f, q.f, q.width/2, q.height/2, q.sigma, q.gain, full_count=q.top, **known)


def detect(scene, observer, frame, image):
    """Run M1 with what a real system would know: image, camera, own attitude and position, star catalogue."""
    q = scene.sensor; r, bodies = bodies_at(scene, observer, frame); t0 = time.perf_counter()
    s = spots_of(q, image, r, stars=scene.stars, bodies=bodies, star_flux=scene.star_e/q.gain)
    return s, time.perf_counter() - t0


def compare(s, truth, key):
    """truth: (label, u, v, magnitude, expected electrons, streak) per target in the image.
    Pairs are made one to one, nearest first; a detection without a partner is a false alarm."""
    found = np.flatnonzero(s['kind'] == m1.TARGET); rows = []; partner = {}
    pairs = [(math.hypot(s['u'][k] - t[1], s['v'][k] - t[2]), j, k) for j, t in enumerate(truth) for k in found]; taken = set()
    for d, j, k in sorted(pairs):
        if d < MATCH_PX and j not in partner and k not in taken:
            partner[j] = k; taken.add(k)
    for j, (label, u, v, mag, electrons, streak) in enumerate(truth):
        k = partner.get(j, -1); hit = j in partner
        rows.append([*key, label, mag, electrons, hit, *((s['u'][k] - u, s['v'][k] - v, s['sigma_px'][k]) if hit else (np.nan,)*3), streak])
    return rows, len(found) - len(taken)


def star_hits(scene, observer, frame, s):
    """[(V, found)] of every catalogue star inside the image, away from its border: found = any detection within 1.5 px."""
    q = scene.sensor; r, bodies = bodies_at(scene, observer, frame); u, v, z = m1.project(scene.stars, r, q.f, q.f, q.width/2, q.height/2)
    k = np.flatnonzero((z > 0) & (u > 5) & (u < q.width - 5) & (v > 5) & (v < q.height - 5))
    for b in bodies:
        k = k[scene.stars[k] @ b[:3] < math.cos(b[3] + 0.01)]
    near = (np.hypot(u[k][:, None] - s['u'], v[k][:, None] - s['v']) < 1.5).any(1) if len(s['u']) else np.zeros(len(k), bool)
    return np.c_[-2.5*np.log10(scene.star_e[k]/q.v0_e), near]


def magnitude_50(mag, hit, step=0.25):
    """V at which half of the sources are found: linear between the last bin above and the first below one half."""
    mag, hit = np.asarray(mag, float), np.asarray(hit, float); b = np.floor(mag/step).astype(int); bins = [k for k in np.unique(b) if (b == k).sum() >= 10]
    x = [(mag[b == k].mean(), hit[b == k].mean()) for k in bins]
    for (m0, p0), (m1_, p1) in zip(x, x[1:]):
        if p0 >= 0.5 > p1:
            return round(float(m0 + (p0 - 0.5)/(p0 - p1)*(m1_ - m0)), 2)
    return None


def per_pass(a, scale):
    """Medians over tracks (one event x one target) as in Stargaze table 4: standard deviation and RMS, arcsec."""
    h = a[a[:, 7] > 0]; key = h[:, 1]*1e6 + h[:, 4]; e = h[:, 8:10]*scale; groups = [e[key == k] for k in np.unique(key)]; groups = [g for g in groups if len(g) >= 5]
    if not groups:
        return None
    sd = np.array([g.std(0, ddof=1) for g in groups]); rms = np.array([np.sqrt((g**2).mean(0)) for g in groups]); med = lambda x: round(float(np.median(x)), 2)
    return dict(passes=len(groups), stddev_uv=[med(sd[:, 0]), med(sd[:, 1])], stddev=med(np.hypot(*sd.T)), rms_uv=[med(rms[:, 0]), med(rms[:, 1])], rms=med(np.hypot(*rms.T)))


def work_synthetic(job):
    world, stars, vmag, overrides, noises, items, dim = job; rows, alarms, cost, seen = [], [], [], []
    for clean in noises:
        key = (world, clean, dim)
        if key not in _SCENES:
            s = json.loads((Path(world)/'scenario.json').read_text(encoding='utf-8')); q = sensor_model.Sensor(s['observers'][0]['camera'], dict(overrides, noise=not clean, mesh_calibration=None))
            _SCENES[key] = sensor_scene.SensorScene(s, Path(world)/'native/trajectory.bin', dict(settings=q.settings, mesh_sphere_albedo={}), stars, vmag)
            _SCENES[key].geo.albedo = _SCENES[key].geo.albedo*10**(-0.4*dim)
        scene = _SCENES[key]
        for event, observer, frame in items:
            t0 = time.perf_counter(); out = scene.compose(dict(observer_index=scene.geo.N + observer, world_frame_index=frame, sun_intensity=5.0, planes=[]), []); t1 = time.perf_counter()
            s, seconds = detect(scene, observer, frame, out['counts'])
            truth = [(t['label'], t['u'], t['v'], t['mag'], t['electrons'], t['streak_px']) for t in out['records']
                     if t['electrons'] > 0 and 0 <= t['u'] < scene.sensor.width and 0 <= t['v'] < scene.sensor.height]
            a, b = compare(s, truth, (clean, event, observer, frame)); rows += a; alarms.append([clean, b, int((s['kind'] == m1.STAR).sum())]); cost.append([clean, t1 - t0, seconds])
            hits = star_hits(scene, observer, frame, s); seen.append(np.c_[np.full(len(hits), clean), hits])
    return rows, alarms, cost, np.concatenate(seen)


def work_run(job):
    run, items = job; run = Path(run)
    if str(run) not in _SCENES:
        _SCENES[str(run)] = sensor_scene.SensorScene.load(run/'native', json.loads((run/'scenario.json').read_text(encoding='utf-8')))
    scene = _SCENES[str(run)]; clean = not scene.info['settings']['noise']; rows, alarms, cost, spots = [], [], [], []
    for event, observer, frame, file, label in items:
        with Image.open(file) as im:
            image = np.asarray(im).astype(np.uint16)
        s, seconds = detect(scene, observer, frame, image); q = scene.sensor
        truth = [(t['mask_value'], *t['centre_uv'], t['apparent_mag'], t['expected_electrons'], t['streak_px']) for t in label
                 if t['expected_electrons'] > 0 and 0 <= t['centre_uv'][0] < q.width and 0 <= t['centre_uv'][1] < q.height]
        a, b = compare(s, truth, (clean, event, observer, frame)); rows += a; alarms.append([clean, b, int((s['kind'] == m1.STAR).sum())]); cost.append([clean, np.nan, seconds])
        k = s['kind'] == m1.TARGET; spots.append(np.c_[np.full(k.sum(), observer), np.full(k.sum(), frame), s['direction'][k], s['sigma_rad'][k]])
    return rows, alarms, cost, np.concatenate(spots) if spots else np.zeros((0, 6))


def split_error(a, scale):
    """Per axis, arcsec at the image centre: total RMS, random part, per-track bias RMS, overall bias; pull = error / stated sigma."""
    h = a[a[:, 7] > 0]
    if len(h) < 5:
        return None
    e = h[:, 8:10]*scale; key = h[:, 1]*1e6 + h[:, 4]; within = dof = 0; means = []
    for k in np.unique(key):
        x = e[key == k]
        if len(x) >= 5:
            within += ((x - x.mean(0))**2).sum(); dof += 2*(len(x) - 1); means.append(x.mean(0))
    return dict(n=len(h), rms=round(float(np.sqrt((e**2).mean())), 1), random=round(math.sqrt(within/dof), 1) if dof else None,
                track_bias_rms=round(float(np.sqrt((np.array(means)**2).mean())), 1) if means else None, bias_uv=[round(float(x), 2) for x in e.mean(0)],
                p95=round(float(np.percentile(abs(e), 95)), 1), pull=round(float(np.sqrt(((h[:, 8:10]/h[:, 10:11])**2).mean())), 2))


def report(rows, alarms, cost, focal, title, star=None):
    rows = np.array(rows, float).reshape(-1, 12); alarms = np.array(alarms, float); cost = np.array(cost, float); scale = math.degrees(1/focal)*3600; out = {}
    for clean in sorted(set(alarms[:, 0]), reverse=True):
        x = rows[rows[:, 0] == clean]; f = alarms[alarms[:, 0] == clean]; c = cost[cost[:, 0] == clean]; name = 'clean' if clean else 'noisy'
        r = dict(frames=len(f), targets=len(x), detected_pct=round(100*float(x[:, 7].mean()), 1) if len(x) else None, false_alarms_per_frame=round(float(f[:, 1].mean()), 3),
                 stars_per_frame=round(float(f[:, 2].mean()), 1), compose_ms=round(1000*float(np.median(c[:, 1])), 1) if np.isfinite(c[:, 1]).any() else None,
                 detect_ms=round(1000*float(np.median(c[:, 2])), 1), all=split_error(x, scale), bins=[])
        print(f'\n{title}, {name}: {len(f)} frames, {len(x)} targets, detected {r["detected_pct"]} %, false alarms/frame {r["false_alarms_per_frame"]}, stars/frame {r["stars_per_frame"]}, compose {r["compose_ms"]} ms, M1 {r["detect_ms"]} ms')
        r['per_pass'] = per_pass(x, scale); r['mag50_targets'] = magnitude_50(x[:, 5], x[:, 7]) if len(x) else None
        if star is not None:
            y = star[star[:, 0] == clean]; r['mag50_stars'] = magnitude_50(y[:, 1], y[:, 2])
        print('  all:', r['all']); print('  per pass (median):', r['per_pass']); print('  half found at V:', {k[6:]: v for k, v in r.items() if k.startswith('mag50')})
        for lo, hi in MAG_BINS:
            y = x[(x[:, 5] >= lo) & (x[:, 5] < hi)]
            if len(y):
                r['bins'].append(dict(mag=[lo, hi], targets=len(y), detected_pct=round(100*float(y[:, 7].mean()), 1), error=split_error(y, scale))); b = r['bins'][-1]; e = b['error']
                print(f'  V {lo:>3} to {hi:<3} {len(y):5d} targets, {b["detected_pct"]:5.1f} %' + (f', rms {e["rms"]}", random {e["random"]}", track bias {e["track_bias_rms"]}", bias {e["bias_uv"]}, pull {e["pull"]}' if e else ''))
        out[name] = r
    return out


def stars_of(args, world, limit):
    if args.stars.is_file():
        with np.load(args.stars) as z:
            if float(z['limit']) >= limit and str(z['epoch']) == world['epoch_utc']:
                k = z['vmag'] <= limit; return z['direction'][k], z['vmag'][k]
    s = world['observers'][0]['initial_state']; d, m = sensor_scene.star_table(args.hipparcos, args.kernel, world['epoch_utc'], s['position_m'], s['velocity_m_s'], limit)
    np.savez_compressed(args.stars, direction=d, vmag=m, limit=limit, epoch=world['epoch_utc']); return d, m


def main():
    p = argparse.ArgumentParser(); p.add_argument('--run', type=Path); p.add_argument('--worlds', type=Path); p.add_argument('--side', choices=['development', 'held_out'], default='development')
    p.add_argument('--stars', type=Path); assets = ROOT/'.setup-cache/environment-assets'; p.add_argument('--hipparcos', type=Path, default=assets/'hipparcos.fits'); p.add_argument('--kernel', type=Path, default=assets/'de440s.bsp')
    p.add_argument('--events', type=int, default=60, help='per scene'); p.add_argument('--frames', type=int, default=10); p.add_argument('--aperture', type=float, help='m; default: camera profile')
    p.add_argument('--no-clean', action='store_true'); p.add_argument('--dim', type=float, nargs='+', default=[0.0], help='magnitudes'); p.add_argument('--workers', type=int, default=4); p.add_argument('--report', type=Path); p.add_argument('--detections', type=Path)
    a = p.parse_args(); result = dict(params=m1.SENSOR_DEFAULTS)
    if a.run:
        seed_of(a.run); capture = json.loads((a.run/'capture/manifest.json').read_text(encoding='utf-8')); s = json.loads((a.run/'scenario.json').read_text(encoding='utf-8')); names = [o['observer_id'] for o in s['observers']]; items = {}
        for number, e in enumerate(capture['events']):
            folder = Path(e['directory'])
            for f, line in zip(e['frames'], (folder/'labels.jsonl').read_text(encoding='utf-8').splitlines()):
                items[names.index(e['observer_id']), f['world_frame_index']] = (number, folder/f['sensor'], json.loads(line)['targets'])
        items = [(n, o, f, str(file), label) for (o, f), (n, file, label) in sorted(items.items())]; jobs = [(str(a.run), items[k:k + 50]) for k in range(0, len(items), 50)]
        with ProcessPoolExecutor(a.workers) as pool:
            parts = list(pool.map(work_run, jobs))
        if a.detections:
            x = np.concatenate([o[3] for o in parts]); np.savez_compressed(a.detections, observer=x[:, 0].astype(np.int64), frame=x[:, 1].astype(np.int64), t=x[:, 1]/s['fps'], u=x[:, 2:5], sigma=x[:, 5])
        camera = s['observers'][0]['camera']; title = f'run {a.run.name}'
    else:
        split = json.loads(SPLIT.read_text(encoding='utf-8'))[a.side]; jobs = []; number = 0; over = dict(noise_seed=split['noise_seed'])
        if a.aperture:
            over['aperture_m'] = a.aperture
        for scene in split['scenes']:
            if scene['seed'] in FORBIDDEN_SEEDS:
                raise SystemExit('Acceptance seeds must not be used here')
            world = next(w for w in (a.worlds/f'designed-world-{scene["seed"]}-tail', a.worlds/f'designed-world-{scene["seed"]}') if (w/'scenario.json').is_file()); seed_of(world)
            s = json.loads((world/'scenario.json').read_text(encoding='utf-8')); camera = s['observers'][0]['camera']; limit = sensor_model.Sensor(camera, over).limiting_magnitude(1.0); stars, vmag = stars_of(a, s, limit)
            for observer, first in pick(world, scene['from_frame'], scene['to_frame'], a.events, a.frames, [split['event_seed'], scene['seed']]):
                for dim in a.dim:
                    jobs.append((str(world), stars, vmag, over, [False] if a.no_clean else [True, False], [(number, observer, f) for f in range(first, first + a.frames)], dim)); number += 1
        with ProcessPoolExecutor(a.workers) as pool:
            parts = list(pool.map(work_synthetic, jobs))
        result.update(side=a.side, split=split, aperture_m=a.aperture or camera['aperture_m'], star_limit=round(limit, 2), stars=len(vmag)); title = f'{a.side}, aperture {1000*result["aperture_m"]:.0f} mm, stars to V {limit:.2f} ({len(vmag)})'
    focal = camera['width']/(2*math.tan(math.radians(camera['horizontal_fov_deg'])/2))
    result.update(report([r for o in parts for r in o[0]], [r for o in parts for r in o[1]], [r for o in parts for r in o[2]], focal, title, None if a.run else np.concatenate([o[3] for o in parts])))
    if a.report:
        a.report.write_text(json.dumps(result, indent=1) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
