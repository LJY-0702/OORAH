"""V2-04 M1 checks on synthetic images only (no Unreal output, no git-ignored files; runs in CI)."""
import ast
import inspect
import math
import sys
from pathlib import Path
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from blocks.ideal_geometry import quat_matrix  # noqa: E402
from od import m1  # noqa: E402

W = 1024
F = W/(2*math.tan(math.radians(15)))
CAM = (F, F, W/2, W/2)
Q = np.array([0.7085, 0.3808, 0.5837, 0.1110]); R = quat_matrix(Q/np.linalg.norm(Q))
FAILED = []


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}")
    if not ok:
        FAILED.append(name)


def sky(rng):
    """Empty sky with the renderer's dither: about 10 % of pixels are one level up."""
    return np.repeat((rng.random((W, W, 1)) < 0.1).astype(np.float64), 3, axis=2)


def add_spot(img, u, v, peak, s=0.7):
    x0, y0 = int(u) - 5, int(v) - 5
    yy, xx = np.mgrid[max(0, y0):min(W, y0 + 11), max(0, x0):min(W, x0 + 11)]
    img[yy, xx] += (peak*np.exp(-((xx + .5 - u)**2 + (yy + .5 - v)**2)/(2*s*s)))[..., None]


def finish(img):
    return np.clip(np.round(img), 0, 255).astype(np.uint8)


def flood(mask):
    label = -np.ones(mask.shape, int); n = 0
    for y, x in np.argwhere(mask):
        if label[y, x] >= 0:
            continue
        stack = [(y, x)]; label[y, x] = n
        while stack:
            a, b = stack.pop()
            for c in range(max(0, a - 1), min(mask.shape[0], a + 2)):
                for d in range(max(0, b - 1), min(mask.shape[1], b + 2)):
                    if mask[c, d] and label[c, d] < 0:
                        label[c, d] = n; stack.append((c, d))
        n += 1
    return label, n


def targets(spots):
    return np.flatnonzero(spots['kind'] == m1.TARGET)


