"""Cameras of different organisations in one network (V2-15): fields, sizes, image rates and clocks differ. numpy only.

What one camera saw must be linked the same way whether or not other cameras take part, M2 to M5 must not know what kind of
camera it was, and a tracks file of another version must be refused with a reason.
"""
import copy
import json
import math
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapter import sensor_model  # noqa: E402
from adapter.sensor_scene import SensorScene  # noqa: E402
from blocks.ideal_geometry import IdealGeometry  # noqa: E402
from blocks.trajectory_reader import TrajectoryReader, write_trajectory  # noqa: E402
from contracts.validate import ContractError, validate  # noqa: E402
from od import data, detections, ideal, m1, m2, m3, m4, m5, scoring  # noqa: E402
from stage import phone, simulated_phone  # noqa: E402
from stage.world import IdealWorld  # noqa: E402
from tools import change_cameras, image_spots, run_ideal_measurements, run_image_chain, run_od  # noqa: E402
from tools.verify_m2_rates import false_alarms, measured  # noqa: E402
from tools.verify_od_chain import raises, words_in_code  # noqa: E402

# (images per second, field in degrees, pixels across, clock offset in images): made-up cameras, none of them a profile
CAMERAS = ((10, 17.0, 1280, 0.0), (30, 30.0, 1024, 0.0), (2, 4.2, 1624, 0.5))
SPACING, PASSES = 60.0, 12      # s between passes, passes per camera
STILL = data.ObserverStates(1e5, np.tile([7e6, 0, 0, 0, 7.5e3, 0.0], (3, len(CAMERAS), 1)))
CAMERA_WORDS = ('fov', 'limiting_mag', 'aperture', 'exposure', 'width', 'camera_profile')     # not 'height': that of an orbit
FAILED = []


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}", flush=True)
    if not ok:
        FAILED.append(name)


def attempt(name, test):
    """A test that cannot even run has failed; the others still run."""
    try:
        test()
    except Exception as error:  # noqa: BLE001
        check(name, False, f'{type(error).__name__}: {error}')


def one_camera(k, clutter):
    """Detections of camera k, and for each the pass it belongs to (-1: false alarm)."""
    rate, field, pixels, offset = CAMERAS[k]
    rng = np.random.default_rng(100 + k); edge = math.tan(math.radians(field / 2)); sigma = 0.2 * 2 * edge / pixels
    tt, uu, ii = [], [], []
    for i in range(PASSES):
        r, v, a = rng.uniform(5e5, 1.5e6), rng.uniform(2e3, 7e3) * min(1.0, field / 17), rng.uniform(0, 2 * math.pi)
        t = (np.arange(int(SPACING * rate)) + offset) / rate; s = v * (t - SPACING / 2)
        p = np.column_stack([s * math.cos(a), s * math.sin(a), np.full(len(t), r)])
        seen = (np.abs(p[:, 0]) < edge * p[:, 2]) & (np.abs(p[:, 1]) < edge * p[:, 2])
        if clutter:
            seen &= rng.random(len(t)) < 0.7
        tt.append(t[seen] + i * SPACING); uu.append(measured(rng, p[seen], sigma)); ii.append(np.full(seen.sum(), i))
    if clutter:
        f, w = false_alarms(rng, int(PASSES * SPACING * rate), edge); tt.append((f + offset) / rate); uu.append(w); ii.append(np.full(len(f), -1))
    t = np.concatenate(tt); return data.Measurements(t, np.full(len(t), k), np.concatenate(uu), np.full(len(t), sigma)), np.concatenate(ii)


