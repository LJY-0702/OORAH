"""V2-05 checks of the image chain (images -> M1 -> M2 ... M5 -> loss table) on a small synthetic world.

The camera is unlike the 30 Hz square wide one on purpose: 10 Hz, 17 x 13 deg, 10 ms. Nothing in the chain may assume a camera.

numpy and Pillow only, no Unreal, no git-ignored files, under a minute. The real worlds are checked by verify_image_worlds.py.
--only-programs: only that every program of the chain is in its list of hashes; an import added anywhere can break it.
"""
import contextlib
import io
import json
import math
from pathlib import Path
import re
import sys
import shutil
import subprocess
import tempfile
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from blocks.ideal_geometry import Cameras, IdealGeometry, axis_angle_matrix, quat_matrix  # noqa: E402
from blocks.trajectory_reader import TrajectoryReader, write_trajectory  # noqa: E402
from od import data, detections, m1, m2, orbit, scoring, star_removal  # noqa: E402
from adapter import sensor_model  # noqa: E402
from od.data import Measurements  # noqa: E402
from adapter.provenance import sha256_file  # noqa: E402
from tools import image_spots, run_image_chain as chain, run_od, score_od, score_image_chain as losses, verify_image_worlds  # noqa: E402
from tools.score_m1_sensor import bodies_at  # noqa: E402
from tools.verify_designed_world import events_from_rows  # noqa: E402
from tools.verify_od_chain import call, circular, raises, words_in_code  # noqa: E402

FPS, STEP, SECONDS = 10, 10.0, 2400
EVERY = 5                       # of the chain run; the plan and M2 are also checked at every frame
WIDTH, HEIGHT, FOV = 320, 240, 17
IDS = [901, 17, 402]
SIGHTINGS = [3, 3, 2]            # per object; the last one can never become an orbit
FAILED = []


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}", flush=True)
    if not ok:
        FAILED.append(name)


def turning(z, state, t):
    """Attitude at t = 0 and body rate of a camera that turns with its circular orbit and looks along z at time t."""
    normal = np.cross(state[:3], state[3:]); normal /= np.linalg.norm(normal); rate = np.linalg.norm(state[3:]) / np.linalg.norm(state[:3])
    q = quaternion(axis_angle_matrix(normal, -rate * t) @ z)
    return dict(quaternion_body_to_world_xyzw=q, angular_velocity_body_rad_s=(rate * quat_matrix(q).T @ normal).tolist())


def quaternion(z):
    """Body to world rotation that turns the camera axis (0, 0, 1) to z."""
    q = np.r_[np.cross([0, 0, 1.0], z), 1.0 + z[2]]
    return (q / np.linalg.norm(q)).tolist()


def make_world(root):
    """A world folder as build_designed_world.py leaves it: scenario, trajectory, ideal measurements. One camera per sighting."""
    n, cameras = len(IDS), sum(SIGHTINGS)
    objects = [circular(6.95e6 + 1e5 * i, 0.5 + 0.4 * i, 1.3 * i, 2.0 * i, 1.0 + 0.01 * i) for i in range(n)]
    pool = [circular(6.75e6 + 1e3 * i, 0.9 + 0.05 * i, 0.7 * i, 1.9 * i) for i in range(150)]
    x0, times = np.array(objects + pool), np.arange(0, SECONDS + 3.2 * 3600, STEP)      # scoring looks 3 h ahead
    states = np.stack([np.concatenate(orbit.propagate(x0[:, :3], x0[:, 3:], t)[:2], axis=1) for t in times])
    sun = np.array([1.5e11, 0.0, 0.0])
    used, aim = [], []
    for i, wanted in enumerate(SIGHTINGS):
        last = -1e9
        for _ in range(wanted):
            for k in range(6, int(SECONDS / STEP) - 6):
                if times[k] - last < 300 or (states[k, i, 0] < 0 and np.linalg.norm(states[k, i, 1:3]) < 6.5e6):
                    continue
                d = states[k, i, :3] - states[k, n:, :3]
                r = np.linalg.norm(d, axis=1)
                # the camera sees the lit side and looks above the horizon, so that Earth stays outside the field
                ok = [j for j in np.argsort(r) if j not in used and 3e5 < r[j] < 2e6 and d[j, 0] < 0 and np.dot(d[j], states[k, n + j, :3]) > 0]
                if ok:
                    used.append(int(ok[0])); aim.append(turning(d[ok[0]] / r[ok[0]], states[k, n + ok[0]], times[k])); last = times[k]
                    break
            else:
                raise RuntimeError('the synthetic world has too few sightings')
    keep = [*range(n), *(n + j for j in used)]
    bodies = np.zeros((len(times), 2, 6)); bodies[:, 0, :3] = sun; bodies[:, 1, :3] = [0, 0, -3.8e8]
    (root / 'native').mkdir(parents=True); (root / 'measurements/ideal').mkdir(parents=True)
    write_trajectory(root / 'native/trajectory.bin', np.concatenate([states[:, keep], bodies], axis=1), STEP, times[-1])
    camera = dict(projection='pinhole', width=WIDTH, height=HEIGHT, horizontal_fov_deg=FOV, exposure_s=0.01, aperture_m=0.05,
                  body_from_camera=dict(translation_m=[0, 0, 0], quaternion_xyzw=[0, 0, 0, 1]), pointing=dict(mode='body_fixed'))
    scenario = dict(fps=FPS, seed=9, epoch_utc='2026-10-12T00:00:00Z', dynamics=dict(gravity_mu_m3_s2=orbit.MU),
                    objects=[dict(instance_id=i, model_id='ball', size_m=6.0, albedo=0.3) for i in IDS],
                    observers=[dict(observer_id=f'o{k}', camera=camera, initial_state=state) for k, state in enumerate(aim)])
    (root / 'scenario.json').write_text(json.dumps(scenario), encoding='utf-8')
    reader = TrajectoryReader(root / 'native/trajectory.bin'); geometry = IdealGeometry(scenario, reader)
    parts = [x for t in range(0, SECONDS, 60) if (x := geometry.evaluate(t, 60, SECONDS * FPS)) is not None]
    x = {k: np.concatenate([p[k] for p in parts]) for k in parts[0]}; seen = x['sunlit'] & ~x['earth_occluded']; x = {k: v[seen] for k, v in x.items()}
    mid = np.arange(len(x['frame']))
    np.savez(root / 'measurements/ideal/l1-0000.npz', measurement_id=mid, **{k: x[k] for k in ('frame', 'observer', 'ra_rad', 'dec_rad', 'u_px', 'v_px')})
    np.savez(root / 'measurements/ideal/truth-0000.npz', measurement_id=mid, instance_id=x['instance_id'], apparent_mag=x['apparent_mag'])
    reader.close()
    directions = orbit.direction(*np.random.default_rng(3).uniform([0, -1.2], [6.28, 1.2], (20000, 2)).T)
    np.savez(root / 'stars.npz', direction=directions, vmag=np.random.default_rng(4).uniform(5, 10, 20000), limit=13.0, epoch=scenario['epoch_utc'])
    return cameras


