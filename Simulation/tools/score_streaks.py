"""M1 on streaks (V2-18): detection, centre, length and direction against the length of the streak. Synthetic images of the sensor model.

    python -B Simulation/tools/score_streaks.py [--report out.json] [--workers 4]
    python -B Simulation/tools/score_streaks.py --worlds <folder with designed-world-1..3> --stars <star cache of score_m1_sensor.py>

Three cases: single frames of both Stargaze cameras, and the five-frame sum of the newer one (od/stack.py), as a step of its own.
Every image has sources of random place, direction and brightness on a loose grid, all with the same length of streak. Length means the
motion against the stars during the exposure (single frame) or from the start of the first to the end of the last exposure (sum).
With --worlds: the same three cases on sightings of development worlds, with stars, noise and all targets; half of them with long streaks.
Only sightings at least 60 px inside the image are drawn, so nothing here says how streaks cut by the border come out (tools/verify_streaks.py does).
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import math
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapter import sensor_model as model, streaks  # noqa: E402
from od import m1, stack  # noqa: E402
from tools.score_m1_sensor import magnitude_50  # noqa: E402
from tools.verify_streaks import batch, camera  # noqa: E402

LENGTHS = (0, 1, 2, 3, 4, 5, 6, 8, 10, 12, 16, 24, 40)
CASES = dict(old=('star_tracker', 1), new=('star_tracker_new', 1), new_sum=('star_tracker_new', 5))
TURN = 0.0010948        # rad/s, the orbital turn of the cameras in the designed worlds
CLEAR_MAG = 1.0         # errors are given for sources at least this much brighter than the limit of their length


def one(job):
    case, length, still, seed = job; name, frames = CASES[case]; q = model.Sensor(camera(name), single_frame=True); q.width, q.height = 1000, 900
    rng = np.random.default_rng([seed, int(length*10), frames]); step = 60 + int(length); gx, gy = np.meshgrid(np.arange(step, q.width - step/2, step), np.arange(step, q.height - step/2, step)); n = gx.size
    u, v, angle, mag = gx.ravel() + rng.random(n), gy.ravel() + rng.random(n), rng.uniform(0, math.pi, n), rng.uniform(still - 4, still + .75, n)
    period = json.loads((ROOT/f'contracts/camera-profiles/{name}.json').read_text(encoding='utf-8')).get('frame_stack', {}).get('period_s', 0); seconds = q.exposure_s + (frames - 1)*period; speed = length/seconds
    images, rotations = batch(q, TURN if frames > 1 else 0, u, v, q.electrons(mag), speed*np.cos(angle), speed*np.sin(angle), frames, period, seed)
    z = stack.add(images, rotations, np.eye(3), q.f, q.width/2, q.height/2, q.top) if frames > 1 else None; image, sigma, top = (z.image, z.spot_sigma(q.sigma), z.full_count) if z else (images[0], q.sigma, q.top)
    s = m1.detect_sensor(image, np.eye(3), q.f, q.f, q.width/2, q.height/2, sigma, q.gain, full_count=top); t = stack.trails(image, s, q.sigma, q.gain, top, frames=z)
    if z:
        s['u'], s['v'] = z.true_position(s['u'], s['v'])
    target = s['kind'] != m1.STAR; rows = []
    for k in range(n):  # everything on the streak or within 3 px of it belongs to this source
        def beside(a, b):
            x, y = a - u[k], b - v[k]; along = x*math.cos(angle[k]) + y*math.sin(angle[k]); return np.hypot(np.maximum(np.abs(along) - length/2, 0), y*math.cos(angle[k]) - x*math.sin(angle[k]))
        mine = np.flatnonzero(target & (beside(s['u'], s['v']) < 3)); joined = np.flatnonzero(beside(t['u'], t['v']) < 3)
        row = [mag[k], len(mine), len(joined)] + [np.nan]*6
        if len(mine):
            i = mine[np.argmax(s['flux'][mine])]; row[3:5] = s['u'][i] - u[k], s['v'][i] - v[k]
        if len(joined):
            i = joined[np.argmax(t['flux'][joined])]; row[5:9] = t['u'][i] - u[k], t['v'][i] - v[k], t['length_px'][i] - length, math.degrees((t['angle_rad'][i] - angle[k] + math.pi/2) % math.pi - math.pi/2)
        rows.append(row)
    return case, length, rows, int(target.sum()) - int(sum(r[1] for r in rows))


def summary(case, length, x, extra, images, still):
    name, _ = CASES[case]; sigma = model.Sensor(camera(name), single_frame=True).sigma; limit = float(streaks.limit_mag(still, length, sigma)); x = np.array(x, float); clear = x[:, 0] < limit - CLEAR_MAG; y = x[clear]
    rms = lambda a: round(float(np.sqrt(np.nanmean(a**2))), 3) if np.isfinite(a).any() else None  # noqa: E731
    return dict(length_px=length, kind=streaks.KINDS[int(streaks.kind(length, sigma))], sources=len(x), limit_v=magnitude_50(x[:, 0], x[:, 1] > 0), limit_v_formula=round(limit, 2), clear_sources=len(y),
                detected_pct=round(100*float((y[:, 1] > 0).mean()), 1), in_pieces_pct=round(100*float((y[:, 1] > 1).mean()), 1), left_cut_pct=round(100*float((y[:, 2] > 1).mean()), 1), length_not_measured_pct=round(100*float(((y[:, 2] > 0) & np.isnan(y[:, 7])).mean()), 1),
                m1_centre_rms_px=rms(y[:, 3:5]), trail_centre_rms_px=rms(y[:, 5:7]), length_bias_px=round(float(np.nanmean(y[:, 7])), 2), length_rms_px=rms(y[:, 7]), direction_rms_deg=rms(y[:, 8]) if length else None,
                false_alarms_per_image=round(extra/images, 2))


def pair_job(job):
    """Pairs of still targets: how many come out as one trail, longer than a spot, in place of two targets."""
    case, apart, brighter, still, seed = job; name, frames = CASES[case]; q = model.Sensor(camera(name), single_frame=True); q.width, q.height = 700, 600; rng = np.random.default_rng([seed, apart, frames, 5]); gx, gy = (a.ravel() for a in np.meshgrid(np.arange(40, 660, 60), np.arange(40, 560, 60))); n = gx.size
    u, v, a = gx + rng.random(n), gy + rng.random(n), rng.uniform(0, 2*math.pi, n); mag = still - brighter + rng.uniform(-.5, .5, (2, n)); images, rotations = batch(q, TURN if frames > 1 else 0, np.r_[u, u + apart*np.cos(a)], np.r_[v, v + apart*np.sin(a)], q.electrons(mag.ravel()), 0, 0, frames, .02, seed)
    z = stack.add(images, rotations, np.eye(3), q.f, q.width/2, q.height/2, q.top) if frames > 1 else None; image, sigma, top = (z.image, z.spot_sigma(q.sigma), z.full_count) if z else (images[0], q.sigma, q.top)
    s = m1.detect_sensor(image, np.eye(3), q.f, q.f, q.width/2, q.height/2, sigma, q.gain, full_count=top); t = stack.trails(image, s, q.sigma, q.gain, top, frames=z); near = [np.hypot(t['u'] - x - apart*np.cos(b)/2, t['v'] - y - apart*np.sin(b)/2) < apart/2 + 2 for x, y, b in zip(u, v, a)]
    return case, apart, brighter, n, sum(int(k.sum() == 1 and t['length_px'][k][0] > streaks.spot_width(q.sigma)) for k in near)  # NaN: not called a trail


def pairs(still, repeats, workers):
    jobs = [(case, apart, brighter, still[case], s) for case in still for apart in (3, 4, 5, 6, 8) for brighter in (1, 2, 3) for s in range(repeats)]; out = {}
    with ProcessPoolExecutor(workers) as pool:
        for case, apart, brighter, n, wrong in pool.map(pair_job, jobs):
            a = out.setdefault(case, {}).setdefault(f'{brighter} mag above the limit', {}).setdefault(str(apart), [0, 0]); a[0] += wrong; a[1] += n
    return {c: {b: {d: round(100*w/n, 1) for d, (w, n) in x.items()} for b, x in y.items()} for c, y in out.items()}


def run(repeats=4, workers=4, lengths=LENGTHS, cases=tuple(CASES)):
    # limits of a still source, measured by the length 0 run itself
    out = {}
    with ProcessPoolExecutor(workers) as pool:
        for case in cases:
            guess = dict(old=7.0, new=8.1, new_sum=9.0)[case]; still = magnitude_50(*zip(*[(r[0], r[1] > 0) for _, _, rows, _ in pool.map(one, [(case, 0, guess, s) for s in range(100, 100 + repeats)]) for r in rows]))
            parts = list(pool.map(one, [(case, length, still, s) for length in lengths for s in range(repeats)])); table = []
            for length in lengths:
                mine = [p for p in parts if p[1] == length]; table.append(summary(case, length, [r for p in mine for r in p[2]], sum(p[3] for p in mine), len(mine), still))
            out[case] = dict(camera=CASES[case][0], frames=CASES[case][1], still_limit_v=still, table=table)
    wrong = pairs({c: x['still_limit_v'] for c, x in out.items()}, repeats, workers)
    for case in out:
        out[case]['still_pairs_called_a_trail_pct_by_distance_px'] = wrong[case]
    return out


def world_job(job):
    folder, case, stars_file, rows = job; from tools.build_streak_view import Scenes, load_stars; from tools.streak_conditions import World; name, frames = CASES[case]
    world = World(folder); stars, vmag = load_stars(stars_file, world.scenario['epoch_utc']); scenes = Scenes(world, name, stars, vmag, True, star_limit=12); q = scenes.sensor; batch_of = scenes.profile.get('frame_stack', {}); out = []
    period = batch_of.get('period_s', 0) if frames > 1 else 0
    for row in rows:
        t, o, n = world.t[row], int(world.observer[row]), int(world.target[row]); times = t + (np.arange(frames) - (frames - 1)/2)*period; shots, records = scenes.frames(o, times); r = world.geometry.cams.pose(np.array([t]), np.array([o]))[0][0]; c = q.width/2, q.height/2
        z = stack.add([s for s, _ in shots], [a for _, a in shots], r, q.f, *c, q.top) if frames > 1 else None; image, sigma, top = (z.image, z.spot_sigma(q.sigma), z.full_count) if z else (shots[0][0], q.sigma, q.top)
        flux = scenes.scene.star_e/q.gain*frames; s = m1.detect_sensor(image, r, q.f, q.f, *c, sigma, q.gain, stars=scenes.scene.stars, star_flux=flux, full_count=top); u, v, front = m1.project(scenes.scene.stars, r, q.f, q.f, *c); ok = front > .5
        x = stack.trails(image, s, q.sigma, q.gain, top, np.stack([u[ok], v[ok], flux[ok]], 1), z); pu, pv = scenes.paths.pixels(t, o, n)
        # motion against the stars over the batch, and the part of the camera's own turn that one exposure leaves in it (all of it in a single frame)
        h = q.exposure_s/2; own = np.array(scenes.paths.streak(t, o, n, q.exposure_s)); inertial = np.array(scenes.paths.streak(t, o, n, (frames - 1)*period + q.exposure_s, True)); wanted = inertial + (own - np.array(scenes.paths.streak(t, o, n, q.exposure_s, True)))/frames; length = float(np.hypot(*wanted))
        ends = np.array([[pu, pv]]) + np.linspace(-.5, .5, 2 + int(length))[:, None]*wanted; near = lambda a, b: np.hypot(a[:, None] - ends[:, 0], b[:, None] - ends[:, 1]).min(1) < 3  # noqa: E731
        if z:
            s['u'], s['v'] = z.true_position(s['u'], s['v'])
        a, b = np.flatnonzero(near(s['u'], s['v']) & (s['kind'] != m1.STAR)), np.flatnonzero(near(x['u'], x['v'])); line = [length, float(world.mag[row]), len(a), len(b)] + [np.nan]*4
        if len(b):
            i = b[np.argmax(x['flux'][b])]; line[4:] = x['u'][i] - pu, x['v'][i] - pv, x['length_px'][i] - length, math.degrees((x['angle_rad'][i] - math.atan2(wanted[1], wanted[0]) + math.pi/2) % math.pi - math.pi/2)
        px, py = (np.clip(np.rint(ends[:, i] - .5).astype(int), 0, size - 1) for i, size in ((0, q.width), (1, q.height))); out.append(line + [bool((image[py, px] >= top).any())])
    return case, out


def on_worlds(root, stars, seeds=(1, 2, 3), each=60, workers=4):
    from tools.streak_conditions import World
    jobs = []
    for seed in seeds:
        folder = root/f'designed-world-{seed}'; w = World(folder); rng = np.random.default_rng([18, seed])
        for case, (name, frames) in CASES.items():
            q = model.Sensor(camera(name), single_frame=True); paths = streaks.Paths(w.geometry, q.f, (q.width, q.height)); pool = np.flatnonzero((w.t > 1) & (w.t < w.reader.duration - 1)); u, v = paths.pixels(w.t[pool], w.observer[pool], w.target[pool])
            limit = dict(old=7, new=8.1, new_sum=9)[case]; seconds = q.exposure_s*frames; length = np.hypot(*paths.streak(w.t[pool], w.observer[pool], w.target[pool], seconds)); small = w.geometry.size_m[w.target[pool]]/w.range_m[pool]*q.f < 1
            pool, length = (a[(np.abs(u - q.width/2) < q.width/2 - 60) & (np.abs(v - q.height/2) < q.height/2 - 60) & (w.mag[pool] < streaks.limit_mag(limit, length, q.sigma) - CLEAR_MAG) & small & (length < 100)] for a in (pool, length)); order = np.argsort(-length)
            rows = np.r_[rng.choice(pool, each//2, replace=False), rng.choice(pool[order[:max(each//2, len(order)//50)]], each//2, replace=False)]; jobs += [(str(folder), case, str(stars), rows[k::3]) for k in range(3)]
    out = {}
    with ProcessPoolExecutor(workers) as pool:
        parts = list(pool.map(world_job, jobs))
    for case, (name, _) in CASES.items():
        x = np.array([r for c, rows in parts if c == case for r in rows]); kinds = streaks.kind(x[:, 0], model.Sensor(camera(name), single_frame=True).sigma); out[case] = []
        for k, label in enumerate(streaks.KINDS):
            y = x[kinds == k]
            if len(y):
                full = y[:, 8] > 0; y, bright = y[~full], y[full]; e = np.abs(y[:, 6]); rms = lambda a: round(float(np.sqrt(np.nanmean(a**2))), 3)  # noqa: E731
                out[case].append(dict(kind=label, saturated_apart=dict(sightings=len(bright), detected_pct=round(100*float((bright[:, 2] > 0).mean()), 1), length_error_median_px=round(float(np.nanmedian(np.abs(bright[:, 6]))), 2), length_error_p95_px=round(float(np.nanpercentile(np.abs(bright[:, 6]), 95)), 2)) if len(bright) else None, sightings=len(y), length_px=[round(float(y[:, 0].min()), 2), round(float(np.median(y[:, 0])), 2), round(float(y[:, 0].max()), 2)], detected_pct=round(100*float((y[:, 2] > 0).mean()), 1), in_pieces_pct=round(100*float((y[:, 2] > 1).mean()), 1),
                                      left_cut_pct=round(100*float((y[:, 3] > 1).mean()), 1), length_not_measured_pct=round(100*float(((y[:, 3] > 0) & np.isnan(y[:, 6])).mean()), 1), centre_rms_px=rms(y[:, 4:6]), length_error_median_px=round(float(np.nanmedian(e)), 2), length_error_p95_px=round(float(np.nanpercentile(e, 95)), 2), direction_error_median_deg=round(float(np.nanmedian(np.abs(y[:, 7]))), 1)))
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); p.add_argument('--report', type=Path); p.add_argument('--workers', type=int, default=4); p.add_argument('--repeats', type=int, default=4); p.add_argument('--worlds', type=Path); p.add_argument('--stars', type=Path); a = p.parse_args()
    r = on_worlds(a.worlds, a.stars, workers=a.workers) if a.worlds else run(a.repeats, a.workers)
    for case, x in r.items():
        if a.worlds:
            print(case, *x, sep='\n  '); continue
        print(f"\n{case}: {x['camera']}, {x['frames']} frame(s), still source found to V {x['still_limit_v']}"); print('  length kind       limit V (formula)  found  pieces  still cut  no length  M1 centre  fit centre  length bias/rms  direction  false/image')
        for t in x['table']:
            print(f"  {t['length_px']:>4}  {t['kind']:<10} {t['limit_v'] or 0:5.2f} ({t['limit_v_formula']:5.2f})  {t['detected_pct']:6.1f} {t['in_pieces_pct']:6.1f}  {t['left_cut_pct']:6.1f}  {t['length_not_measured_pct']:6.1f}   {t['m1_centre_rms_px'] or 0:8.3f}  {t['trail_centre_rms_px'] or 0:9.3f}   {t['length_bias_px']:5.2f} / {t['length_rms_px'] or 0:5.2f}   {t['direction_rms_deg'] or 0:6.1f}   {t['false_alarms_per_image']}")
        print('  still pairs called a trail, % by distance:', x['still_pairs_called_a_trail_pct_by_distance_px'])
    if a.report:
        a.report.write_text(json.dumps(r, indent=1) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