def linking(clutter):
    parts = [one_camera(k, clutter) for k in range(len(CAMERAS))]
    rates = [c[0] for c in CAMERAS]
    density = [m1.false_alarms_per_sr(c[2] / 2 / math.tan(math.radians(c[1] / 2))) for c in CAMERAS] if clutter else None
    z = data.Measurements(*(np.concatenate([getattr(p, name) for p, _ in parts]) for name in ('t', 'observer', 'u', 'sigma')))
    owner = np.concatenate([i for _, i in parts]); start = np.cumsum([0] + [len(p.t) for p, _ in parts])
    kind = 'with false alarms' if clutter else 'without false alarms'
    tracklets, rows = m2.link(z, STILL, rates, false_per_sr=density)
    for k in range(len(CAMERAS)):
        mine = [r for x, r in zip(tracklets, rows) if x.observer == k]; passes = [set(owner[r].tolist()) for r in mine]
        wanted = [{i} for i in range(PASSES)]
        clean = [x - {-1} for x in passes]
        name, found = f'{CAMERAS[k][0]} Hz in the mixed network, {kind}', f'{len(mine)} tracklets of {PASSES} passes'
        if clutter:
            check(f'{name}: one tracklet per pass', sorted(clean, key=sorted) == sorted(wanted, key=sorted), found)
        else:       # this link counts images and joins objects that follow each other closely, with one camera as with several
            print(f'INFO {name}: {found}')
        alone = m2.link(parts[k][0], STILL, rates[k], false_per_sr=density[k] if clutter else None)[1]
        check('  the same detections as when this camera is alone', len(alone) == len(mine) and all(np.array_equal(a + start[k], b) for a, b in zip(alone, mine)))


def inexact_times():
    """Times of images that are off by up to 0.4 of an image, as from another clock or a slow readout, leave the image numbers right.

    The links stay the same too, unless a target moves further in that time than the error stated for its direction: with false
    alarms around, the slower two cameras then lose the thread, whatever the numbers (02 section 5). Not tested here."""
    rates = np.array([c[0] for c in CAMERAS], float)
    for k, (rate, field, pixels, offset) in enumerate(CAMERAS):
        for clutter in (False, True):
            z, owner = one_camera(k, clutter); image = np.rint(z.t * rate - offset).astype(int)
            late = np.random.default_rng(7).uniform(-0.4, 0.4, image.max() + 1); late[image.min()] = -0.4      # the first one most of all
            t = z.t + late[image] / rate; name = f'{rate} Hz{", false alarms" if clutter else ""}, times off by 0.4 of an image'
            check(f'{name}: every image keeps its number', len(set((m2._image_numbers(t, z.observer, rates) - image).tolist())) == 1)
            if clutter and rate < 30:
                continue
            density = m1.false_alarms_per_sr(pixels / 2 / math.tan(math.radians(field / 2))) if clutter else None
            found = [sorted(sorted(set(owner[x].tolist()) - {-1}) for x in
                            m2.link(data.Measurements(at, z.observer, z.u, z.sigma), STILL, rates, false_per_sr=density)[1]) for at in (z.t, t)]
            check('  the same tracklets as with exact times', found[0] == found[1], f'{len(found[0])} and {len(found[1])}')


def wrong_lists():
    z, _ = one_camera(0, False)
    check('M2 refuses a list of rates that does not fit the cameras', raises(ValueError, m2.link, z, STILL, [10, 30]) and raises(ValueError, m2.link, z, STILL, [10, 30, 0]))


PROFILES = [dict(profile=f'made-up-{k}', width=p, height=round(p * 0.75), horizontal_fov_deg=f, fps=r, exposure_s=0.01 * (k + 1), aperture_m=0.02)
            for k, (r, f, p, _) in enumerate(CAMERAS)]


def small_world(folder):
    """Nine satellites side by side look at 12 objects that cross in front of them for 90 s, some of them again after a gap of 8 or 15 s."""
    rng = np.random.default_rng(4); here = np.array([7.0e6, 0, 0]); half = math.sqrt(0.5); step, seconds = 2.0, 90
    observers = [dict(observer_id=f's{k}', initial_state=dict(position_m=[7.0e6, 0, 100.0 * k], velocity_m_s=[0, 0, 0], quaternion_body_to_world_xyzw=[-half, 0, 0, half],
                 angular_velocity_body_rad_s=[0, 0, 0]), camera=dict(projection='pinhole', width=640, height=480, horizontal_fov_deg=20, exposure_ev100=0,
                 body_from_camera=dict(translation_m=[0, 0, 0], quaternion_xyzw=[0, 0, 0, 1]), pointing=dict(mode='body_fixed'))) for k in range(9)]
    t = np.arange(0, seconds + step, step); states = []
    for k in range(12):
        far = rng.uniform(2e5, 8e5); w = rng.uniform(0.04, 0.08) if k % 2 else 2 * math.pi / (8 if k % 4 else 15)     # sweeps through every field, or swings
        x = far * (0.4 * np.sin(w * t) if k % 2 == 0 else 0.1 * w * (t - rng.uniform(20, 70))); v = np.gradient(x, step)
        z = far * rng.uniform(-0.01, 0.01); states.append(np.column_stack([here[0] + x, np.full(len(t), far), np.full(len(t), z), v, np.zeros(len(t)), np.zeros(len(t))]))
    still = [np.r_[7.0e6, 0, 100.0 * k, 0, 0, 0] for k in range(9)] + [np.r_[1.5e11, -2e10, 0, 0, 0, 0], np.r_[0, 3.8e8, 0, 0, 0, 0]]
    states = np.stack(states + [np.tile(x, (len(t), 1)) for x in still], axis=1)
    write_trajectory(folder / 'trajectory.bin', states, step, t[-1])
    return dict(fps=5, seed=1, objects=[dict(instance_id=11 + 7 * k, size_m=3.0, albedo=0.2) for k in range(12)], observers=observers), seconds


