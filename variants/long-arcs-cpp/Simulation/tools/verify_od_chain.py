"""Production M2-M5 (Simulation/od): a small synthetic two-body world, from measurement files to a scored catalogue.

No git-ignored inputs, a few seconds. The comparison with the prototype on real cases is verify_od_prototype.py.
"""
import ast
import contextlib
import copy
import dataclasses
import inspect
import io
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from od import data, ideal, m2, m3, m4, m5, orbit, scoring
from tools import run_ideal_measurements, run_od, score_od

import numpy as np

from adapter.provenance import read_progress
from blocks.ideal_geometry import quat_matrix
from blocks.trajectory_reader import write_trajectory
from blocks.truth_columns import truth_columns

FPS, STEP, HOURS = 10, 10.0, 1.0
NOISE_ARCSEC = 1.0
N_OBSERVERS = 24
IDS = [901, 17, 402]                 # instance ids, unrelated to the order of the objects
ARCS = [3, 3, 2]                     # sightings per object; the last object stays below three
TRUTH_WORDS = ('truth', 'instance_id', 'measurement_id', 'object_id', 'target_id', 'prototype', 'scoring')
PUBLIC = {m2.link: {'measurements', 'observers', 'fps', 'progress', 'false_per_sr'},
          m3.find_candidates: {'tracklets', 'workers', 'progress'},
          m4.associate: {'tracklets', 'candidates', 'workers', 'progress'},
          m5.refine: {'tracklets', 'groups', 'progress'}}
SAMPLED = ('t', 'u', 'sigma', 'pos', 'vel', 'pos_sigma')
FIELDS = {data.Measurements: {'t', 'observer', 'u', 'sigma'},
          data.Tracklet: {'observer', 'n_detections', 't_start', 't_end', 't', 'u', 'sigma', 'pos', 'vel', 'satellite', 'pos_sigma'},
          data.Candidates: {'t_ref', 'states', 'covs', 'chi2'},
          data.Group: {'tracklets', 'fit'}, data.Fit: {'t_epoch', 'state', 'cov', 'chi2'}}


def circular(radius, inc, raan, phase, stretch=1.0):
    """State of an orbit at its apsis; stretch scales the circular speed."""
    x = np.array([np.cos(raan), np.sin(raan), 0.0])
    y = np.array([-np.sin(raan) * np.cos(inc), np.cos(raan) * np.cos(inc), np.sin(inc)])
    speed = stretch * np.sqrt(orbit.MU / radius)
    return np.r_[radius * (np.cos(phase) * x + np.sin(phase) * y), speed * (np.cos(phase) * y - np.sin(phase) * x)]


def make_world(root):
    """Files as the ideal layer writes them. Each sighting is 20 s long and at most 2,000 km away."""
    rng = np.random.default_rng(5)
    objects = [circular(6.95e6 + 1e5 * i, 0.5 + 0.4 * i, 1.3 * i, 2.0 * i, 1.0 + 0.01 * i) for i in range(len(IDS))]
    observers = [circular(6.928e6, 0.9, 0.7 * i, 1.9 * i) for i in range(N_OBSERVERS)]
    x0 = np.array(objects + observers)
    times = np.arange(0, 4.2 * 3600 + STEP, STEP)
    states = np.empty((len(times), len(x0), 6))
    for k, t in enumerate(times):
        r, v, _ = orbit.propagate(x0[:, :3], x0[:, 3:], t)
        states[k] = np.c_[r, v]
    (root / 'ideal').mkdir(parents=True)
    write_trajectory(root / 'trajectory.bin', states, STEP, times[-1])
    scenario = dict(fps=FPS, objects=[dict(instance_id=i) for i in IDS], observers=[dict(id=k) for k in range(N_OBSERVERS)],
                    dynamics=dict(gravity_mu_m3_s2=orbit.MU))
    (root / 'scenario.json').write_text(json.dumps(scenario), encoding='utf-8')

    rows = []
    n = len(IDS)
    for i, wanted in enumerate(ARCS):
        got, last = 0, -900.0
        for k in range(6, int(HOURS * 3600 / STEP) - 6):
            if got == wanted or times[k] - last < 900:
                continue
            d = np.linalg.norm(states[k, n:, :3] - states[k, i, :3], axis=1)
            j = int(np.argmin(d))
            if d[j] > 2e6:
                continue
            frames = int(times[k] * FPS) + np.arange(20 * FPS)
            a, _, _ = orbit.propagate(np.tile(x0[i, :3], (len(frames), 1)), np.tile(x0[i, 3:], (len(frames), 1)), frames / FPS)
            b, _, _ = orbit.propagate(np.tile(x0[n + j, :3], (len(frames), 1)), np.tile(x0[n + j, 3:], (len(frames), 1)), frames / FPS)
            u = (a - b) / np.linalg.norm(a - b, axis=1)[:, None]
            rows += [(f, j, np.arctan2(w[1], w[0]) % (2 * np.pi), np.arcsin(w[2]), IDS[i]) for f, w in zip(frames, u)]
            got, last = got + 1, times[k]
        if got < wanted:
            raise RuntimeError(f'the synthetic world shows object {i} only {got} times')
    rows.sort(key=lambda r: r[:2])
    for part, chunk in enumerate((rows[:len(rows) // 2], rows[len(rows) // 2:])):
        frame, observer, ra, dec, iid = map(np.array, zip(*chunk))
        mid = np.arange(len(chunk)) + 10_000 * part + 7
        np.savez(root / 'ideal' / f'l1-{part:04d}.npz', measurement_id=mid, frame=frame, observer=observer, ra_rad=ra, dec_rad=dec)
        np.savez(root / 'ideal' / f'truth-{part:04d}.npz', measurement_id=mid, instance_id=iid)
    return states


def call(main, *args):
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main([str(a) for a in args])
    except SystemExit as error:
        code = error.code
    return code, out.getvalue()


def raises(kind, fn, *args, **kw):
    try:
        fn(*args, **kw)
    except kind:
        return True
    return False


def words_in_code(path):
    """Identifiers, imports and strings of a source file; docstrings and comments do not count."""
    tree = ast.parse(path.read_text(encoding='utf-8'))
    docs = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef))
            and n.body and isinstance(n.body[0], ast.Expr)}
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
            yield n.value
        for key in ('id', 'attr', 'arg', 'name', 'module'):
            if isinstance(getattr(n, key, None), str):
                yield getattr(n, key)


