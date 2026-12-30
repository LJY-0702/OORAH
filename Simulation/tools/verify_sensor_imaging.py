"""V2-13 checks of the production sensor mode (numpy only, synthetic world, no Unreal, no git-ignored files, seconds).

Covers adapter/sensor_model.py and adapter/sensor_scene.py: photometry, sub-pixel placement, resolved bodies, hand-over,
Earth and Moon occlusion, the packet format, noise statistics, and that the mode leaves version 1 settings alone.
"""
import json
import math
from pathlib import Path
import sys
import tempfile
import time
import tracemalloc
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapter import consumer_worker, sensor_model as model, sensor_scene as scene  # noqa: E402
from adapter.consumer_worker import process_packet  # noqa: E402
from od.m1 import TARGET  # noqa: E402
from blocks.trajectory_reader import write_trajectory  # noqa: E402
from tools.run_config import DEFAULT_CONFIG, load_run_config  # noqa: E402

FAILED = []
CAMERA = dict(projection='pinhole', width=256, height=256, horizontal_fov_deg=8.0, exposure_s=0.0333, aperture_m=0.05,
              body_from_camera=dict(translation_m=[0, 0, 0], quaternion_xyzw=[0, 0, 0, 1]), pointing=dict(mode='body_fixed'))
CLEAN = dict(noise=False, mesh_calibration=None)


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}")
    if not ok:
        FAILED.append(name)


def ball_light(q, diameter, albedo, sun):
    """Electrons of a diffuse sphere this many pixels wide."""
    a = math.acos(-sun[2]); return albedo/math.pi*diameter**2/4*2/3*(math.sin(a) + (math.pi - a)*math.cos(a))*q.sun_e/q.f**2


def moments(image):
    total = image.sum(); yy, xx = np.indices(image.shape) + 0.5
    return (total, (image*xx).sum()/total, (image*yy).sum()/total) if total > 0 else (0.0, math.inf, math.inf)


def reference(size, u, v, electrons, sigma, diameter, sun, sub=48):
    """Independent brute force: diffuse sphere on a fine grid, blurred numerically, then binned to pixels."""
    c = (np.arange(size*sub) + .5)/sub; x = (c[None, :] - u)/(diameter/2); y = (c[:, None] - v)/(diameter/2); rr = x*x + y*y
    light = np.where(rr < 1, np.maximum(0, x*sun[0] + y*sun[1] - np.sqrt(np.maximum(0, 1 - rr))*sun[2]), 0)
    k = np.arange(-int(6*sigma*sub), int(6*sigma*sub) + 1)/sub; g = np.exp(-k*k/(2*sigma*sigma)); g /= g.sum()
    for axis in (0, 1):
        light = np.apply_along_axis(lambda a: np.convolve(a, g, 'same'), axis, light)
    out = light.reshape(size, sub, size, sub).sum((1, 3))
    return out*electrons/out.sum()


def world(folder, targets, moon=(0.0, 3.8e8, 0.0), sun=(1.5e11, 0.0, 0.0), observer=(7.0e6, 0.0, 0.0), stars=(), vmag=(), overrides=None, velocity=None, other=None):
    """One observer that looks along +Z (world), image right = +X, image down = +Y; targets: (offset m, size m, albedo)."""
    n = len(targets); now = np.zeros((n + 3, 6)); now[:, :3] = [np.add(observer, t[0]) for t in targets] + [observer, sun, moon]
    if other is not None:  # a second observer satellite, this far from the first
        now = np.insert(now, n + 1, [*np.add(observer, other), 0, 0, 0], 0)
    if velocity is not None:
        now[:n, 3:] = velocity
    states = np.stack([now + np.c_[now[:, 3:]*k, np.zeros((len(now), 3))] for k in (0.0, 1.0, 2.0)])
    write_trajectory(folder/'trajectory.bin', states, 1.0, 2.0)
    still = dict(quaternion_body_to_world_xyzw=[0, 0, 0, 1], angular_velocity_body_rad_s=[0, 0, 0])
    s = dict(fps=30, objects=[dict(instance_id=100 + i, model_id='ball', size_m=t[1], albedo=t[2]) for i, t in enumerate(targets)],
             observers=[dict(observer_id=k, initial_state=still, camera=CAMERA) for k in 'ab'[:len(now) - n - 2]])
    q = model.Sensor(CAMERA, dict(CLEAN, **(overrides or {})))
    return scene.SensorScene(s, folder/'trajectory.bin', dict(settings=q.settings, mesh_sphere_albedo={}), np.reshape(stars, (-1, 3)), np.asarray(vmag, float))


