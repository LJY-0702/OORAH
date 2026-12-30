"""M1 in C++ (od/cpp/m1.cpp) against the Python reference star_removal.by_both(): same images, same spots (V2-06).

Images are made here with the sky of verify_star_removal.py. Prints the largest and the median difference in position and
brightness, and the time of both. Needs CMake and a C++ compiler, as verify_od_native.py.
"""
import argparse
import math
from pathlib import Path
import re
import sys
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from od import m1, native, star_removal as sr  # noqa: E402
from tools.verify_star_removal import Sky, check, grid, nudge, FAILED  # noqa: E402

# Largest accepted differences. Both compute in double precision with the same formulas, so only the last digits of exp() and the
# order of sums may differ; a real M1 error is 0.05 px. They are far below that and far above rounding.
POSITION_PX, RELATIVE = 1e-6, 1e-6
TELLING = (1168, 1228, 1334, 1337, 1501, 1632)       # few cameras show a wrong limit for fixed lights (place left out of `usual`): these do
TOTAL = dict(position=[], brightness=[], sigma=[], direction=[], python=[], native=[])


def difference(a, b, total=None):
    """a: reference, b: C++. Returns what is wrong ('' when nothing) and keeps the differences."""
    if len(a['u']) != len(b['u']):
        return f'{len(a["u"])} spots in Python, {len(b["u"])} in C++'
    if set(a) != set(b):
        return f'other columns: {sorted(set(a) ^ set(b))}'
    if (np.diff(b['flux']) > 0).any():
        return 'C++ spots are not sorted by brightness'
    a, b = ({k: x[np.lexsort((s['box'][:, 0], s['box'][:, 1]))] for k, x in s.items()} for s in (a, b))  # spots of equal light may come in another order
    for k in ('kind', 'pixels', 'box'):
        if not np.array_equal(a[k], b[k]):
            return f'{k} differs in {(np.asarray(a[k]) != b[k]).sum()} places'
    if not len(a['u']):
        return ''
    d = dict(position=np.hypot(a['u'] - b['u'], a['v'] - b['v']), brightness=np.abs(a['flux'] - b['flux'])/np.abs(a['flux']),
             sigma=np.abs(a['sigma_px'] - b['sigma_px'])/a['sigma_px'], direction=np.linalg.norm(a['direction'] - b['direction'], axis=1))
    peak = np.abs(a['peak'] - b['peak'])/np.abs(a['peak']); radian = np.abs(a['sigma_rad'] - b['sigma_rad'])/a['sigma_rad']
    for k, x in d.items():
        (TOTAL if total is None else total)[k].append(x)
    ok = d['position'].max() <= POSITION_PX and max(d['brightness'].max(), d['sigma'].max(), peak.max(), radian.max()) <= RELATIVE and d['direction'].max() <= 1e-9
    return '' if ok else ', '.join(f'{k} {x.max():.2g}' for k, x in d.items()) + f', peak {peak.max():.2g}'


def both(image, r, t, o, stars, flux, memories, bodies=None, timed=True):
    """(reference, C++), each with its own memory."""
    t0 = time.perf_counter(); a = sr.by_both(image, r, t, o, stars, flux, memories[0], bodies); t1 = time.perf_counter()
    b = native.by_both(image, r, t, o, stars, flux, memories[1], bodies); t2 = time.perf_counter()
    if timed:
        TOTAL['python'].append(t1 - t0); TOTAL['native'].append(t2 - t1)
    return a, b


def pair(o):
    return sr.SkyMemory(o), native.SkyMemory(o)


def remember(memories, *image):
    for m in memories:
        m.add(*image)