def ideal_layer():
    """Frames, angles, events and sightings of a camera are the same with other kinds of cameras around it."""
    with tempfile.TemporaryDirectory(prefix='mixed-cameras-') as folder:
        folder = Path(folder); base, seconds = small_world(folder); got = {}
        for name, profiles in (('mixed', PROFILES), *((k, [PROFILES[k]]) for k in range(3))):
            out = folder / str(name); out.mkdir(); (out / 'scenario.json').write_text(json.dumps(change_cameras.change(base, profiles)), encoding='utf-8')
            manifest = run_ideal_measurements.run(out / 'scenario.json', folder / 'trajectory.bin', out / 'm', seconds, checkpoint_seconds=30)
            rows = [np.concatenate(x) for x in zip(*([z[c] for c in ('observer', 'frame', 'u_px', 'v_px', 'ra_rad', 'dec_rad')] for z in map(np.load, sorted((out / 'm/ideal').glob('l1-*.npz')))))]
            events = [json.loads(x) for x in (out / 'm/events.jsonl').read_text(encoding='utf-8').splitlines()]
            truth = scoring.Truth(out / 'm/ideal', out / 'scenario.json', folder / 'trajectory.bin'); rates, n_objects, n_observers = ideal.read_scenario(out / 'scenario.json')
            z = ideal.read_measurements(out / 'm/ideal', 10.0 * rates, 80.0 * rates, rates, 0.0, 1); states = ideal.read_observers(folder / 'trajectory.bin', n_objects, n_observers, 80.0)
            got[name] = dict(rows=rows, events=events, truth=truth, z=z, tracklets=m2.link(z, states, rates)[0], manifest=manifest, first=[np.rint(x * truth.rates) for x in (10.0, 80.0)])
        mixed = got['mixed']
        for k, (rate, *_) in enumerate(CAMERAS):
            alone = got[k]; name = f'{rate} Hz camera among others'
            pick = lambda x: [c[x['rows'][0] % 3 == k] for c in x['rows']]
            a, b = pick(mixed), pick(alone); same = len(a[0]) > 50 and all(np.array_equal(x[np.lexsort((a[2], a[0], a[1]))], y[np.lexsort((b[2], b[0], b[1]))]) for x, y in zip(a, b))
            check(f'{name}: same frames, pixels and angles as alone', same, f'{len(a[0])} and {len(b[0])} rows')
            e = [sorted((tuple(x.values()) for x in w['events'] if x['observer'] % 3 == k)) for w in (mixed, alone)]
            check(f'{name}: same events, up to its own last frame', e[0] == e[1] and len(e[0]) > 5 and max(x[5] for x in e[0]) == seconds * rate - 1, f'{len(e[0])} events')
            t = [[(x.observer, x.t_start, x.t_end, x.n_detections) for x in w['tracklets'] if x.observer % 3 == k] for w in (mixed, alone)]
            check(f'{name}: same time window and tracklets', t[0] == t[1] and len(t[0]) > 3 and min(x[1] for x in t[0]) >= 10 and max(x[2] for x in t[0]) < 80, f'{len(t[0])} tracklets')
            truth = mixed['truth']; wrong = 0; count = 0
            for (o, i), rows in truth.rows.items():         # tracklets of one object each
                if o % 3 != k or len(rows) < 6:
                    continue
                t = rows[:6]; at = truth.frame[t] / rate; count += 1
                if at[-1] - at[0] > 5.01 / rate:
                    continue
                x = data.Tracklet(o, 6, at[0], at[-1], at, truth.u[t], np.full(6, 1e-5), np.zeros((6, 3)), np.zeros((6, 3)), o, np.zeros(6)); wrong += truth.shown([x]) != [i]
            check(f'{name}: the scorer names the object of a tracklet', count > 10 and not wrong, f'{wrong} of {count} wrong')
        # a sighting is a visible stretch without a gap of more than 10 s, whatever the image rate: count it here in seconds
        truth = mixed['truth']; mine = {}
        for (o, i), rows in truth.rows.items():
            t = truth.frame[rows] / truth.rates[o]; t = t[(t >= 10) & (t < 80)]
            mine[i] = mine.get(i, 0) + (1 + int((np.diff(t) > 10 + 1e-6).sum()) if len(t) else 0)
        check('sightings of all cameras together, gaps in seconds', dict(truth.sightings(*mixed['first'])) == {i: n for i, n in mine.items() if n}, str(mine))
        check('the manifest gives the rate of each camera', mixed['manifest']['camera_fps'] == [CAMERAS[k % 3][0] for k in range(9)] and 'fps' not in mixed['manifest'] and got[0]['manifest']['fps'] == 10)
        geometry = IdealGeometry(json.loads((folder / 'mixed/scenario.json').read_text(encoding='utf-8')), TrajectoryReader(folder / 'trajectory.bin'))
        check('a program that expects one camera is stopped, not misled', all(raises(ValueError, getattr, *x) for x in ((geometry, 'fps'), (truth, 'fps'), *((geometry.cams, n) for n in ('width', 'height', 'fx', 'fy', 'half_diag')))))
        geometry.reader.close()