def ball_tile(q, u, v, distance, size, albedo, sun, label, samples=256, span=16, intensity=5.0):
    """What Unreal would return for a diffuse sphere: scene value = albedo/pi * intensity * cos(incidence)."""
    x0, y0 = math.floor(u) - span//2, math.floor(v) - span//2; at = (np.arange(samples) + .5)*span/samples
    x = (x0 + at[None, :] - u)/(size/distance*q.f/2); y = (y0 + at[:, None] - v)/(size/distance*q.f/2); rr = x*x + y*y
    value = np.where(rr < 1, np.maximum(0, x*sun[0] + y*sun[1] - np.sqrt(np.maximum(0, 1 - rr))*sun[2]), 0)*albedo/math.pi*intensity
    head = dict(width=samples, height=samples, label=label, x0=x0, y0=y0, size=span)
    colour = np.repeat(value[..., None], 4, 2).astype('<f2')
    return [dict(head, kind='tile_rgba16f'), dict(head, kind='tile_label_u16')], colour.tobytes() + np.where(rr < 1, label, 0).astype('<u2').tobytes()


def fast_passes(q):
    """A 1 m target at 10 km/s crosses the image during one exposure: accuracy, memory and time stay bounded."""
    sun = (0.8, 0.1, -0.59); shape = (1024, 1024); focal = 512/math.tan(math.radians(15)); worst = [0.0]*5
    for km, angle in ((20, 0.0), (5, 0.6), (3, 1.1), (0.5, 0.3)):
        d = focal/(1000*km); length = 1e4*0.0333/(1000*km)*focal; streak = (length*math.cos(angle), length*math.sin(angle)); u, v = 500.3, 520.7
        n = 64; c = (np.arange(n) + .5)/n - .5; x, y = np.meshgrid(2*c, 2*c); rr = x*x + y*y
        tile = np.where(rr < 1, np.maximum(0, x*sun[0] + y*sun[1] - np.sqrt(np.maximum(0, 1 - rr))*sun[2]), 0); tile *= 1e6/tile.sum()
        for kind in ('point', 'mesh'):
            tracemalloc.start(); t = time.perf_counter()
            part = model.source_patch(shape, u, v, 1e6, q.sigma, streak, d, sun) if kind == 'point' else model.tile_patch(shape, tile, u - d/2, v - d/2, d/n, q.sigma, streak)
            worst[0] = max(worst[0], time.perf_counter() - t); worst[1] = max(worst[1], tracemalloc.get_traced_memory()[1]/2**20); tracemalloc.stop()
            if worst[1] > 400:
                return worst, f'{kind} at {km} km'
            got = np.zeros(shape); scene.SensorScene._add(got, part); half = math.ceil(d/2 + 5*q.sigma) + 1; steps = math.ceil(length/0.2); want = np.zeros(shape)
            for k in (np.arange(steps) + .5)/steps - .5:  # reference: one small patch after another
                cu, cv = u + k*streak[0], v + k*streak[1]; x0, y0 = math.floor(cu) - half, math.floor(cv) - half; end = 2*half + 1
                if x0 >= 0 and y0 >= 0 and x0 + end <= 1024 and y0 + end <= 1024:
                    want[y0:y0 + end, x0:x0 + end] += model._weights(cv + c*d, y0, y0 + end, q.sigma).T @ tile @ model._weights(cu + c*d, x0, x0 + end, q.sigma)/steps
            a = 2*half + 2; g, w = got[a:-a, a:-a], want[a:-a, a:-a]; p, r = moments(g), moments(w)
            worst[2:] = [max(worst[2], abs(p[0]/r[0] - 1)), max(worst[3], abs(p[1] - r[1]), abs(p[2] - r[2])), max(worst[4], np.abs(g - w).max()/w.max())]
    return worst, 'all cases'


