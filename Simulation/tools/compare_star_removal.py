"""Compare the ways M1 can remove stars on the same images (V2-17, V2-14). Scorer side: reads truth.

Images of designed worlds come from adapter/sensor_scene.py (no Unreal, kept in memory only). Extra targets are added to
every image with the same camera model, because the worlds have about one target per image. The images are the same in
every case; only what M1 is told changes: star magnitudes, missing stars, attitude, earlier images.

    python -B Simulation/tools/compare_star_removal.py --world <designed world> --camera star_tracker --stars <cache.npz> --report <part.json>
    python -B Simulation/tools/compare_star_removal.py --merge <part.json> <part.json> ... --report <all.json>
    python -B Simulation/tools/compare_star_removal.py --world ... --stars ... --timing

Plan and rules: docs/research/star-removal-2026.md; split and seeds: tools/star_removal_split.json. The star cache is
written on first use from the Hipparcos file (--hipparcos, --kernel; needs jplephem).
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import math
from pathlib import Path
import sys
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapter import sensor_model, sensor_scene  # noqa: E402
from od import m1, star_removal as sr  # noqa: E402
from tools.score_m1_sensor import bodies_at, seed_of, stars_of  # noqa: E402

SPLIT = json.loads(Path(__file__).with_name('star_removal_split.json').read_text(encoding='utf-8'))
MATCH_PX = 1.5; NORMAL, NEAR_STAR, SLOW, WORLD = range(4); GROUPS = ('normal', 'near_star', 'slow', 'world')
COUNTS = dict(normal=60, near_star=6, slow=12)  # normal and slow per sequence, near_star per tested image
# name: (magnitude error RMS, share of stars told 0.5 mag too faint, share missing, attitude error in px per axis, earlier images)
CASES = dict(ok=(0, 0, 0, 0, True), mag01=(.1, 0, 0, 0, True), mag02=(.2, 0, 0, 0, True), dim05=(0, .02, 0, 0, True), att02=(0, 0, 0, .2, True),
             missing=(0, 0, .05, 0, True), all=(.2, 0, .02, .2, True), start=(.2, 0, .02, .2, False))
METHODS = ('today', 'A', 'B', 'C')
FIELDS = ('case', 'method', 'sequence', 'frame', 'group', 'mag', 'rate_deg_s', 'distance_px', 'found', 'du', 'dv', 'marked_fixed')


def pose_of(scene, observer, frame):
    """Attitude and known bodies, as the satellite knows them."""
    return bodies_at(scene, observer, frame)


def make_targets(scene, observer, frames, rng, rates, limit):
    """Extra targets: (direction at their own time, rate vector per s, time s, V, group, rate deg/s)."""
    q = scene.sensor; fps = scene.geo.fps; out = []; bright = scene.star_e > q.electrons(limit - 1)

    def add(direction, frame, rate, group):
        e1 = np.cross(direction, [0.3, 0.5, 0.8]); e1 /= np.linalg.norm(e1); e2 = np.cross(direction, e1); a = rng.uniform(0, 2*math.pi)
        out.append((direction, math.radians(rate)*(math.cos(a)*e1 + math.sin(a)*e2), frame/fps, rng.uniform(limit - 5, limit + 1.5), group, rate))
    for group, n in ((NORMAL, COUNTS['normal']), (SLOW, COUNTS['slow'])):
        for _ in range(n):
            f = int(rng.choice(frames)); r = pose_of(scene, observer, f)[0]
            add(m1.directions([rng.uniform(5, q.width - 5)], [rng.uniform(5, q.height - 5)], r, q.f, q.f, q.width/2, q.height/2)[0], f,
                float(rng.choice(rates)) if group == NORMAL else math.exp(rng.uniform(math.log(.0005), math.log(.05))), group)
    for f in frames:
        r = pose_of(scene, observer, f)[0]; u, v, z = m1.project(scene.stars, r, q.f, q.f, q.width/2, q.height/2)
        k = np.flatnonzero(bright & (z > 0) & (u > 15) & (u < q.width - 15) & (v > 15) & (v < q.height - 15))
        for i in rng.choice(k, min(COUNTS['near_star'], len(k)), replace=False):
            d, a = rng.uniform(0, 6), rng.uniform(0, 2*math.pi); at = m1.directions([u[i] + d*math.cos(a)], [v[i] + d*math.sin(a)], r, q.f, q.f, q.width/2, q.height/2)[0]
            add(at, f, float(rng.choice(rates)), NEAR_STAR)
    return out


def places(scene, observer, frame, targets):
    q = scene.sensor; r = pose_of(scene, observer, frame)[0]; h = scene.half; t = frame/scene.geo.fps; out = []
    for dt in (-h, 0.0, h):
        d = np.array([a + w*(t + dt - t0) for a, w, t0, *_ in targets]); turn = scene.geo.cams.pose(np.array([t + dt]), np.array([observer]))[0][0]
        u, v, z = m1.project(d, turn, q.f, q.f, q.width/2, q.height/2); out.append((np.where(z > 0, u, -1e6), np.where(z > 0, v, -1e6)))
    return out


def image_of(scene, observer, frame, targets):
    """(counts, truth rows: u, v, V, group, rate) with the added targets, noise included."""
    q = scene.sensor; light, records = scene.light(observer, frame); (u0, v0), (u, v), (u1, v1) = places(scene, observer, frame, targets)
    k = np.flatnonzero((u > -20) & (u < q.width + 20) & (v > -20) & (v < q.height + 20)); mag = np.array([x[3] for x in targets])
    for i in k:
        sensor_scene.SensorScene._add(light, sensor_model.source_patch(light.shape, u[i], v[i], float(q.electrons(mag[i])), q.sigma, (u1[i] - u0[i], v1[i] - v0[i])))
    truth = [(u[i], v[i], mag[i], targets[i][4], targets[i][5]) for i in k] + [(x['u'], x['v'], x['mag'], WORLD, np.nan) for x in records if x['electrons'] > 0]
    truth = np.array(truth, float).reshape(-1, 5); inside = (truth[:, 0] >= 0) & (truth[:, 0] < q.width) & (truth[:, 1] >= 0) & (truth[:, 1] < q.height)
    return q.counts(q.expose(light, (observer, frame))), truth[inside], truth


def told_attitude(scene, observer, frame, px, seed):
    r, bodies = bodies_at(scene, observer, frame)
    if px:
        a, b = np.random.default_rng([seed, observer, frame]).normal(0, px/scene.sensor.f, 2); turn = np.array([[1, 0, b], [0, 1, a], [-b, -a, 1.0]]); r = r @ (turn/np.linalg.norm(turn, axis=0))
    return r, bodies


def told_catalogue(scene, case, seed):
    """Row numbers of the catalogue M1 has, and the counts it predicts from its magnitudes."""
    sigma, dim, missing, *_ = CASES[case]; rng = np.random.default_rng([seed, 77]); n = len(scene.star_e); error = rng.normal(0, 1, n)*sigma + 0.5*(rng.random(n) < dim)
    keep = np.flatnonzero(rng.random(n) >= missing); return scene.stars[keep], (scene.star_e*10**(-0.4*error)/scene.sensor.gain)[keep]


def match(s, truth, every):
    """One to one, nearest first. Returns rows (found, du, dv, marked fixed) and the number of false alarms."""
    k = np.flatnonzero(s['kind'] == m1.TARGET); fixed = np.flatnonzero(s['kind'] == sr.FIXED); found = {}; taken = set()
    pairs = sorted((math.hypot(s['u'][i] - x[0], s['v'][i] - x[1]), j, i) for j, x in enumerate(every) for i in k if abs(s['u'][i] - x[0]) < MATCH_PX and abs(s['v'][i] - x[1]) < MATCH_PX)
    for d, j, i in pairs:
        if d < MATCH_PX and j not in found and i not in taken:
            found[j] = i; taken.add(i)
    rows = []; inside = {tuple(x[:3]) for x in truth}
    for j, x in enumerate(every):
        if tuple(x[:3]) in inside:
            i = found.get(j); near = len(fixed) and np.hypot(s['u'][fixed] - x[0], s['v'][fixed] - x[1]).min() < MATCH_PX
            rows.append((i is not None, *((s['u'][i] - x[0], s['v'][i] - x[1]) if i is not None else (np.nan, np.nan)), bool(near)))
    return rows, len(k) - len(taken)


def search(method, image, r, t, o, catalogue, memory, bodies):
    if method == 'today':
        return m1.detect_sensor(image, r, *o[:6], stars=catalogue[0], star_flux=catalogue[1], bodies=bodies, full_count=o.full_count)
    if method == 'A':
        return sr.by_catalogue(image, r, o, *catalogue, bodies=bodies)
    if method == 'B':
        return sr.by_images(image, r, t, o, memory, bodies=bodies)
    return sr.by_both(image, r, t, o, *catalogue, memory, bodies=bodies)


def open_scene(world, stars, vmag, noise_seed):
    s = json.loads((Path(world)/'scenario.json').read_text(encoding='utf-8')); q = sensor_model.Sensor(s['observers'][0]['camera'], dict(noise_seed=noise_seed, mesh_calibration=None))
    return sensor_scene.SensorScene(s, Path(world)/'native/trajectory.bin', dict(settings=q.settings, mesh_sphere_albedo={}), stars, vmag)


def optics(scene):
    q = scene.sensor; return sr.Optics(q.f, q.f, q.width/2, q.height/2, q.sigma, q.gain, q.top)


def sequence(job):
    """All cases and methods on one sequence: eight earlier images, then the tested ones."""
    world, stars, vmag, side, number, observer, first, rates, cases = job; plan = SPLIT[side]; scene = open_scene(world, stars, vmag, plan['noise_seed']); o = optics(scene)
    step = round(SPLIT['seconds_between_frames']*scene.geo.fps); n = SPLIT['tested_frames_per_sequence']; frames = [first + step*i for i in range(sr.FRAMES + n)]; tested = frames[sr.FRAMES:]
    seed = plan['case_seed']*1000 + number; targets = make_targets(scene, observer, tested, np.random.default_rng([seed, 5]), rates, scene.sensor.limiting_magnitude(5.0))
    told = {c: told_catalogue(scene, c, seed) for c in cases}; memories = {px: sr.SkyMemory(o) for px in {CASES[c][3] for c in cases}}; empty = sr.SkyMemory(o); rows, alarms = [], []
    bright = scene.star_e > scene.sensor.electrons(scene.sensor.limiting_magnitude(5.0) - 1)
    for frame in frames:
        t = frame/scene.geo.fps; image, truth, every = image_of(scene, observer, frame, targets); pose = {px: told_attitude(scene, observer, frame, px, seed) for px in memories}
        if frame in tested:
            u, v, z = m1.project(scene.stars[bright], pose_of(scene, observer, frame)[0], o.fx, o.fy, o.cx, o.cy); u = np.where(z > 0, u, np.inf); away = [float(np.hypot(u - x[0], v - x[1]).min()) for x in truth]; done = {}
            for case in cases:
                px, history = CASES[case][3:]; r, bodies = pose[px]
                for i, method in enumerate(METHODS):
                    same = (method, px, history) if method == 'B' else (method, case if method == 'C' else ('start' if case == 'all' else case))
                    if same not in done:  # B does not see the catalogue, today and A do not see earlier images
                        done[same] = match(search(method, image, r, t, o, told[case], memories[px] if history else empty, bodies), truth, every)
                    hits, false = done[same]; c = list(CASES).index(case); alarms.append((c, i, number, frame, false))
                    rows += [(c, i, number, frame, x[3], x[2], x[4], d, *h) for x, d, h in zip(truth, away, hits)]
        for px, memory in memories.items():
            memory.add(image, pose[px][0], t, pose[px][1])
    return np.array(rows, float), np.array(alarms, float)


def interval(values, groups, rng, draws=400):
    """95 % interval of the mean, sequences drawn again."""
    keys = np.unique(groups); total = np.array([values[groups == k].sum() for k in keys]); n = np.array([(groups == k).sum() for k in keys]); i = rng.integers(0, len(keys), (draws, len(keys)))
    return [round(float(x), 4) for x in np.percentile(total[i].sum(1)/np.maximum(n[i].sum(1), 1), [2.5, 97.5])]


def summary(rows, alarms, limit, scale):
    """Tables per case and method. limit: V of a still source at signal to noise 5; scale: arcsec per pixel."""
    rng = np.random.default_rng(1); f = {k: rows[:, i] for i, k in enumerate(FIELDS)}; out = {}; base = (f['case'] == 0) & (f['method'] == 0)
    for c, case in enumerate(CASES):
        for i, method in enumerate(METHODS):
            a = alarms[(alarms[:, 0] == c) & (alarms[:, 1] == i)]
            if not len(a):
                continue
            k = (f['case'] == c) & (f['method'] == i); hit = f['found'][k]; reference = f['found'][base]; mag, group, seq, away = (f[x][k] for x in ('mag', 'group', 'sequence', 'distance_px')); free = np.isin(group, (NORMAL, WORLD))

            def part(sel):
                e = np.stack([f['du'][k][sel], f['dv'][k][sel]], 1)[hit[sel] > 0]; lost = reference[sel] - hit[sel]
                return dict(n=int(sel.sum()), found_pct=round(100*float(hit[sel].mean()), 2), lost_to_today_pct=round(100*float(lost.mean()), 2), lost_interval=[round(100*x, 2) for x in interval(lost, seq[sel], rng)],
                            rms_px=round(float(np.sqrt((e**2).mean())), 3) if len(e) else None, rms_arcsec=round(float(np.sqrt((e**2).mean()))*scale, 1) if len(e) else None) if sel.any() else None
            r = dict(images=len(a), false_alarms=round(float(a[:, 4].mean()), 3), false_interval=interval(a[:, 4], a[:, 2], rng), v_below_9=part(free & (mag < 9)), v_below_limit=part(free & (mag < limit)))
            r['by_magnitude'] = {f'{lo:+.0f}..{lo + 1:+.0f}': part(free & (mag >= limit + lo) & (mag < limit + lo + 1)) for lo in (-5, -4, -3, -2, -1, 0)}
            r['near_star'] = {f'{lo}-{hi} px': part((group == NEAR_STAR) & (away >= lo) & (away < hi) & (mag < limit - .5)) for lo, hi in ((0, 1), (1, 2), (2, 4), (4, 6), (0, 4))}
            slow = (group == SLOW) & (mag < limit - .5) & (away > 4); rate = f['rate_deg_s'][k]
            r['slow'] = {f'{lo}-{hi} deg/s': dict(part(slow & (rate >= lo) & (rate < hi)) or {}, marked_fixed_pct=round(100*float(f['marked_fixed'][k][slow & (rate >= lo) & (rate < hi)].mean()), 1) if (slow & (rate >= lo) & (rate < hi)).any() else None)
                         for lo, hi in ((.0005, .002), (.002, .005), (.005, .01), (.01, .02), (.02, .05))}
            out.setdefault(case, {})[method] = r
    return out


def show(tables):
    for case, methods in tables.items():
        for method, r in methods.items():
            g = lambda x: '  -  ' if not x else f'{x["found_pct"]:5.1f}'  # noqa: E731
            print(f'{case:8}{method:6} false/image {r["false_alarms"]:7.3f} {r["false_interval"]}  V<limit {g(r["v_below_limit"])} % (lost {r["v_below_limit"]["lost_to_today_pct"]:+.2f} {r["v_below_limit"]["lost_interval"]})  V<9 lost {r["v_below_9"]["lost_to_today_pct"]:+.2f} {r["v_below_9"]["lost_interval"]}'
                  f'  rms {r["v_below_limit"]["rms_px"]} px  star 0-4 px {g(r["near_star"]["0-4 px"])} rms {(r["near_star"]["0-4 px"] or {}).get("rms_px")}  slow {" ".join(g(x) if "n" in x else "-" for x in r["slow"].values())}')


def pick(world, side, scene, count, rng):
    """Sequences: random observers and start times with the Sun outside the exclusion angle of the camera."""
    fps = scene.geo.fps; camera = scene.s['observers'][0]['camera']; need = round((sr.FRAMES + SPLIT['tested_frames_per_sequence'])*SPLIT['seconds_between_frames']*fps); last = int(json.loads((world/'build-manifest.json').read_text(encoding='utf-8')).get('duration_s', 7200)*fps); out = []
    while len(out) < count:
        observer, first = int(rng.integers(scene.geo.M)), int(rng.integers(0, last - need)); r, bodies = bodies_at(scene, observer, first)
        if math.degrees(math.acos(np.clip(r[:, 2] @ bodies[2][:3], -1, 1))) > max(camera.get('sun_exclusion_deg') or 0, camera['horizontal_fov_deg']):
            out.append((observer, first))
    return out


def timing(scene, job):
    """Median time of one image and the largest extra memory, one process, one method at a time."""
    import tracemalloc
    observer, first = job; o = optics(scene); fps = round(scene.geo.fps); memory = sr.SkyMemory(o); told = told_catalogue(scene, 'all', 1); out = {}
    for i in range(sr.FRAMES):
        f = first + i*fps; image, _ = scene.sensor.counts(scene.sensor.expose(scene.light(observer, f)[0], (observer, f))), 0; r, b = told_attitude(scene, observer, f, .2, 1); memory.add(image, r, f/fps, b)
    f = first + sr.FRAMES*fps; image = scene.sensor.counts(scene.sensor.expose(scene.light(observer, f)[0], (observer, f))); r, b = told_attitude(scene, observer, f, .2, 1)
    for method in METHODS:
        t = []
        for _ in range(15):
            t0 = time.perf_counter(); search(method, image, r, f/fps, o, told, memory, b); t.append(time.perf_counter() - t0)
        tracemalloc.start(); search(method, image, r, f/fps, o, told, memory, b); peak = tracemalloc.get_traced_memory()[1]; tracemalloc.stop()
        out[method] = dict(ms=round(1000*float(np.median(t)), 1), working_mb=round(peak/1e6, 1), stored_images_mb=round(memory.bytes/1e6, 1) if method in 'BC' else 0.0)
    return out


def main():
    p = argparse.ArgumentParser(); p.add_argument('--world', type=Path); p.add_argument('--camera', choices=['star_tracker', 'wide']); p.add_argument('--side', choices=['development', 'held_out'], default='development')
    p.add_argument('--stars', type=Path); assets = ROOT/'.setup-cache/environment-assets'; p.add_argument('--hipparcos', type=Path, default=assets/'hipparcos.fits'); p.add_argument('--kernel', type=Path, default=assets/'de440s.bsp')
    p.add_argument('--sequences', type=int, help='fewer than the split asks for, for a quick look'); p.add_argument('--cases', nargs='+', choices=list(CASES), default=list(CASES)); p.add_argument('--workers', type=int, default=6)
    p.add_argument('--timing', action='store_true'); p.add_argument('--merge', type=Path, nargs='+'); p.add_argument('--report', type=Path); a = p.parse_args()
    if a.merge:
        parts = [json.loads(x.read_text(encoding='utf-8')) for x in a.merge]
        if len({(x['camera'], x['side'], x['commit_of_method']) for x in parts}) != 1:
            raise SystemExit('Parts differ in camera, side or method')
        load = [np.load(x.with_suffix('.npz')) for x in a.merge]; rows = np.concatenate([z['rows'] + np.eye(len(FIELDS))[2]*1000*i for i, z in enumerate(load)]); alarms = np.concatenate([z['alarms'] + np.eye(5)[2]*1000*i for i, z in enumerate(load)])
        result = {**{k: parts[0][k] for k in ('camera', 'side', 'constants', 'commit_of_method', 'limit_snr5')}, 'worlds': [x['seed'] for x in parts], 'sequences': sum(x['sequences'] for x in parts)}; scale = parts[0]['arcsec_per_px']
    else:
        seed = seed_of(a.world); s = json.loads((a.world/'scenario.json').read_text(encoding='utf-8')); camera = s['observers'][0]['camera']; plan = SPLIT[a.side]
        planned = [x for x in plan['scenes'] if x['seed'] == seed and x['camera'] == a.camera]
        if seed in SPLIT['refused_seeds'] or not planned or a.camera != (camera.get('profile') or 'wide'):
            raise SystemExit(f'World seed {seed} with this camera is not in the {a.side} side of the split')
        stars, vmag = stars_of(a, s, sensor_model.Sensor(camera).limiting_magnitude(1.0)); scene = open_scene(a.world, stars, vmag, plan['noise_seed']); q = scene.sensor; count = a.sequences or planned[0]['sequences']
        chosen = pick(a.world, a.side, scene, count, np.random.default_rng([plan['case_seed'], seed]))
        if a.timing:
            result = timing(scene, chosen[0]); print(json.dumps(result, indent=1)); return
        rates = []
        for t in sorted((a.world/'measurements/ideal').glob('truth-*.npz')):
            with np.load(t) as z:
                rates.append(np.degrees(z['angular_rate_rad_s'][::50]))
        jobs = [(str(a.world), stars, vmag, a.side, seed*100 + i, *x, np.concatenate(rates), a.cases) for i, x in enumerate(chosen)]
        with ProcessPoolExecutor(a.workers) as pool:
            parts = []
            for x in pool.map(sequence, jobs):
                parts.append(x); print(f'{len(parts)}/{len(jobs)} sequences', file=sys.stderr, flush=True)
        rows, alarms = (np.concatenate([x[i] for x in parts]) for i in (0, 1)); scale = math.degrees(1/q.f)*3600
        import hashlib
        method = hashlib.sha256(b''.join((ROOT/'od'/f).read_bytes().replace(b'\r\n', b'\n') for f in ('m1.py', 'star_removal.py'))).hexdigest()[:12]
        result = dict(camera=a.camera, side=a.side, seed=seed, sequences=len(jobs), limit_snr5=round(q.limiting_magnitude(5.0), 2), arcsec_per_px=scale, commit_of_method=method,
                      constants={k: getattr(sr, k) for k in ('SIGMA_MAG', 'TOLERANCE_SIGMA', 'STEP_S', 'FRAMES', 'LIGHT_ERROR', 'SEEN_SIGMA')})
        if a.report:
            np.savez_compressed(a.report.with_suffix('.npz'), rows=rows, alarms=alarms)
    result['tables'] = summary(rows, alarms, result['limit_snr5'], scale); show(result['tables'])
    if a.report:
        a.report.write_text(json.dumps(result, indent=1) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
