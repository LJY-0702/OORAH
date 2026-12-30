"""Star-tracker camera profiles, brightness limit and camera mounting (pure tier: synthetic, numpy only, seconds).

The limit and the centroid errors here are those of M1 on this camera model, not of a real star tracker.
"""
import copy
import json
import math
from pathlib import Path
import sys
import tempfile

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapter import sensor_model as model, sensor_scene  # noqa: E402
from blocks.ideal_geometry import IdealGeometry  # noqa: E402
from blocks.trajectory_reader import write_trajectory  # noqa: E402
from od import m1, scoring  # noqa: E402

PROFILES = {p.stem: json.loads(p.read_text(encoding='utf-8')) for p in (ROOT/'contracts/camera-profiles').glob('*.json')}
CORE = ('width', 'height', 'horizontal_fov_deg', 'exposure_s', 'aperture_m', 'limiting_mag', 'sun_exclusion_deg')
FAILED = []


def check(name, fn):
    try:
        ok, detail = fn()
    except Exception as error:  # a missing feature is a failed check, not a crash
        ok, detail = False, f'{type(error).__name__}: {error}'
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}", flush=True)
    if not ok:
        FAILED.append(name)


def camera(name, **change):
    p = PROFILES[name]
    return dict(projection='pinhole', profile=name, body_from_camera=dict(translation_m=[0, 0, 0], quaternion_xyzw=[0, 0, 0, 1]),
                pointing=dict(mode='body_fixed'), **{**{k: p[k] for k in CORE if k in p}, **change})


def refused(fn, *a):
    try:
        fn(*a)
    except ValueError:
        return True
    return False


def published():
    """Every published number of table 1 and section 2.1.1; field and central sampling must both hold after rounding."""
    want = dict(star_tracker=dict(fov=17, arcsec=49, megapixel=1.2, pixel_um=3.75, aperture_m=.0133, exposure_s=.01, fps=10, limiting_mag=7),
                star_tracker_new=dict(fov=4, arcsec=9.3, megapixel=2.0, pixel_um=4.5, aperture_m=.06, exposure_s=.02, limiting_mag=9)); bad = []
    for name, w in want.items():
        p = PROFILES[name]; sampling = math.degrees(math.atan(2*math.tan(math.radians(p['horizontal_fov_deg']/2))/p['width']))*3600
        if round(p['horizontal_fov_deg']) != w['fov'] or abs(sampling - w['arcsec']) > .01 or round(p['width']*p['height']/1e6, 1) != w['megapixel']:
            bad.append((name, p['horizontal_fov_deg'], sampling))
        bad += [(name, k) for k in w if k in p and p[k] != w[k]]
        bad += [(name, k, 'not labelled as an assumption') for k in ('width', 'height', 'distortion') if 'assum' not in p['labels'][k]]
    stack = PROFILES['star_tracker_new']['frame_stack']['frames'] == 5
    t = PROFILES['star_tracker_terma']; terma = [t[k] for k in ('horizontal_fov_deg', 'width', 'height', 'exposure_s', 'fps', 'aperture_m')] == [20, 1024, 1024, .1, 10, .026]
    schema = json.loads((ROOT/'contracts/schemas/scenario-1.schema.json').read_text(encoding='utf-8'))
    known = set(schema['properties']['observers']['items']['properties']['camera']['properties']['profile']['enum']) == set(PROFILES) and all(k == p['profile'] for k, p in PROFILES.items())
    return not bad and stack and terma and known, f'{bad}; stack kept apart: {stack}; Terma unchanged: {terma}; schema lists every profile: {known}'