def cluttered(root):
    """M2 on ideal directions of every frame (10 Hz) with 15 % missed and 0.2 false alarms in every image."""
    rng = np.random.default_rng(8)
    with np.load(root / 'measurements/ideal/l1-0000.npz') as z, np.load(root / 'measurements/ideal/truth-0000.npz') as b:
        f, o, ident = z['frame'].astype(int), z['observer'].astype(int), b['instance_id']; u = orbit.direction(z['ra_rad'], z['dec_rad'])
    observers = run_od.ideal.read_observers(root / 'native/trajectory.bin', len(IDS), sum(SIGHTINGS), SECONDS)
    scenario = json.loads((root / 'scenario.json').read_text(encoding='utf-8')); sigma = 15 * orbit.ARCSEC
    clean = m2.link(data.Measurements(f / FPS, o, u, np.full(len(f), sigma)), observers, FPS)[0]
    hit = rng.random(len(f)) > 0.15; f, o, u, ident = f[hit], o[hit], u[hit], ident[hit]
    e1, e2 = orbit.tangent_basis(u); u = u + rng.normal(0, sigma, (len(u), 1)) * e1 + rng.normal(0, sigma, (len(u), 1)) * e2; u /= np.linalg.norm(u, axis=1)[:, None]
    ff, oo, uu = [f], [o], [u]
    cameras = Cameras(scenario['observers'])
    for k in range(len(scenario['observers'])):
        n = rng.poisson(0.2 * SECONDS * FPS); t = rng.integers(0, SECONDS * FPS, n); edge = math.tan(math.radians(FOV / 2)); s = rng.uniform(-edge, edge, (n, 2)) * [1, HEIGHT / WIDTH]
        w = np.einsum('nij,nj->ni', cameras.pose(t / FPS, np.full(n, k))[0], np.column_stack([s, np.ones(n)])); ff.append(t); oo.append(np.full(n, k)); uu.append(w / np.linalg.norm(w, axis=1)[:, None])
    f, o, u = map(np.concatenate, (ff, oo, uu)); ident = np.r_[ident, np.full(len(f) - len(ident), -1)]
    found, rows = m2.link(data.Measurements(f / FPS, o, u, np.full(len(f), sigma)), observers, FPS, false_per_sr=run_od.false_alarm_density(root / 'scenario.json'))
    owners = [np.unique(ident[r], return_counts=True) for r in rows]; pure = [len(i) == 1 for i, _ in owners]; real = [i[0] != -1 for (i, _), p in zip(owners, pure) if p]
    objects = {(int(found[k].observer), int(ident[rows[k][0]])) for k in range(len(rows)) if pure[k] and ident[rows[k][0]] != -1}
    wanted = {(x.observer, i) for x in clean if x.n_detections >= 8 for i in [min(IDS, key=lambda i: _off(root, x, i))]}
    check('m2_clutter_real_passes_kept', wanted <= objects, f'{len(wanted & objects)}/{len(wanted)} passes')
    check('m2_clutter_no_false_tracklets', all(pure) and all(real), f'{len(f) - hit.sum()} false alarms, {len(rows)} tracklets, {pure.count(False)} mixed, {real.count(False)} false')


def thinning():
    """60 noiseless detections of a close pass, 2 Hz: every sample must lie on the true path, not on the chord between two detections."""
    def path(t):
        p = np.stack([7e3 * (t - 15.0), np.full(len(t), 3e5), 1e4 + 100 * t], 1); return p / np.linalg.norm(p, axis=1)[:, None]
    t = np.arange(60) * 0.5; still = data.ObserverStates(100.0, np.tile([7e6, 0, 0, 0, 7.5e3, 0.0], (3, 1, 1)))
    x = m2.link(data.Measurements(t, np.zeros(60, int), path(t), np.full(60, orbit.ARCSEC)), still, 2.0, false_per_sr=0.0)[0][0]
    worst = float(np.linalg.norm(x.u - path(x.t), axis=1).max() / orbit.ARCSEC)
    check('m2_samples_follow_the_curve', len(x.t) == 40 and worst < 0.2, f'worst {worst:.2f} arcsec')


