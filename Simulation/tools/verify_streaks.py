"""Streaks (V2-18): formulas, definition of point / elongated / line, frame stack, trail measurement and the page data.

Pure tier: synthetic, numpy and Pillow only, seconds. Expected values are worked out here, not taken from adapter/streaks.py.
"""
import json
import math
from pathlib import Path
import sys
import tempfile

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapter import sensor_model as model, streaks  # noqa: E402
from blocks.ideal_geometry import IdealGeometry, axis_angle_matrix  # noqa: E402
from blocks.trajectory_reader import write_trajectory  # noqa: E402
from od import m1, stack  # noqa: E402

PROFILES = {n: json.loads((ROOT/f'contracts/camera-profiles/{n}.json').read_text(encoding='utf-8')) for n in ('star_tracker', 'star_tracker_new')}
CORE = ('width', 'height', 'horizontal_fov_deg', 'exposure_s', 'aperture_m')
FAILED = []


def check(name, fn):
    try:
        ok, detail = fn()
    except Exception as error:  # a missing feature is a failed check, not a crash
        ok, detail = False, f'{type(error).__name__}: {error}'
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}", flush=True)
    if not ok:
        FAILED.append(name)


def camera(name):
    return dict(profile=name, projection='pinhole', body_from_camera=dict(translation_m=[0, 0, 0], quaternion_xyzw=[0, 0, 0, 1]), pointing=dict(mode='body_fixed'),
                **{k: PROFILES[name][k] for k in CORE})


def small(noise=True, size=(400, 300), name='star_tracker_new', **over):
    """A cut-out of one camera: same pixels, exposure and noise, fewer of them."""
    q = model.Sensor(camera(name), dict(noise=noise, **over), single_frame=True); q.width, q.height = size; return q


def by_calculator():
    """15 km/s at 2,000 km and the published 49 and 9.3 arcsec per pixel: 1547 arcsec/s, times 10 or 20 ms."""
    out = []
    for name, arcsec in (('star_tracker', 49), ('star_tracker_new', 9.3)):
        q = model.Sensor(camera(name), single_frame=True); want = 15/2000*206265*PROFILES[name]['exposure_s']/arcsec
        got = float(streaks.length_px(streaks.rate(15e3, 2000e3), q.exposure_s, q.f)); back = float(streaks.range_for(got, 15e3, q.exposure_s, q.f)); out.append((round(want, 3), round(got, 3), abs(got - want) < .002*want and abs(back - 2e6) < 1))
    return all(o[2] for o in out) and out[0][0] == .316 and out[1][0] == 3.327, str(out)


def world(root, turning, bend=0.0, roll=0.0):
    """One camera that turns about its vertical axis, a target crossing at 7,500 m/s in 1,000 km; bend: its acceleration downwards, m/s2.
    roll: turn about the line of sight instead (then turning must be 0)."""
    now = np.zeros((5, 4, 6)); t = np.arange(5)*2.0; now[:, 0, 0] = 7e6 + 7500*(t - 4); now[:, 0, 3] = 7500; now[:, 0, 1] = bend*(t - 4)**2/2; now[:, 0, 4] = bend*(t - 4); now[:, 0, 2] = 1e6; now[:, 1, 0] = 7e6; now[:, 2, 0], now[:, 3, 1] = 1.5e11, 3.8e8
    write_trajectory(root/'trajectory.bin', now, 2.0, 8.0); back = math.sin(-(turning + roll)*2), math.cos((turning + roll)*2)  # looks along z at t = 4 s
    s = dict(fps=10, objects=[dict(instance_id=5, size_m=8.0, albedo=.2)], observers=[dict(initial_state=dict(quaternion_body_to_world_xyzw=[0, 0, back[0], back[1]] if roll else [0, back[0], 0, back[1]], angular_velocity_body_rad_s=[0, turning, roll]), camera=camera('star_tracker'))])
    from blocks.trajectory_reader import TrajectoryReader
    return s, TrajectoryReader(root/'trajectory.bin')


