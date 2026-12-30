"""V2-17 and V2-14: star removal by catalogue, by earlier images, and by both (pure tier: made-up sky, numpy only).

The sky, the errors and the targets are made here. Two cameras with different field, frame rate and noise run through
the same code with the same settings. Scores on designed worlds: tools/compare_star_removal.py.
"""
import inspect
import json
import math
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapter import sensor_model as model  # noqa: E402
from od import m1  # noqa: E402

FAILED = []


def check(name, fn):
    try:
        ok, detail = fn()
    except Exception as error:  # a missing feature is a failed check, not a crash
        ok, detail = False, f'{type(error).__name__}: {error}'
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}", flush=True)
    if not ok:
        FAILED.append(name)


class Sky:
    """A camera that turns with an orbit, random stars, and targets on great circles."""

    def __init__(self, profile, seed):
        p = json.loads((ROOT/'contracts/camera-profiles'/f'{profile}.json').read_text(encoding='utf-8'))
        self.q = model.Sensor(dict({k: p[k] for k in ('width', 'height', 'horizontal_fov_deg', 'exposure_s', 'aperture_m')}, profile=profile), dict(noise_seed=seed))
        self.fps = p['fps']; self.rng = np.random.default_rng(seed); self.limit = self.q.limiting_magnitude(5.0)
        z = self.rng.normal(size=(60000, 3)); z[:, 2] = np.abs(z[:, 2]); z /= np.linalg.norm(z, axis=1)[:, None]
        near = z[:, 2] > math.cos(math.radians(p['horizontal_fov_deg'])); self.stars = z[near]  # numbers grow three times per magnitude, as in the real sky
        self.mag = self.limit + 1.9 + np.log10(self.rng.random(near.sum()))/0.48
        self.targets = []  # (direction at t = 0, rate vector rad/s, V)

    def attitude(self, t):
        a = 0.0011*t; c, s = math.cos(a), math.sin(a)
        return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])

    def add_target(self, direction, rate_deg_s, mag, angle):
        e1 = np.cross(direction, [0.0, 1.0, 0.0]); e1 /= np.linalg.norm(e1); e2 = np.cross(direction, e1)
        self.targets.append((np.asarray(direction), math.radians(rate_deg_s)*(math.cos(angle)*e1 + math.sin(angle)*e2), mag))

    def where(self, t):
        q = self.q; d = np.array([a + b*t for a, b, _ in self.targets]).reshape(-1, 3); u, v, _ = m1.project(d, self.attitude(t), q.f, q.f, q.width/2, q.height/2)
        return np.stack([u, v], 1)

    def image(self, t):
        q = self.q; light = np.zeros((q.height, q.width)); u, v, _ = m1.project(self.stars, self.attitude(t), q.f, q.f, q.width/2, q.height/2); at = self.where(t)
        u = np.r_[u, at[:, 0]]; v = np.r_[v, at[:, 1]]; mag = np.r_[self.mag, [x[2] for x in self.targets]]
        k = (u > -9) & (u < q.width + 9) & (v > -9) & (v < q.height + 9); zero = np.zeros(k.sum())
        model.add_points(light, u[k], v[k], q.electrons(mag[k]), q.sigma, zero, zero)
        return q.counts(q.expose(light, (int(round(t*1000)),)))

    def optics(self):
        from od import star_removal
        q = self.q; return star_removal.Optics(q.f, q.f, q.width/2, q.height/2, q.sigma, q.gain, q.top)

    def flux(self, mag):
        return self.q.electrons(mag)/self.q.gain


def compare(sky, spots, t):
    """(found per target, false alarms per image, distances in px)."""
    k = np.flatnonzero(spots['kind'] == m1.TARGET); at = sky.where(t)
    if not len(at):
        return np.zeros(0, bool), len(k), np.zeros(0)
    d = np.hypot(at[:, 0][:, None] - spots['u'][k], at[:, 1][:, None] - spots['v'][k]) if len(k) else np.full((len(at), 1), np.inf)
    return d.min(1) < 1.5, int((d.min(0) >= 1.5).sum()) if len(k) else 0, d.min(1)