def settings():
    """Sensor values come from the profile, the run configuration wins, and a mismatch or a frame stack is refused."""
    q = model.Sensor(camera('star_tracker')); over = model.Sensor(camera('star_tracker'), dict(read_noise_e=6.6)); plain = {k: v for k, v in camera('star_tracker').items() if k != 'profile'}
    ok = [all(q.settings[k] == v for k, v in PROFILES['star_tracker']['sensor'].items()), over.read_e == 6.6 and over.gain == q.gain, q.top == 4095,
          model.Sensor(plain).settings == model.settings(), model.Sensor(camera('wide')).settings == model.settings(),
          refused(model.Sensor, camera('star_tracker', aperture_m=.05)), refused(model.Sensor, camera('star_tracker_new'))]
    return all(ok), str(ok)


def field(q, mags, seed, streak=(0.0, 0.0)):
    """One frame of point sources on a loose grid: (image, u, v, V)."""
    rng = np.random.default_rng(seed); gx, gy = np.meshgrid(np.arange(20, q.width - 20, 32), np.arange(20, q.height - 20, 32)); n = gx.size
    u, v, mag = gx.ravel() + rng.uniform(0, 1, n), gy.ravel() + rng.uniform(0, 1, n), rng.uniform(*mags, n); light = np.zeros((q.height, q.width))
    model.add_points(light, u, v, q.electrons(mag), q.sigma, np.full(n, streak[0]), np.full(n, streak[1]))
    return q.counts(q.expose(light, (seed,))), u, v, mag


def match(q, image, u, v):
    from tools.score_m1_sensor import spots_of
    s = spots_of(q, image, np.eye(3))
    d = np.hypot(u[:, None] - s['u'], v[:, None] - s['v']); k = d.argmin(1); hit = d.min(1) < 1.5
    return hit, np.stack([s['u'][k] - u, s['v'][k] - v], 1), len(s['u']) - hit.sum(), s['sigma_px'][k]


def limit():
    """Half of the sources are found within half a magnitude of the published limit, on the full non-square image."""
    q = model.Sensor(camera('star_tracker')); image, u, v, mag = field(q, (5.5, 8.5), 1); hit, _, extra, _ = match(q, image, u, v)
    edges = np.arange(5.5, 8.51, .25); share = np.array([hit[(mag >= a) & (mag < a + .25)].mean() for a in edges[:-1]]); k = int(np.argmax(share < .5))
    m50 = edges[k - 1] + .125 + .25*(share[k - 1] - .5)/(share[k - 1] - share[k]); bright = hit[mag < 6].mean()
    return image.shape == (960, 1280) and abs(m50 - PROFILES['star_tracker']['limiting_mag']) < .5 and bright == 1 and extra <= 3, f'50 % at V {m50:.2f}, V < 6: {100*bright:.0f} %, false alarms {extra}'


def centroid():
    """Clean and noisy per-axis error of sources with V 3 to 6, moving 0.1 px during the exposure; M1 must state its noisy error rightly."""
    out = []
    for noise in (False, True):
        q = model.Sensor(camera('star_tracker'), dict(noise=noise)); image, u, v, _ = field(q, (3, 6), 2, (.08, .06)); hit, e, extra, sigma = match(q, image, u, v)
        out.append((float(np.sqrt((e[hit]**2).mean()))*math.degrees(1/q.f)*3600, hit.mean(), extra, float(np.sqrt(((e[hit]/sigma[hit][:, None])**2).mean()))))
    return out[0][0] < 2 and out[1][0] < 10 and .8 < out[1][3] < 1.2 and all(o[1] == 1 and o[2] <= 3 for o in out), f'clean {out[0][0]:.2f}", noisy {out[1][0]:.2f}" RMS per axis, {out[1][3]:.2f} times the stated error'