def images():
    """A camera takes the same images with other kinds around it, and a scene refuses the cameras it was not made for."""
    with tempfile.TemporaryDirectory(prefix='mixed-cameras-') as folder:
        folder = Path(folder); base, _ = small_world(folder); rng = np.random.default_rng(8); stars = rng.normal(size=(20000, 3)); stars /= np.linalg.norm(stars, axis=1)[:, None]
        plain = PROFILES; rng_mag = rng.uniform(1, 6, len(stars)); (folder / 'native').mkdir(); (folder / 'trajectory.bin').replace(folder / 'native/trajectory.bin')

        def scene(profiles, k):
            return SensorScene(change_cameras.change(base, profiles), folder / 'native/trajectory.bin', dict(settings=dict(mesh_calibration=None, noise=True), mesh_sphere_albedo={}), stars, rng_mag, observer=k)
        for k, (rate, _, pixels, _) in enumerate(CAMERAS):
            mixed, alone = scene(plain, k), scene([plain[k]], k); seen = 0; same = True
            for frame in (12 * rate + 1, 47 * rate):
                a, b = (s.light(k + 3, frame) for s in (mixed, alone)); seen += len(a[1])
                same &= np.array_equal(a[0], b[0]) and [t['instance_id'] for t in a[1]] == [t['instance_id'] for t in b[1]] and a[0].shape[1] == pixels and a[0].max() > 0
            check(f'{rate} Hz camera among others: same images as alone', same and seen > 0, f'{seen} targets')
            check('  images of another kind of camera are refused', raises(ValueError, mixed.light, (k + 1) % 3, 5))
            mixed.reader.close(); alone.reader.close()       # Windows deletes no open file
            made = []
            for name, profiles in (('mixed', plain), ('alone', [plain[k]])):
                world = change_cameras.change(base, profiles); _, fps, first = run_image_chain.one_kind(world, [k + 3, k + 6]); path = folder / f'{name}-{k}.npz'
                image_spots.setup(folder, world, stars, rng_mag, {'noisy': sensor_model.settings(dict(mesh_calibration=None))}, dict(method='both', catalogue_error=[0.0, 0.0]), 0, fps, first)
                image_spots.block(path, np.array([[k + 3, fps * f, 0] for f in (3, 4, 5)] + [[k + 6, fps * 47, 0]])); image_spots._WORK['scenes']['noisy'].reader.close()
                with np.load(path) as z:
                    made.append({x: z[x] for x in z.files})
            check('  M1 finds the same spots, also with the star memory', all(np.array_equal(made[0][x], made[1][x], equal_nan=True) for x in made[0]) and len(made[0]['spots_noisy']) > 0, f'{len(made[0]["spots_noisy"])} spots, {len(made[0]["truth"])} targets')
        image_spots._WORK.clear(); world = change_cameras.change(base, plain)
        try:
            run_image_chain.one_kind(world, None); said = ''
        except ValueError as error:
            said = str(error)
        check('the image chain asks for one kind of camera and lists the groups', '0 3 6 | 1 4 7 | 2 5 8' in said and run_image_chain.one_kind(world, [1, 7])[1:] == (30, 1), said)


