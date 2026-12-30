"""V2-19: sunlight reflected by the Earth onto the targets (blocks/earthshine.py). Synthetic, numpy only, under a minute.

    python -B tools/verify_earthshine.py [--report <json>] [--baseline <git ref>]

1. The magnitude agrees within 0.1 with a brute-force sum over Earth patches that shares no code with the formula.
2. Nothing comes from the night side; a target in the Earth's shadow gets exactly nothing.
3. Switched off (default) every output is bit for bit what the code gave before the switch existed: against a frozen copy of
   the old expression, and against the old code itself when git has that commit (a shallow clone does not; then it says SKIP).
4. Switched on, the ideal layer, the measurement table, the designed-world pool and the sensor image agree with one another.
"""
import argparse
import copy
import hashlib
import io
import json
import math
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import types
import numpy as np

HERE = Path(__file__).resolve()
BASELINE = 'b335cbead27fd969957712ad9e519c7581d43bd4'  # main before V2-19
LIMIT_MAG = 0.1
R, SUN_M, ALBEDO = 6378137.0, 1.495978707e11, 0.294  # stated again on purpose, not imported


# ---- 1. the independent sum -------------------------------------------------------------------------------------------
def unit(x):
    x = np.asarray(x, float); return x/np.linalg.norm(x, axis=-1, keepdims=True)


def sphere_table(steps=1441, n=600):
    """Light a diffuse unit sphere sends to an observer at each phase angle, per unit albedo and irradiance, at distance 1:
    the sum of (n.source)(n.observer)/pi over the part of its surface that is both lit and seen, in slices of height z."""
    z = -1 + (np.arange(n) + .5)*2/n; heights = (1 - z*z).sum()*2/n; angle = np.linspace(0, math.pi, steps); out = []
    for a in angle:
        width = math.pi - a; p = a - math.pi/2 + (np.arange(n) + .5)*width/n; out.append((np.cos(p)*np.cos(p - a)).sum()*width/n*heights/math.pi)
    return angle, np.array(out)


def patch_sum(target, observer, sun, table, n=500, earth_albedo=ALBEDO):
    """(direct, by way of the Earth) light at the observer, per unit albedo and radius^2 of the target and solar irradiance,
    times the distance squared. Fankhauser et al. 2023, Eq. 10-12: every patch of the visible cap, equal areas, lit or not."""
    d = np.linalg.norm(target); up = target/d; to_observer = unit(observer - target); send = lambda c: np.interp(np.arccos(np.clip(c, -1, 1)), *table)
    a = unit(np.cross(up, [0.3, -0.5, 0.8])); b = np.cross(up, a); low = R/d
    h = low + (1 - low)*(np.arange(n) + .5)/n; q = np.sqrt(1 - h*h)[:, None]; p = (np.arange(2*n) + .5)*math.pi/n
    normal = h[:, None, None]*up + q[..., None]*(np.cos(p)[:, None]*a + np.sin(p)[:, None]*b)
    away = target - R*normal; r = np.sqrt((away*away).sum(-1)); area = R*R*(1 - low)/n*math.pi/n
    lit = np.maximum(normal @ unit(sun), 0); seen = np.maximum((normal*away).sum(-1)/r, 0)
    arriving = earth_albedo/math.pi*lit*seen*area/r**2
    return float(send(unit(sun - target) @ to_observer)), float((arriving*send(-(away @ to_observer)/r)).sum())


def geometries():
    """Heights from 300 km to beyond GEO, Sun from overhead to the edge of the shadow, observers in many directions."""
    rng = np.random.default_rng(19); out = []
    for height in (300e3, 550e3, 1000e3, 2000e3, 8000e3, 35786e3):
        d = R + height; edge = math.degrees(math.pi - math.asin(R/d))  # Sun this far from the zenith: the shadow begins
        for name, zenith in dict(noon=0.0, day=40.0, low_sun=75.0, terminator=90.0, half_way=(90 + edge)/2, shadow_edge=edge - .05).items():
            frame = np.linalg.qr(rng.normal(size=(3, 3)))[0]; up, side = frame[0], frame[1]; z = math.radians(zenith)
            s = math.cos(z)*up + math.sin(z)*side; target = d*up
            for phase in (5, 60, 100, 140, 170, 179):
                turn = unit(np.cross(s, rng.normal(size=3))); a = math.radians(phase); view = math.cos(a)*s + math.sin(a)*np.cross(turn, s)
                out.append((f'{height/1e3:.0f} km {name}', height, zenith, phase, target, target + view*10**rng.uniform(4.5, 6.5), s*SUN_M))
    return out