def profile_camera(world, tmp):
    """The detector of a camera with a profile: default, then profile, then --sensor-config, then the options; the same for images and scorer."""
    profile = json.loads((ROOT / 'contracts/camera-profiles/star_tracker.json').read_text(encoding='utf-8')); own = profile['sensor']; default = sensor_model.settings()
    other = tmp / 'profile'; shutil.copytree(world, other); scenario = json.loads((other / 'scenario.json').read_text(encoding='utf-8'))
    for x in scenario['observers']:
        x['camera'].update({k: profile[k] for k in ('width', 'height', 'horizontal_fov_deg', 'exposure_s', 'aperture_m')}, profile='star_tracker')
    (other / 'scenario.json').write_text(json.dumps(scenario), encoding='utf-8'); camera = scenario['observers'][0]['camera']
    (tmp / 'sensor.json').write_text(json.dumps(dict(sensor=dict(enabled=True, read_noise_e=9.0, noise_seed=3))), encoding='utf-8')

    def used(**options):
        a = dict(world=other, stars=world / 'stars.npz', every=None, coverage='all', from_hour=0.0, to_hour=1.0, observers=None, noise=['clean', 'noisy'], block=100, sensor_config=None, noise_seed=None, aperture=None, star_removal='both', catalogue_error=[0.0, 0.0], objects=None, release=None, gpu=False)
        settings = chain.settle(SimpleNamespace(**dict(a, **options)))[-1]; return {name: sensor_model.Sensor(camera, s) for name, s in settings['sensors'].items()}, settings
    plain, settings = used(); wanted = sensor_model.Sensor(camera, dict(mesh_calibration=None))
    check('camera_profile_reaches_the_detector', any(own[k] != default[k] for k in own) and all(q.settings == dict(wanted.settings, noise=name == 'noisy') for name, q in plain.items()) and settings['aperture_m'] == profile['aperture_m'],
          f'{ {k: plain["noisy"].settings[k] for k in own} }')
    q = used(sensor_config=tmp / 'sensor.json')[0]['noisy'].settings; check('sensor_config_overrides_the_profile', q['read_noise_e'] == 9.0 and q['noise_seed'] == 3 and all(q[k] == own[k] for k in own if k != 'read_noise_e'))
    q = used(sensor_config=tmp / 'sensor.json', noise_seed=8, aperture=0.02)[0]['noisy']; check('options_override_the_sensor_config', q.settings['noise_seed'] == 8 and q.aperture_m == 0.02 and q.settings['read_noise_e'] == 9.0)


def world_record(world, tmp):
    """A pass with a hole of 5 s: two events for a version 2 world, one pass for the scorer. Scoring must refuse, not drop the object.
    Version 3 counts like the scorer: same list, nothing refused."""
    other = tmp / 'hole'; shutil.copytree(world, other); folder = other / 'measurements/ideal'; spec = json.loads((ROOT / 'scenarios/specs/designed-world-v2.json').read_text(encoding='utf-8'))
    spec['conditions']['duration_s'] = SECONDS; needed = spec['conditions']['eligible_min_events']

    def record():
        events = events_from_rows(folder, data.world_gap_frames(spec['conditions'], FPS)); (other / 'designed-world.json').write_text(json.dumps(dict(spec=spec, objects=[dict(instance_id=i, events=len(events.get(i, []))) for i in IDS])), encoding='utf-8'); return {i: len(e) for i, e in events.items()}

    def refused(window=(0, SECONDS)):
        try:
            scoring.check_world_record(scoring.Truth(folder, other / 'scenario.json', other / 'native/trajectory.bin'), folder, window, needed)
        except ValueError as error:
            return str(error)
        return ''
    before = record(); same = refused()
    with np.load(folder / 'l1-0000.npz') as z, np.load(folder / 'truth-0000.npz') as b:
        rows, truth = {k: z[k] for k in z.files}, {k: b[k] for k in b.files}
    k = np.flatnonzero(truth['instance_id'] == IDS[-1]); k = k[rows['observer'][k] == rows['observer'][k[0]]]; middle = int(np.median(rows['frame'][k])); keep = np.ones(len(rows['frame']), bool)
    keep[k[np.abs(rows['frame'][k] - middle) < 2.5 * FPS]] = False
    np.savez(folder / 'l1-0000.npz', **{n: v[keep] for n, v in rows.items()}); np.savez(folder / 'truth-0000.npz', **{n: v[keep] for n, v in truth.items()})
    after = record(); told = refused()
    check('eligible_objects_as_the_world_recorded', not same and after[IDS[-1]] == before[IDS[-1]] + 1 == needed and str(IDS[-1]) in told and not refused((0, SECONDS / 2)), told[:140])
    old, spec = spec, json.loads((ROOT / 'scenarios/specs/designed-world-v3.json').read_text(encoding='utf-8')); spec['conditions']['duration_s'] = SECONDS
    now = record(); told = refused(); check('version_3_counts_like_the_scorer', now == before and not told, told[:140]); spec = old; record()
    code, text = call(chain.main, '--world', other, '--output', tmp / 'hole-run', '--stars', world / 'stars.npz', '--to-hour', SECONDS / 3600, '--workers', 1)
    check('chain_refuses_before_making_images', code not in (0, None) and 'eligible' in text and not (tmp / 'hole-run/parts').exists(), text.strip()[-120:])