def same(a, b):
    return len(a) == len(b) and all(x.observer == y.observer and x.satellite == y.satellite and np.array_equal(x.t, y.t) and np.array_equal(x.u, y.u) and np.array_equal(x.sigma, y.sigma) for x, y in zip(a, b))


def entry_points():
    """run_od.py joins the spots of each kind of camera, and the phone gets the rate of each of its cameras."""
    with tempfile.TemporaryDirectory(prefix='mixed-cameras-') as folder:
        world = Path(folder); base, seconds = small_world(world); (world / 'native').mkdir(); (world / 'trajectory.bin').replace(world / 'native/trajectory.bin')
        for o in base['observers'][:2]:
            o['satellite_id'] = 'pair'
        scenario = change_cameras.change(base, PROFILES); scenario['epoch_utc'] = '2026-10-12T00:00:00Z'; (world / 'scenario.json').write_text(json.dumps(scenario), encoding='utf-8')
        run_ideal_measurements.run(world / 'scenario.json', world / 'native/trajectory.bin', world / 'measurements', seconds)
        files = dict(scenario=world / 'scenario.json', trajectory=world / 'native/trajectory.bin'); noise = [3.0 + k for k in range(9)]
        load = lambda **kw: run_od.load_measurements(SimpleNamespace(**dict(dict(measurements=world / 'measurements/ideal', noise_arcsec=noise, seed=1, from_hour=0.0, to_hour=80 / 3600, observers=None), **kw), **files))
        z, observers, rates, provenance = load(); whole, _ = m2.link(z, observers, rates, false_per_sr=run_od.false_alarm_density(files['scenario']))
        check('run_od takes the rate, the field and the angle error of each camera', rates.tolist() == [CAMERAS[k % 3][0] for k in range(9)] and len(set(run_od.false_alarm_density(files['scenario']).tolist())) == 3
              and provenance['settings']['noise_arcsec'] == noise and len(whole) > 20 and {x.satellite for x in whole if x.observer < 2} == {0})
        check('  a list of errors that does not fit is refused', raises(ValueError, load, noise_arcsec=[1.0, 2.0]))
        paths = []
        for k, (rate, *_) in enumerate(CAMERAS):
            keep = z.observer % 3 == k; paths.append(world / f'{k}/detections.npz'); paths[-1].parent.mkdir()
            detections.write(paths[-1], data.Measurements(z.t[keep], z.observer[keep], z.u[keep], z.sigma[keep]), dict(rate_hz=rate, window_s=[0, 80], frame_plan=dict(observers=[k, k + 3, k + 6]), aperture_m=0.02 + k, noise='noisy', noise_seed=1, inputs=run_od.describe(files.values())))
        z2, observers2, rates2, provenance2 = load(detections=paths); joined, _ = m2.link(z2, observers2, rates2, false_per_sr=run_od.false_alarm_density(files['scenario']))
        check('one detections file per kind of camera: the same tracklets', same(whole, joined) and rates2.tolist() == rates.tolist(), f'{len(whole)} and {len(joined)}')
        check('  every file is recorded, and the same cameras twice are refused', len({x['file'] for x in provenance2['inputs']}) == 5 and raises(ValueError, load, detections=[paths[0], paths[1], paths[0]]))
        stage = IdealWorld(world, 3.0, 1, 0.0, 80 / 3600); chosen = [1, 2, 3, 6]; job, payload, _ = stage.phone_input(chosen); job = json.loads(json.dumps(dict(job, run_id='x')))
        search = m3.find_candidates; m3.find_candidates = lambda tracklets, **_: [None] * len(tracklets)        # M3 is not the question here
        try:
            got = simulated_phone.compute(job, payload, lambda *_: None)[0]
        finally:
            m3.find_candidates = search
        z, observers, rates, _ = load(noise_arcsec=3.0, observers=chosen); own, _ = m2.link(z, observers, rates)
        check('the phone finds the tracklets the laptop finds', same(got, own) and job['rates_hz'] == [30, 2, 10, 10] and {x.observer for x in got} == set(chosen), f'{len(got)} and {len(own)}')
        view = stage.view(1, chosen); check('the stage page gets the size and the times of the camera shown', (view['width'], view['height']) == (1024, 768) and 60 < max(x[0] for w in view['spots'] for x in w) < 80)