def turning_camera():
    """Against the stars: (speed / range) x exposure x focal length. In the camera: minus its own turn. The sensor scene draws the same length."""
    from adapter.sensor_scene import SensorScene
    turn = .0011
    with tempfile.TemporaryDirectory() as tmp:
        s, reader = world(Path(tmp), turn); g = IdealGeometry(s, reader); f = g.cams.fx; p = streaks.Paths(g); fixed = p.streak(4.0, 0, 0, .01, True); own = p.streak(4.0, 0, 0, .01)
        q = model.Sensor(s['observers'][0]['camera'], dict(mesh_calibration=None)); scene = SensorScene(s, Path(tmp)/'trajectory.bin', dict(settings=q.settings, mesh_sphere_albedo={}), np.zeros((0, 3)), np.zeros(0))
        drawn = scene.light(0, 40)[1][0]['streak_px']; scene.reader.close(); reader.close()
    want = (.0075*.01*f, (.0075 - turn)*.01*f); got = float(np.hypot(*fixed)), float(np.hypot(*own))
    return np.allclose(got, want, rtol=1e-4) and abs(drawn - got[1]) < 1e-6 and abs(want[0] - want[1]) > .04, f'against stars {got[0]:.4f} (hand {want[0]:.4f}), in camera {got[1]:.4f} (hand {want[1]:.4f}), drawn {drawn:.4f} px'


def profile_along(length, sigma=.7):
    """Light along a finely sampled streak, from the sensor model."""
    fine = 20; a, y, x = model.source_patch((200, 200*fine), 100*fine, 100., 1.0, sigma*fine, (length*fine, 0)); return a.sum(0), fine


def appearance():
    """What the two limits claim, measured in images of the sensor model with 20 fold sampling (the 1/12 px2 of the pixel is added by hand)."""
    s = math.sqrt(.7**2 + 1/12); w = 2.35482*s; half = []
    for length in (w, 2*w):
        a, fine = profile_along(length, s); half.append((a > a.max()/2).sum()/fine/w)
    peak = [profile_along(k*w, s)[0].max()*k for k in (2, 6)]  # light per length in the middle: the exposure cancels
    kinds = streaks.kind(np.array([0, .99*w, 1.01*w, 1.99*w, 2.01*w]), .7).tolist()
    return kinds == [0, 0, 1, 1, 2] and half[1] > 1.95 and half[0] < 1.4 and peak[0]/peak[1] > .97, f'spot width {w:.2f} px; length:width at half brightness {half[0]:.2f} and {half[1]:.2f}; middle at {100*peak[0]/peak[1]:.0f} % of an endless line; kinds {kinds}'


def lost_light():
    """The magnitude loss against M1's own filter on images of streaks."""
    s = math.sqrt(.7**2 + 1/12); x = np.arange(-3, 4); worst = 0; k = np.exp(-x*x/(2*s*s))
    for length in (.5, 2, 4, 8, 16):
        peaks = []
        for l in (length, 0):
            image = np.zeros((80, 80)); a, y, xx = model.source_patch(image.shape, 40.5, 40.5, 1.0, .7, (l*.6, l*.8)); image[y:y + a.shape[0], xx:xx + a.shape[1]] += a; peaks.append(m1._convolve(image, k).max())
        worst = max(worst, abs(-2.5*math.log10(peaks[0]/peaks[1]) - float(streaks.loss_mag(length, .7))))
    return worst < .05, f'largest difference {worst:.3f} mag; loss at 4 px {float(streaks.loss_mag(4, .7)):.2f} mag'


def curvature():
    """A circle of radius 1000 px over a chord of 200 px: 5.01 px; a straight line: 0."""
    a = np.linspace(-math.asin(.1), math.asin(.1), 101); bow = streaks.sagitta(1000*np.sin(a), 1000*np.cos(a)); line = streaks.sagitta(np.arange(5.), 3*np.arange(5.))
    return abs(bow - 1000*(1 - math.sqrt(1 - .01))) < .01 and line < 1e-9, f'{bow:.3f} px, line {line:.1e} px'


def refusal():
    """A finished measurement of the new camera is a sum of frames, so a run that records single frames must still refuse it."""
    refused = False
    try:
        model.Sensor(camera('star_tracker_new'))
    except ValueError:
        refused = True
    return refused and model.Sensor(camera('star_tracker_new'), single_frame=True).exposure_s == .02, f'refused {refused}'