# ---- 3 and 4. one synthetic world through every reader ----------------------------------------------------------------
CAMERA = dict(projection='pinhole', width=256, height=256, horizontal_fov_deg=40.0, exposure_s=0.01, aperture_m=0.05,
              body_from_camera=dict(translation_m=[0, 0, 0], quaternion_xyzw=[0, 0, 0, 1]), pointing=dict(mode='body_fixed'))


def scenario(photometry=None):
    """Observers all around the Earth, each with targets in front of it (its camera looks along +Z)."""
    rng = np.random.default_rng(3); eyes = (R + 550e3)*unit(rng.normal(size=(12, 3))); eyes[:, 2] = np.abs(eyes[:, 2])
    off = np.stack([*rng.uniform(-.3, .3, (2, 12, 8)), np.ones((12, 8))], -1)*rng.uniform(2e4, 1.5e6, (12, 8, 1)); targets = (eyes[:, None] + off).reshape(-1, 3)
    still = dict(quaternion_body_to_world_xyzw=[0, 0, 0, 1], angular_velocity_body_rad_s=[0, 0, 0])
    s = dict(fps=5, seed=0, objects=[dict(instance_id=100 + i, model_id='ball', size_m=float(rng.uniform(.5, 8)), albedo=float(rng.uniform(.05, .3))) for i in range(len(targets))],
             observers=[dict(observer_id=f'o{i}', initial_state=still, camera=CAMERA) for i in range(len(eyes))])
    if photometry is not None:
        s['photometry'] = photometry
    sun = np.array([[.36, .8, .48]])*SUN_M; now = np.concatenate([targets, eyes, sun, [[0, 0, 3.8e8]]]); speed = np.zeros_like(now); speed[:-2] = rng.normal(0, 30, speed[:-2].shape)
    return s, np.stack([np.c_[now + speed*t, speed] for t in (0.0, 1.0, 2.0)])


def dump(folder, photometry=None):
    """Everything downstream of the brightness, as files: ideal layer, augmented measurement table, sensor image."""
    from adapter import sensor_model, sensor_scene
    from blocks.trajectory_reader import write_trajectory
    from tools.augment_measurements import augment
    from tools.run_ideal_measurements import run
    folder = Path(folder); (folder/'native').mkdir(parents=True); (folder/'capture/measurements').mkdir(parents=True)
    s, states = scenario(photometry); path = folder/'native/trajectory.bin'; write_trajectory(path, states, 1.0, 2.0); (folder/'scenario.json').write_text(json.dumps(s), encoding='utf-8')
    run(folder/'scenario.json', path, folder/'ideal-run', 2)
    n = len(s['objects']); who = np.arange(n); eye = n + who//8; zero = np.zeros(n)
    np.savez(folder/'capture/measurements/measurements-000001.npz', t=zero, frame=who*0, observer=who//8, target=who + 1, obs_pos_m=states[0, eye, :3], obs_vel_m_s=states[0, eye, 3:],
             tgt_pos_m=states[0, :n, :3], tgt_vel_m_s=states[0, :n, 3:])
    (folder/'capture/measurements/index.json').write_text(json.dumps(dict(chunks=1, columns=['t'])), encoding='utf-8'); augment(folder)
    q = sensor_model.Sensor(CAMERA, dict(noise=False, mesh_calibration=None))
    eyes = sensor_scene.SensorScene(s, path, dict(settings=q.settings, mesh_sphere_albedo={}), np.zeros((0, 3)), np.zeros(0)); images, electrons = [], {}
    for m in range(len(s['observers'])):
        image, records = eyes.light(m, 0); images.append(image); electrons.update({r['instance_id']: r['electrons'] for r in records if r['mag'] is not None})
    np.savez(folder/'images.npz', images=np.array(images), who=np.array(list(electrons)), electrons=np.array(list(electrons.values())))