def same_fields(a, b):
    return len(a) == len(b) and all(np.array_equal(getattr(x, f.name), getattr(y, f.name))
                                    for x, y in zip(a, b) for f in dataclasses.fields(x))


def check_identity(check, root):
    """Which object a tracklet shows does not depend on the limiting magnitude, and noise stays noise.

    One camera with limit V 7. The targets move side by side in straight lines, 500 km away; their sizes give the magnitudes."""
    half, step, seconds = np.sqrt(0.5), 2.0, 40; t = np.arange(0, seconds + step, step); here = np.array([7.0e6, 0, 0]); sun = np.array([1.5e11, -2e10, 0])
    lines = dict(bright=(6.0, 0, 0), dim=(7.6, 8e3, 0), leaving=(6.6, 16e3, 6e3), faint=(8.5, 24e3, 0), hidden=(12.0, 32e3, 0), beside=(12.0, 25.0, 0))      # V at t = 0, height (m), speed away (m/s)
    ids = {name: 40 + 3 * k for k, name in enumerate([*lines, 'behind'])}; paths, objects = {}, []
    for name, (mag, up, away) in lines.items():
        v = np.array([500.0, away, 0]); paths[name] = here + np.array([-1e4, 5e5, up]) + t[:, None] * v, v
        one = truth_columns(here[None], np.zeros((1, 3)), paths[name][0][:1], v[None], sun[None], np.ones(1), np.full(1, 0.2))['apparent_mag'][0]
        objects.append(dict(instance_id=ids[name], size_m=float(10**((one - mag) / 5)), albedo=0.2))
    paths['behind'] = np.array([-8.0e6, 0, 0]) + t[:, None] * np.array([0, 500.0, 0]), np.array([0, 500.0, 0]); objects.append(dict(instance_id=ids['behind'], size_m=1000.0, albedo=0.2))
    camera = dict(projection='pinhole', width=1280, height=960, horizontal_fov_deg=17.29, fps=5, limiting_mag=7.0, body_from_camera=dict(translation_m=[0, 0, 0], quaternion_xyzw=[0, 0, 0, 1]), pointing=dict(mode='body_fixed'))
    observer = dict(observer_id='s0', camera=camera, initial_state=dict(position_m=here.tolist(), velocity_m_s=[0, 0, 0], quaternion_body_to_world_xyzw=[-half, 0, 0, half], angular_velocity_body_rad_s=[0, 0, 0]))
    truths = {}
    for side, place in (('lit', sun), ('dark', -sun)):          # with the Sun behind Earth every target but `behind` is in the shadow
        folder = root / side; folder.mkdir(parents=True)
        still = [np.tile(np.r_[x, 0, 0, 0], (len(t), 1)) for x in (here, place, [0, 3.8e8, 0])]
        write_trajectory(folder / 'trajectory.bin', np.stack([np.c_[p, np.tile(v, (len(t), 1))] for p, v in paths.values()] + still, axis=1), step, t[-1])
        (folder / 'scenario.json').write_text(json.dumps(dict(seed=1, objects=objects, observers=[observer])), encoding='utf-8')
        run_ideal_measurements.run(root / 'lit/scenario.json', root / 'lit/trajectory.bin', folder / 'm', seconds)
        truths[side] = scoring.Truth(folder / 'm/ideal', folder / 'scenario.json', folder / 'trajectory.bin')
    lit, dark = truths['lit'], truths['dark']; at = np.linspace(2, 38, 20); rng = np.random.default_rng(3)

    def tracklet(*names, error=5.0, shift=0.0):
        """Samples in turn from the paths of these targets (None: spots anywhere on a smooth line of its own)."""
        u = np.empty((len(at), 3))
        for k, x in enumerate(at):
            name = names[k * len(names) // len(at)]; start, v = (here + [-1e4, 5e5, -9e3], np.array([700.0, 0, 90.0])) if name is None else (paths[name][0][0], paths[name][1])
            d = start + x * v - here + [0, 0, shift]; u[k] = d / np.linalg.norm(d)
        u += rng.normal(0, error * orbit.ARCSEC, u.shape); u /= np.linalg.norm(u, axis=1)[:, None]
        return data.Tracklet(0, len(at), at[0], at[-1], at, u, np.full(len(at), error * orbit.ARCSEC), np.tile(here, (len(at), 1)), np.zeros((len(at), 3)), 0, np.zeros(len(at)))

    def shown(kind, *names, truth=lit, **kw):
        return truth.shown([tracklet(*names, **kw)], scoring.FAINTER[kind])[0]

    rows = {i: len(x) for (_, i), x in lit.rows.items()}
    check('the test world: a dim target has no ideal rows, one that moves away only some', set(rows) == {ids['bright'], ids['leaving']} and rows[ids['leaving']] < 0.7 * rows[ids['bright']], str(rows))
    check('a target fainter than the limit is recognised', shown('noisy', 'dim') == ids['dim'] and shown('clean', 'dim') == ids['dim'])
    check('  also when it fades beyond the limit on the way', shown('noisy', 'leaving') == ids['leaving'])
    check('  and still is no sighting, so nothing becomes eligible', set(lit.sightings(0, 5 * seconds)) == {ids['bright'], ids['leaving']})
    check('  without noise M1 sees deeper', (shown('noisy', 'faint'), shown('clean', 'faint')) == (None, ids['faint']))
    check('  ideal angles end at the limit', shown('ideal', 'bright') == ids['bright'] and shown('ideal', 'dim') is None)
    check('noise on a line of its own matches nothing', all(shown(k, None) is None for k in scoring.FAINTER))
    check('noise on the path of a target too faint for the image is no target', all(shown(k, 'hidden') is None for k in scoring.FAINTER))
    check('a target too faint for the image takes no votes from one beside it', shown('clean', 'bright', shift=25.0) == ids['bright'])
    check('no majority, no object: half and half, or two fifths each and noise', shown('noisy', 'bright', 'dim') is None and shown('noisy', 'bright', 'bright', 'dim', 'dim', None) is None)
    check('  three fifths are a majority', shown('noisy', 'dim', 'dim', 'dim', 'bright', None) == ids['dim'])
    check('a target in the shadow of Earth, or behind Earth, is not in the image', shown('noisy', 'bright', truth=dark) is None and shown('noisy', 'behind', truth=dark) is None)
    dark.scenario = dict(dark.scenario, observers=[dict(observer, camera={k: v for k, v in camera.items() if k != 'limiting_mag'})])
    check('  also for a camera without a limit', shown('noisy', 'bright', truth=dark) is None)
    x = tracklet('bright'); k = len(at) // 2; x.u[k] = np.cos(0.1) * x.u[k] + np.sin(0.1) * orbit.tangent_basis(x.u[k:k + 1])[0][0]
    check('one wrong sample in the middle, 6 degrees off, does not hide the target', lit.shown([x], 1.0) == [ids['bright']])
    pose = observer['initial_state']['quaternion_body_to_world_xyzw']; up = quat_matrix(pose).T @ [0, 0, 2000.0]; moved = copy.copy(lit)       # 2 km: far more than on any satellite, to be seen from 500 km
    moved.scenario = dict(lit.scenario, observers=[dict(observer, camera=dict(camera, body_from_camera=dict(translation_m=up.tolist(), quaternion_xyzw=[0, 0, 0, 1])))])
    check('directions start at the camera, not at the centre of its satellite', (shown('noisy', 'bright', truth=moved, shift=-2000.0), shown('noisy', 'bright', shift=-2000.0)) == (ids['bright'], None))
    shine = copy.copy(lit); start, v = paths['bright'][0][0], paths['bright'][1]; one = lambda earth: truth_columns(here[None], np.zeros((1, 3)), start[None], v[None], sun[None], np.ones(1), np.full(1, 0.2), earth)['apparent_mag'][0]
    size = 10**(((one(None) + one(0.294)) / 2 - 8.0) / 5); objects = [dict(o, size_m=float(size)) if o['instance_id'] == ids['bright'] else o for o in objects]       # V 8 lies between with and without the light of Earth
    shine.scenario = dict(lit.scenario, objects=objects); without = shown('noisy', 'bright', truth=shine); shine.scenario = dict(shine.scenario, photometry=dict(earthshine=True))
    check('the light of Earth counts where the world has it', (without, shown('noisy', 'bright', truth=shine)) == (None, ids['bright']), f'{one(None) - one(0.294):.2f} mag')
    made = lambda **settings: scoring.fainter_of(dict(provenance=dict(settings=settings)))
    check('the kind of image decides how faint', (made(noise_arcsec=10), made(source='images', noise='noisy'), made(source='images', noise='clean')) == (0.0, 1.0, 2.0))


def far_tracklet(obj, observer, t0, angle, rng, span=20.0, n=21, arcsec=10.0):
    """n sightings of one object within span seconds, from a 550 km observer `angle` rad (geocentric) behind it."""
    r, v, _ = orbit.propagate(obj[None, :3], obj[None, 3:], t0)
    up, along = r[0] / np.linalg.norm(r[0]), v[0] / np.linalg.norm(v[0])
    at = 6.928e6 * (np.cos(angle) * up - np.sin(angle) * along)
    speed = np.sqrt(orbit.MU / 6.928e6) * (np.cos(angle) * along + np.sin(angle) * up)
    t = t0 + np.linspace(0.0, span, n)
    eye = np.hstack(orbit.propagate(np.tile(at, (n, 1)), np.tile(speed, (n, 1)), t - t0)[:2])
    seen = orbit.propagate(np.tile(obj[:3], (n, 1)), np.tile(obj[3:], (n, 1)), t)[0]
    u = seen - eye[:, :3]
    far = np.linalg.norm(u, axis=1)
    u /= far[:, None]
    sigma = np.radians(arcsec / 3600)
    b1, b2 = orbit.tangent_basis(u)
    u = u + sigma * (rng.standard_normal((n, 1)) * b1 + rng.standard_normal((n, 1)) * b2)
    u /= np.linalg.norm(u, axis=1)[:, None]
    return data.Tracklet(observer, n, float(t[0]), float(t[-1]), t, u, np.full(n, sigma), eye[:, :3], eye[:, 3:], observer, np.zeros(n)), float(far.min())


def long_passes():
    """(name, state at the middle of the pass, three tracklets of it: one of 1,300 s and two of 60 s), twice."""
    rng = np.random.default_rng(12)
    for name, obj in (('low orbit', circular(7.24e6, 0.7, 2.1, 0.1, 1.01)), ('perigee of a transfer orbit', circular(6.9e6, 0.7, 2.1, 0.1, 1.3))):
        back = np.hstack(orbit.propagate(obj[None, :3], obj[None, 3:], -650.0)[:2])[0]      # the apsis is in the middle of the pass
        tracklets = [far_tracklet(back, 0, 0.0, 0.1, rng, 1300.0, 40, 1.5)[0]] + [
            far_tracklet(back, k, t0, angle, rng, 60.0, 40, 1.5)[0] for k, t0, angle in ((1, -500.0, 0.1), (2, 1900.0, -0.1))]
        yield name, obj, tracklets


def check_long(check):
    """A pass of 1,300 s, a quarter of a low orbit: one arc for M4, as exact at its ends as in the middle."""
    for name, obj, tracklets in long_passes():
        cands = m3.find_candidates(tracklets, workers=1)
        T, c = m4.Track(tracklets[0], cands[0].t_ref), cands[0]
        fits = m4.associate(tracklets, cands, workers=1)
        check(f'long pass, {name}: it alone fits an orbit', c.chi2[0] < 160, str(c.chi2[:3]))
        check(f'long pass, {name}: linked to the short ones', [sorted(g.tracklets) for g in fits] == [[0, 1, 2]] and fits[0].fit.chi2 < 320,
              str([(g.tracklets, g.fit.chi2) for g in fits]))
        state = np.hstack(orbit.propagate(obj[None, :3], obj[None, 3:], cands[0].t_ref - 650.0)[:2])
        d = state[0, :3] - T.o
        e = np.stack([T.l, T.e1, T.e2])
        scale = d @ T.l
        th = np.r_[np.log(scale), (e @ (state[0, 3:] - T.vo)) / scale][[0, 1, 2, 3]]
        th = np.array([[th[0], th[1], (d @ T.e1) / scale, (d @ T.e2) / scale, th[2], th[3]]])
        _, J = m4.arc_residuals(T, th)
        num = np.stack([(m4.arc_residuals(T, th + h)[0] - m4.arc_residuals(T, th - h)[0])[0] / 2e-6 for h in 1e-6 * np.eye(6)], 1)
        wrong = (np.abs(J[0] - num).max(0) / np.abs(num).max(0)).max()
        check(f'long pass, {name}: derivatives of the arc', wrong < 1e-3, str(wrong))


def check_far(check):
    """Objects more than 5,000 km from their observers: linked to their own sightings and to nothing else."""
    rng = np.random.default_rng(11)
    # 2,000 km circular orbits (the highest of the design): two crossing planes and a follower in the first one.
    objects = [circular(8.378e6, 0.9, 0.0, 0.0), circular(8.378e6, 1.1, 0.0, 0.0), circular(8.378e6, 0.9, 0.0, 0.05)]
    made = [far_tracklet(x, 3 * i + k, t0, angle, rng) for i, x in enumerate(objects)
            for k, (t0, angle) in enumerate(((0.0, 0.70), (900.0, -0.68), (2100.0, 0.69)))]
    tracklets = [m[0] for m in made]
    check('far sightings are all beyond 5,000 km', min(m[1] for m in made) > 5e6, str(min(m[1] for m in made)))
    cands = m3.find_candidates(tracklets, workers=1)
    # Lone and joint hypotheses live in one region, the prior ball; rays that miss the Earth must be searched exactly to its edge.
    ball, ends, cells = orbit.MIN_PERIGEE + m4.RHO_MAX, [], []
    for x, c in zip(tracklets, cands):
        for away in (1, -1):                     # as seen, and the same observer looking the opposite way
            T = m4.Track(dataclasses.replace(x, u=away * x.u), c.t_ref)
            o, l = T.o, T.l
            b = o @ l
            if not (b < 0 and b * b > o @ o - orbit.EARTH_RADIUS ** 2):
                ends.append(np.linalg.norm(o + T.smax * l) - ball)
        C = m4.Cloud(m4.Track(x, c.t_ref))
        cells.append(np.linalg.norm(m4.to_state(C.T, C.th)[0], axis=1).max() - ball)
    check('every search ray ends where it leaves the prior ball', ends and max(map(abs, ends)) < 1.0, str((min(ends), max(ends))))
    check('no orbit cell of a lone sighting lies outside the prior ball', max(cells) < 1e3, str(max(cells)))
    groups = sorted(sorted(g.tracklets) for g in m4.associate(tracklets, cands, workers=1))
    check('objects beyond 5,000 km: the sightings of each are linked', all(any(set(range(3 * i, 3 * i + 3)) <= set(g) for g in groups) for i in range(3)), str(groups))
    check('different far objects are not joined', all(len({k // 3 for k in g}) == 1 for g in groups), str(groups))


def main():
    checks = []

    def check(name, ok, detail=''):
        checks.append(bool(ok))
        print(f'{"PASS" if ok else "FAIL"}: {name}' + (f'\n{detail}' if detail and not ok else ''), flush=True)

    # --- orbit mathematics ---
    x = np.array([circular(7e6, 0.9, 1.0, 0.3, 1.08), circular(6.9e6, 1.7, 4.0, 2.0), circular(8e6, 0.4, 2.0, 1.0, 1.5)])
    r, v, phi = orbit.propagate(x[:, :3], x[:, 3:], 5000.0, stm=True)
    back = np.hstack(orbit.propagate(r, v, -5000.0)[:2])
    check('propagation there and back, also hyperbolic', np.abs(back - x).max() < 1e-3, str(np.abs(back - x).max()))
    worst = 0.0
    for k in range(6):
        d = np.zeros(6)
        d[k] = 10.0 if k < 3 else 0.01
        hi, lo = (np.hstack(orbit.propagate((x + s * d)[:, :3], (x + s * d)[:, 3:], 5000.0)[:2]) for s in (1, -1))
        num = (hi - lo) / (2 * d[k])
        worst = max(worst, (np.linalg.norm(num - phi[:, :, k], axis=1) / np.linalg.norm(num, axis=1)).max())
    check('state-transition matrix against finite differences', worst < 1e-4, str(worst))

    check_far(check)
    check_long(check)

    # --- the models cannot be given the answer ---
    check('M2-M5 take exactly the documented arguments', all(set(inspect.signature(f).parameters) == p for f, p in PUBLIC.items()))
    check('their data types hold exactly the documented fields', all({f.name for f in dataclasses.fields(c)} == p for c, p in FIELDS.items()))
    one = dict(t=np.zeros(1), observer=np.zeros(1, int), u=np.eye(3)[:1], sigma=np.ones(1))
    check('a measurement id or instance id is refused', data.Measurements(**one) and all(
        raises(TypeError, data.Measurements, **one, **{word: np.zeros(1)}) for word in ('measurement_id', 'instance_id')))
    leaks = [(p.name, w) for p in [*sorted((ROOT / 'od').glob('*.py')), ROOT / 'tools' / 'run_od.py'] if p.name != 'scoring.py'
             for w in words_in_code(p) if any(t in w.lower() for t in TRUTH_WORDS)]
    check('only scoring.py names truth; nothing imports a prototype', not leaks, str(leaks))

    with tempfile.TemporaryDirectory(prefix='verify_od_chain_') as tmp:
        tmp = Path(tmp)
        states = make_world(tmp / 'w')
        source = ('--measurements', tmp / 'w' / 'ideal', '--scenario', tmp / 'w' / 'scenario.json',
                  '--trajectory', tmp / 'w' / 'trajectory.bin', '--noise-arcsec', NOISE_ARCSEC, '--seed', 3, '--workers', 2)
        code, out = call(run_od.main, *source, '--output', tmp / 'run')
        check('measurements to catalogue', code == 0, out)
        percent = [x for x in map(read_progress, out.splitlines()) if x]
        check('progress rises to 100%', len(percent) > 5 and percent == sorted(percent) and percent[-1] == (100, True) and not any(ended for _, ended in percent[:-1]), out)
        tracklets, cands, meta = data.read_tracks(tmp / 'run' / 'tracks.bin')
        catalogue = data.read_catalogue(tmp / 'run' / 'catalogue.json')
        orbits = catalogue['orbits']
        sizes = sorted(len(o['tracklets']) for o in orbits)
        check('every sighting in the right orbit', sizes == sorted(ARCS), str(sizes))
        for name, p in (('catalogue', catalogue['provenance']), ('tracks', meta['provenance'])):
            files = {f['file'] for f in p['inputs']}
            check(f'{name} records inputs, commit and seed', p['seed'] == 3 and len(p['commit']) == 40 and
                  {'l1-0000.npz', 'l1-0001.npz', 'scenario.json', 'trajectory.bin'} == files and
                  all(len(f['sha256']) == 64 for f in p['inputs']), str(p))

        # --- the answer is not needed either ---
        (tmp / 'blind' / 'ideal').mkdir(parents=True)
        for p in (tmp / 'w' / 'ideal').glob('l1-*.npz'):
            with np.load(p) as z:
                np.savez(tmp / 'blind' / 'ideal' / p.name, **{k: z[k] for k in z.files if k != 'measurement_id'})
        hidden = states.copy()
        hidden[:, :len(IDS)] = np.nan
        write_trajectory(tmp / 'blind' / 'trajectory.bin', hidden, STEP, STEP * (len(hidden) - 1))
        (tmp / 'blind' / 'scenario.json').write_text(json.dumps(dict(fps=FPS, objects=[{}] * len(IDS), observers=[{}] * N_OBSERVERS)), encoding='utf-8')
        code, out = call(run_od.main, '--measurements', tmp / 'blind' / 'ideal', '--scenario', tmp / 'blind' / 'scenario.json',
                         '--trajectory', tmp / 'blind' / 'trajectory.bin', *source[6:], '--output', tmp / 'blind' / 'run')
        check('complete run without truth files, ids and object states', code == 0, out)
        if code == 0:
            blind_t, blind_c, _ = data.read_tracks(tmp / 'blind' / 'run' / 'tracks.bin')
            check('  gives the same tracklets, candidates and catalogue', same_fields(tracklets, blind_t) and same_fields(cands, blind_c)
                  and data.read_catalogue(tmp / 'blind' / 'run' / 'catalogue.json')['orbits'] == orbits)

        # --- order, splitting and the number of processes do not matter ---
        order = np.random.default_rng(1).permutation(len(tracklets))
        groups = m4.associate(tracklets, cands, workers=1)
        mixed = m4.associate([tracklets[i] for i in order], [cands[i] for i in order], workers=2)
        mapped = [data.Group(tuple(int(order[i]) for i in g.tracklets), g.fit) for g in mixed]
        check('shuffled tracklets, two processes: same groups and bits', [g.tracklets for g in groups] == [g.tracklets for g in mapped]
              and all(np.array_equal(a.fit.state, b.fit.state) for a, b in zip(groups, mapped)))
        fps, n_objects, n_observers = ideal.read_scenario(tmp / 'w' / 'scenario.json')
        observers = ideal.read_observers(tmp / 'w' / 'trajectory.bin', n_objects, n_observers, 3600.0)
        z = ideal.read_measurements(tmp / 'w' / 'ideal', 0, 3600 * FPS, fps, NOISE_ARCSEC, 3)
        first, rows0 = m2.link(z, observers, fps)
        mix = np.random.default_rng(2).permutation(len(z.t))
        again, rows = m2.link(data.Measurements(z.t[mix], z.observer[mix], z.u[mix], z.sigma[mix]), observers, fps)
        check('shuffled measurements: same tracklets', len(first) == len(again) and all(
            np.array_equal(a.u, b.u) and np.array_equal(p, mix[q]) for a, b, p, q in zip(first, again, rows0, rows)))
        # As on stage: the phone computes some observers, the laptop the rest, and only tracks.bin travels.
        for name, ids in (('phone', range(0, N_OBSERVERS, 2)), ('laptop', range(1, N_OBSERVERS, 2))):
            code, out = call(run_od.main, *source, '--observers', *ids, '--tracks-only', '--output', tmp / name)
            check(f'{name}: M2 and M3 of some observers, tracks only', code == 0 and
                  sorted(p.name for p in (tmp / name).iterdir()) == ['timing.json', 'tracks.bin'], out)
        phone, laptop = tmp / 'phone' / 'tracks.bin', tmp / 'laptop' / 'tracks.bin'

        def join(*files, name='refused'):
            return call(run_od.main, '--tracks', *files, '--output', tmp / name, '--workers', 1)
        code, out = join(laptop, phone, name='joined')
        check('tracks from two computers give the same catalogue', code == 0 and
              data.read_catalogue(tmp / 'joined' / 'catalogue.json')['orbits'] == orbits, out)
        code, out = join(phone, phone)
        check('the same observer in two files is refused', code not in (0, None) and not (tmp / 'refused').exists(), out)
        part_t, part_c, part_meta = data.read_tracks(phone)
        for file in ('scenario.json', 'trajectory.bin'):
            other = json.loads(json.dumps(part_meta))
            next(x for x in other['provenance']['inputs'] if x['file'] == file)['sha256'] = '0' * 64
            data.write_tracks(tmp / 'other.bin', part_t, part_c, other)
            code, out = join(laptop, tmp / 'other.bin')
            check(f'tracks made from another {file} are refused by name', code not in (0, None) and file in out and
                  not (tmp / 'refused').exists(), out)
        lone = m4.associate(tracklets[:1], cands[:1], workers=1)
        check('no tracklets and one tracklet', m4.associate([], [], workers=1) == [] and [g.tracklets for g in lone] == [(0,)])

        check('sigma 0 is refused', raises(ValueError, m2.link, dataclasses.replace(z, sigma=0 * z.sigma), observers, fps))

        # --- format ---
        data.write_tracks(tmp / 'copy.bin', tracklets, cands, meta)
        raw = (tmp / 'run' / 'tracks.bin').read_bytes()
        check('tracks survive writing and reading bit by bit', (tmp / 'copy.bin').read_bytes() == raw)
        flipped = bytearray(raw)
        flipped[48 + 24 * len(tracklets) + 24 * len(tracklets) + 96 * 3 + 8 * 5 + 5] ^= 1      # one bit of an observer position
        bad = dict(cut=raw[:-9], longer=raw + b' ', version=raw[:8] + (9).to_bytes(4, 'little') + raw[12:], flipped=bytes(flipped), empty=b'')
        for name, content in bad.items():
            (tmp / 'bad.bin').write_bytes(content)
            check(f'damaged tracks refused: {name}', raises(ValueError, data.read_tracks, tmp / 'bad.bin'))
        # Wrong content behind a valid checksum.
        x = tracklets[0]
        wrong = dict(sigma_zero=dict(sigma=0 * x.sigma), sigma_negative=dict(sigma=-x.sigma), time_order=dict(t=x.t[::-1]),
                     direction=dict(u=2 * x.u), position=dict(pos=x.pos / 2), velocity=dict(vel=x.vel * 100), start=dict(t_start=x.t_start + 1),
                     end=dict(t_end=x.t_end - 1), detections=dict(n_detections=3), observer=dict(observer=-1), satellite=dict(satellite=-1), position_error=dict(pos_sigma=-1 - x.pos_sigma))
        for name, change in wrong.items():
            data.write_tracks(tmp / 'bad.bin', [dataclasses.replace(x, **change), *tracklets[1:]], cands, meta)
            check(f'wrong tracklet refused: {name}', raises(ValueError, data.read_tracks, tmp / 'bad.bin'))
        k = next(k for k, c in enumerate(cands) if len(c.chi2) > 1)
        c = cands[k]
        for name, change in dict(t_ref=dict(t_ref=c.t_ref + 0.01), chi2=dict(chi2=c.chi2 - 1e6), order=dict(chi2=c.chi2[::-1] + 1)).items():
            data.write_tracks(tmp / 'bad.bin', tracklets, [*cands[:k], dataclasses.replace(c, **change), *cands[k + 1:]], meta)
            check(f'wrong candidates refused: {name}', raises(ValueError, data.read_tracks, tmp / 'bad.bin'))
        shifted = [dataclasses.replace(tracklets[0], **{k: np.concatenate([getattr(tracklets[0], k), getattr(tracklets[1], k)[:1]]) for k in SAMPLED}),
                   dataclasses.replace(tracklets[1], **{k: getattr(tracklets[1], k)[1:] for k in SAMPLED}), *tracklets[2:]]
        data.write_tracks(tmp / 'bad.bin', shifted, cands, meta)
        check('shifted sample counts are refused', raises(ValueError, data.read_tracks, tmp / 'bad.bin'))
        text = (tmp / 'run' / 'catalogue.json').read_text(encoding='utf-8')
        (tmp / 'old.json').write_text(text.replace('od-catalogue/1', 'od-catalogue/0'), encoding='utf-8')
        check('unknown catalogue version is refused', raises(ValueError, data.read_catalogue, tmp / 'old.json'))

        # --- scoring ---
        truth = ('--truth', tmp / 'w' / 'ideal', '--scenario', tmp / 'w' / 'scenario.json', '--trajectory', tmp / 'w' / 'trajectory.bin')
        code, out = call(score_od.main, '--run', tmp / 'run', *truth)
        s = json.loads((tmp / 'run' / 'score.json').read_text(encoding='utf-8')) if code == 0 else {}
        check('perfect run scores 100%', code == 0 and s['eligible'] == s['found'] == 2 and s['pair_precision'] == 1 and
              s['pairs']['eligible'] == dict(total=6, missed=0, objects=[]) and s['pairs']['ineligible']['total'] == 1, out)
        check('position errors are small', code == 0 and s['error_median']['pos_err_m'] < 100, str(s.get('error_median')))
        check('every limit has its own pass rate', code == 0 and set(s['parameter_pass']) == set(s['limits']) and len(s['limits']) == 8, out)
        world = scoring.Truth(*[Path(p) for p in truth[1::2]])
        code, out = call(score_od.main, '--run', tmp / 'joined', *truth)
        joined = json.loads((tmp / 'joined' / 'score.json').read_text(encoding='utf-8')) if code == 0 else {}
        check('joined tracks get the same score', code == 0 and {k: v for k, v in joined.items() if k != 'provenance'} ==
              {k: v for k, v in s.items() if k != 'provenance'}, out)
        x = tracklets[0]
        e1, _ = orbit.tangent_basis(x.u)
        away = dataclasses.replace(x, u=np.cos(0.01) * x.u + np.sin(0.01) * e1)
        check('a tracklet away from every object matches none', world.shown([x])[0] in IDS and world.shown([away]) == [None])
        seen = {t.observer for t in tracklets}
        code, out = call(run_od.main, *source, '--observers', min(set(range(N_OBSERVERS)) - seen), '--output', tmp / 'nothing')
        check('a run without tracklets completes', code == 0, out)
        code, out = call(score_od.main, '--run', tmp / 'nothing', *truth)
        nothing = json.loads((tmp / 'nothing' / 'score.json').read_text(encoding='utf-8')) if code == 0 else {}
        code2, out2 = call(run_od.main, *source, '--observers', N_OBSERVERS, '--output', tmp / 'refused')
        check('an observer that does not exist is refused', code2 not in (0, None) and not (tmp / 'refused').exists(), out2)
        check('  and scores 0 found', code == 0 and (nothing['eligible'], nothing['found'], nothing['orbit_pass'], nothing['pair_precision']) == (2, 0, 0, None), out)
        (tmp / 'mixed').mkdir()
        (tmp / 'mixed' / 'catalogue.json').write_bytes((tmp / 'run' / 'catalogue.json').read_bytes())
        (tmp / 'mixed' / 'tracks.bin').write_bytes(phone.read_bytes())
        code, out = call(score_od.main, '--run', tmp / 'mixed', *truth)
        check('a catalogue next to other tracks is refused', code not in (0, None) and 'tracks.bin' in out, out)
        config = json.loads(score_od.DEFAULT_CONFIG.read_text(encoding='utf-8'))
        config['limits'] = dict(config['limits'], pos_err_m=0.0)
        (tmp / 'strict.json').write_text(json.dumps(config), encoding='utf-8')
        code, out = call(score_od.main, '--run', tmp / 'run', *truth, '--config', tmp / 'strict.json', '--output', tmp / 'strict-score.json')
        t = json.loads((tmp / 'strict-score.json').read_text(encoding='utf-8')) if code == 0 else {}
        check('limits come from the configuration', code == 0 and t['parameter_pass']['pos_err_m'] == 0 and t['orbit_pass'] == 0
              and t['parameter_pass']['vel_err_m_s'] == s['parameter_pass']['vel_err_m_s'], out)

        check_identity(check, tmp / 'identity')

        # Break the catalogue in known ways: split the pair of the two-sighting object, and take one of three away.
        broken = json.loads(text)
        two = next(o for o in broken['orbits'] if len(o['tracklets']) == 2)
        three = next(o for o in broken['orbits'] if len(o['tracklets']) == 3)
        a, b = two['tracklets'].pop(), three['tracklets'].pop()
        broken['orbits'].append(dict(two, tracklets=[a, b]))
        got = scoring.score(broken, tracklets, world, config)
        check('wrong and missed pairs are counted', (got['found'], got['pair_precision']) == (1, 4 / 5) and
              got['pairs']['eligible']['missed'] == 2 and got['pairs']['ineligible'] == dict(total=1, missed=1, objects=[
                  dict(instance_id=IDS[2], total=1, missed=1)]) and got['parameter_pass']['ecc_err'] <= 1 / 2, str(got['pairs']))
        # Two passes in three pieces are not three sightings.
        whole = json.loads(text)
        three = next(o for o in whole['orbits'] if len(o['tracklets']) == 3)
        gone, cut = three['tracklets'].pop(), three['tracklets'][0]
        x = tracklets[cut]
        half = len(x.t) // 2
        parts = [dataclasses.replace(x, t_start=x.t[k][0], t_end=x.t[k][-1], **{f: getattr(x, f)[k] for f in SAMPLED}) for k in (slice(None, half), slice(half, None))]
        pieces = [*tracklets, parts[1]]
        pieces[cut] = parts[0]
        three['tracklets'].append(len(tracklets))
        whole['orbits'].append(dict(three, tracklets=[gone]))
        got = scoring.score(whole, pieces, world, config)
        check('pieces of one pass count once', got['found'] == 1 and data.count_passes(parts) == 1, f'found {got["found"]}')
        with np.load(tmp / 'w' / 'ideal' / 'l1-0000.npz') as f:
            changed = dict(f)
        changed['ra_rad'] = changed['ra_rad'] + 1e-9
        np.savez(tmp / 'w' / 'ideal' / 'l1-0000.npz', **changed)
        code, out = call(score_od.main, '--run', tmp / 'run', *truth)
        check('scoring against other measurements is refused', code not in (0, None) and 'l1-0000.npz' in out + str(code), out)

    print(f'{sum(checks)}/{len(checks)} passed')
    return 0 if all(checks) else 1


if __name__ == '__main__':
    raise SystemExit(main())