def batch(q, turn, u, v, electrons, speed_u=0.0, speed_v=0.0, frames=5, period=.02, seed=1):
    """(images, rotations) of a camera that turns by `turn` rad/s about an axis off the image. u, v: positions in the middle of the batch,
    seen by the camera of that moment; speed: px/s against the stars; electrons: per frame."""
    axis = np.array([.3, .9, .3])/math.sqrt(.99); times = (np.arange(frames) - (frames - 1)/2)*period; images, rotations = [], []; c = q.width/2, q.height/2; h = q.exposure_s/2
    u, v, electrons, speed_u, speed_v = np.broadcast_arrays(*(np.atleast_1d(np.asarray(x, float)) for x in (u, v, electrons, speed_u, speed_v)))

    def seen(t):
        a, b, _ = m1.project(m1.directions(u + speed_u*t, v + speed_v*t, np.eye(3), q.f, q.f, *c), axis_angle_matrix(axis, turn*t), q.f, q.f, *c); return a, b
    for k, t in enumerate(times):
        light = np.zeros((q.height, q.width)); (a, b), (a0, b0), (a1, b1) = seen(t), seen(t - h), seen(t + h)
        for z in zip(a, b, electrons, a1 - a0, b1 - b0):
            part = model.source_patch(light.shape, z[0], z[1], z[2], q.sigma, z[3:])
            if part is not None:
                light[part[1]:part[1] + part[0].shape[0], part[2]:part[2] + part[0].shape[1]] += part[0]
        images.append(q.counts(q.expose(light, (seed, k)))); rotations.append(axis_angle_matrix(axis, turn*t))
    return images, rotations


def grid(q, step=36, seed=2):
    rng = np.random.default_rng(seed); gx, gy = np.meshgrid(np.arange(24, q.width - 24, step), np.arange(24, q.height - 24, step)); return gx.ravel() + rng.random(gx.size), gy.ravel() + rng.random(gx.size)


def find(q, z):
    return m1.detect_sensor(z.image, np.eye(3), q.f, q.f, q.width/2, q.height/2, z.spot_sigma(q.sigma), q.gain, full_count=z.full_count)


def stacked():
    """Stars stay points in the aligned sum (they trail in the plain one), at the right place, with M1's stated error; no light is lost."""
    q = small(); u, v = grid(q); images, rotations = batch(q, .002, u, v, 9000.); z = stack.add(images, rotations, np.eye(3), q.f, q.width/2, q.height/2, q.top)
    s = find(q, z); a, b = z.true_position(s['u'], s['v']); d = np.hypot(u[:, None] - a, v[:, None] - b); k = d.argmin(1); e = np.r_[a[k] - u, b[k] - v]; pull = math.sqrt(np.mean((e/np.r_[s['sigma_px'][k], s['sigma_px'][k]])**2))
    flux = np.median(s['flux'])*q.gain/(5*9000); plain = m1.detect_sensor(sum(images), np.eye(3), q.f, q.f, q.width/2, q.height/2, q.sigma, q.gain, full_count=z.full_count); t = stack.trails(sum(images), plain, q.sigma, q.gain, z.full_count)
    ok = len(s['u']) == len(u) and d.min(1).max() < .5 and abs(e.mean()) < .02 and .75 < pull < 1.3 and .9 < flux < 1.1 and 3.5 < np.median(t['length_px']) < 5.5
    return ok, f'{len(s["u"])} of {len(u)} stars, mean error {e.mean():.3f} px, {pull:.2f} times the stated one, light {100*flux:.0f} %; without alignment they trail {np.median(t["length_px"]):.1f} px'


def order_and_edges():
    """Same frame twice without motion doubles the counts; a frame that points elsewhere adds only empty sky."""
    q = small(noise=False); u, v = grid(q); images, _ = batch(q, 0, u, v, 9000., frames=2); z = stack.add(images, [np.eye(3)]*2, np.eye(3), q.f, q.width/2, q.height/2, q.top)
    away = stack.add(images, [np.eye(3), axis_angle_matrix(np.array([0., 1, 0]), .5)], np.eye(3), q.f, q.width/2, q.height/2, q.top)
    return np.array_equal(z.image, images[0].astype(int)*2) and z.spread < 1e-12 and np.array_equal(away.image, images[0].astype(int) + int(np.median(images[1]))), f'spread {z.spread:.1e}'


