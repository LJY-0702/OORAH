"""Lights that M1 marked FIXED reach M2 with their mark, and only those that move stay (pure tier: made-up spots and images, numpy only).

What must hold: an object that is slow for a while, or during its whole pass, gives one tracklet; a star that the catalogue does not know, a
planet and a hot pixel give none; without a mark nothing changes. The limits are computed here from the camera, not copied from the program.
M2 knows only the centroid error of a spot and cuts paths when the attitude is wrong by more, with or without marks. So the checks about whole
paths have a correct attitude; those about stars have the stated error of 0.2 px in every image.
"""
import json
import math
from pathlib import Path
import sys
import tempfile

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from od import data, detections, m1, m2  # noqa: E402
from tools import verify_star_removal as sky_test  # noqa: E402

check, FAILED = sky_test.check, sky_test.FAILED
FPS, WIDTH, HEIGHT = 10.0, 1280, 960
FOCAL = WIDTH/2/math.tan(math.radians(17.29/2)); PIXEL = 1/FOCAL
SIGMA_PX = 0.09                                  # centroid error M1 states for a spot of magnitude 6.5
DENSITY = m1.false_alarms_per_sr(FOCAL)
STILL = data.ObserverStates(1e5, np.zeros((2, 3, 6)))
NEEDED = 6*math.sqrt(2*(0.2**2 + SIGMA_PX**2))*PIXEL     # 6 sigma between two directions: attitude and lens 0.2 px per axis, and the centroid


def attitude(t, rate_deg_s):
    a = math.radians(rate_deg_s)*t; c, s = math.cos(a), math.sin(a); return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])


def spots(path, seconds, seed, marked, turn=0.06, hot=False, attitude_px=0.2, start=0.0):
    """Spots of one light: path(t) -> angle (rad) moved since t = 0. marked(t, random) -> mark. hot: it stays on its pixel instead.
    The error of the attitude is the same for all spots of an image and new in every image."""
    rng = np.random.default_rng(seed); x0, y0 = rng.uniform(-300, 300, 2); rows = []
    for k in range(round(seconds*FPS)):
        t = start + k/FPS; r = attitude(t, turn); shake = np.random.default_rng(int(round(t*FPS)) + 10**6).normal(0, attitude_px, 2)
        if hot:
            u, v = x0, y0
        else:
            a = path(t - start); d = np.array([x0*PIXEL + a*0.8, y0*PIXEL + a*0.6, 1.0]); d = attitude(start + seconds/2, turn) @ (d/np.linalg.norm(d)); c = r.T @ d; u, v = c[0]/c[2]*FOCAL, c[1]/c[2]*FOCAL
        u, v = u + rng.normal(0, SIGMA_PX), v + rng.normal(0, SIGMA_PX); c = np.array([(u + shake[0])*PIXEL, (v + shake[1])*PIXEL, 1.0])
        rows.append((t, *(r @ (c/np.linalg.norm(c))), u + WIDTH/2, v + HEIGHT/2, marked(t - start, rng)))
    return np.array(rows, float)


def split(rows, camera=0):
    """(measurements of the targets, marked lights) as M1 gives them."""
    from od import slow_lights
    rows = rows[np.argsort(rows[:, 0], kind='stable')]; f = rows[:, 6] > 0
    def z(x): return data.Measurements(x[:, 0], np.full(len(x), camera), x[:, 1:4], np.full(len(x), SIGMA_PX*PIXEL))
    return z(rows[~f]), slow_lights.Lights(z(rows[f]), rows[f, 4:6])


def link(rows):
    from od import slow_lights
    return slow_lights.link(*split(rows), STILL, FPS, PIXEL, false_per_sr=DENSITY)


def always(t, rng): return True


def rates_and_times():
    """A light with a mark in every image is an object from about the time it needs to move by the position error on; before that it is left out."""
    out, ok = [], True
    for rate in (0.0005, 0.001, 0.003, 0.005):
        need = NEEDED/math.radians(rate); w = math.radians(rate)
        short, long = (np.mean([len(link(spots(lambda t: w*t, need*k, s, always))[0]) for s in range(2)]) for k in (0.7, 1.8)); out.append(f'{rate} deg/s: {0.7*need:.0f} s {short:.0f}, {1.8*need:.0f} s {long:.0f}'); ok &= short == 0 and long == 1
    return ok, '; '.join(out)