def grid(sky, n, rate, dim):
    """n x n moving targets, dim magnitudes brighter than the limit, spread over the image at t = 9 s."""
    q = sky.q; r = sky.attitude(9.0)
    for i in range(n):
        for j in range(n):
            u, v = q.width*(i + 1)/(n + 1) + sky.rng.uniform(-9, 9), q.height*(j + 1)/(n + 1) + sky.rng.uniform(-9, 9); a = sky.rng.uniform(0, 2*math.pi)
            d = m1.directions([u], [v], r, q.f, q.f, q.width/2, q.height/2)[0]; before = len(sky.targets); sky.add_target(d, rate, sky.limit - dim, a)
            d0, w, m = sky.targets[before]; sky.targets[before] = (d0 - 9.0*w, w, m)


def filled(sky, attitude_px=0.0):
    from od import star_removal
    memory = star_removal.SkyMemory(sky.optics())
    for t in range(1, 9):
        memory.add(sky.image(float(t)), nudge(sky, float(t), attitude_px), float(t))
    return memory


def nudge(sky, t, px):
    """Reported attitude: wrong by px pixels per axis (RMS), different in every image."""
    if not px:
        return sky.attitude(t)
    a, b = np.random.default_rng(int(t*1000) + 7).normal(0, px/sky.q.f, 2); turn = np.array([[1, 0, b], [0, 1, a], [-b, -a, 1.0]])
    return sky.attitude(t) @ (turn/np.linalg.norm(turn, axis=0))


TIMES = (9.0, 9.1, 9.2, 9.3, 9.4)


def over_images(sky, methods, attitude_px=0.0):
    """[(share of the targets found, false alarms per image)] of methods(image, r, t) -> list of results."""
    rows = []
    for t in TIMES:
        for i, s in enumerate(methods(sky.image(t), nudge(sky, t, attitude_px), t)):
            found, false, _ = compare(sky, s, t); rows.append((i, found.mean(), false))
    rows = np.array(rows); return [tuple(rows[rows[:, 0] == i, 1:].mean(0)) for i in range(int(rows[:, 0].max()) + 1)]


def show(rows):
    return ', '.join(f'{100*a:.1f} % / {b:.1f}' for a, b in rows)


def catalogue(profile):
    """Magnitude errors of 0.2, new in every image: today's rule reports stars as targets, method A does not, and both find the same targets."""
    def run():
        from od import star_removal as sr
        sky = Sky(profile, 5); grid(sky, 7, 0.15, 0.8); o = sky.optics()

        def methods(image, r, t):
            wrong = sky.flux(sky.mag + sky.rng.normal(0, 0.2, len(sky.mag)))
            return [*(m1.detect_sensor(image, r, *o[:6], stars=sky.stars, star_flux=f, full_count=o.full_count) for f in (sky.flux(sky.mag), wrong)), sr.by_catalogue(image, r, o, sky.stars, wrong)]
        exact, old, new = x = over_images(sky, methods); return old[1] > new[1] <= 1 and new[0] >= exact[0] - 0.01, f'found / false alarms per image, today with correct magnitudes, today, A: {show(x)}'
    return run


def images_only(profile):
    """Method B has no catalogue. With earlier images it finds the targets and no star; without them it reports nothing."""
    def run():
        from od import star_removal as sr
        sky = Sky(profile, 6); grid(sky, 7, 0.15, 0.8); o = sky.optics(); memory = filled(sky, 0.2); bare = sr.by_images(sky.image(9.0), sky.attitude(9.0), 9.0, o, sr.SkyMemory(o))
        x = over_images(sky, lambda image, r, t: [sr.by_images(image, r, t, o, memory)], 0.2)
        return x[0][0] > 0.95 and x[0][1] <= 1 and not (bare['kind'] == m1.TARGET).any() and (bare['kind'] == sr.UNKNOWN).any(), f'{show(x)}; without earlier images {(bare["kind"] == m1.TARGET).sum()} targets'
    return run