def digests(folder):
    """SHA-256 of every output that holds results (manifests and progress files hold wall times and paths)."""
    keep = [p for p in sorted(Path(folder).rglob('*')) if p.suffix == '.npz' or p.name in ('events.jsonl', 'index.json')]
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in keep}


def old_magnitude(phase, eclipse, size, albedo, r):
    """Frozen copy of the expression in blocks/truth_columns.py at BASELINE."""
    f_phi = (2.0 / (3.0 * np.pi * np.pi)) * ((np.pi - phase) * np.cos(phase) + np.sin(phase))
    area_term = albedo * np.pi * ((size / 2.0) ** 2) * f_phi; out = np.full_like(r, np.nan, dtype=np.float64)
    with np.errstate(divide='ignore', invalid='ignore'):
        ok = (~eclipse) & (area_term > 0.0) & (r > 0.0) & np.isfinite(area_term) & np.isfinite(r)
        out[ok] = -26.77 - 2.5 * np.log10(area_term[ok]) + 5.0 * np.log10(r[ok])
    return out


def table_of(folder):
    with np.load(Path(folder)/'capture/measurements/measurements-000001.npz') as z:
        return {k: z[k] for k in z.files}


def drawn_targets(imaging, check):
    """Targets with a shape: Unreal draws them in sunlight only, whatever their attitude; the Earth's light is added to it."""
    sunward = np.array([.9, 0, .43])*SUN_M

    def shot(offsets, size, sun=sunward, observer=(7e6, 0., 0.), paint=None):
        """((image, record of target 1) without, with the Earth's light, electrons the Earth adds by the truth columns); paint(radiance, label) changes the tile."""
        with tempfile.TemporaryDirectory() as tmp:
            scene = imaging.world(Path(tmp), [(x, size if i == 0 else 1., .2) for i, x in enumerate(offsets)], sun=tuple(sun), observer=observer); r = float(np.linalg.norm(offsets[0])); q = scene.sensor
            planes, data = imaging.ball_tile(q, 128., 128., r, size, .2, unit(np.asarray(sun) - np.add(observer, offsets[0])), 1, span=32); planes = imaging.scene.read_planes(dict(planes=planes), data)
            light, label = (a.copy() for _, a in planes)
            if paint:
                paint(light, label)
            planes = [(planes[0][0], light), (planes[1][0], label)]; out = []
            for x in (None, ALBEDO):
                scene.geo.earth_albedo = x; image, records = scene.light(0, 0, [(dict(h), a) for h, a in planes]); out.append((float(image.sum()), records[0], int((scene.masks(records)[0] == 1).sum())))
            zero = np.zeros((1, 3)); t = scene.geo.reader.sample(np.zeros(1), np.zeros(1, int))[0]; both = truth(np.array([observer], float), zero, t, zero, np.array([sun], float), np.array([size]), np.array([.2]), earth_albedo=ALBEDO)
            scene.reader.close(); return out[0], out[1], float(q.electrons(both['apparent_mag'][0]) - q.electrons(both['direct_mag'][0]))

    from blocks.truth_columns import truth_columns as truth
    ahead = (0., 0., 7e5); wide = 7000.; square = lambda n: (slice(3*n//8, 5*n//8),)*2

    def dark_square(light, label):  # a flat face turned away from the Sun
        light[:] = 0; label[:] = 0; label[square(len(label))] = 1

    def one_lit_strip(light, label):  # the same face with a bright edge
        dark_square(light, label); n = len(label); light[3*n//8:5*n//8, 3*n//8:3*n//8 + 4, :] = 1.0

    rows = {}
    for name, paint in dict(sphere=None, dark_face=dark_square, bright_edge=one_lit_strip).items():
        off, on, extra = shot([ahead], wide, paint=paint); rows[name] = (abs((on[0] - off[0])/extra - 1), abs((on[1]['electrons'] - off[1]['electrons'])/extra - 1), on[2], off[0], on[1]['mesh_share'])
    full = shot([ahead], wide)
    check('drawn_target_gets_the_earth_light', max(max(x[:2]) for x in rows.values()) < 1e-3 and all(x[2] > 0 and x[4] == 1 for x in rows.values()) and rows['dark_face'][3] == 0 and full[2] > .05*full[0][0],
          f'light added to the image against the truth columns, largest relative error {max(max(x[:2]) for x in rows.values()):.1e} (sphere, face in the dark, face with a bright edge); the dark face gets a mask of {rows["dark_face"][2]} pixels')

    def half(light, label):  # another target covers the left half of the square
        dark_square(light, label); label[:, :len(label)//2] = 2

    near, far = (shot([ahead, (3e4*k, 0., 7e5*k)], wide, paint=half) for k in (.5, 1.5)); got = [x[1][1]['electrons']/x[2] for x in (near, far)]
    # The horizon crosses the disc: rays pass the Earth at half way, so the part more than 2*(R - x) to its side is hidden.
    size, x = 6e5, 6.4e6; h = 2*(R - x)/(size/2); hidden = (math.acos(-h) - (-h)*math.sqrt(1 - h*h))/math.pi
    dark = lambda light, label: light.__setitem__(slice(None), 0); limb = shot([(0., 0., 6e7)], size, sun=(SUN_M, 0., 0.), observer=(x, 0., -3e7), paint=dark); seen = limb[1][1]['electrons']/limb[2]
    check('covered_part_gets_none', abs(got[0] - .5) < .02 and abs(got[1] - 1) < 1e-3 and abs(seen - (1 - hidden)) < .02, f'half behind a nearer target: {got[0]:.3f} of the light; the other one behind it: {got[1]:.3f}; {100*hidden:.0f} % behind the horizon: {seen:.3f}')


def builder_output(objects, spec, mu):
    """(photometry block that tools/build_scenario.py writes when the spec has one, everything else unchanged). CI has neither the ephemeris nor
    the 3D models (Git LFS): a stand-in gives Sun and Moon, which these objects do not use, and the scenario is checked against its schema only."""
    from dynamics.orbit_families import _elements_from_state
    from tools import build_scenario
    body = lambda name, x: dict(body_id=name, position_m=[x, 0, 0], velocity_m_s=[0, 0, 0])
    class SolarSystem:
        def __init__(self, *_, **__): pass
        def snapshot(self, *_): return dict(bodies=[body('sun', SUN_M), body('earth', 0), body('moon', 3.8e8)])
        def close(self): pass
    ready = [dict(r=c['r'], v=c['v'], size_m=c['size_m'], albedo=c['albedo'], quat=[0, 0, 0, 1], omega=[0, 0, 0], orbit_class='bound', family='leo_mixed', elements=_elements_from_state(c['r'], c['v'], mu)) for c in objects]
    before = sys.modules.get('adapter.solar_system'); sys.modules['adapter.solar_system'] = types.SimpleNamespace(SolarSystem=SolarSystem); made = []
    full = build_scenario.validate; build_scenario.validate = lambda data, kind, path, _files: full(data, kind, path, False)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            for i, x in enumerate(({}, dict(photometry=dict(earthshine=True)))):
                build_scenario.build(dict(spec['scenario'], scenario_id='earthshine-check', seed=1, targets=[dict(family='leo_mixed', count=len(ready))], **x), Path(tmp)/str(i), check=False, targets=copy.deepcopy(ready))
                made.append(json.loads((Path(tmp)/str(i)/'scenario.json').read_text(encoding='utf-8')))
    finally:
        build_scenario.validate = full; sys.modules.pop('adapter.solar_system')
        if before is not None:
            sys.modules['adapter.solar_system'] = before
    return made[1].pop('photometry', None), made[0] == made[1]


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument('--report', type=Path); a.add_argument('--baseline', default=BASELINE); a.add_argument('--root', type=Path, default=HERE.parents[1]); a.add_argument('--dump', type=Path, help='internal: write the outputs of the code in --root')
    a = a.parse_args(); sys.path.insert(0, str(a.root))
    if a.dump:
        dump(a.dump); return 0
    from adapter.provenance import progress
    from blocks.truth_columns import truth_columns
    failed = []; report = dict(evidence_label='project-validated', limit_mag=LIMIT_MAG)

    def check(name, ok, detail):
        print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}", flush=True); report[name] = dict(ok=bool(ok), detail=detail)
        if not ok:
            failed.append(name)

    def magnitude(target, observer, sun, earth_albedo):
        zero = np.zeros_like(target); return truth_columns(observer, zero, target, zero, sun, np.full(len(target), 2.0), np.full(len(target), .2), earth_albedo=earth_albedo)

    # 1. formula against the sum
    table = sphere_table(); cases = geometries(); target, observer, sun = (np.array([c[k] for c in cases]) for k in (4, 5, 6))
    off, on = (magnitude(target, observer, sun, x)['apparent_mag'] for x in (None, ALBEDO)); want = []; change = 0.0
    for i, c in enumerate(cases):
        direct, earth = patch_sum(*c[4:], table); want.append(-26.77 - 2.5*math.log10(.2*(direct + earth)) + 5*math.log10(np.linalg.norm(c[5] - c[4])))
        if i % 12 == 5:
            coarse = patch_sum(*c[4:], table, n=250)[1]; change = max(change, 2.5*abs(math.log10((direct + earth)/(direct + coarse))))
        if i % 36 == 35:
            progress('獨立積分', i + 1, len(cases))
    error = np.abs(on - np.array(want)); k = int(np.nanargmax(error)); gain = off - on
    check('agrees_with_independent_sum', np.isfinite(error).all() and error.max() <= LIMIT_MAG,
          f'{len(cases)} geometries, largest difference {error.max():.4f} mag at {cases[k][0]}, phase {cases[k][3]} deg (limit {LIMIT_MAG}); the sum itself changes by {change:.4f} mag when its grid is halved')
    check('the_test_is_not_empty', (gain > .3).mean() > .2 and (gain >= 0).all(), f'the Earth brightens these cases by {np.median(gain):.2f} mag (median), {gain.max():.2f} at most; {100*(gain > .3).mean():.0f} % by more than 0.3')
    report['cases'] = [dict(place=c[0], sun_zenith_deg=round(c[2], 2), phase_deg=c[3], direct_only_mag=round(float(x), 4), with_earth_mag=round(float(y), 4), independent_mag=round(z, 4)) for c, x, y, z in zip(cases, off, on, want)]

    # Far away the Earth is a diffuse ball seen as a point: the textbook phase law gives the answer by hand.
    d = 400*R; hand = []
    for z in (0, 50, 120):
        s = np.array([math.cos(math.radians(z)), math.sin(math.radians(z)), 0]); t = np.array([[d, 0, 0]]); eye = t + [[0, 0, 1e6]]; f = lambda x: 2/(3*math.pi**2)*((math.pi - x)*math.cos(x) + math.sin(x))
        by_hand = ALBEDO*math.pi*(R/d)**2*f(math.radians(z))*f(math.pi/2); from blocks.earthshine import earth_term
        hand.append(abs(earth_term(t, eye, s[None]*SUN_M, ALBEDO)[0]/by_hand - 1))
    check('far_away_the_earth_is_a_point', max(hand) < .02, f'largest relative difference {max(hand):.4f} (limit 0.02)')

    # 2. night side
    rng = np.random.default_rng(5); up = unit(rng.normal(size=(20000, 3))); t = up*(R + 10**rng.uniform(5.3, 7.6, 20000))[:, None]; eye = t + 1e6*unit(rng.normal(size=t.shape)); s = np.broadcast_to([SUN_M, 0, 0], t.shape)
    term = earth_term(t, eye, s, ALBEDO); dark = (t[:, 0] < 0) & (np.hypot(t[:, 1], t[:, 2]) < R); one, two = (magnitude(t, eye, s, x) for x in (None, ALBEDO))
    # a target sees lit ground only if the terminator is nearer than its horizon
    lit = np.degrees(np.arccos(np.clip(up[:, 0], -1, 1))) - 90 < np.degrees(np.arccos(R/np.linalg.norm(t, axis=1))) - 1e-9
    check('night_side_gives_nothing', dark.sum() > 1000 and (term[dark] == 0).all() and (term[~lit] == 0).all() and np.isnan(two['apparent_mag'][dark]).all() and (term[lit & ~dark] > 0).all(),
          f'{dark.sum()} targets in the shadow: largest term {term[dark].max()}, magnitude stays undefined; {int((~lit).sum())} targets that see only night ground: largest term {term[~lit].max()}')
    same = all(one[x].tobytes() == two[x].tobytes() for x in one if x != 'apparent_mag'); ok = ~dark
    check('only_the_magnitude_changes', same and (two['apparent_mag'][ok] <= one['apparent_mag'][ok]).all(), 'every other truth column is bit for bit the same; no target gets fainter')

    # 3. off is what it was
    r = np.linalg.norm(t - eye, axis=-1); size, rho = np.full(len(t), 2.0), np.full(len(t), .2)
    check('off_equals_the_frozen_expression', one['apparent_mag'].tobytes() == old_magnitude(one['phase_angle_rad'], one['in_eclipse'], size, rho, r).tobytes(), f'{len(t)} rows, bit for bit')
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp); dump(tmp/'default'); dump(tmp/'false', dict(earthshine=False)); dump(tmp/'on', dict(earthshine=True)); now = digests(tmp/'default')
        check('off_and_absent_are_the_same', now == digests(tmp/'false') and len(now) >= 5, f'{len(now)} files, same SHA-256')
        archive = subprocess.run(['git', 'archive', '--format=tar', a.baseline, 'blocks', 'adapter', 'tools', 'od', 'contracts', 'dynamics'], cwd=HERE.parents[1], capture_output=True)
        if archive.returncode:
            print(f'SKIP off_equals_the_old_code: git has no {a.baseline[:7]} here'); report['off_equals_the_old_code'] = 'skipped: commit not in this clone'
        else:
            with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as f:
                f.extractall(tmp/'old', filter='data')
            subprocess.run([sys.executable, '-B', str(HERE), '--root', str(tmp/'old'), '--dump', str(tmp/'before')], check=True, capture_output=True)
            before = digests(tmp/'before'); check('off_equals_the_old_code', before == now, f'{len(now)} files against {a.baseline[:7]}: ideal layer, events, measurement table, sensor images; differ: {[x for x in now if now[x] != before.get(x)]}')

        # 4. on: one answer everywhere
        dark_table, light_table = table_of(tmp/'default'), table_of(tmp/'on'); seen = np.isfinite(dark_table['apparent_mag']); gain = (dark_table['apparent_mag'] - light_table['apparent_mag'])[seen]
        rows = {}
        for name in ('default', 'on'):
            with np.load(tmp/name/'ideal-run/ideal/truth-0000.npz') as z, np.load(tmp/name/'ideal-run/ideal/l1-0000.npz') as l:
                rows[name] = {int(i): m for i, m, f in zip(z['instance_id'], z['apparent_mag'], l['frame']) if f == 0}
            with np.load(tmp/name/'images.npz') as z:
                rows[name + '_e'] = dict(zip(z['who'].tolist(), z['electrons'].tolist()))
        mags = dict(zip(light_table['instance_id'].tolist(), light_table['apparent_mag'].tolist())); ideal = max(abs(mags[i] - m) for i, m in rows['on'].items())
        electrons = max(abs(2.5*math.log10(rows['on_e'][i]/rows['default_e'][i]) - (rows['default'][i] - rows['on'][i])) for i in rows['on'] if rows['default_e'].get(i))
        check('every_reader_agrees_when_on', len(rows['on']) > 20 and gain.max() > .1 and ideal < 1e-6 and electrons < 1e-6,
              f'{len(rows["on"])} targets, up to {gain.max():.2f} mag brighter; ideal layer against table {ideal:.1e} mag, sensor image against ideal layer {electrons:.1e} mag')
        check('table_says_so', json.loads((tmp/'on/capture/measurements/index.json').read_text())['truth_columns'].get('earthshine') == dict(earth_albedo=ALBEDO)
              and json.loads((tmp/'on/ideal-run/manifest.json').read_text())['photometry'] == dict(earthshine=True, earth_albedo=ALBEDO)
              and 'photometry' not in json.loads((tmp/'default/ideal-run/manifest.json').read_text()), 'index.json and manifest.json name the Earth albedo when on')

    # A target wide enough to be drawn by Unreal (which lights it by the Sun only) and the pool of a designed world.
    from tools import build_designed_world as pool, verify_sensor_imaging as imaging
    drawn_targets(imaging, check)
    spec = json.loads((HERE.parents[1]/'scenarios/specs/designed-world-v2.json').read_text(encoding='utf-8')); base = json.loads((HERE.parents[1]/'scenarios'/spec['scenario']['observers']['source']).read_text(encoding='utf-8'))
    profile = json.loads((HERE.parents[1]/f'contracts/camera-profiles/{spec["scenario"]["camera_profile"]}.json').read_text(encoding='utf-8')); eyes = pool.camera_observers(base, spec['scenario'], profile); mu = base['dynamics']['gravity_mu_m3_s2']
    knots = np.arange(0, 121, pool.STEP_S); sky = np.zeros((len(knots), 2, 6)); sky[:, 0, 0] = SUN_M; sky[:, 1, 1] = 3.8e8; draw = pool.candidates(5, spec, mu); some = [next(draw) for _ in range(300)]
    path = pool.propagate([o['initial_state']['position_m'] for o in eyes], [o['initial_state']['velocity_m_s'] for o in eyes], mu, knots)
    frames, faint = [], []
    for x in (None, dict(earthshine=False), dict(earthshine=True)):
        events = pool.chunk_events(some, eyes, path, sky, mu, spec['conditions'], spec['scenario']['fps'], x); frames.append(events); faint.append({(i, e[2]): e[3] for i, ev in enumerate(events) for e in ev})
    both = [k for k in faint[0] if k in faint[2]]
    check('designed_world_pool', frames[0] == frames[1] and len(both) >= 5 and sum(b - a + 1 for ev in frames[2] for a, b, *_ in ev) > sum(b - a + 1 for ev in frames[0] for a, b, *_ in ev),
          f'off = absent: {frames[0] == frames[1]}; {len(both)} events in both; on: {sum(b - a + 1 for ev in frames[2] for a, b, *_ in ev)} visible frames instead of {sum(b - a + 1 for ev in frames[0] for a, b, *_ in ev)}')

    light, same = builder_output(some[:2], spec, mu); check('scenario_builder_passes_it_on', light == dict(earthshine=True) and same, f'scenario.json holds {light}; without it in the spec nothing is written')

    # the switch in the files people write
    import fastjsonschema
    from blocks.earthshine import earth_albedo
    schema = json.loads((HERE.parents[1]/'contracts/schemas/scenario-1.schema.json').read_text(encoding='utf-8'))['properties']; valid = fastjsonschema.compile(schema.get('photometry', False))
    def accepts(x):
        try:
            valid(x); return True
        except fastjsonschema.JsonSchemaException:
            return False
    states = [accepts(x) for x in (dict(earthshine=True), dict(earthshine=False), dict(earthshine=True, earth_albedo=.3), dict(earthshine='yes'), dict(earthshine=True, earth_albedo=1.2), dict(earth_albedo=.3), dict(earthshine=True, x=1))]
    values = [earth_albedo(x) for x in ({}, dict(photometry=dict(earthshine=False, earth_albedo=.3)), dict(photometry=dict(earthshine=True)), dict(photometry=dict(earthshine=True, earth_albedo=.3)),
                                        dict(environment=dict(illumination=dict(earthshine_enabled=True))))]
    check('switch', states == [True]*3 + [False]*4 and values == [None, None, ALBEDO, .3, None], f'schema {states}; albedo used {values} (the renderer flag earthshine_enabled does not switch it on)')
    def lit(files):  # {name: Earth albedo} of the scenarios and of the specs of scenarios (whose settings may be one level down) with the light on
        return {name: value for name, x in files.items() for part in (x, x.get('scenario')) if isinstance(part, dict) and (value := earth_albedo(part)) is not None}
    files = {p.relative_to(HERE.parents[1]).as_posix(): json.loads(p.read_text(encoding='utf-8')) for p in (HERE.parents[1]/'scenarios').rglob('*.json')}; third = 'scenarios/specs/designed-world-v3.json'
    off = [lit({third: dict(files[third], scenario=dict(files[third]['scenario'], photometry=x))}) for x in (dict(earthshine=False), dict(earth_albedo=ALBEDO), None)]
    check('the_light_must_be_on_not_just_named', off == [{}]*3, f'{off}')
    check('only_design_conditions_3_turn_it_on', lit(files) == {third: ALBEDO}, f'{lit(files)} of {len(files)} files')  # user, 2026-12-26: on in the acceptance and demo worlds, nowhere else
    if a.report:
        a.report.parent.mkdir(parents=True, exist_ok=True); a.report.write_text(json.dumps(dict(passed=not failed, **report), indent=1) + '\n', encoding='utf-8')
    print(f"{'FAIL ' + str(failed) if failed else 'PASS'} earthshine")
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