def sensor_checks(rng):
    """detect_sensor() on linear 16-bit images: pixel-integrated spots, Poisson and read noise, 100 counts pedestal (V2-13)."""
    s = 0.7; sky_e, read = 3.2, 5.0; per_axis = 14
    cdf = lambda x: 0.5*(1 + np.vectorize(math.erf)(x/(s*math.sqrt(2))))  # noqa: E731

    def add(light, u, v, e):
        x0, y0 = int(u) - 5, int(v) - 5
        light[y0:y0 + 11, x0:x0 + 11] += e*np.outer(np.diff(cdf(y0 + np.arange(12) - v)), np.diff(cdf(x0 + np.arange(12) - u)))

    def expose(light, noisy):
        return np.clip(np.rint((rng.poisson(light + sky_e) + rng.normal(0, read, light.shape) if noisy else light) + 100), 0, 65535).astype(np.uint16)
    run = lambda image, **kw: m1.detect_sensor(image, R, *CAM, s, 1.0, **kw)  # noqa: E731

    # a brightness ladder: errors shrink with light, and the stated uncertainty is the real one
    light = np.zeros((W, W)); true = []
    for i in range(per_axis):
        for j in range(per_axis):
            u, v, e = 60 + 68*i + rng.random(), 60 + 68*j + rng.random(), (150., 400., 3000., 1e5)[j % 4]; true.append((u, v, e)); add(light, u, v, e)
    true = np.array(true); clean = run(expose(light, False)); k = [int(np.argmin(np.hypot(clean['u'] - a, clean['v'] - b))) for a, b, _ in true]
    worst = max(np.abs(clean['u'][k] - true[:, 0]).max(), np.abs(clean['v'][k] - true[:, 1]).max()); flux = np.abs(clean['flux'][k]/true[:, 2] - 1).max()
    check('sensor_clean', len(clean['u']) == len(true) and worst < 0.04 and flux < 0.03, f'{len(clean["u"])} of {len(true)}, worst {worst:.4f} px, flux {100*flux:.1f} %')
    found = {e: [0, []] for e in (150., 400., 3000., 1e5)}; extra = frames = 0
    for _ in range(4):
        d = run(expose(light, True)); used = np.zeros(len(d['u']), bool); frames += 1
        for a, b, e in true:
            r = np.hypot(d['u'] - a, d['v'] - b); n = int(np.argmin(r)); used |= r < 3
            if r[n] < 3:
                found[e][0] += 1; found[e][1] += [(d['u'][n] - a)/d['sigma_px'][n], (d['v'][n] - b)/d['sigma_px'][n]]
        extra += int((~used).sum())
    pull = {e: float(np.sqrt(np.mean(np.square(x[1])))) for e, x in found.items()}; rate = {e: x[0]/(4*sum(true[:, 2] == e)) for e, x in found.items()}
    check('sensor_noise', min(rate.values()) > 0.98 and all(0.75 < pull[e] < 1.3 for e in (150., 400., 3000.)) and extra <= 3*frames,
          f'found {[round(x, 3) for x in rate.values()]}, error/stated {[round(x, 2) for x in pull.values()]} at 150, 400, 3000, 100000 e; {extra} false in {frames} images')
    # stars, a wide object, a body, an empty and a filled image
    star = m1.directions(true[:, 0], true[:, 1], R, *CAM); image = light.copy(); add(image, 511.3, 88.8 + 5, 900.); image[700:706, 95:125] += 400
    d = run(expose(image, True), stars=star); t = targets(d)
    near = [int(np.argmin(np.hypot(d['u'][t] - a, d['v'][t] - b))) for a, b in ((511.3, 93.8), (110, 703))]
    check('sensor_stars_and_shape', len(t) <= 5 and math.hypot(d['u'][t][near[0]] - 511.3, d['v'][t][near[0]] - 93.8) < 0.15 and abs(d['u'][t][near[1]] - 110) < 0.2
          and d['sigma_px'][t][near[1]] > 1, f'{(d["kind"] == m1.STAR).sum()} stars, {len(t)} others')
    centre = m1.directions([300.], [500.], R, *CAM)[0]; body = [np.r_[centre, 0.12]]; yy, xx = np.mgrid[0:W, 0:W] + 0.5
    inside = (m1.directions(xx.ravel(), yy.ravel(), R, *CAM) @ centre > math.cos(0.118)).reshape(W, W); image = np.zeros((W, W)); image[inside] = 6e4; add(image, 900.4, 500.6, 900.)
    d = run(expose(image, True), bodies=body); t = targets(d); everywhere = [np.r_[centre, 1.5]]
    check('sensor_body', len(t) <= 4 and np.hypot(d['u'][t] - 900.4, d['v'][t] - 500.6).min() < 0.2 and len(run(expose(image, True), bodies=everywhere)['u']) == 0, f'{inside.sum()} body pixels, {len(t)} spots')
    # a target 8 times as bright as a catalogue star on almost the same line of sight stays a target; the star alone does not
    image = np.zeros((W, W)); at = []; flux = []; true = []
    for k in range(48):
        u, v = 80 + 110*(k % 8) + rng.random(), 80 + 140*(k//8) + rng.random(); f = (300., 2000., 2e4)[k % 3]; a = 2*math.pi*rng.random(); r = (0.39, 0.9, 2.0)[k//3 % 3]
        add(image, u, v, f); at.append((u, v)); flux.append(f)
        if k % 2:
            true.append((u + r*math.cos(a), v + r*math.sin(a))); add(image, *true[-1], min(8*f, 1e5))
    at = np.array(at); extra = dict(star_flux=np.array(flux)) if 'star_flux' in inspect.signature(m1.detect_sensor).parameters else {}
    err = {False: [], True: []}; lost = wrong = 0
    for noisy in (False, *[True]*6):
        d = run(expose(image, noisy), stars=m1.directions(at[:, 0], at[:, 1], R, *CAM), **extra); t = targets(d); used = np.zeros(len(t), bool)
        for a, b in true:
            e = np.hypot(d['u'][t] - a, d['v'][t] - b); n = int(np.argmin(e)) if len(t) else -1
            if n < 0 or e[n] > 0.5:
                lost += 1
            else:
                used[n] = True; err[noisy] += [(d['u'][t][n] - a)/d['sigma_px'][t][n], (d['v'][t][n] - b)/d['sigma_px'][t][n]]
        wrong += int((~used).sum())
    ratio = [float(np.sqrt(np.mean(np.square(x)))) if x else math.nan for x in err.values()]
    check('sensor_target_on_star', lost == 0 and wrong <= 3 and max(ratio) < 1.4, f'{lost} of {7*len(true)} lost, {wrong} false in 7 images, error/stated clean {ratio[0]:.2f}, noisy {ratio[1]:.2f}')

    # motion blur, also across a faint star: one spot per target, and an honest uncertainty
    x = []; spots = 0
    for noisy in (False, True):
        for length in (2., 4., 6., 10.2, 15.):
            for k in range(8):
                u, v = 200 + 100*rng.random(2); a = 2*math.pi*rng.random(); image = np.zeros((W, W)); along = np.arange(-.5, .5001, 1/60)
                for part in along:
                    add(image, u + part*length*math.cos(a), v + part*length*math.sin(a), 2e4*length/len(along))
                add(image, u + 1, v, 300.); d = run(expose(image, noisy), stars=m1.directions(np.array([u + 1]), np.array([v]), R, *CAM), **({'star_flux': np.array([300.])} if extra else {}))
                t = targets(d); e = np.hypot(d['u'][t] - u, d['v'][t] - v); spots += int((e < 10).sum())
                if len(e):
                    x.append((e.min(), e.min()/math.sqrt(2)/d['sigma_px'][t][e.argmin()]))
    x = np.array(x); check('sensor_motion_blur', len(x) == 80 and spots <= 82 and x[:, 0].max() < 0.6 and x[:, 1].max() < 4, f'{len(x)} of 80 found, {spots} spots, worst {x[:, 0].max():.3f} px and {x[:, 1].max():.1f} sigma')

    # without noise only rounding is left, and the stated uncertainty follows it at every brightness
    ratio = []
    for e in (40., 80., 200., 600., 3000.):
        image = np.zeros((W, W)); at = np.array([(40 + 24*i + rng.random(), 40 + 24*j + rng.random()) for i in range(40) for j in range(40)])
        for u, v in at:
            add(image, u, v, e)
        d = run(expose(image, False), params=dict(sigma_floor_px=0.0)); near = np.round((np.stack([d['u'], d['v']], 1) - 40.5)/24).astype(int); a = at[np.clip(near[:, 0]*40 + near[:, 1], 0, 1599)]
        x = np.stack([d['u'], d['v']], 1) - a; ok = np.abs(x).max(1) < 1.5; ratio.append(float(np.sqrt((x[ok]**2).mean()/(d['sigma_px'][ok]**2).mean())) if ok.sum() > 800 else math.nan)
    check('sensor_clean_sigma', all(0.6 < r < 1.6 for r in ratio[:4]), f'error/stated {[round(r, 2) for r in ratio]} at 40, 80, 200, 600, 3000 e')

    a, b = (run(expose(np.zeros((W, W)), False)) for _ in range(2)); check('sensor_empty', len(a['u']) == 0 and all(a[k].tobytes() == b[k].tobytes() for k in a))


def main():
    rng = np.random.default_rng(4)

    # 1 components equal a plain flood fill, labels included
    same = True
    for k in range(60):
        mask = rng.random((37, 41)) < (0.05 + 0.012*k)
        want, n = flood(mask); ys, xs = np.nonzero(mask)
        got, m = m1._components(ys, xs)
        same &= n == m and np.array_equal(got, want[ys, xs])
    check('components_match_flood_fill', same, '60 random masks')

    # 2 empty dithered sky gives nothing
    check('empty_sky_no_spots', len(m1.detect(finish(sky(rng)), R, *CAM)['u']) == 0)

    # 3 sub-pixel centroid of blurred spots
    img = sky(rng); true = []
    for i in range(12):
        for j in range(12):
            u, v = 50 + 80*i + rng.random(), 50 + 80*j + rng.random(); true.append((u, v)); add_spot(img, u, v, 180)
    s = m1.detect(finish(img), R, *CAM); true = np.array(true)
    err = np.array([np.hypot(s['u'] - a, s['v'] - b).min() for a, b in true])
    check('blurred_spot_centroid', len(s['u']) == 144 and np.percentile(err, 95) < 0.06, f'p95 {np.percentile(err, 95):.4f} px')

    # 4 one lit pixel: its centre, with the uncertainty of a pixel-sized box
    img = np.zeros((W, W, 3), np.uint8); img[200, 300] = 40
    s = m1.detect(img, R, *CAM)
    check('single_pixel', len(s['u']) == 1 and s['u'][0] == 300.5 and s['v'][0] == 200.5 and 0.2 < s['sigma_px'][0] < 0.5)

    # 5 directions invert the camera projection of the ideal layer
    d = rng.normal(size=(4000, 3)); d /= np.linalg.norm(d, axis=1)[:, None]
    u, v, z = m1.project(d, R, *CAM); ok = (z > 0) & (u >= 0) & (u < W) & (v >= 0) & (v < W)
    back = m1.directions(u[ok], v[ok], R, *CAM)
    c = d[ok] @ R
    worst = np.linalg.norm(back - d[ok], axis=1).max()
    check('direction_round_trip', ok.sum() > 20 and worst < 1e-14 and np.allclose(u[ok], F*c[:, 0]/c[:, 2] + W/2, atol=1e-9), f'{worst:.1e} rad')

    # 6 catalogue stars are labelled, a target between them is kept
    star_px = rng.uniform(20, W - 20, (100, 2)); stars = m1.directions(star_px[:, 0], star_px[:, 1], R, *CAM)
    tu, tv = 511.3, 402.8
    far = np.hypot(star_px[:, 0] - tu, star_px[:, 1] - tv) > 12
    stars, star_px = stars[far], star_px[far]; img = sky(rng)
    for a, b in star_px:
        add_spot(img, a + rng.uniform(-.3, .3), b + rng.uniform(-.3, .3), rng.uniform(30, 220), 0.6)
    add_spot(img, tu, tv, 60)
    s = m1.detect(finish(img), R, *CAM, stars=stars); t = targets(s)
    check('stars_rejected_target_kept', len(t) == 1 and math.hypot(s['u'][t[0]] - tu, s['v'][t[0]] - tv) < 0.1 and (s['kind'] == m1.STAR).sum() > 80,
          f"{(s['kind'] == m1.STAR).sum()} stars")
    check('without_catalogue_stars_are_targets', len(targets(m1.detect(finish(img), R, *CAM))) > 80)

    # 7 bright textured Earth and the Moon are removed, a target near the limb is kept
    yy, xx = np.mgrid[0:W, 0:W] + 0.5
    ray = m1.directions(xx.ravel(), yy.ravel(), R, *CAM)
    obs = np.array([0., 0., 0.])
    earth_dir = m1.directions([-900.], [500.], R, *CAM)[0]; moon_dir = m1.directions([800.], [150.], R, *CAM)[0]
    earth = m1.known_body(earth_dir*1.2e7, 6.378e6, obs, math.radians(0.3)); moon = m1.known_body(moon_dir*3.8e8, 1.7374e6, obs, 0.002)
    img = sky(rng).reshape(-1, 3)
    inside = ray @ earth_dir > math.cos(math.asin(6.378e6/1.2e7)); img[inside] = rng.uniform(20, 250, (inside.sum(), 1))
    img[ray @ moon_dir > math.cos(1.7374e6/3.8e8)] = 200; img = img.reshape(W, W, 3)
    limb = int(np.flatnonzero(~inside.reshape(W, W)[500])[0]); tu = limb + 30.4; add_spot(img, tu, 500.6, 90)
    s = m1.detect(finish(img), R, *CAM, bodies=[earth, moon]); t = targets(s)
    check('earth_and_moon_rejected', inside.sum() > 50000 and len(t) == 1 and abs(s['u'][t[0]] - tu) < 0.1, f'{inside.sum()} Earth pixels, {len(t)} target')

    # 8 a resolved object broken by a dark band is one spot; a separate far point stays separate
    img = sky(rng); img[300:330, 400:440] = 120; img[312:316, 400:440] = 0; add_spot(img, 700.5, 700.5, 90)
    s = m1.detect(finish(img), R, *CAM); t = targets(s)
    check('fragments_joined', len(t) == 2 and abs(s['u'][t[0]] - 420) < 0.1 and s['sigma_px'][t[0]] > 1)

    # 8b two pieces one dark pixel apart are one spot, two pieces further apart are two
    img = np.zeros((W, W, 3), np.uint8); img[100, 100] = 50; img[102, 101] = 50; img[100, 200] = 50; img[104, 200] = 50
    check('one_pixel_gap_joined', len(m1.detect(img, R, *CAM)['u']) == 3)

    # 9 resolved object cut by the border is not reported as a target
    img = sky(rng); img[0:12, 400:440] = 120
    check('cut_object_marked_edge', m1.detect(finish(img), R, *CAM)['kind'].tolist() == [m1.EDGE])

    # 10 same input, same bytes
    a, b = m1.detect(finish(img), R, *CAM), m1.detect(finish(img), R, *CAM)
    check('deterministic', all(a[k].tobytes() == b[k].tobytes() for k in a))

    sensor_checks(rng)

    # 11 no truth input and no dependency besides numpy
    names = [x for f in (m1.detect, m1.detect_sensor, m1.directions, m1.project, m1.known_body) for x in inspect.signature(f).parameters]
    tree = ast.parse(inspect.getsource(m1))
    used = {(n.module or '').split('.')[0] if isinstance(n, ast.ImportFrom) else n.names[0].name.split('.')[0]
            for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))}
    check('no_truth_input', not any(w in n for n in names for w in ('truth', 'mask', 'instance', 'target')) and used <= {'math', 'numpy'}, str(sorted(used)))

    print(f'M1 detector: {"FAIL " + ", ".join(FAILED) if FAILED else "all checks passed"}')
    return 1 if FAILED else 0


if __name__ == '__main__':
    sys.exit(main())