def recorded_programs():
    """Every module of the project that makes the images or the results must be in the list whose hashes decide about continuing."""
    code = ('import json, sys; from pathlib import Path; root = Path(sys.argv[1]); sys.path.insert(0, str(root)); names = lambda: sorted({Path(m.__file__).resolve().relative_to(root).as_posix() '
            'for m in list(sys.modules.values()) if getattr(m, "__file__", None) and Path(m.__file__).resolve().is_relative_to(root) and ".setup-cache" not in m.__file__ and Path(m.__file__).name != "__init__.py"}); '
            'import tools.image_spots; a = names(); import tools.run_image_chain; print(json.dumps([a, names()]))')
    run = subprocess.run([sys.executable, '-B', '-c', code, str(ROOT)], capture_output=True, text=True); images, results = json.loads(run.stdout) if run.returncode == 0 else ([run.stderr[-300:]], [])
    images = [*images, Path(chain.__file__).resolve().relative_to(ROOT).as_posix()]      # it chooses the images and gives each spot its time
    no_effect = {'od/data.py'}, {'adapter/provenance.py', 'od/parallel.py'}      # containers for M2 to M5; who made it, and how the work is shared out
    missing = set(images) - set(chain.SOURCES) - no_effect[0], set(results) - set(chain.SOURCES) - set(chain.RESULT_SOURCES) - no_effect[1]
    check('every_program_is_recorded', not any(missing) and len(images) > 5, f'images {sorted(missing[0])}, results {sorted(missing[1])}')


def star_memory(world, tmp):
    """Blocks give what one camera gives that runs without a break: whole, cut anywhere, made in any order, or only the middle of it.
    M1 misses a fifth of the stars here, so that lights stand still that no catalogue knows."""
    scenario = json.loads((world / 'scenario.json').read_text(encoding='utf-8')); every, start = 5, 10
    with np.load(world / 'stars.npz') as z:
        stars, vmag = z['direction'], z['vmag']
    camera = scenario['observers'][0]['camera']; sensors = {'noisy': sensor_model.settings(dict(sensor_model.profile_settings(camera), mesh_calibration=None))}
    image_spots.setup(world, scenario, stars, vmag, sensors, dict(method='both', catalogue_error=[0.2, 0.2]), start, every); scene = image_spots._WORK['scenes']['noisy']; q = scene.sensor
    told, optics = image_spots._WORK['told']['noisy'], image_spots._WORK['optics']['noisy']; spots, fixed = [], []
    plan = np.array([(o, f, 0) for o in (0, 1) for f in range(start, start + 41 * every, every)])
    for o in (0, 1):        # the plain way: every image in order, each offered to the memory after it was searched
        memory = star_removal.SkyMemory(optics)
        for f in plan[plan[:, 0] == o, 1].tolist():
            r, bodies = bodies_at(scene, o, f); image = q.counts(q.expose(scene.light(o, f)[0], (o, f))); s = star_removal.by_both(image, r, f / FPS, optics, *told, memory, bodies); memory.add(image, r, f / FPS, bodies)
            for kind, out in ((m1.TARGET, spots), (star_removal.FIXED, fixed)):
                k = s['kind'] == kind; out.append(np.column_stack([np.full(k.sum(), o), np.full(k.sum(), f), s['direction'][k], s['sigma_rad'][k]]))
    spots, fixed = np.concatenate(spots), np.concatenate(fixed)

    def blocks(cuts, rows=plan, forward=False):
        names = [(tmp / f'memory-{forward}-{len(rows)}-{len(cuts)}-{i}.npz', x) for i, x in enumerate(np.split(rows, cuts))]; got = []; image_spots._WORK.pop('memory', None)
        for path, x in names if forward else reversed(names):       # backwards every block starts without a memory; forwards it takes over the one of the block before
            image_spots.block(path, x)
        for path, _ in names:
            with np.load(path) as z:
                got.append((z['spots_noisy'], z['fixed_noisy'][:, :6]))
        return [np.concatenate(x) for x in zip(*got)]
    same = [all(np.array_equal(a, b) for a, b in zip(blocks(cuts), (spots, fixed))) for cuts in ([], [1, 18, 47, 60])]
    middle = plan[(plan[:, 1] > start + 100) & (plan[:, 1] < start + 150)]; part = [x[(x[:, 1] > start + 100) & (x[:, 1] < start + 150)] for x in (spots, fixed)]
    same.append(all(np.array_equal(a, b) for a, b in zip(blocks([3], middle), part)))
    of = lambda x, rows: x[np.isin(x[:, 0] * 1e6 + x[:, 1], rows[:, 0] * 1e6 + rows[:, 1])]  # noqa: E731
    holes = plan[np.random.default_rng(4).random(len(plan)) < 0.5]; far = plan[(plan[:, 1] < start + 60) | (plan[:, 1] > start + 170)]; taken = []
    for rows, cuts in ((plan, [1, 18, 47, 60]), (holes, [3, 9, 10, 25]), (far, [5, 12, 20])):
        taken.append(all(np.array_equal(a, of(b, rows)) for a, b in zip(blocks(cuts, rows, forward=True), (spots, fixed))))
    check('a_block_that_takes_over_the_memory_gives_the_same', all(taken) and len(of(spots, holes)) > 10, f'every image, with holes, with a long gap: {taken}')
    check('star_memory_does_not_depend_on_the_blocks', all(same) and len(spots) > 20, f'whole, cut, middle only: {same}; {len(spots)} spots')
    scene.reader.close(); image_spots._WORK.clear()
    ours = {tuple(x) for x in fixed.tolist()}; check('fixed_lights_are_kept_apart', len(fixed) > 20 and not ours & {tuple(x) for x in spots.tolist()}, f'{len(fixed)} fixed lights in {len(plan)} images')
    late = [star_removal.remembered(f, start, every, FPS) for f in (start, start + 1, start + 10, start + 11, start + 400)]
    check('memory_holds_one_image_per_second', late[:3] == [[], [start], [start]] and late[3] == [start, start + 10] and late[4] == list(range(start + 320, start + 400, 10)), str(late))