def scenario_rules():
    base = json.loads((ROOT / 'scenarios/stargaze-gmat-50-10.json').read_text(encoding='utf-8')); base['observers'] = base['observers'][:6]
    known = [json.loads((ROOT / f'contracts/camera-profiles/{n}.json').read_text(encoding='utf-8')) for n in ('star_tracker', 'star_tracker_new', 'wide')]
    mixed = change_cameras.change(base, known); alone = change_cameras.change(base, known[:1])

    def refused(world, edit):
        world = copy.deepcopy(world); edit(world)
        return raises(ContractError, validate, world, 'test')
    check('a world of different cameras is a valid scenario, so is one of equal cameras', not refused(mixed, lambda w: None) and not refused(alone, lambda w: None) and 'fps' not in mixed and alone['fps'] == 10)
    check('one rate for the world and one per camera together are refused', refused(mixed, lambda w: w.update(fps=10)) and refused(alone, lambda w: w['observers'][2]['camera'].update(fps=10)))
    check('a camera without a rate is refused', refused(mixed, lambda w: w['observers'][2]['camera'].pop('fps')))
    check('different cameras under one rate for the world are refused', refused(alone, lambda w: w['observers'][2]['camera'].update(horizontal_fov_deg=5.0)))
    first = base['observers'][0]['initial_state']
    check('two cameras may name the same satellite, if it is in one place', not refused(mixed, lambda w: (w['observers'][1].update(satellite_id='s', initial_state=first), w['observers'][0].update(satellite_id='s')))
          and refused(mixed, lambda w: [w['observers'][k].update(satellite_id='s') for k in (0, 1)]))


def no_camera_kind():
    """M2 to M5 may use times, directions and their errors only."""
    names = [p.stem for p in (ROOT / 'contracts/camera-profiles').glob('*.json')]      # file names only; one camera is held out
    files = [ROOT / 'od' / f'{x}.py' for x in ('data', 'm2', 'm3', 'm4', 'm5', 'fit', 'orbit', 'parallel')]
    found = [(p.name, w) for p in files for w in words_in_code(p) if w.lower() in names or any(x in w.lower() for x in CAMERA_WORDS)]
    check('M2 to M5 name no camera and none of its properties', len(names) >= 4 and not found, str(found))


def satellites():
    """The camera is the unit of an observation; its satellite and the error of its position travel with the tracklet."""
    z, _ = one_camera(0, False); states = np.tile([7e6, 0, 0, 0, 7.5e3, 0.0], (3, 3, 1)); z = data.Measurements(np.tile(z.t, 2), np.repeat([1, 2], len(z.t)), np.tile(z.u, (2, 1)), np.tile(z.sigma, 2))
    plain = m2.link(z, STILL, 10)[0]; both = m2.link(z, data.ObserverStates(1e5, states, np.array([0, 1, 1]), np.array([0, 5.0, 7.0])), 10)[0]
    check('two cameras on one satellite stay two observers', len(both) == len(plain) and {(x.observer, x.satellite) for x in both} == {(1, 1), (2, 1)} and {(x.observer, x.satellite) for x in plain} == {(1, 1), (2, 2)})
    none = [data.Candidates(x.t[0], np.zeros((0, 6)), np.zeros((0, 6, 6)), np.zeros(0)) for x in both]
    with tempfile.TemporaryDirectory(prefix='mixed-cameras-') as folder:
        path = Path(folder) / 'tracks.bin'; data.write_tracks(path, both, none, dict(provenance={})); back = data.read_tracks(path)[0]
        check('  tracks.bin keeps the satellite and the position error', [(x.satellite, x.pos_sigma.tolist()) for x in back] == [(1, [5.0 if x.observer == 1 else 7.0] * len(x.t)) for x in both])
        (Path(folder) / 's.json').write_text(json.dumps(dict(observers=[dict(observer_id='a'), dict(observer_id='b', satellite_id='x'), dict(observer_id='c'), dict(observer_id='d', satellite_id='x'), dict(observer_id='e', satellite_id='a')])), encoding='utf-8')
        check('  numbered by its first camera; without satellite_id it is the observer_id, as the validator says', ideal.read_satellites(Path(folder) / 's.json').tolist() == [0, 1, 2, 1, 0])
    check('a position error is refused by M3, M4 and M5, not ignored', raises(ValueError, m3.find_candidates, both, workers=1) and raises(ValueError, m4.associate, both, none, workers=1)
          and raises(ValueError, m5.refine, both, [data.Group((k,), None) for k in range(len(both))]))