def storage_and_prepared(tmp):
    """Disk estimates count every stored folder; a prepared world cannot silently lose sensor mode."""
    from replay import event_recorder
    ev = tmp/'store/event'
    for name, size in dict(rgb=10, instance=20, sensor=3000, unoccluded=500).items():
        (ev/name).mkdir(parents=True); (ev/name/'000000.png').write_bytes(b'x'*size)
    (ev/'labels.jsonl').write_bytes(b'x'*7); got = getattr(event_recorder, 'm1_event_bytes', lambda folder: 0)(ev)
    used = all('m1_event_bytes' in (ROOT/'tools'/name).read_text(encoding='utf-8') for name in ('summarize_run.py', 'project_storage.py'))
    check('storage_counts_sensor', got == 3037 and used, f'{got} bytes of 3037; used by both tools: {used}')
    native = tmp/'prepared'; native.mkdir(); q = model.Sensor(CAMERA, dict(aperture_m=0.1)); results = []

    def refused(wanted):
        try:
            scene.check_prepared(native, wanted); return False
        except ValueError:
            return True
    if hasattr(scene, 'check_prepared'):
        (native/'world.json').write_text('{}', encoding='utf-8'); results += [refused(dict(enabled=True)), not refused(None), not refused(dict(enabled=False))]
        (native/'world.json').write_text('{"sensor": {}}', encoding='utf-8'); results.append(refused(dict(enabled=True, aperture_m=0.1)))
        (native/'sensor.json').write_text(json.dumps(dict(settings=q.settings)), encoding='utf-8'); (native/'sensor-stars.npz').write_bytes(b'')
        results += [not refused(dict(enabled=True, aperture_m=0.1)), refused(dict(enabled=True, aperture_m=0.05)), refused(None)]
    launcher = (ROOT/'tools/Start-AutonomousWorld.ps1').read_text(encoding='utf-8'); copied = all(n in launcher for n in ('sensor.json', 'sensor-stars.npz'))
    check('prepared_world', len(results) == 7 and all(results) and copied, f'{results}, launcher copies the sensor files: {copied}')


def matching():
    """One detection scores one target; every other detection near it is a false alarm."""
    from tools.score_m1_sensor import compare

    def spots(*uv):
        return dict(u=np.array([a for a, _ in uv]), v=np.array([b for _, b in uv]), kind=np.full(len(uv), TARGET), sigma_px=np.full(len(uv), .1))

    def hits(found, *uv):
        rows, extra = compare(spots(*found), [(k, a, b, 5.0, 1e3, 0.0) for k, (a, b) in enumerate(uv)], (0,)); return [bool(r[4]) for r in rows], extra
    got = [hits([(100., 100.)], (100.2, 100.), (101.5, 100.)), hits([(100., 100.), (101., 100.)], (100.1, 100.)), hits([(100., 100.), (102., 100.)], (101.2, 100.), (99.5, 100.)), hits([], (5., 5.))]
    check('one_to_one_scoring', got == [([True, False], 0), ([True], 1), ([True, True], 0), ([False], 0)], str(got))