def loss_judge(table):
    """verify_image_worlds.py must not pass a table in which M4 joined nothing, or lost a bright object."""
    def verdict(change):
        r = json.loads(json.dumps(table))
        for s in r['subsets']:
            s.update(eligible=8, found=8, pair_precision=1.0, lost=dict.fromkeys(losses.STAGES, 0)); change(s)
        verify_image_worlds.FAILED.clear()
        with contextlib.redirect_stdout(io.StringIO()):
            verify_image_worlds.judge(r)
        return set(verify_image_worlds.FAILED) & {'pairs_right', 'bright_objects_not_lost_by_software'}
    nothing = verdict(lambda s: s.update(found=0, pair_precision=None)); one = [verdict(lambda s, k=k: s['lost'].update({k: 1})) for k in ('M3', 'M4')]
    check('world_check_sees_a_dead_m4', not verdict(lambda s: None) and 'pairs_right' in nothing and all('bright_objects_not_lost_by_software' in x for x in one), f'{nothing} {one}')


def _off(root, x, instance):
    with np.load(root / 'measurements/ideal/l1-0000.npz') as z, np.load(root / 'measurements/ideal/truth-0000.npz') as b:
        k = np.flatnonzero((b['instance_id'] == instance) & (z['observer'] == x.observer) & (z['frame'] == round(x.t_start * FPS)))
        return np.linalg.norm(orbit.direction(z['ra_rad'][k], z['dec_rad'][k]) - x.u[0], axis=1).min() if len(k) else np.inf