def crowd(sky):
    """Four bright stars in a row that touch each other, and targets that pass 1 to 3 px beside bright stars at t = 1 to 8 s."""
    q = sky.q; at = (q.f, q.f, q.width/2, q.height/2); row = m1.directions(q.width*0.7 + 3.5*np.arange(4), np.full(4, q.height*0.3), sky.attitude(4.0), *at)
    sky.stars = np.concatenate([sky.stars, row]); sky.mag = np.r_[sky.mag, np.full(4, sky.limit - 4)]
    for i in range(40):
        t = 1.0 + i % 8; r = sky.attitude(t); u, v, z = m1.project(sky.stars, r, *at)
        near = np.flatnonzero((z > 0) & (u > 20) & (u < q.width - 20) & (v > 20) & (v < q.height - 20) & (sky.mag < sky.limit - 0.5)); k = sky.rng.choice(near); a, far = sky.rng.uniform(0, 2*math.pi), sky.rng.uniform(1, 3)
        d = m1.directions([u[k] + far*math.cos(a)], [v[k] + far*math.sin(a)], r, *at)[0]; sky.add_target(d, 0.15, sky.mag[k] + sky.rng.uniform(-0.5, 0.5), a); d0, w, m = sky.targets[-1]; sky.targets[-1] = (d0 - t*w, w, m)


def shapes(sky, image, at):
    """Adds a long bright object, one that is cut by the border, two fragments, and a clipped spot with a faint light beside it."""
    q = sky.q; image = image.astype(np.int64); y, x = at
    for box, light in (((y, y + 9, x, x + 30), 300), ((y + 60, y + 72, 0, 25), 250), ((y + 120, y + 128, x, x + 14), 200), ((y + 120, y + 128, x + 17, x + 30), 200), ((y + 180, y + 183, x, x + 3), 70000), ((y + 220, y + 223, x, x + 1), 70000), ((y + 221, y + 222, x + 4, x + 5), 60)):
        image[box[0]:box[1], box[2]:box[3]] += light
    return np.minimum(image, q.top).astype(np.uint16)