def measured_trails():
    """One bright target at a time: centre, length and direction of the sum of five frames against the motion that was put in.
    Alignment moves whole frames, so the camera's own turn during one exposure smears every fifth of the trail; one fifth of it adds to the trail."""
    q = small(size=(200, 160)); rows = []; turn_px = [m1.project(np.array([[0, 0, 1.]]), axis_angle_matrix(np.array([.3, .9, .3])/math.sqrt(.99), .0011*.02), q.f, q.f, 0, 0)[i][0] for i in (0, 1)]; speed = np.array([0, 30, 60, 120, 240, 600.])
    for k, px_s in enumerate(speed):
        angle = .4 + .45*k; move = (px_s*math.cos(angle), px_s*math.sin(angle)); images, rotations = batch(q, .0011, 101.3, 82.6, 40000., *move, seed=k)
        z = stack.add(images, rotations, np.eye(3), q.f, q.width/2, q.height/2, q.top); t = stack.trails(z.image, find(q, z), q.sigma, q.gain, z.full_count, frames=z); u, v = t['u'], t['v']
        want = move[0]*.1 + turn_px[0]/5, move[1]*.1 + turn_px[1]/5; turn = abs((t['angle_rad'][0] - math.atan2(want[1], want[0]) + math.pi/2) % math.pi - math.pi/2); rows.append((len(t['u']), math.hypot(*want), t['length_px'][0], math.hypot(u[0] - 101.3, v[0] - 82.6), math.degrees(turn) if px_s else 0))
    ok = all(n == 1 and abs(got - want) < .4 and off < .15 and turn < 2 for n, want, got, off, turn in rows)
    return ok, '; '.join(f'{want:.2f} px: {got:.2f}, off {off:.2f}, {turn:.1f} deg' for _, want, got, off, turn in rows)


def splitting():
    """M1 alone cuts some clear streaks into two spots with a wrong centre; od.stack.trails makes one trail of each. M1 itself is unchanged."""
    from tools.score_streaks import one
    out = []
    for case, length, still in (('old', 6, 7.0), ('new', 8, 8.1), ('new_sum', 6, 9.0)):
        x = np.array([r for s in range(1) for r in one((case, length, still, s))[2]]); x = x[x[:, 0] < still - 2.2]; out.append((case, len(x), int((x[:, 1] > 1).sum()), int((x[:, 2] != 1).sum()), float(np.sqrt(np.nanmean(x[:, 3:5]**2))), float(np.sqrt(np.nanmean(x[:, 5:7]**2))), float(np.nanmax(np.abs(x[:, 7])))))
    return all(o[2] > 0 and o[3] == 0 and o[5] < .5*o[4] and o[5] < .12 for o in out), '; '.join(f'{c}: {n} streaks, M1 cuts {a}, joined wrongly {b}, centre {m:.2f} -> {t:.2f} px, worst length {l:.2f} px' for c, n, a, b, m, t, l in out)


def seen_pass(root, bend=0.0, turn=.0011, roll=0.0):
    """The world of turning_camera with the newer camera and two stars, as build_streak_view wants it."""
    from types import SimpleNamespace
    from tools import build_streak_view as view
    s, reader = world(root, turn, bend, roll); s['objects'][0].update(size_m=5.0); f = PROFILES['star_tracker_new']['width']/2/math.tan(math.radians(PROFILES['star_tracker_new']['horizontal_fov_deg']/2))
    stars = np.array([[60/f, -90/f, 1.], [-150/f, 70/f, 1.]]); stars /= np.linalg.norm(stars, axis=1, keepdims=True)
    w = SimpleNamespace(scenario=s, reader=reader, geometry=IdealGeometry(s, reader), observer=np.array([0]), target=np.array([0]), t=np.array([4.0]), seed=0); return view, w, view.Scenes(w, 'star_tracker_new', stars, np.array([4.0, 6.0]), False), turn, f