def small_world(root, limits=(7, None)):
    """Two observers behind one another look at two targets of different size; circular orbits are not needed for 4 s."""
    cams = [camera('star_tracker') for _ in limits]
    for c, x in zip(cams, limits):
        c.pop('limiting_mag'); c.pop('sun_exclusion_deg'); c.update({} if x is None else dict(limiting_mag=x))
    now = np.zeros((6, 6)); now[:, :3] = [(7e6, -3e4, 1e6), (7e6, 3e4, 1e6), (7e6, 0, 0), (7e6, 0, -1e4), (1.5e11, 0, 0), (0, 3.8e8, 0)]
    write_trajectory(root/'trajectory.bin', np.repeat(now[None], 3, 0), 2.0, 4.0)
    s = dict(fps=10, seed=0, objects=[dict(instance_id=5, size_m=8.0, albedo=.2, initial_state={}), dict(instance_id=6, size_m=.5, albedo=.2, initial_state={})],
             observers=[dict(initial_state=dict(quaternion_body_to_world_xyzw=[0, 0, 0, 1], angular_velocity_body_rad_s=[0, 0, 0]), camera=c) for c in cams])
    (root/'scenario.json').write_text(json.dumps(s), encoding='utf-8'); return s


def brightness():
    """A camera with a limit does not see the faint target, one without does, and none sees anything with the Sun (90 deg off)
    inside its exclusion angle; the scorer counts the same frames even on unfiltered rows."""
    from tools.run_ideal_measurements import run
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp); s = small_world(tmp); run(tmp/'scenario.json', tmp/'trajectory.bin', tmp/'a', 4); seen = set()
        for t in (tmp/'a/ideal').glob('truth-*.npz'):
            with np.load(t) as a, np.load(t.with_name(t.name.replace('truth', 'l1'))) as b:
                seen |= set(zip(b['observer'].tolist(), a['instance_id'].tolist())); mags = {int(i): round(float(m), 2) for i, m in zip(a['instance_id'], a['apparent_mag'])}
        s['observers'][1]['camera']['limiting_mag'] = 7; (tmp/'limited.json').write_text(json.dumps(s), encoding='utf-8')
        s['observers'][0]['camera']['sun_exclusion_deg'] = 89; s['observers'][1]['camera']['sun_exclusion_deg'] = 91; (tmp/'sun.json').write_text(json.dumps(s), encoding='utf-8')
        ideal_sun = run(tmp/'sun.json', tmp/'trajectory.bin', tmp/'b', 4)['visible_rows']
        counts = [dict(scoring.Truth(tmp/'a/ideal', tmp/name, tmp/'trajectory.bin').sightings(0, 40)) for name in ('scenario.json', 'limited.json', 'sun.json')]
    return seen == {(0, 5), (1, 5), (1, 6)} and counts == [{5: 2, 6: 1}, {5: 2}, {5: 1}] and ideal_sun == 40, f'V {mags}, seen {sorted(seen)}, sightings {counts}, rows with the Sun rule {ideal_sun}'


def mounting():
    """Tilt and azimuth from the finished quaternions by plain geometry, also a quarter orbit later."""
    from dynamics.observer_mounting import mount
    base = json.loads((ROOT/'scenarios/stargaze-gmat-50-10.json').read_text(encoding='utf-8'))['observers']; got = mount(base, dict(tilt_deg=[0, 5], azimuth_step_deg=137.508)); worst = 0.0
    from blocks.ideal_geometry import Cameras
    cams = Cameras([dict(o, camera=dict(o['camera'])) for o in got]); quarter = math.pi/2/cams.rate[0]
    for i, o in enumerate(got):
        r, v = (np.array(o['initial_state'][k]) for k in ('position_m', 'velocity_m_s')); a, b = r/np.linalg.norm(r), v/np.linalg.norm(v)
        for t, up, ahead in ((0.0, a, b), (quarter, b, -a)):
            c = cams.pose(np.array([t]), np.array([i]))[0][0]; z, y = c[:, 2], c[:, 1]; east = np.cross(up, ahead)
            tilt, az = math.degrees(math.asin(z @ up)), math.degrees(math.atan2(z @ east, z @ ahead))
            # orbit normal = position x velocity = up x ahead
            worst = max(worst, abs(tilt - 5*(i % 2)), abs((az - i*137.508 + 180) % 360 - 180), 0 if y @ up < -.99 else 90)
    return worst < 1e-3 and got[0]['initial_state'] == base[0]['initial_state'] and base == json.loads((ROOT/'scenarios/stargaze-gmat-50-10.json').read_text(encoding='utf-8'))['observers'], f'largest error {worst:.1e} deg over 50 cameras at two times'