def sequence(profile, seed, attitude_px, noise=True):
    """A camera from its first image on: empty memory, too few images, full memory; wrong magnitudes, missing stars, a bright body."""
    def run():
        sky = Sky(profile, seed); grid(sky, 6, 0.15, 0.8); crowd(sky); o = sky.optics(); wrong = sky.flux(sky.mag + sky.rng.normal(0, 0.2, len(sky.mag)))
        if not noise:
            sky.q.settings['noise'] = False
        keep = sky.rng.random(len(sky.mag)) > 0.05; stars, wrong = sky.stars[keep], wrong[keep]; memories = pair(o); bad = []; kinds = np.zeros(5, int); q = sky.q
        for t in (0.0, 0.3, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 8.2, 9.1):
            image = sky.image(float(t)); r = nudge(sky, float(t), attitude_px); body = None
            if t >= 3:
                body = np.array([[*m1.directions([300.0], [250.0], r, q.f, q.f, q.width/2, q.height/2)[0], 65/q.f]])
                yy, xx = np.ogrid[:q.height, :q.width]; image[(xx - 299.5)**2 + (yy - 249.5)**2 < 60**2] = q.top
            if t >= 8:
                image = shapes(sky, image, (q.height//2, q.width//2))
            a, b = both(image, r, float(t), o, stars, wrong, memories, body); kinds += np.bincount(a['kind'], minlength=5); wrong_at = difference(a, b)
            if wrong_at:
                bad.append(f't {t}: {wrong_at}')
            remember(memories, image, r, float(t), body)
        return not bad and kinds[:4].min() > 0, f'targets, stars, cut by the border, fixed lights: {kinds[:4].tolist()}; {"; ".join(bad[:3])}'
    return run


def random_cameras(seeds):
    """Cameras of many kinds: narrow to wide spots, any focal length, gain, size and centre; crowded skies, streaks, bodies, with and without noise."""
    def run():
        bad, images, kinds = [], 0, np.zeros(5, int)
        for seed in seeds:
            g = np.random.default_rng(seed); width, height = (int(n) for n in g.integers(90, 420, 2)); f, gain = 10**g.uniform(2.5, 4), 10**g.uniform(-1, 1)
            o = sr.Optics(f, f*g.uniform(0.95, 1.05), width/2 + g.uniform(-9, 9), height/2 + g.uniform(-9, 9), float(g.choice([0.12, 0.3, 0.5, 0.8, 1.3, 2.2])), gain, float(g.choice([4095, 65535])))
            noise, level, rate, s2 = g.choice([0, 0, 1.5, 6, 40]), g.uniform(20, 900), g.uniform(0, 2)/f, o.spot_sigma_px**2 + 1/12; first, _ = np.linalg.qr(g.normal(size=(3, 3)))
            n = int(g.integers(0, 150)); u, v = g.uniform(-15, width + 15, n), g.uniform(-15, height + 15, n)
            if n > 9:       # four stars that touch each other
                u[1:4], v[1:4] = u[0] + g.uniform(-4, 4, 3), v[0] + g.uniform(-4, 4, 3)
            stars = m1.directions(u, v, first, *o[:4]).reshape(-1, 3); light = 10**g.uniform(0.5, 5, n); told = light*10**(-0.4*g.normal(0, 0.3, n)); known = g.random(n) > 0.1
            start, speed, bright, blur = g.uniform(0, [width, height], (12, 2)), g.normal(0, 8, (12, 2)), 10**g.uniform(1, 5, 12), g.uniform(0, 6, 12); memories, t = pair(o), 0.0
            for _ in range(int(g.integers(2, 11))):
                t += float(g.choice([0.3, 1, 1, 1, 2])); a = rate*t; r = first @ np.array([[math.cos(a), 0, math.sin(a)], [0, 1, 0], [-math.sin(a), 0, math.cos(a)]])
                along = np.linspace(-0.5, 0.5, 5)[:, None]*(speed*(blur/np.hypot(*speed.T))[:, None])[:, None]      # [targets][5][2]: a streak
                su, sv, _ = m1.project(stars, r, *o[:4]) if n else (u, v, None); at = np.concatenate([np.stack([su, sv], 1), ((start + speed*t)[:, None] + along).reshape(-1, 2)])
                x, y = (np.exp(-(np.arange(m)[:, None] + 0.5 - at[:, k])**2/(2*s2)) for k, m in ((0, width), (1, height)))
                image = level + (y*np.r_[light, np.repeat(bright/5, 5)]/(2*math.pi*s2)) @ x.T
                image = g.poisson(np.minimum(image*gain, 1e9))/gain + g.normal(0, noise, image.shape) if noise else image
                image = np.clip(np.round(image), 0, o.full_count).astype(np.uint16)
                body = np.array([[*m1.directions([g.uniform(0, width)], [g.uniform(0, height)], r, *o[:4])[0], g.uniform(5, 60)/f]]) if g.random() < 0.4 else None
                one, two = both(image, r, t, o, stars[known], told[known], memories, body, timed=False); wrong = difference(one, two); images += 1; kinds += np.bincount(one['kind'], minlength=5)
                bad += [f'seed {seed}, t {t:g}: {wrong}'] if wrong else []; remember(memories, image, r, t, body)
        return not bad and kinds[:4].min() > 0, f'{images} images of {len(seeds)} cameras; targets, stars, cut by the border, fixed lights: {kinds[:4].tolist()}; {len(bad)} differ: {"; ".join(bad[:3])}'
    return run


def corner_cases():
    """No stars, no light, an image full of a bright body, a repeated time, a jump back in time, forgotten images."""
    sky = Sky('wide', 21); grid(sky, 3, 0.15, 1.0); o = sky.optics(); f = sky.flux(sky.mag); q = sky.q; bad = []; image = sky.image(9.0); r = sky.attitude(9.0)
    everywhere = np.array([[*r[:, 2], 1.5]]); flat = np.full((q.height, q.width), 100, np.uint16); none = np.zeros((0, 3))
    for name, args in dict(no_stars=(image, r, 9.0, o, none, np.zeros(0)), flat=(flat, r, 9.0, o, sky.stars, f), covered=(image, r, 9.0, o, sky.stars, f)).items():
        for full in (False, True):
            memories = pair(o)
            for t in range(1, 9) if full else ():
                remember(memories, sky.image(float(t)), sky.attitude(float(t)), float(t))
            a, b = both(*args, memories, everywhere if name == 'covered' else None, timed=False); bad += [f'{name}, memory {full}: {x}' for x in (difference(a, b, {k: [] for k in TOTAL}),) if x]
    memories = pair(o); held = []
    for t in (1.0, 1.0, 1.5, 2.0, 2.9999999, 4.0, 5.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 11.0, 12.0):
        remember(memories, sky.image(t), sky.attitude(t), t); held.append(([x.t for x in memories[0].frames], memories[1].times))
    remember(memories, image, r, 13.0, everywhere); held.append(([x.t for x in memories[0].frames], memories[1].times))
    memories[1].forget(7.0); held.append(([x.t for x in memories[0].frames if x.t >= 7.0], memories[1].times))
    bad += [f'remembered {a} and {b}' for a, b in held if a != b]
    return not bad and memories[1].bytes == 6*flat.nbytes, '; '.join(bad[:3])


def wrong_input():
    """Wrong input is a ValueError with a reason, never a crash."""
    sky = Sky('wide', 22); o = sky.optics(); f = sky.flux(sky.mag); image = np.full((64, 64), 100, np.uint16); r = np.eye(3); m = native.SkyMemory(o); out = []
    nan = np.full((3, 3), np.nan)
    for args in ((image.astype(np.float64), r, 0.0, o, sky.stars, f, m), (image, nan, 0.0, o, sky.stars, f, m), (image, r, math.nan, o, sky.stars, f, m), (image, r, 0.0, o, sky.stars, f[:-1], m),
                 (image, r, 0.0, o, sky.stars, np.r_[f[:-1], math.nan], m), (image, r, 0.0, o, np.r_[sky.stars[:-1], [[0, math.inf, 1]]], f, m),
                 (image, r, 0.0, o._replace(spot_sigma_px=0.0), sky.stars, f, native.SkyMemory(o._replace(spot_sigma_px=0.0)))):
        try:
            native.by_both(*args); out.append('accepted')
        except ValueError as error:
            out.append(str(error))
    return 'accepted' not in out and all(out), str(out)


def same_constants():
    """The constants are written down twice; a change of the reference must not leave the C++ behind."""
    text = (native.SOURCE / 'm1.cpp').read_text(encoding='utf-8'); d = m1.SENSOR_DEFAULTS; e = m1.DEFAULTS
    want = {**{k.upper(): d[k] for k in d if k not in ('star_excess', 'star_flux_error', 'blend_snr')}, 'LEAST_EXCESS': d['star_excess'], 'RESOLVED_PX': e['resolved_px'], 'JOIN_GAP': e['join_gap'],
            'SIGMA_POINT_PX': e['sigma_point_px'], 'SIGMA_EXTENT': e['sigma_extent'], **{k: getattr(sr, k) for k in ('SIGMA_MAG', 'TOLERANCE_SIGMA', 'STEP_S', 'FRAMES', 'POSITION_PX', 'BEYOND', 'LIGHT_ERROR', 'SEEN_SIGMA')}}
    have = {k: float(v) for k, v in re.findall(r'\b([A-Z][A-Z_0-9]+) = ([-+.\de]+)[,;]', text)}; wrong = {k: (v, have.get(k)) for k, v in want.items() if have.get(k) != v}
    return not wrong and e['gamma'] == 1.0, f'{len(want)} compared; different: {wrong}'


def main():
    checks = dict(star_tracker=sequence('star_tracker', 31, 0.2), wide=sequence('wide', 32, 0.2), wrong_attitude=sequence('star_tracker', 34, 1.0), without_noise=sequence('star_tracker', 33, 0.0, noise=False),
                  random_cameras=random_cameras([*range(1000, 1060), *TELLING]), corner_cases=corner_cases, wrong_input=wrong_input, same_constants=same_constants)
    ap = argparse.ArgumentParser(description=__doc__); ap.add_argument('--only', nargs='+', choices=checks); only = ap.parse_args().only
    for name, fn in checks.items():
        if not only or name in only:
            t0 = time.perf_counter(); check(name, fn); print(f'INFO {name}: {time.perf_counter() - t0:.1f} s', flush=True)
    if TOTAL['position']:
        for k, unit in (('position', 'px'), ('brightness', 'of the light'), ('sigma', 'of sigma'), ('direction', 'rad')):
            x = np.concatenate(TOTAL[k]); print(f'INFO {k}: largest {x.max():.2g}, median {np.median(x):.2g} {unit} ({len(x)} spots)')
    if TOTAL['python']:
        a, b = (1000*np.median(TOTAL[k]) for k in ('python', 'native')); print(f'INFO one image: Python {a:.1f} ms, C++ {b:.1f} ms (median of {len(TOTAL["native"])}), {a/b:.1f} times')
    print('FAIL ' + ', '.join(FAILED) if FAILED else 'PASS M1 in C++'); return 1 if FAILED else 0


if __name__ == '__main__':
    sys.exit(main())