def pairs_across_kinds():
    """The pairing rate between kinds of cameras counts only the pairs whose two tracklets come from different kinds."""
    kinds = ['a', 'a', 'b', 'b', 'c']
    shown = [1, 1, 1, 2, 2]     # object of each tracklet
    got = scoring._across_kinds(shown, [[0, 1, 2], [3], [4]], {1, 2}, kinds)      # 0-2 and 1-2 joined, 3-4 missed
    check('pairs of one kind do not count', got == dict(grouped=2, correct=2, precision=1.0, total=3, missed=1), str(got))
    got = scoring._across_kinds(shown, [[0, 3], [1, 2], [4]], {1}, kinds)          # 0-3 wrong; of object 1, 0-2 is missed
    check('  a wrong pair lowers the rate, a missed one is listed', got == dict(grouped=2, correct=1, precision=0.5, total=2, missed=1), str(got))


def span(observer, satellite, first, last):
    return data.Tracklet(observer, 4, first, last, np.array([first, last]), np.eye(3)[[0, 0]], np.full(2, 1e-5), np.zeros((2, 3)), np.zeros((2, 3)), satellite, np.zeros(2))


def passes_of_a_satellite():
    """More cameras on a satellite are no more occasions to see an object (07 section 3 asks for 3 of those)."""
    together = [span(0, 0, 0, 20), span(1, 0, 5, 25), span(2, 0, 34, 40)]
    check('three cameras of one satellite within 10 s are one pass', data.count_passes(together) == 1, str(data.count_passes(together)))
    check('  after a longer gap it is another one, and so is another satellite', data.count_passes([*together, span(1, 0, 50.1, 60), span(3, 3, 0, 20)]) == 3)
    with tempfile.TemporaryDirectory(prefix='mixed-cameras-') as folder:
        folder = Path(folder); base, seconds = small_world(folder); scenario = change_cameras.change(base, PROFILES); counts = []
        for shared in (False, True):
            if shared:
                for o in scenario['observers']:
                    o['satellite_id'] = 'all'
            (folder / 'scenario.json').write_text(json.dumps(scenario), encoding='utf-8')
            if not shared:
                run_ideal_measurements.run(folder / 'scenario.json', folder / 'trajectory.bin', folder / 'measurements', seconds)
            truth = scoring.Truth(folder / 'measurements/ideal', folder / 'scenario.json', folder / 'trajectory.bin'); counts.append(dict(truth.sightings(0, np.rint(seconds * truth.rates))))
        times = {}
        for (o, i), rows in truth.rows.items():
            times.setdefault(i, []).extend((truth.frame[rows] / truth.rates[o]).tolist())
        wanted = {i: 1 + int((np.diff(np.sort(t)) > 10 + 1e-6).sum()) for i, t in times.items()}
        check('  the scorer counts eligible objects the same way', counts[1] == wanted and sum(counts[0].values()) > sum(wanted.values()), f'{sum(counts[0].values())} passes of 9 satellites, {sum(counts[1].values())} of one with 9 cameras')


def noise_of_each_camera():
    """One number for all cameras gives the bits it always gave; a list gives each camera its own error."""
    rng = np.random.default_rng(1); n = 3000
    with tempfile.TemporaryDirectory(prefix='mixed-cameras-') as folder:
        np.savez(Path(folder) / 'l1-0000.npz', frame=np.arange(n), observer=np.arange(n) % 3, ra_rad=rng.uniform(0, 6, n), dec_rad=rng.uniform(-1, 1, n))
        read = lambda noise: ideal.read_measurements(folder, 0, n, 10.0, noise, 5)
        one, same, own, clean = read(8.0), read(np.full(3, 8.0)), read(np.array([2.0, 0.0, 30.0])), read(0.0)
    off = np.linalg.norm(own.u - clean.u, axis=1) / math.radians(1 / 3600); size = [float(np.sqrt((off[own.observer == k]**2).mean() / 2)) for k in range(3)]
    check('each camera has its own angle error', np.array_equal(one.u, same.u) and np.array_equal(one.sigma, same.sigma) and np.allclose(size, [2, 0, 30], rtol=0.08, atol=1e-6)
          and np.allclose([own.sigma[k] / math.radians(1 / 3600) for k in range(3)], [2, 0.01, 30]), str(size))