def added_pictures():
    """Every segment of the sum lies where a calculator puts it, the gaps are dark, stars trail or stay as named, and nothing is drawn."""
    with tempfile.TemporaryDirectory() as tmp:
        view, w, scenes, turn, f = seen_pass(Path(tmp)); images, facts = view.pictures(scenes, 0); w.reader.close(); scenes.scene.reader.close()
    dt = np.array(facts['time_s']) - 4; u = f*np.tan(np.arctan(.0075*dt) - turn*dt) + scenes.sensor.width/2 - facts['origin'][0]; v = np.full(len(dt), scenes.sensor.height/2 - facts['origin'][1]); total = images['fixed'][-1]; worst = 0
    for a, b in zip(u, v):  # centre of the light around the predicted place
        y0, x0 = int(b) - 5, int(a) - 7; part = total[y0:y0 + 11, x0:x0 + 15].astype(float); worst = max(worst, abs((part.sum(0) @ (np.arange(15) + x0 + .5))/part.sum() - a), abs((part.sum(1) @ (np.arange(11) + y0 + .5))/part.sum() - b))
    gaps = max(total[int(b), int((a + c)/2)] for a, c, b in zip(u, u[1:], v)); bright = total.max(); q = scenes.sensor; star = {}
    for kind in ('fixed', 'stars'):
        x = images[kind][-1][:110].sum(0); lit = np.flatnonzero(x > .05*x.max()); star[kind] = lit[-1] - lit[0] + 1  # the bright star is alone in the upper third
    seconds = dt[-1] - dt[0]; single = [x[:110].sum() for x in images['single']]; twinkle = (max(single) - min(single))/np.mean(single); same = np.array_equal(sum(images['single']), total)
    ok = worst < .15 and gaps < .002*bright and abs(star['fixed'] - star['stars'] - turn*seconds*f) < 2 and star['stars'] <= 6 and twinkle < .02 and same and facts['kind'] == 'elongated' and abs(facts['rows'][facts['middle']]['streak_px'] - (.0075 - turn)*.02*f) < .01
    return ok, f'{len(dt)} segments within {worst:.2f} px, gaps {gaps:.0f} of {bright:.0f} e, star {star["fixed"]} px long and {star["stars"]} px aligned (turn {turn*seconds*f:.0f}), star light changes {100*twinkle:.1f} %, sum of the frames {same}'


def one_image(q, sources, seed, stars=()):
    """M1 and the trail step on still sources (u, v, V), of which the first len(stars) are in the star catalogue. Attitude: identity."""
    light = np.zeros((q.height, q.width)); c = q.width/2, q.height/2
    for u, v, mag in (*stars, *sources):
        a, y, x = model.source_patch(light.shape, u, v, float(q.electrons(mag)), q.sigma); light[y:y + a.shape[0], x:x + a.shape[1]] += a
    image = q.counts(q.expose(light, (seed,))); known = {}; rows = None
    if stars:
        z = np.array(stars); flux = q.electrons(z[:, 2])/q.gain; known = dict(stars=m1.directions(z[:, 0], z[:, 1], np.eye(3), q.f, q.f, *c), star_flux=flux); rows = np.c_[z[:, :2], flux]
    s = m1.detect_sensor(image, np.eye(3), q.f, q.f, *c, q.sigma, q.gain, full_count=q.top, **known); return s, stack.trails(image, s, q.sigma, q.gain, q.top, rows)


def neighbours():
    """Still targets close to one another, and one close to a bright listed star, never become a trail; M1's spots stay as they are."""
    rng = np.random.default_rng(7); cases = {}
    for name, bright in (('star_tracker', (4.5, 5.5)), ('star_tracker_new', (5.5, 6.5))):
        q = small(size=(120, 100), name=name); w = 2.35482*math.sqrt(.7**2 + 1/12)
        for apart in (3, 4, 5, 6):
            wrong = lost = 0
            for k in range(20):
                a = rng.uniform(0, 2*math.pi); u, v = 50 + rng.random(2); s, t = one_image(q, [(u, v, bright[0]), (u + apart*math.cos(a), v + apart*math.sin(a), bright[k % 2])], k)
                wrong += bool((t['length_px'] > w).any()); lost += len(t['u']) != (s['kind'] != m1.STAR).sum()
            cases[name, f'{apart} px apart'] = wrong, lost
    q = small(size=(120, 100), name='star_tracker')
    for apart in (4, 5, 6):
        wrong = 0
        for k in range(20):
            a = rng.uniform(0, 2*math.pi); u, v = 50 + rng.random(2); s, t = one_image(q, [(u + apart*math.cos(a), v + apart*math.sin(a), 5.0)], k, stars=[(u, v, 3.0)]); wrong += bool((t['length_px'] > w).any()) or len(t['u']) != (s['kind'] != m1.STAR).sum()
        cases['star_tracker', f'{apart} px from a V 3 star'] = wrong, 0
    return not any(sum(x) for x in cases.values()), '; '.join(f'{n[13:] or "old"} {c}: {a} trails, {b} spots lost of 20' for (n, c), (a, b) in cases.items())