def main():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp); world = tmp / 'world'; make_world(world); out = tmp / 'run'
        recorded_programs(); star_memory(world, tmp); cluttered(world); thinning(); profile_camera(world, tmp); world_record(world, tmp)

        # the plan of a full run needs no truth; the reduced one says that it does
        full = chain.frame_plan(chain.PlanSettings(every=1, coverage='all', seconds=(0, SECONDS)), sum(SIGHTINGS), FPS)
        check('plan_all_is_a_plain_grid', len(full) == sum(SIGHTINGS) * SECONDS * FPS and chain.default_every(10) == 1 and chain.default_every(30) == 30, f'{len(full)} images')
        settings = chain.PlanSettings(every=EVERY, coverage='events', seconds=(0, SECONDS), pad=5, target_free=(6, 10.0))
        plan = chain.frame_plan(settings, sum(SIGHTINGS), FPS, world / 'measurements/ideal'); free = plan[plan[:, 2] == chain.TARGET_FREE]
        with np.load(world / 'measurements/ideal/l1-0000.npz') as z:
            seen = {(int(a), int(b)) for a, b in zip(z['observer'], z['frame'])}
        planned = {(int(a), int(b)) for a, b, _ in plan}
        check('plan_events_covers_passes', {x for x in seen if x[1] % EVERY == 0} <= planned and len(planned) == len(plan) > len({x for x in seen if x[1] % EVERY == 0}))
        check('plan_target_free', len(free) == 120 and not {(int(a), int(b)) for a, b, _ in free} & seen, f'{len(free)} images')

        args = ['--world', world, '--output', out, '--stars', world / 'stars.npz', '--every', EVERY, '--coverage', 'events', '--target-free', 6, 10,
                '--to-hour', SECONDS / 3600, '--noise', 'clean', 'noisy', '--workers', 2]
        refused = []
        for extra, word in ((['--catalogue-error', 0.2, 2], '0.02 = 2 %'), (['--catalogue-error', 0.2, 1], '0.02 = 2 %'), (['--catalogue-error', 0.2, -0.1], '0.02 = 2 %'), (['--catalogue-error', -0.1, 0], '0.02 = 2 %'), (['--catalogue-error', 'nan', 0], '0.02 = 2 %'),
                            (['--catalogue-error', 'inf', 0], '0.02 = 2 %'), (['--catalogue-error', 0, 0.9999999], 'no star'), (['--objects', IDS[0], 555, 556], '[555, 556]')):
            code, text = call(chain.main, *args, *extra); refused.append(code not in (0, None) and word in text and not out.exists())
        check('wrong_options_stop_before_anything_is_made', all(refused), str(refused))
        code, text = call(chain.main, *args)
        check('chain_runs', code == 0, '' if code == 0 else text[-1500:])
        if code:
            return
        percents = [float(x) for x in re.findall(r'^影像與 M1 ([\d.]+)%', text, re.M)]
        check('progress_rises_to_100', percents == sorted(percents) and len(percents) > 3 and percents[-1] == 100, str(percents[-3:]))
        for noise in ('clean', 'noisy'):
            score = json.loads((out / noise / 'od/score.json').read_text(encoding='utf-8')); table = json.loads((out / noise / 'od/losses.json').read_text(encoding='utf-8'))
            stages = table['objects']['stages']
            check(f'{noise}_objects_found', score['eligible'] == 2 and score['found'] == 2 and score['pair_precision'] == 1.0, f'{score["found"]}/{score["eligible"]}')
            check(f'{noise}_losses_add_up', sum(stages.values()) + table['objects']['passed'] == score['eligible'] and
                  sum(table['pairs']['stages'].values()) + table['pairs']['joined'] == table['pairs']['total'], json.dumps(stages))
            z, meta = detections.read(out / noise / 'detections.npz')
            check(f'{noise}_sigma_is_m1s', len(np.unique(z.sigma)) > len(z.t) / 2 and np.median(z.sigma) < 0.2 * math.radians(FOV) / WIDTH, f'median {np.median(z.sigma) / orbit.ARCSEC:.1f} arcsec')
        loss_judge(table)
        with np.load(out / 'clean/detections.npz') as z:
            told = json.loads((out / 'chain.json').read_text(encoding='utf-8'))['settings']; check('stars_told_are_recorded', told['star_removal'].get('stars_told') == told['stars'] > 0, str(told['star_removal']))
        check('detections_have_no_truth', set(z.files) == {'t', 'observer', 'u', 'sigma', 'meta'})
        with np.load(out / 'noisy/fixed-lights.npz') as z:
            about = json.loads(str(z['meta'])); told = json.loads((out / 'noisy/od/losses.json').read_text(encoding='utf-8'))['fixed_lights']
            check('fixed_lights_are_counted', about['count'] == told['count'] == len(z['t']) and about['used_for_orbits'] is told['used_for_orbits'] is False, str(told))
        check('fixed_lights_cannot_be_read_as_detections', raises(ValueError, detections.read, out / 'noisy/fixed-lights.npz'))
        check('m2_to_m5_do_not_read_truth', not any(w in x.lower() for x in words_in_code(ROOT / 'od/detections.py') for w in ('truth', 'instance', 'scoring')))
        check('no_images_stored', not [p for p in out.rglob('*') if p.suffix in ('.png', '.raw', '.exr')])

        # interruption: only the missing part is made again, and the result is the same; other settings are refused
        before = detections.read(out / 'noisy/detections.npz')[0]
        parts = sorted((out / 'parts').glob('*.npz')); kept = {p: p.stat().st_mtime_ns for p in parts[1:]}; parts[0].unlink()
        for name in ('clean', 'noisy'):
            (out / name / 'detections.npz').unlink()
        code, text = call(chain.main, *args); after = detections.read(out / 'noisy/detections.npz')[0]
        check('resume_same_result', code == 0 and all(np.array_equal(getattr(before, k), getattr(after, k)) for k in ('t', 'observer', 'u', 'sigma'))
              and all(p.stat().st_mtime_ns == t for p, t in kept.items()), text[-300:] if code else f'{len(kept)} of {len(parts)} parts kept')
        code, text = call(chain.main, *args, '--aperture', 0.1)
        check('resume_refuses_other_settings', code not in (0, None) and 'aperture' in text, text.strip()[-120:])

        for name, extra in (('star_removal', ['--star-removal', 'm1']), ('catalogue', ['--catalogue-error', 0.2, 0])):
            code, text = call(chain.main, *args, *extra); check(f'resume_refuses_other_{name}', code not in (0, None) and 'star_removal' in text, text.strip()[-120:])
        for name, changed in (('brightness_model', 'earthshine.py'), ('chain_program', 'run_image_chain.py')):
            chain.file_hash = lambda path, changed=changed: 'changed' if Path(path).name == changed else sha256_file(path)
            code, text = call(chain.main, *args, '--images-only'); chain.file_hash = sha256_file
            check(f'resume_refuses_other_{name}', code not in (0, None) and 'sources' in text, text.strip()[-120:])

        # results made by other programs, limits or brightness subsets are not shown again as if they were new
        losses_file = out / 'clean/od/losses.json'; kept = losses_file.read_bytes(); strict = json.loads(score_od.DEFAULT_CONFIG.read_text(encoding='utf-8')); strict['limits']['pos_err_m'] = 1e-9
        (tmp / 'strict.json').write_text(json.dumps(strict), encoding='utf-8'); old = chain.RESULT_SOURCES; told = []
        for name, extra in (('config', ['--config', tmp / 'strict.json']), ('mag_limits', ['--mag-limits', 3]), ('od/m2.py', [])):
            if not extra:
                chain.file_hash = lambda path, real=chain.file_hash: 'changed' if Path(path).name == 'm2.py' else real(path)
            code, text = call(chain.main, *args, *extra); told.append(code not in (0, None) and name in text)
        chain.file_hash = sha256_file
        check('resume_refuses_stale_results', all(told) and losses_file.read_bytes() == kept and 'od/m4.py' in old, str(told))
        code, text = call(chain.main, *args, '--config', tmp / 'strict.json', '--result', 'strict'); s = json.loads((out / 'clean/strict/score.json').read_text(encoding='utf-8')) if code == 0 else {}
        check('new_result_from_the_same_images', code == 0 and s['orbit_pass'] == 0 and losses_file.read_bytes() == kept, text[-300:] if code else '')

        # another world, or a second score on top of the first
        other = tmp / 'other'; shutil.copytree(world, other); (other / 'scenario.json').write_text((world / 'scenario.json').read_text(encoding='utf-8') + ' ', encoding='utf-8')
        code, text = call(losses.main, '--run', out, '--noise', 'clean', '--world', other, '--output', tmp / 'x.json'); again, _ = call(losses.main, '--run', out, '--noise', 'clean', '--world', world)
        check('scorer_refuses_other_world_and_overwriting', code not in (0, None) and 'scenario.json' in text and again not in (0, None) and losses_file.read_bytes() == kept, text.strip()[-120:])

        # the seam for the stage: same methods as the ideal world
        from stage.world import ImageWorld
        stage = ImageWorld(world, out / 'clean/detections.npz'); job, payload, _ = stage.phone_input([0, 1])
        with np.load(io.BytesIO(payload)) as z:
            check('stage_phone_gets_m1_spots', job['images'] is None and job['rates_hz'] == [FPS / EVERY] * 2 and set(z['observer']) <= {0, 1} and len(z['t']) > 10, f'{len(z["t"])} spots')
        a = [str(x) for x in stage.od_arguments()]
        code, text = call(run_od.main, *a, '--observers', 0, 1, '--tracks-only', '--workers', 1, '--output', tmp / 'share')
        check('stage_arguments_work', code == 0 and data.read_tracks(tmp / 'share/tracks.bin')[2]['provenance'] == job['provenance'], text[-300:] if code else '')
        phone_runs_m1(world, out, tmp)
        phone_test_junk(world, out, tmp)
        show_files(world, out, tmp)
        thinned_spots(tmp)
        check('detections_of_another_world_refused', raises(ValueError, wrong_world, world, out, tmp))