def one_pass():
    """Fast, almost still, fast again, as the slowest pass of the development worlds: one tracklet with all images. Without the marks it is cut in two."""
    def path(t): return math.radians(0.003)*(t - 50) + math.radians(2e-6)*(t - 50)**3
    def rate(t): return 0.003 + 6e-6*(t - 50)**2
    rows = spots(path, 100, 4, lambda t, rng: rng.random() < np.clip((0.0065 - rate(t))/0.003, 0, 1), attitude_px=0.0); alone = m2.link(split(rows)[0], STILL, FPS, false_per_sr=DENSITY)[0]; both = link(rows)[0]
    return len(both) == 1 and both[0].n_detections > 0.97*len(rows) and sum(x.n_detections for x in alone) < 0.9*len(rows), f'{len(rows)} images; targets only {[x.n_detections for x in alone]}, with the marks {[x.n_detections for x in both]}'


def stars():
    """Stars missing in the catalogue: a target for 4 s, then marked for a minute. None becomes a tracklet, although the attitude is wrong in every image."""
    n = [len(link(spots(lambda t: 0.0, 60, s, lambda t, rng: t > 4))[0]) for s in range(12)]; weak = [len(link(r[np.random.default_rng(s).random(len(r)) < 0.4])[0]) for s, r in enumerate(spots(lambda t: 0.0, 60, s, always) for s in range(20, 28))]
    return not any(n) and not any(weak), f'tracklets of 12 stars {sum(n)}, of 8 stars seen in 40 % of the images {sum(weak)}'


def planet():
    """Mercury at its fastest, 2.2 degrees a day, watched for two hours by a camera that does not turn: it moves by far more than the position error, but no bound object of Earth is so slow for so long."""
    w = math.radians(2.2)/86400; rows = spots(lambda t: w*t, 7200, 3, always, turn=0.0)[::10]
    from od import slow_lights
    got = slow_lights.link(*split(rows), STILL, FPS/10, PIXEL, false_per_sr=DENSITY)[0]; return w*7200 > 3*NEEDED and not got, f'moves {w*7200*FOCAL:.0f} px, tracklets {len(got)}'


def hot_pixel():
    """A camera that turns at 0.003 deg/s sees a hot pixel move among the stars like a slow object. Its place on the sensor gives it away; an object on the same path stays."""
    w = math.radians(0.003); hot = link(spots(None, 60, 5, always, turn=0.003, hot=True, attitude_px=0.0))[0]; real = link(spots(lambda t: w*t, 60, 5, always, turn=0.06))[0]
    return not hot and len(real) == 1, f'hot pixel {len(hot)}, object {len(real)}'


def few_marks():
    """An object that M1 marked twice, 0.1 s apart, or a few times at the start: the marks are close together on the sensor because no time passed, not because of a defect."""
    w = math.radians(0.05); got = [[x.n_detections for x in link(spots(lambda t: w*t, 30, 9, mark, attitude_px=0.0))[0]] for mark in (lambda t, rng: 9.95 < t < 10.15, lambda t, rng: t < 0.75, always)]
    return got == [[300]]*3, f'images in the tracklets {got}'


def beside_a_star():
    """An object passes a marked star at one pixel: it keeps its tracklet and the star gets none."""
    w = math.radians(0.1); star = spots(lambda t: 0.0, 40, 6, always, attitude_px=0.0); other = spots(lambda t: w*(t - 20), 40, 6, lambda t, rng: False, attitude_px=0.0); other[:, 1:4] += [0, PIXEL, 0]
    got, rows = link(np.concatenate([star, other])); return len(got) == 1 and got[0].n_detections > 380 and np.degrees(math.dist(got[0].u[0], got[0].u[-1])) > 3, f'{[x.n_detections for x in got]}'


def no_mark():
    """Cameras without a mark: exactly the tracklets of M2, also when another camera has marks."""
    from od import slow_lights
    z = split(spots(lambda t: math.radians(0.05)*t, 30, 7, lambda t, rng: False))[0]; plain = m2.link(z, STILL, FPS, false_per_sr=DENSITY); empty = slow_lights.Lights(data.Measurements(np.zeros(0), np.zeros(0, int), np.zeros((0, 3)), np.zeros(0)), np.zeros((0, 2)))
    star = split(spots(lambda t: 0.0, 30, 8, always), 1)[1]; out = [slow_lights.link(z, x, STILL, FPS, PIXEL, false_per_sr=DENSITY) for x in (empty, star)]
    return all(len(a[0]) == len(plain[0]) == 1 and data.pack_tracks(a[0], [data.Candidates(0.0, np.empty((0, 6)), np.empty((0, 6, 6)), np.empty(0))], {}) == data.pack_tracks(plain[0], [data.Candidates(0.0, np.empty((0, 6)), np.empty((0, 6, 6)), np.empty(0))], {}) for a in out), 'no lights, lights of another camera'