def beside_a_trail():
    """A clear trail with a still target 1 magnitude dimmer beside it or ahead of it: wherever M1 has a spot on both, both stay. Lone trails are still joined."""
    out, ok = [], True
    for name, bright in (('star_tracker', 3.5), ('star_tracker_new', 5.0)):
        q = small(size=(120, 100), name=name); c = q.width/2, q.height/2
        for length, apart in ((6, 3), (10, 4), (10, 5), (16, 5)):
            both = lost = 0
            for k in range(24):
                rng = np.random.default_rng([k, length, apart]); a = rng.uniform(0, math.pi); u, v = 55 + rng.random(2); along, across = (0, apart) if k % 2 else (length/2 + apart, 0); x, y = u + along*math.cos(a) - across*math.sin(a), v + along*math.sin(a) + across*math.cos(a); light = np.zeros((q.height, q.width))
                for z in ((u, v, float(q.electrons(bright)), q.sigma, (length*math.cos(a), length*math.sin(a))), (x, y, float(q.electrons(bright + 1)), q.sigma)):
                    part, j, i = model.source_patch(light.shape, *z); light[j:j + part.shape[0], i:i + part.shape[1]] += part
                image = q.counts(q.expose(light, (k,))); s = m1.detect_sensor(image, np.eye(3), q.f, q.f, *c, q.sigma, q.gain, full_count=q.top); own = np.hypot(s['u'] - x, s['v'] - y) < 1; p, r = s['u'] - u, s['v'] - v
                on = np.hypot(np.maximum(np.abs(p*math.cos(a) + r*math.sin(a)) - length/2, 0), r*math.cos(a) - p*math.sin(a)) < 1
                if own.any() and (on & ~own).any():
                    t = stack.trails(image, s, q.sigma, q.gain, q.top); both += 1; lost += len(t['u']) < 2 or not (np.hypot(t['u'] - x, t['v'] - y) < 1.2).any()
            ok &= both >= 5 and lost == 0; out.append(f'{name[13:] or "old"} {length} px, {apart} px apart: {lost} of {both} lost')
    q = small(size=(140, 120)); c = q.width/2, q.height/2; both = lost = 0  # the same in a sum of five frames, where the whole-pixel shifts leave bumps
    for k in range(24):
        rng = np.random.default_rng([k, 10, 5]); a = rng.uniform(0, math.pi); u, v = 65 + rng.random(), 60 + rng.random(); along, across = (0, 5) if k % 2 else (10, 0); x, y = u + along*math.cos(a) - across*math.sin(a), v + along*math.sin(a) + across*math.cos(a); e = float(q.electrons(6.0))
        images, rotations = batch(q, .0011, [u, x], [v, y], [e, e*10**-.4], [100*math.cos(a), 0], [100*math.sin(a), 0], seed=k); z = stack.add(images, rotations, np.eye(3), q.f, *c, q.top); s = find(q, z); pu, pv = z.true_position(s['u'], s['v']); own = np.hypot(pu - x, pv - y) < 1.2; p, r = pu - u, pv - v
        if own.any() and ((np.hypot(np.maximum(np.abs(p*math.cos(a) + r*math.sin(a)) - 5, 0), r*math.cos(a) - p*math.sin(a)) < 1.2) & ~own).any():
            t = stack.trails(z.image, s, q.sigma, q.gain, z.full_count, frames=z); both += 1; lost += len(t['u']) < 2 or not (np.hypot(t['u'] - x, t['v'] - y) < 1.5).any()
    ok &= both >= 5 and lost == 0; out.append(f'sum of five, 10 px, 5 px apart: {lost} of {both} lost')
    return ok, '; '.join(out)