def phone_runs_m1(world, out, tmp):
    """The phone gets images instead of spots and must end with the tracks file the laptop makes from its own M1."""
    from stage import phone
    from stage.compare import compare_tracks, load_tolerance
    from stage.control import PHONE_CONFIG, SIMULATED_PHONE
    from stage.processes import Child
    from stage.world import ImageWorld
    from tools import make_phone_images
    args = ['--chain', out, '--world', world, '--stars', world / 'stars.npz', '--noise', 'noisy', '--observers', 0, 1]
    whole, made = make_phone_images.phone_data.image_message, []

    def full_disk(*x):
        made.append(1)
        if len(made) > 20:
            raise OSError('disk full')
        return whole(*x)
    make_phone_images.phone_data.image_message = full_disk
    try:
        code, text = call(make_phone_images.main, *args)
    finally:
        make_phone_images.phone_data.image_message = whole
    stopped = ImageWorld(world, out / 'noisy/detections.npz')
    check('phone_images_interrupted_the_stage_still_sends_spots', code == 1 and 'disk full' in text and stopped.phone_images([0, 1]) is None and stopped.phone_input([0, 1])[0]['images'] is None, text[-300:])
    code, text = call(make_phone_images.main, *args); check('phone_images_are_made_after_an_interruption', code == 0, text[-800:])
    if code:
        return
    stage = ImageWorld(world, out / 'noisy/detections.npz'); images = stage.phone_images([0, 1]); job, payload, observers = stage.phone_input([0, 1]); job['run_id'] = 'images'
    with np.load(io.BytesIO(payload)) as z:
        check('phone_gets_images_and_no_spots', len(z['t']) == 0 < len(z['star_direction']) and z['star_counts'].shape == (2, len(z['star_direction'])) and job['images']['count'] > 50 and images.is_file(), str(job['images']))
    check('without_images_for_these_cameras_spots_are_sent', stage.phone_images([0]) is None and stage.phone_input([0])[0]['images'] is None)
    code, text = call(run_od.main, *stage.od_arguments(), '--observers', 0, 1, '--tracks-only', '--workers', 1, '--output', tmp / 'own'); own = tmp / 'own/tracks.bin'

    def ask(name, stream):
        child = Child(SIMULATED_PHONE); link = phone.SocketLink('127.0.0.1', int(next(child.lines).split()[1])); path = tmp / f'phone-{name}.bin'; heard = []
        try:
            path.write_bytes(phone.fetch(link, job, payload, 120.0, lambda **x: heard.append(x), stream)); phone.check_tracks(path, job, payload, observers, 0.01)
        except phone.PhoneLost as error:
            return str(error), heard
        finally:
            link.close(); child.stop()
        return path, heard
    path, heard = ask('good', images); result = compare_tracks(path, own, load_tolerance(PHONE_CONFIG)) if isinstance(path, Path) else dict(problem=path, tracklets=0, largest={})
    check('phone_with_images_finds_what_the_laptop_finds', result['problem'] is None and result['tracklets'] >= 2 and result['largest']['direction_arcsec'] == 0 and result['other_count'] == 0, str(result))
    counts = [x['images'] for x in heard if 'images' in x]; check('phone_tells_how_many_images_it_has_done', counts == sorted(counts) and counts[-1] == job['images']['count'], str(counts[-3:]))
    lines = images.read_bytes(); (tmp / 'changed').write_bytes(lines[:-20] + bytes([lines[-20] ^ 1]) + lines[-19:]); reason, _ = ask('changed', tmp / 'changed')
    check('phone_refuses_a_damaged_image', isinstance(reason, str) and '影像' in reason, str(reason))
    images.write_bytes(lines[:-20]); check('an_incomplete_file_of_images_is_refused_before_it_is_sent', raises(ValueError, stage.phone_images, [0, 1])); images.write_bytes(lines)
    code, text = call(make_phone_images.main, *args); check('phone_images_can_be_made_again', code == 0 and images.read_bytes() == lines, text[-300:])
    with (out / 'noisy/detections.npz').open('rb') as f:
        kept = f.read()
    z, meta = detections.read(out / 'noisy/detections.npz'); detections.write(out / 'noisy/detections.npz', Measurements(z.t[1:], z.observer[1:], z.u[1:], z.sigma[1:]), meta)
    check('images_of_other_detections_are_refused', raises(ValueError, ImageWorld(world, out / 'noisy/detections.npz').phone_images, [0, 1])); (out / 'noisy/detections.npz').write_bytes(kept)