def both(profile):
    """Method C with wrong magnitudes, wrong attitude and 5 % of the stars missing from the catalogue.
    A missing star stays a false alarm until enough earlier images show its place: about 4 % of the image, along the border."""
    def run():
        from od import star_removal as sr
        sky = Sky(profile, 7); grid(sky, 7, 0.15, 0.8); o = sky.optics(); keep = sky.rng.random(len(sky.mag)) > 0.05; memory = filled(sky, 0.2)
        stars = sky.stars[keep]; wrong = sky.flux(sky.mag + sky.rng.normal(0, 0.2, len(sky.mag)))[keep]; image = sky.image(9.0)
        a, start = sr.by_catalogue(image, np.eye(3), o, stars, wrong), sr.by_both(image, np.eye(3), 9.0, o, stars, wrong, sr.SkyMemory(o)); same = all(start[k].tobytes() == a[k].tobytes() for k in a)
        alone, c = x = over_images(sky, lambda image, r, t: [sr.by_catalogue(image, r, o, stars, wrong), sr.by_both(image, r, t, o, stars, wrong, memory)], 0.2)
        return c[0] > 0.95 and c[1] <= max(1, 0.1*alone[1]) and alone[1] > 1 and same, f'A, C: {show(x)}; without earlier images C equals A: {same}'
    return run


def slow():
    """What a target must do to be told from a star: 0.03 deg/s is enough for B and C; one that stands still is a fixed light for them and a target for A."""
    from od import star_removal as sr
    out = []
    for rate in (0.03, 0.0):
        sky = Sky('star_tracker', 8); grid(sky, 5, rate, 1.5); t = 9.0; image = sky.image(t); o = sky.optics(); memory = filled(sky); r = sky.attitude(t); f = sky.flux(sky.mag)
        c = sr.by_both(image, r, t, o, sky.stars, f, memory); k = c['kind'] == sr.FIXED; at = sky.where(t)
        marked = (np.hypot(at[:, 0][:, None] - c['u'][k], at[:, 1][:, None] - c['v'][k]) < 1.5).any(1).sum() if k.any() else 0
        out.append([int(compare(sky, s, t)[0].sum()) for s in (sr.by_catalogue(image, r, o, sky.stars, f), sr.by_images(image, r, t, o, memory), c)] + [int(marked)])
    moving, still = out
    return min(moving[:3]) >= 23 and still[0] >= 23 and still[1] == 0 and still[2] <= 1 and still[3] >= 23, f'of 25, found by A, B, C and marked as fixed: at 0.03 deg/s {moving}, standing still {still}'


def off_attitude():
    """An attitude error of 0.6 px in the searched image (three times the usual one per axis) does not turn bright stars into targets."""
    from od import star_removal as sr
    out = []
    for profile in ('star_tracker', 'wide'):
        sky = Sky(profile, 12); o = sky.optics(); memory = filled(sky, 0.2); f = sky.flux(sky.mag); false = []
        for i, t in enumerate(TIMES):
            a = 2*math.pi*i/len(TIMES); r = sky.attitude(t); r = np.linalg.qr(r @ (np.eye(3) + 0.6/sky.q.f*np.array([[0, 0, math.cos(a)], [0, 0, math.sin(a)], [-math.cos(a), -math.sin(a), 0]])))
            r = r[0]*np.sign(np.diag(r[1])); image = sky.image(t); false.append([compare(sky, s, t)[1] for s in (sr.by_images(image, r, t, o, memory), sr.by_both(image, r, t, o, sky.stars, f, memory))])
        out.append(np.mean(false, 0).tolist())
    return max(x[1] for x in out) <= 1 and max(x[0] for x in out) <= 2, f'false alarms per image of B and C: {out}'