def main():
    started = time.perf_counter(); q = model.Sensor(CAMERA, CLEAN); sigma = q.sigma

    # 1 settings: nothing is decided here; the camera profile is the source unless the run says otherwise
    big = model.Sensor(CAMERA, dict(CLEAN, aperture_m=0.1)); bad = 0
    for wrong in (dict(aperture_m=0), dict(bit_depth=17), dict(typo=1), dict(hand_over_px=[4, 2]), dict(noise=1), dict(read_noise_e=-1)):
        try:
            model.settings(wrong)
        except (ValueError, TypeError):
            bad += 1
    check('settings', q.aperture_m == 0.05 and abs(big.v0_e/q.v0_e - 4) < 1e-9 and bad == 6 and abs(q.v0_e/2.766e5 - 1) < .01,
          f'V=0 gives {q.v0_e:.4g} electrons at 50 mm, 4 times that at 100 mm; {bad} of 6 invalid settings refused')
    e = q.electrons(np.array([0.0, 5.0, np.nan])); m = big.limiting_magnitude(5.0); x = float(big.electrons(m))
    noise = math.sqrt((big.read_e**2 + big.sky_e + 1/12)*4*math.pi*(sigma**2 + 1/12) + x)
    check('photometry', abs(e[0]/e[1] - 100) < 1e-9 and e[2] == 0 and abs(x/noise - 5) < 1e-6 and 1.3 < m - q.limiting_magnitude(5.0) < 1.6,
          f'limit at 5 sigma: V {q.limiting_magnitude(5.0):.2f} at 50 mm, {m:.2f} at 100 mm')

    worst, where = fast_passes(q)
    check('fast_pass', worst[0] < 3 and worst[1] < 400 and max(worst[2:]) <= 0.02, f'{where}: {worst[0]:.2f} s, {worst[1]:.0f} MiB, flux {100*worst[2]:.3f} %, centroid {worst[3]:.4f} px, worst pixel {100*worst[4]:.2f} %')
    matching()

    # 2 placement inside a pixel: single sources and the fast star path
    worst = [0.0, 0.0]
    for streak in ((0, 0), (2.4, -1.8)):
        for a in np.linspace(0, 1, 11):
            for b in np.linspace(0, 1, 11):
                one = np.zeros((32, 32)); scene.SensorScene._add(one, model.source_patch(one.shape, 15 + a, 16 + b, 1000., sigma, streak, 0.03, (0.6, 0, -0.8)))
                many = np.zeros((32, 32)); model.add_points(many, [15 + a], [16 + b], [1000.], sigma, [streak[0]], [streak[1]])
                for im in (one, many):
                    f, x, y = moments(im); worst = [max(worst[0], abs(f/1000 - 1)), max(worst[1], abs(x - 15 - a), abs(y - 16 - b))]
    check('sub_pixel', worst[1] <= 0.02 and worst[0] <= 0.02, f'worst centroid {worst[1]:.5f} px per axis, flux {100*worst[0]:.4f} %, 484 cases')
    a = np.zeros((40, 40)); b = np.zeros((40, 20)); model.add_points(a, [20.0], [20.3], [1000.], sigma, [0], [0]); model.add_points(b, [20.0], [20.3], [1000.], sigma, [0], [0])
    check('border', np.allclose(a[:, :20], b, atol=1e-9) and abs(b.sum() - 500) < 1)

    # 3 bodies with a size, analytic and as a rendered tile, against the oversampled reference
    err = []
    for d in (0.3, 1.0, 2.5, 5.0):
        for phase in (30, 100, 140):
            sun = (math.sin(math.radians(phase)), 0.0, -math.cos(math.radians(phase))); want = reference(24, 12.3, 11.6, 1000., sigma, d, sun)
            c = (np.arange(384) + .5)/16; x = (c[None] - 12.3)/(d/2); y = (c[:, None] - 11.6)/(d/2); rr = x*x + y*y
            tile = np.where(rr < 1, np.maximum(0, x*sun[0] - np.sqrt(np.maximum(0, 1 - rr))*sun[2]), 0)
            cases = [model.source_patch((24, 24), 12.3, 11.6, 1000., sigma, (0, 0), d, sun)] + ([model.tile_patch((24, 24), tile*1000/tile.sum(), 0, 0, 1/16, sigma)] if d > 2 else [])
            for part in cases:
                im = np.zeros((24, 24)); scene.SensorScene._add(im, part); p, w = moments(im), moments(want)
                err.append((abs(p[1] - w[1]), abs(p[0]/w[0] - 1), np.abs(im - want).max()/want.max()))
    err = np.array(err).max(0)
    check('resolved_reference', err.max() <= 0.02, f'centroid {err[0]:.4f} px, flux {100*err[1]:.3f} %, worst pixel {100*err[2]:.2f} % of peak')

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp); made = []; storage_and_prepared(tmp)

        def make(name, *args, **kw):
            (tmp/name).mkdir(); made.append(world(tmp/name, *args, **kw)); return made[-1]

        # 4 scene: magnitude law, projection, streak, shadow and Earth in between
        w = make('basic', [((1000., 2000., 7e5), 10., .2), ((-9e6, 100., 9e5), 10., .2), ((-7.0e6, 0., 3e7), 10., .2)], velocity=[[3000., 0, 0], [0, 0, 0], [0, 0, 0]])
        light, rec = w.light(0, 0); t = rec[0]; f, x, y = moments(light); r = t['range_m']
        want = w.sensor.electrons(-26.77 - 2.5*math.log10(.2*math.pi*25*2/(3*math.pi**2)*((math.pi/2)*math.cos(math.pi/2) + 1)) + 5*math.log10(r))
        shift = 3000*w.sensor.exposure_s/7e5*w.sensor.f
        check('scene_point', len(rec) == 1 and abs(f/want - 1) < 0.01 and math.hypot(x - 128 - 1000/7e5*w.sensor.f, y - 128 - 2000/7e5*w.sensor.f) < .02 and abs(t['streak_px'] - shift) < 1e-3,
              f'flux {f:.0f} e of {float(want):.0f} e, streak {t["streak_px"]:.3f} px')
        w2 = make('occluded', [((0., 0., 3e7), 1000., .2)], observer=(5.0e6, 0., -7e6)); a = w2.light(0, 0)[1]  # looks through the Earth
        w3 = make('shadow', [((100., 0., 7e5), 10., .2)], sun=(-1.5e11, 0., 0.)); b = w3.light(0, 0)[1]
        check('occlusion_shadow', len(a) == 1 and a[0]['electrons'] == 0 and len(b) == 1 and b[0]['electrons'] == 0, 'behind the Earth and in its shadow: no light, still listed')

        # 5 stars behind the Earth ellipsoid and the Moon
        z = np.array([[0.02, 0.0, 1.0], [-0.02, 0.0, 1.0], [0.0, 0.03, 1.0]]); z /= np.linalg.norm(z, axis=1)[:, None]
        w4 = make('stars', [((0., 0., -7e5), 10., .2)], stars=z, vmag=[3., 3., 3.], moon=tuple(np.add((7.0e6, 0., 0.), 3.8e8*z[0]))); light, _ = w4.light(0, 0)
        spots = [light[int(128 + w4.sensor.f*d[1]/d[2]) - 4:, int(128 + w4.sensor.f*d[0]/d[2]) - 4:][:9, :9].sum() for d in z]
        limb = np.array([[-math.cos(k), math.sin(k), 0.0] for k in (math.asin(scene.EARTH_A/7e6) - 1e-3, math.asin(scene.EARTH_A/7e6) + 1e-3)])
        hit = scene.blocked(np.array([7e6, 0., 0.]), limb, None, infinite=True)
        pole = [scene.blocked(np.array([-2e7, 0., h]), np.array([[2e7, 0., h]]))[0] for h in (6.356e6, 6.358e6)]
        check('stars_occluded', spots[0] < 1e-6 < 1000 < spots[1] and abs(spots[1]/spots[2] - 1) < 0.01 and list(hit) == [True, False] and pole == [True, False],
              f'star behind the Moon {spots[0]:.1g} e, free {spots[1]:.0f} e; Earth limb within 1 mrad; flattened pole')

        # 6 hand-over: a body that grows from 1.5 to 6 px while a rendered sphere takes over; packet format
        flux = []; place = []; share = []; sun = np.array([1.0, 0.0, 0.0])
        for k, d in enumerate(np.linspace(1.5, 6, 19)):
            size = 1000.; distance = size/d*w.sensor.f; w5 = make(f'grow{k}', [((.13*distance/w.sensor.f, -.21*distance/w.sensor.f, distance), size, .2)])
            r = math.hypot(.13*distance/w.sensor.f, .21*distance/w.sensor.f, distance)
            head, data = ball_tile(w5.sensor, 128.13, 127.79, r, size, .2, sun, 1); meta = dict(observer_index=1, world_frame_index=0, sun_intensity=5.0, planes=head if d >= 2 else [])
            out = w5.compose(meta, scene.read_planes(meta, data if d >= 2 else b'')); f, x, y = moments(out['light']); t = out['records'][0]
            only = np.zeros((256, 256)); scene.SensorScene._add(only, model.source_patch(only.shape, t['u'], t['v'], float(w5.sensor.electrons(t['mag'])), sigma, (0, 0), d, sun))
            p = moments(only); flux.append(f/p[0]); place.append(math.hypot(x - p[1], y - p[2])); share.append(t['mesh_share'])
        try:
            scene.read_planes(meta, data[:-2]); short = False
        except ValueError:
            short = True
        check('hand_over', max(np.abs(np.array(flux) - 1)) < 0.02 and max(place) < 0.02 and share[0] == 0 and share[-1] == 1 and short,
              f'rendered sphere against the analytic one: flux within {100*max(np.abs(np.array(flux) - 1)):.2f} %, centroid {max(place):.4f} px')

        # a resolved observer satellite hides stars and targets behind it, not a target in front
        w7 = make('satellite', [((0., 0., 9e5), 10., .2), ((0.5, 0., 2e4), 0.5, .2)], other=(0., 0., 1e5), stars=[[0., 0., 1.]], vmag=[2.0]); wide = 250./1e5*w7.sensor.f
        head, data = ball_tile(w7.sensor, 128., 128., 1e5, 250., .2, sun, 4); meta7 = dict(observer_index=2, world_frame_index=0, sun_intensity=5.0, planes=head)
        out = w7.compose(meta7, scene.read_planes(meta7, data)); empty = w7.compose(dict(meta7, planes=[]), []); t = {t['label']: t['electrons'] for t in out['records']}
        body = (out['light'].sum() - t[2])/ball_light(w7.sensor, wide, .2, sun)
        check('behind_satellite', t[1] == 0 and t[2] > 0 and empty['records'][0]['electrons'] > 0 and abs(body - 1) < 0.02 and set(np.unique(out['mask'])) == {0, 2},
              f'{wide:.1f} px satellite: target behind {t[1]:.0f} e, in front {t[2]:.0f} e, other light/satellite {body:.4f}')

        # 7 masks, rows and labels agree; a hidden target keeps only the auxiliary mark
        meta = dict(observer_index=1, world_frame_index=0, sun_intensity=5.0, planes=[])
        out = make('mask', [((0., 0., 7e5), 10., .2), ((9e3, 0., 7e5), 10., .2)]).compose(dict(meta, observer_index=2), [])
        dark = w3.compose(meta, []); row = out['rows'][0]
        check('masks', [r['pixels'] for r in out['rows']] == [int((out['mask'] == k).sum()) for k in (1, 2)] and 1 <= row['pixels'] <= 16 and abs(row['u'] - 128) < .02
              and dark['mask'].max() == 0 and dark['aux'].sum() == 1 and dark['rows'][0]['pixels'] == 0 and out['labels'][1]['state'] == 'unresolved')

        # 8 detector: noise has the promised size, does not depend on the order of work, and saturates
        n = make('noise', [((0., 0., 7e5), 10., .2)], overrides=dict(noise=True)); a = n.compose(meta, []); b = n.compose(meta, []); c = n.compose(dict(meta, world_frame_index=1), [])
        sky = a['counts'][:100].astype(float); s = n.sensor
        check('noise', np.array_equal(a['counts'], b['counts']) and not np.array_equal(a['counts'], c['counts']) and abs(sky.std()/math.sqrt(s.read_e**2 + s.sky_e + 1/12) - 1) < .02
              and abs(sky.mean() - 100 - s.sky_e) < .1 and s.counts(np.array([1e9, 0.0])).tolist() == [65535, 100], f'empty sky {sky.std():.2f} counts RMS')

        # 9 the consumer: a packet file becomes a 16-bit image, its preview and masks, and the same numbers
        run = tmp/'run'; (run/'native').mkdir(parents=True); w6 = world(run/'native', [((0., 0., 7e5), 10., .2)], overrides=dict(noise=True)); made.append(w6)
        (run/'scenario.json').write_text(json.dumps(w6.s), encoding='utf-8'); (run/'native/sensor.json').write_text(json.dumps(w6.info), encoding='utf-8')
        np.savez_compressed(run/'native/sensor-stars.npz', direction=np.array([[0.02, 0.01, 1.0]]), vmag=np.array([2.0]))
        text = json.dumps(dict(meta, packet_version=3, capture_index=7, width=256, height=256)).encode(); (run/'7.pkt').write_bytes(len(text).to_bytes(4, 'little') + text)
        got = process_packet(run/'7.pkt', 1, run/'scratch', sensor_native=str(run/'native')); cached = consumer_worker._SCENES.pop(str(run/'native')); made.append(cached)
        want = cached.compose(meta, []); folder = Path(got['folder'])
        with Image.open(folder/'sensor.png') as a, Image.open(folder/'rgb.png') as b, Image.open(folder/'mask.png') as c:
            stored, preview, mask = np.asarray(a).astype(np.uint16), np.asarray(b), np.asarray(c)
        (run/'8.pkt').write_bytes(len(text).to_bytes(4, 'little') + text.replace(b'"packet_version": 3', b'"packet_version": 2'))
        try:
            process_packet(run/'8.pkt', 1, run/'scratch', sensor_native=str(run/'native')); old = False
        except ValueError:
            old = True
        consumer_worker._SCENES.clear()
        # a sensor packet with exactly the size of a version 1 packet, read without sensor settings
        (run/'9.pkt').write_bytes(len(text).to_bytes(4, 'little') + text + bytes(256*256*8))
        try:
            process_packet(run/'9.pkt', 1, run/'scratch-v1'); refused = False
        except ValueError as error:
            refused = 'sensor.json' in str(error)
        check('sensor_packet_needs_sensor_settings', refused, 'a sensor packet is not read as a version 1 image')
        check('packet_files', np.array_equal(stored, want['counts']) and preview.shape == (256, 256, 3) and preview.dtype == np.uint8 and (mask[..., 0] == 1).sum() == got['counts'][1] > 0
              and got['sensor_labels'][1]['expected_electrons'] == want['labels'][1]['expected_electrons'] and old, f'{(folder/"sensor.png").stat().st_size} bytes; a version 2 packet is refused')
        for item in made:
            item.reader.close()

    # 10 version 1 settings are untouched: no sensor key appears unless it is asked for
    plain, _ = load_run_config(None); asked, _ = load_run_config(ROOT/'contracts/run-config-sensor.json')
    check('off_by_default', 'sensor' not in DEFAULT_CONFIG and 'sensor' not in plain and asked['sensor']['enabled'] is True
          and json.loads((ROOT/'contracts/run-config-default.json').read_text(encoding='utf-8')).get('sensor') is None)

    print(f'{time.perf_counter() - started:.1f} s; sensor imaging: {"FAIL " + ", ".join(FAILED) if FAILED else "all checks passed"}')
    return 1 if FAILED else 0


if __name__ == '__main__':
    sys.exit(main())