def cut_by_the_border():
    """A trail that goes on outside the image is said to be cut and gets no length, direction or error; one well inside is measured as before."""
    q = small(size=(120, 100)); c = q.width/2, q.height/2; count = dict(cut=0, inside=0); ok = True
    for length in (12, 24):
        for side in range(4):
            for k in range(6):
                rng = np.random.default_rng([k, length, side]); tilt = rng.uniform(-.5, .5)
                for where, depth in (('cut', 3), ('inside', length/2 + 6)):
                    u, v, a = ((depth, 50, tilt), (q.width - depth, 50, tilt), (60, depth, tilt + math.pi/2), (60, q.height - depth, tilt + math.pi/2))[side]; u, v = u + rng.random() - .5, v + rng.random() - .5
                    light = np.zeros((q.height, q.width)); part, j, i = model.source_patch(light.shape, u, v, float(q.electrons(4.5)), q.sigma, (length*math.cos(a), length*math.sin(a))); light[j:j + part.shape[0], i:i + part.shape[1]] += part
                    image = q.counts(q.expose(light, (k,))); s = m1.detect_sensor(image, np.eye(3), q.f, q.f, *c, q.sigma, q.gain, full_count=q.top); t = stack.trails(image, s, q.sigma, q.gain, q.top); told = bool(t['cut'].any()); values = np.array([t[n][0] for n in ('length_px', 'angle_rad', 'sigma_u', 'sigma_v', 'length_sigma', 'angle_sigma')])
                    good = told and np.isnan(values).all() if where == 'cut' else not told and abs(values[0] - length) < 1 and math.hypot(t['u'][0] - u, t['v'][0] - v) < .5
                    ok &= len(t['u']) == 1 and good; count[where] += good
    images, rotations = batch(q, .0011, 60., 3., 20000., 200., 0.); z = stack.add(images, rotations, np.eye(3), q.f, *c, q.top); t = stack.trails(z.image, find(q, z), q.sigma, q.gain, z.full_count, frames=z)
    ok &= .5 < z.border < 3 and bool(t['cut'].all()) and len(t['u']) == 1; return ok, f'{count["cut"]} of 48 cut ones told, {count["inside"]} of 48 inside ones measured; sum: {z.border:.1f} px of the border not in every frame, told {t["cut"].tolist()}'


def direction_counts():
    """compare_streak_geometry.py must notice a wrong direction although the length is right."""
    from tools.compare_streak_geometry import LIMIT_PX, difference
    du, dv = np.array([3., .4, 0]), np.array([4., .3, 0]); start = np.array([10., 20, 30]), np.array([5., 6, 7]); end = start[0] + du, start[1] + dv
    got = difference(du, dv, start, end), difference(du, -dv, start, end), difference(-du, -dv, start, end), difference(du*1.2, dv*1.2, start, end), difference(np.r_[du[:2], np.nan], dv, start, end)
    return got[0] < 1e-9 and min(got[1:]) > LIMIT_PX and abs(got[1] - 8) < 1e-9, f'right {got[0]:.1e}, mirrored {got[1]:.1f}, reversed {got[2]:.1f}, too long {got[3]:.1f}, not a number {got[4]}'


def page_numbers():
    """Length and bow of the whole path and the step between frames, as the page prints them, for both ways of adding: worked out here from the motion alone."""
    import re
    from stage import streaks as stage
    from adapter.provenance import sha256_file
    out, ok, bend = [], True, 250.0
    for turn, roll in ((.0011, 0.0), (0.0, .02)):  # the first changes the length between the two ways, the second the bow
        with tempfile.TemporaryDirectory() as tmp:
            view, w, scenes, _, f = seen_pass(Path(tmp), bend, turn, roll); images, facts = view.pictures(scenes, 0); w.reader.close(); scenes.scene.reader.close(); (Path(tmp)/'scenario.json').write_text('{}', encoding='utf-8')
            case = dict(facts, camera='star_tracker_new', case='typical', images={k: ['']*len(x) for k, x in images.items()}); (Path(tmp)/'streaks.json').write_text(json.dumps(dict(schema=stage.SCHEMA, scenario_sha256=sha256_file(Path(tmp)/'scenario.json'), width=4, height=3, cases=[case])), encoding='utf-8')
            text = stage.load(tmp, Path(tmp)/'scenario.json')['cases'][0]; text, verdict = text['bow'], text['verdict']
        hand, steps = {}, {}
        for mode, moving in (('fixed', 1), ('stars', 0)):
            p = []
            for t in np.array(facts['time_s']) - 4:
                x, y, z = 7500*t, bend*t*t/2, 1e6; c, s = math.cos(turn*t*moving), math.sin(turn*t*moving); x, z = x*c - z*s, x*s + z*c; c, s = math.cos(roll*t*moving), math.sin(roll*t*moving); x, y = x*c + y*s, y*c - x*s; p.append((f*x/z, f*y/z))
            (a, b), (c, d) = p[0], p[-1]; length = math.hypot(c - a, d - b); bow = max(abs((u - a)*(d - b) - (v - b)*(c - a)) for u, v in p)/length; hand[mode] = length, bow; got = [float(n) for n in re.findall(r'[0-9.]+', text[mode])]
            step = sum(math.dist(a, b) for a, b in zip(p, p[1:]))/(len(p) - 1); said = float(re.search(r'相距 ([0-9.]+)', verdict[mode])[1]); steps[mode] = step; ok &= abs(said - step) < max(.006*step, .02)
            ok &= abs(got[0] - length) < max(.006*length, .5) and abs(got[1] - bow) < max(.01, .02*bow); out.append(f'{mode}: page {got[0]:g} and {got[1]:g}, by hand {length:.1f} and {bow:.2f} px, step {said:g}, by hand {step:.2f}')
        ok &= not turn or abs(steps['fixed'] - steps['stars']) > .5
        ok &= abs(hand['fixed'][0] - hand['stars'][0]) > 20 if turn else abs(hand['fixed'][1] - hand['stars'][1]) > 1
    return ok, '; '.join(out)