def compose():
    """A frame of the sensor scene with this camera: 1280 x 960, 12 bit, exposure and frame time from the scenario."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp); s = small_world(tmp); q = model.Sensor(s['observers'][0]['camera'], dict(mesh_calibration=None)); s2 = copy.deepcopy(s)
        scene = sensor_scene.SensorScene(s2, tmp/'trajectory.bin', dict(settings=q.settings, mesh_sphere_albedo={}), np.zeros((0, 3)), np.zeros(0))
        out = scene.compose(dict(observer_index=scene.geo.N, world_frame_index=10, sun_intensity=5.0, planes=[]), []); t = next(t for t in out['records'] if t['instance_id'] == 5)
        ok = out['counts'].shape == (960, 1280) and out['counts'].max() <= 4095 and abs(t['u'] - 640) < 1 and abs(t['v'] - 480 + 3e4/1e6*q.f) < 1 and scene.half == .005; scene.reader.close()
    return ok, f"target at ({t['u']:.1f}, {t['v']:.1f}), V {t['mag']:.2f}"


def wide_image():
    """Which targets a non-square camera sees and at which pixel, worked out here from the angles alone."""
    from tools.build_designed_world import MemoryTrajectory
    c = camera('star_tracker'); f = c['width']/2/math.tan(math.radians(c['horizontal_fov_deg']/2)); offsets = [(0, 0), (600, 0), (-600, 0), (0, 450), (0, -450), (600, -450), (700, 0), (-700, 0), (0, 500), (0, -500)]
    now = np.zeros((len(offsets) + 3, 6)); now[:len(offsets), :3] = [(7e6 + a/f*1e6, b/f*1e6, 1e6) for a, b in offsets]; now[len(offsets):, :3] = [(7e6, 0, 0), (1.5e11, 0, 0), (0, 3.8e8, 0)]
    s = dict(fps=10, objects=[dict(instance_id=i) for i in range(len(offsets))], observers=[dict(initial_state=dict(quaternion_body_to_world_xyzw=[0, 0, 0, 1], angular_velocity_body_rad_s=[0, 0, 0]), camera=c)])
    x = IdealGeometry(s, MemoryTrajectory(np.repeat(now[None], 3, 0), 2.0)).evaluate(0, 1, 10); k = x['frame'] == 0; got = dict(zip(x['instance_id'][k].tolist(), zip(x['u_px'][k], x['v_px'][k])))
    want = {i: (640 + a, 480 + b) for i, (a, b) in enumerate(offsets) if abs(a) < 640 and abs(b) < 480}
    return got.keys() == want.keys() and all(np.allclose(got[i], want[i], atol=1e-6) for i in want), f'seen {sorted(got)}, expected {sorted(want)}'


def fitted_noise():
    """4.0 electrons is below what the sensor class has at this low gain, so the profile must call it a fitted effective value."""
    p = PROFILES['star_tracker']; label = p['labels']['read_noise_e']
    return 'fitted effective value' in label and 'published range' not in label, label


def main():
    for name, fn in dict(published_values=published, sensor_settings=settings, limiting_magnitude=limit, centroid=centroid, brightness_limit=brightness,
                         camera_mounting=mounting, non_square_frame=compose, non_square_geometry=wide_image, read_noise_label=fitted_noise).items():
        check(name, fn)
    print('FAIL ' + ', '.join(FAILED) if FAILED else 'PASS star tracker'); return 1 if FAILED else 0


if __name__ == '__main__':
    sys.exit(main())