def crossing():
    """A target one magnitude brighter than a star passes in front of it: found all the way, and measured without the pull of the star."""
    from od import star_removal as sr
    sky = Sky('star_tracker', 9); o = sky.optics(); q = sky.q; u, v, z = m1.project(sky.stars, sky.attitude(9.0), q.f, q.f, q.width/2, q.height/2)
    ok = np.flatnonzero((z > 0) & (u > 60) & (u < q.width - 60) & (v > 60) & (v < q.height - 60) & (sky.mag > sky.limit - 3) & (sky.mag < sky.limit - 1.5)); lonely = []
    for i in ok:
        d = np.hypot(u - u[i], v - v[i]); d[i] = 99
        if d[sky.mag < sky.limit + 1].min() > 12 and len(lonely) < 12:
            lonely.append(i)
    for i in lonely:  # closest at 9.0 s, 0.3 px beside the star
        sky.add_target(sky.stars[i], 0.15, sky.mag[i] - 1, 0.4); d0, w, m = sky.targets[-1]; sky.targets[-1] = (d0 - 9.0*w + 0.3/q.f*np.cross(d0, w)/np.linalg.norm(w), w, m)
    memory = filled(sky); wrong = sky.flux(sky.mag + sky.rng.normal(0, 0.2, len(sky.mag))); out = []
    for t in (8.9, 9.0, 9.1, 9.2):
        image = sky.image(t); r = sky.attitude(t)
        out.append([compare(sky, s, t) for s in (sr.by_catalogue(image, r, o, sky.stars, wrong), sr.by_images(image, r, t, o, memory), sr.by_both(image, r, t, o, sky.stars, wrong, memory))])
    n = [sum(int(x[i][0].sum()) for x in out) for i in range(3)]; rms = [float(np.sqrt(np.mean(np.concatenate([x[i][2][x[i][0]] for x in out])**2)/2)) for i in range(3)]; total = 4*len(lonely)
    return total >= 24 and n[2] >= 0.95*total and rms[2] < 0.15, f'found by A, B, C {n} of {total}; error per axis {[round(x, 3) for x in rms]} px'


def memory_rule():
    """One stored image per second whatever the frame rate, at most eight, and the newest one is not compared with itself."""
    from od import star_removal as sr
    out = []
    for profile in ('star_tracker', 'wide'):
        sky = Sky(profile, 10); m = sr.SkyMemory(sky.optics()); image = np.full((sky.q.height, sky.q.width), 100, np.uint16)
        for k in range(int(12*sky.fps) + 1):
            m.add(image, np.eye(3), k/sky.fps)
        times = [f.t for f in m.frames]; out.append(len(times) == 8 and np.allclose(np.diff(times), 1.0) and m.bytes == 8*image.nbytes and all(f.t < 12 - 0.5 for f in m.usable(12.0)))
    return all(out), str(out)


def per_star():
    """Tolerances per star: equal numbers for all stars give exactly the result of the single number."""
    sky = Sky('star_tracker', 11); grid(sky, 5, 0.15, 1.0); image = sky.image(9.0); o = sky.optics(); n = len(sky.mag); d = m1.SENSOR_DEFAULTS; f = sky.flux(sky.mag)
    a, b = (m1.detect_sensor(image, sky.attitude(9.0), *o[:6], stars=sky.stars, star_flux=f, full_count=o.full_count, params=p) for p in ({}, {k: np.full(n, d[k]) for k in ('star_excess', 'star_flux_error')}))
    return all(a[k].tobytes() == b[k].tobytes() for k in a), f'{len(a["u"])} spots'


def no_truth():
    from od import star_removal as sr
    names = [x for f in (sr.by_catalogue, sr.by_images, sr.by_both, sr.SkyMemory.__init__, sr.SkyMemory.add) for x in inspect.signature(f).parameters]
    source = inspect.getsource(sr); return not any(w in n for n in names for w in ('truth', 'mask', 'instance', 'target')) and 'adapter' not in source and 'blocks' not in source, str(sorted(set(names)))


def main():
    checks = {f'{name}_{p}': fn(p) for p in ('star_tracker', 'wide') for name, fn in dict(catalogue=catalogue, images=images_only, both=both).items()}
    for name, fn in dict(checks, slow_targets=slow, attitude_error=off_attitude, crossing_a_star=crossing, memory_rule=memory_rule, tolerance_per_star=per_star, no_truth_input=no_truth).items():
        check(name, fn)
    print('FAIL ' + ', '.join(FAILED) if FAILED else 'PASS star removal'); return 1 if FAILED else 0


if __name__ == '__main__':
    sys.exit(main())