def page_data():
    """The page gets the pictures only for its own world, and says in words what is added up, exposure, range and speed."""
    import base64
    from stage import streaks as stage
    from adapter.provenance import sha256_file
    dot = base64.b64encode(b'x').decode(); case = dict(camera='star_tracker_new', case='line', frames=2, exposure_s=.02, period_s=.1, spot_width_px=1.78, step_px=20, path_px=20, bow_fixed_px=.1, bow_stars_px=2, kind='line', images=dict(single=[dot]*2, fixed=[dot]*2, stars=[dot]*2), paths=dict(fixed=[[1, 2]]*2, stars=[[1, 2]]*2),
                                                       rows=[dict(range_km=345.6, speed_km_s=9, across_km_s=7.25, streak_px=5)]*2)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp); (tmp/'scenario.json').write_text('{}', encoding='utf-8'); (tmp/'other.json').write_text('[]', encoding='utf-8'); text = dict(schema=stage.SCHEMA, scenario_sha256=sha256_file(tmp/'scenario.json'), width=4, height=3, cases=[case]); (tmp/'streaks.json').write_text(json.dumps(text), encoding='utf-8')
        x = stage.load(tmp, tmp/'scenario.json'); refused = False
        try:
            stage.load(tmp, tmp/'other.json')
        except ValueError:
            refused = True
    c = x['cases'][0]; html = (ROOT/'stage/page.html').read_text(encoding='utf-8'); section = html[html.index('<section id="streaks"'):]; section = section[:section.index('</section>')]
    says = '不是一張照片' in c['sum'] and '0.1 秒' in c['sum'] and '20 毫秒' in c['single'] and '共 2 幀' in c['progress'][1][1] and '346 公里' in c['rows'][0] and '7.25 公里' in c['rows'][0] and '假設' in c['assumed'] and '正確位置' in x['note'] and '直線' in c['bow']['fixed'] and '彎曲' in c['bow']['stars']
    import re
    empty = not re.search(r'>[^<]*[0-9][^<]*<', section); return refused and says and empty, f'other world refused {refused}, words {says}, no number in the page itself {empty}'


def main():
    for name, fn in dict(by_calculator=by_calculator, turning_camera=turning_camera, appearance=appearance, lost_light=lost_light, curvature=curvature, stack_still_refused=refusal,
                         stack_of_frames=stacked, stack_edges=order_and_edges, trails=measured_trails, clear_streaks=splitting, close_neighbours=neighbours, target_beside_a_trail=beside_a_trail, cut_by_the_border=cut_by_the_border, direction_counts=direction_counts, page_numbers=page_numbers,
                         added_pictures=added_pictures, page_data=page_data).items():
        check(name, fn)
    print('FAIL ' + ', '.join(FAILED) if FAILED else 'PASS streaks'); return 1 if FAILED else 0


if __name__ == '__main__':
    sys.exit(main())