def phone_test_junk(world, out, tmp):
    """run_phone_test.py --tests junk with images, as on the emulator, here against the simulated phone."""
    from stage.control import SIMULATED_PHONE
    from stage.processes import Child
    from tools import run_phone_test
    child = Child(SIMULATED_PHONE, '--repeat')
    try:
        code, text = call(run_phone_test.main, '--world', world, '--detections', out / 'noisy/detections.npz', '--observers', 0, 1, '--tests', 'junk',
                          '--address', f'127.0.0.1:{int(next(child.lines).split()[1])}', '--output', tmp / 'phone-test')
    finally:
        child.stop()
    record = json.loads((tmp / 'phone-test/result.json').read_text(encoding='utf-8'))
    check('phone_refuses_damaged_images_and_does_the_next_job', code == 0 and sum(x.startswith('image') for x in record['tests']['junk'].get('lines', [])) == 5, text[-500:])


def show_files(world, out, tmp):
    """prepare_show.py takes the camera run_stage.py takes by itself, and lists every file as it is; a sealed world stays closed without its record."""
    from stage.world import ImageWorld, images_folder
    from tools import prepare_show
    args = ['--world', world, '--chain', out, '--noise', 'clean', '--stars', world / 'stars.npz']; code, text = call(prepare_show.main, *args, '--output', tmp / 'show')
    x = json.loads((tmp / 'show/show.json').read_text(encoding='utf-8')) if code == 0 else dict(files={}, phone_observers=None); stage = ImageWorld(world, out / 'clean/detections.npz'); files = [f for v in x['files'].values() for f in v]
    check('show_files_are_listed', code == 0 and 'seed' in x and x['every'] >= 1 and x['phone_images'] == json.loads(str(np.load(out / 'clean' / images_folder(x['phone_observers']) / 'known.npz')['meta']))['images']['count'] and x['phone_deadline_s'] >= 60 + 2 * .0495 * x['phone_images'] and x['phone_observers'] == [stage.busiest()] and stage.phone_images(x['phone_observers']) is not None and set(x['files']) == {'world', 'spots', 'phone', 'stars'} and len(files) >= 9
          and all(sha256_file(tmp / f['file']) == f['sha256'] and (tmp / f['file']).stat().st_size == f['bytes'] for f in files), text[-300:])
    sealed = tmp / 'sealed'; shutil.copytree(world, sealed); scenario = json.loads((world / 'scenario.json').read_text(encoding='utf-8')); (sealed / 'scenario.json').write_text(json.dumps(dict(scenario, seed=301)), encoding='utf-8')
    told = [call(chain.main, '--world', sealed, '--stars', world / 'stars.npz', '--output', tmp / 'sealed-run', *extra) for extra in ([], ['--release', tmp / 'none.json'])]
    check('sealed_seeds_need_their_release', all(code not in (0, None) for code, _ in told) and not (tmp / 'sealed-run').exists(), str([c for c, _ in told])[:200])


def thinned_spots(tmp):
    """thin_spots.py: at 10 Hz M1 compares an image with the same earlier ones at every rate, so its spots do not depend on the rate."""
    from tools import thin_spots
    same = all(star_removal.remembered(f, 0, n, FPS) == star_removal.remembered(f, 0, 1, FPS) for n in (2, 5, 10) for f in range(0, 400, n)); frame = np.arange(41); u = np.tile([0.0, 0.0, 1.0], (41, 1)); source, out = tmp / 'dense.npz', tmp / 'thin.npz'
    detections.write(source, Measurements(frame / FPS, np.zeros(41, np.int64), u, np.full(41, 1e-5)), dict(rate_hz=float(FPS), frame_plan=dict(every=1), provenance={}, window_s=[0, 5]))
    code, _ = call(thin_spots.main, '--detections', source, '--every', 5, '--output', out); z, meta = detections.read(out); wrong = [call(thin_spots.main, '--detections', x, '--every', n, '--output', tmp / 'no.npz')[0] for x, n in ((source, 3), (out, 2))]
    check('thinned_spots_are_those_of_a_slower_camera', same and code == 0 and np.rint(z.t * FPS).tolist() == list(range(0, 41, 5)) and meta['rate_hz'] == 2 and meta['frame_plan']['every'] == 5 and wrong == [1, 1] and not (tmp / 'no.npz').exists())


def wrong_world(world, out, tmp):
    text = (world / 'scenario.json').read_text(encoding='utf-8'); (tmp / 'scenario.json').write_text(text + ' ', encoding='utf-8')
    with contextlib.redirect_stdout(io.StringIO()):
        run_od.load_measurements(SimpleNamespace(detections=out / 'clean/detections.npz', scenario=tmp / 'scenario.json', trajectory=world / 'native/trajectory.bin', observers=None))


if __name__ == '__main__':
    recorded_programs() if sys.argv[1:] == ['--only-programs'] else main()
    print(f'{"FAILED: " + ", ".join(FAILED) if FAILED else "ALL PASSED"}')
    raise SystemExit(bool(FAILED))