def reason(path):
    try:
        data.read_tracks(path)
    except ValueError as error:
        return str(error)
    return ''


def versions():
    t = np.arange(3.0); u = np.eye(3)[[0, 0, 0]]
    x = data.Tracklet(0, 3, 0.0, 2.0, t, u, np.full(3, 1e-5), np.tile([7e6, 0, 0], (3, 1)), np.tile([0, 7.5e3, 0], (3, 1)), 0, np.zeros(3))
    none = data.Candidates(0.0, np.zeros((0, 6)), np.zeros((0, 6, 6)), np.zeros(0))
    with tempfile.TemporaryDirectory(prefix='mixed-cameras-') as folder:
        path = Path(folder) / 'tracks.bin'; data.write_tracks(path, [x], [none], dict(provenance={})); raw = path.read_bytes()
        said = {}
        for version in (1, data.TRACKS_VERSION + 1):
            path.write_bytes(raw[:8] + version.to_bytes(4, 'little') + raw[12:]); said[version] = reason(path)
            check(f'tracks.bin of version {version} is refused, naming both versions', f'version {version}' in said[version] and f'version {data.TRACKS_VERSION}' in said[version] and version != data.TRACKS_VERSION, said[version])
        check('  the old one is told how to be made again', 'again' in said[1], said[1])
        for version, side in ((1, '手機'), (data.TRACKS_VERSION + 1, '筆電')):
            path.write_bytes(raw[:8] + version.to_bytes(4, 'little') + raw[12:])
            try:
                phone.check_tracks(path, dict(run_id='x', provenance={}), b'', STILL, 1.0); told = ''
            except phone.PhoneLost as error:
                told = str(error)
            check(f'  version {version} from the phone: the stage page says whose program is old', '版本' in told and f'{side}程式要更新' in told, told)
        path.write_bytes(b'something else' * 9)
        check('another kind of file is not called an old version', 'not a tracks file' in reason(path) and 'version' not in reason(path), reason(path))


def another_protocol():
    """A phone that gets a job of another version says so, instead of failing on a field it does not know."""
    said = {}
    with simulated_phone.socket.create_server(('127.0.0.1', 0)) as server:
        port = server.getsockname()[1]
    original = phone.SPOTS_PROTOCOL; process = simulated(port)
    try:
        phone.SPOTS_PROTOCOL = other = 'bastion.phone-link/0'       # never a current one
        link = phone.SocketLink('127.0.0.1', port)
        try:
            phone.fetch(link, dict(run_id='x'), b'abc', 20.0, lambda **_: None)
        except phone.PhoneLost as error:
            said = str(error)
        link.close()
    finally:
        phone.SPOTS_PROTOCOL = original; process.join(5)
    check('a job of another protocol version is refused by the phone with both versions', other in said and original in said, said)


def simulated(port):
    thread = threading.Thread(target=simulated_phone.main, args=(['--port', str(port)],), daemon=True); thread.start()
    return thread


TESTS = {'mixed image rates': lambda: linking(False), 'mixed image rates and false alarms': lambda: linking(True), 'inexact times': inexact_times,
         'lists of rates': wrong_lists, 'ideal layer': ideal_layer, 'images': images, 'entry points': entry_points, 'scenario rules': scenario_rules,
         'no kind of camera': no_camera_kind, 'pairs across kinds': pairs_across_kinds, 'satellites': satellites, 'passes of a satellite': passes_of_a_satellite, 'noise': noise_of_each_camera,
         'versions': versions, 'another protocol': another_protocol}


def main():
    """All tests, or those named on the command line."""
    for name in sys.argv[1:] or TESTS:
        attempt(name, TESTS[name])


if __name__ == '__main__':
    main()
    print(f'{"FAILED: " + ", ".join(FAILED) if FAILED else "ALL PASSED"}')
    raise SystemExit(bool(FAILED))