def images():
    """From images: M1 with 5 % of the stars missing, a target at 0.0015 deg/s and one at 0.15 deg/s, 2 images a second for 30 s. Each object gives one tracklet, no star does."""
    from od import slow_lights, star_removal as sr
    sky = sky_test.Sky('star_tracker', 13); q = sky.q; o = sky.optics(); keep = sky.rng.random(len(sky.mag)) > 0.05; memory = sr.SkyMemory(o); f = sky.flux(sky.mag)[keep]
    for u, v, rate in ((0.45, 0.4, 0.0015), (0.55, 0.6, 0.15)):
        sky.add_target(m1.directions([q.width*u], [q.height*v], sky.attitude(20.0), q.f, q.f, q.width/2, q.height/2)[0], rate, sky.limit - 1.5, 0.5)
    parts = {m1.TARGET: [], sr.FIXED: []}
    for k in range(60):
        t = 5 + k/2; r = sky_test.nudge(sky, t, 0.2); image = sky.image(t); s = sr.by_both(image, r, t, o, sky.stars[keep], f, memory); memory.add(image, r, t)
        for kind, out in parts.items():
            m = s['kind'] == kind; out.append(np.column_stack([np.full(m.sum(), t), s['direction'][m], s['sigma_rad'][m], s['u'][m], s['v'][m]]))
    a, b = (np.concatenate(parts[k]) for k in (m1.TARGET, sr.FIXED)); z, y = (data.Measurements(x[:, 0], np.zeros(len(x), int), x[:, 1:4], x[:, 4]) for x in (a, b)); density = m1.false_alarms_per_sr(q.f)
    def named(tracklets):
        out = []
        for x in tracklets:
            d = np.array([[p + w*t for p, w, _ in sky.targets] for t in (x.t[0], x.t[-1])]); d /= np.linalg.norm(d, axis=2)[..., None]; near = np.linalg.norm(d - np.array([x.u[0], x.u[-1]])[:, None], axis=2).max(0) < 3/q.f; out.append((int(near.argmax()) if near.any() else 'star', x.n_detections))
        return out
    old, new = named(m2.link(z, STILL, 2.0, false_per_sr=density)[0]), named(slow_lights.link(z, slow_lights.Lights(y, b[:, 5:7]), STILL, 2.0, 1/q.f, false_per_sr=density)[0])
    slow_old = sum(n for k, n in old if k == 0)     # the first 4 s, before M1 has enough earlier images
    return sorted(k for k, _ in new if k != 'star') == [0, 1] and len(new) == 2 and dict(new)[0] > 50 > 2*slow_old and any(k == 'star' for k, _ in old), f'{len(y.t)} marks; (object 0 is slow, 1 fast; images) of the tracklets, targets only: {old}, with the marks: {new}'


def program():
    """run_od.py --fixed-lights: reads the file of the chain, refuses one of other images, and says what it used."""
    from tools import run_od
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)/'fixed-lights.npz'; about = dict(schema='bastion.fixed-lights/1', count=3, images=50, rate_hz=10.0, noise='noisy', used_for_orbits=False)
        detections.save(path, t=np.arange(3)/10, observer=np.zeros(3, np.int64), u=np.tile([0, 0, 1.0], (3, 1)), sigma=np.full(3, 1e-5), pixel=np.full((3, 2), 5.0), counts=np.ones(3), meta=np.array(json.dumps(about)))
        lights = run_od.load_fixed_lights([path], [dict(images=50, rate_hz=10.0, noise='noisy')], None); wrong = 0
        for other in (dict(images=51, rate_hz=10.0, noise='noisy'), dict(images=50, rate_hz=5.0, noise='noisy'), dict(images=50, rate_hz=10.0, noise='clean')):
            try:
                run_od.load_fixed_lights([path], [other], None)
            except ValueError:
                wrong += 1
        return len(lights.z.t) == 3 and lights.pixel.shape == (3, 2) and wrong == 3 and not len(run_od.load_fixed_lights([path], [dict(images=50, rate_hz=10.0, noise='noisy')], [1]).z.t), f'{wrong} of 3 wrong files refused'


def main():
    for name, fn in dict(rates_and_times=rates_and_times, one_pass=one_pass, stars=stars, planet=planet, hot_pixel=hot_pixel, few_marks=few_marks, beside_a_star=beside_a_star, no_mark=no_mark, images=images, program=program).items():
        check(name, fn)
    print('FAIL ' + ', '.join(FAILED) if FAILED else 'PASS slow lights'); return 1 if FAILED else 0


if __name__ == '__main__':
    sys.exit(main())
