"""Build one reproducible designed world for the stage demo (V2-08): scenario, GMAT trajectory and ideal measurements.

    python -B tools/build_designed_world.py --seed 1 --output outputs/designed-world-1 [--workers 4] [--setup-cache <Simulation/.setup-cache>]

1. Draw bound LEO candidates in seed order, propagate them with two-body motion, and get their ideal events with the
   same geometry code as the ideal layer.
2. Walk through them in draw order. Keep the first N that meet every row of the condition table and the first M that are
   seen only 1-2 times; skip the rest. Only event times, brightness, observers and orbits are looked at, never association or orbit fits.
3. Write a scenario with only those objects, run the normal GMAT trajectory and ideal layer on it, and judge the result again.

Exit code 0 only when every condition holds in the final world. Conditions: scenarios/specs/designed-world-v3.json;
--spec scenarios/specs/designed-world-v2.json makes a version 2 world again. Everything about the camera comes from its profile.
The result does not depend on --workers. Independent check: tools/verify_designed_world.py --world <output>.
"""
import argparse, json, math, os, random, sys, time
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import numpy as np
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapter.provenance import progress
from blocks.ideal_geometry import EventTracker, IdealGeometry, quat_matrix, sun_to_axis, visible
from blocks.trajectory_reader import TrajectoryReader
from dynamics.observer_mounting import local_axes, mount
from dynamics.orbit_families import R_EARTH, _elements_from_state, _random_unit_quat, _spin_from_inertia
from dynamics.orbital_elements import basis, state_from_basis
from od.data import world_gap_frames

SPEC = ROOT/'scenarios/specs/designed-world-v3.json'
STEP_S = 2.0  # trajectory knot spacing, same as adapter.trajectory.build
TRUTH_TAIL_S = 3*3600  # true orbits continue past the observations: scoring checks a prediction 3 h after the last one


def candidates(seed, spec, mu):
    """Endless stream of bound LEO states; shells alternate, planes and phases are isotropic."""
    rng = random.Random(f'{seed}-designed-world'); body = random.Random(f'{seed}-designed-world-body'); pool = spec['pool']; i = 0
    while True:
        shell = pool['shells'][i % len(pool['shells'])]
        while True:
            perigee = R_EARTH + rng.uniform(*pool['perigee_alt_m']); e = rng.uniform(*shell['eccentricity']); a = perigee/(1 - e)
            if a*(1 + e) - R_EARTH <= spec['conditions']['orbit']['max_apogee_alt_m']:
                break
        p, q = basis(math.acos(rng.uniform(-1, 1)), rng.uniform(0, math.tau), rng.uniform(0, math.tau))
        r, v = state_from_basis(a, e, rng.uniform(0, math.tau), p, q, mu)
        c = dict(index=i, shell=shell['name'], r=r, v=v)
        if 'size_m' in pool:  # same law as build_scenario, but drawn before anyone knows whether the object is seen
            c.update(size_m=math.exp(body.uniform(*map(math.log, pool['size_m']))), albedo=body.uniform(*pool['albedo']))
        yield c
        i += 1


def propagate(r, v, mu, t):
    """Two-body states (len(t), n, 6) of n bound orbits, by the change in eccentric anomaly."""
    r, v = np.asarray(r, float), np.asarray(v, float); t = np.asarray(t, float)[:, None]
    rn = np.linalg.norm(r, axis=1); a = 1/(2/rn - np.einsum('ij,ij->i', v, v)/mu)
    if (a <= 0).any():
        raise ValueError('bound orbits only')
    n = np.sqrt(mu/a**3); ec = 1 - rn/a; es = np.einsum('ij,ij->i', r, v)/np.sqrt(mu*a)
    m = n*t; x = m.copy()
    for _ in range(50):
        step = (x - ec*np.sin(x) + es*(1 - np.cos(x)) - m)/(1 - ec*np.cos(x) + es*np.sin(x)); x -= step
        if np.abs(step).max() < 1e-13*max(1.0, np.abs(m).max()):
            break
    else:
        raise ValueError('Kepler iteration did not converge')
    c, s = np.cos(x), np.sin(x); rt = a*(1 - ec*c + es*s)
    f = 1 - a/rn*(1 - c); g = t - (x - s)/n
    fd = -np.sqrt(mu*a)/(rt*rn)*s; gd = 1 - a/rt*(1 - c)
    return np.concatenate([f[..., None]*r + g[..., None]*v, fd[..., None]*r + gd[..., None]*v], axis=-1)


class MemoryTrajectory(TrajectoryReader):
    """TrajectoryReader over an array instead of a file."""
    def __init__(self, states, step):
        self.path = None; self.states = states; self.step = step
        self.count, self.n = states.shape[:2]; self.duration = (self.count - 1)*step


def camera_observers(base, world, profile):
    """The observers of a world: satellites of the source scenario with this camera and mounting."""
    observers = [dict(o, camera=dict(o['camera'], **{k: profile[k] for k in ('width', 'height', 'horizontal_fov_deg', 'limiting_mag', 'sun_exclusion_deg') if k in profile}))
                 for o in base['observers'][:world['observers']['count']]]
    return mount(observers, world['observers']['mounting']) if 'mounting' in world['observers'] else observers


def with_light(events, observer, frame, mag, sun):
    """Append to every event of one object the V of its faintest frame and the smallest angle between Sun and camera axis
    (deg); observer, frame, mag, sun (rad): its visible rows."""
    out = []
    for a, b, o in events:
        k = (observer == o) & (frame >= a) & (frame <= b); out.append((a, b, o, float(mag[k].max()), math.degrees(sun[k].min())))
    return out


def chunk_events(candidates, observers, observer_states, sun_moon, mu, cond, fps, photometry=None, batch_s=30):
    """Event list per object, sorted: (first frame, last frame, observer), and with_light() if the conditions ask for brightness."""
    r, v = [c['r'] for c in candidates], [c['v'] for c in candidates]; bright = 'bright_mag' in cond; kept = []
    duration = round((len(sun_moon) - 1)*STEP_S); total = duration*fps
    states = np.concatenate([propagate(r, v, mu, np.arange(len(sun_moon))*STEP_S), observer_states, sun_moon], axis=1)
    geometry = IdealGeometry(dict(fps=fps, observers=observers, photometry=photometry, objects=[dict(instance_id=i, size_m=c.get('size_m'), albedo=c.get('albedo')) for i, c in enumerate(candidates)]),
                             MemoryTrajectory(states, STEP_S))
    tracker = EventTracker(total, world_gap_frames(cond, fps)/2)  # it merges up to twice the pad
    for t0 in range(0, duration, batch_s):
        seconds = min(batch_s, duration - t0); rows = geometry.evaluate(t0, seconds, total)
        if rows is not None:
            seen = visible(rows, geometry.cams)
            tracker.update(rows['frame'][seen], rows['observer'][seen], rows['instance_id'][seen], (t0 + seconds)*fps)
            if bright:
                kept.append([rows[k][seen] for k in ('instance_id', 'observer', 'frame', 'apparent_mag', 'sun_axis_rad')])
    events = [[] for _ in r]
    for e in tracker.finish():
        events[e['instance_id']].append((e['first_visible_frame'], e['last_visible_frame'], e['observer']))
    events = [sorted(e) for e in events]
    if bright and kept:
        who, *rows = (np.concatenate(x) for x in zip(*kept))
        for i in np.unique(who):
            events[i] = with_light(events[i], *(x[who == i] for x in rows))
    return events


def event_facts(ev, cond, fps):
    long = [e for e in ev if e[1] - e[0] >= cond['long_event_min_s']*fps and ('bright_mag' not in cond or e[3] < cond['bright_mag'])]
    gap, end = 0, ev[0][1]
    for first, last, *_ in ev[1:]:
        gap = max(gap, first - end); end = max(end, last)
    return dict(events=len(ev), long_events=len(long), long_event_observers=len({e[2] for e in long}), max_gap_s=gap/fps)


def classify(ev, cond, fps):
    if len(ev) >= cond['eligible_min_events']:
        x = event_facts(ev, cond, fps)
        ok = (x['long_events'] >= cond['min_long_events'] and x['long_event_observers'] >= cond['min_long_event_observers']
              and x['max_gap_s'] <= cond['max_gap_s'])
        return 'eligible' if ok else 'breaks_a_condition'
    return 'bystander' if cond['bystander_events'][0] <= len(ev) <= cond['bystander_events'][1] else 'never_seen'


def find_objects(seed, spec, observers, mu, sun_moon, workers=4, log=progress):
    """Selected candidates in draw order (each with role and events), and pool statistics."""
    cond, pool, fps = spec['conditions'], spec['pool'], spec['scenario']['fps']
    need = dict(eligible=spec['selection']['eligible'], bystander=spec['selection']['bystanders'])
    pos = np.array([o['initial_state']['position_m'] for o in observers]); vel = np.array([o['initial_state']['velocity_m_s'] for o in observers])
    observer_states = propagate(pos, vel, mu, np.arange(len(sun_moon))*STEP_S)
    stream = candidates(seed, spec, mu); drawn = 0; chosen = []; have = dict.fromkeys(need, 0)
    tally = dict.fromkeys(('eligible', 'bystander', 'breaks_a_condition', 'never_seen'), 0); used = 0
    executor = ProcessPoolExecutor(workers) if workers > 1 else None
    pending = deque()
    try:
        while any(have[k] < need[k] for k in need):
            while drawn < pool['max_candidates'] and len(pending) < max(1, workers):
                batch = [next(stream) for _ in range(min(pool['chunk'], pool['max_candidates'] - drawn))]; drawn += len(batch)
                args = (batch, observers, observer_states, sun_moon, mu, cond, fps, spec['scenario'].get('photometry'))
                pending.append((batch, executor.submit(chunk_events, *args).result if executor else (lambda a=args: chunk_events(*a))))
            if not pending:
                raise SystemExit(f'Conditions not reached with {used} candidates: found {have}, need {need}, tally {tally}')
            batch, result = pending.popleft()
            for c, ev in zip(batch, result()):
                role = classify(ev, cond, fps); tally[role] += 1; used += 1
                if role in need and have[role] < need[role]:
                    have[role] += 1; chosen.append(dict(c, role=role, events=ev))
            log('挑選目標', min(have[k]/need[k] for k in need), 1, f'候選 {used}，合格 {have["eligible"]}/{need["eligible"]}，陪襯 {have["bystander"]}/{need["bystander"]}')
    finally:
        if executor:
            executor.shutdown(cancel_futures=True)
    return chosen, dict(candidates=used, tally=tally)


def read_events(path, gap):
    """{instance_id: [(first, last, observer), ...]}; the runs of the ideal layer are cut for recording (10 frames), here they are
    joined over gaps up to `gap` frames."""
    events = {}
    for line in Path(path).read_text(encoding='utf-8').splitlines():
        e = json.loads(line)
        events.setdefault(e['instance_id'], []).append((e['first_visible_frame'], e['last_visible_frame'], e['observer']))
    for k, runs in events.items():
        joined = []
        for first, last, observer in sorted(runs, key=lambda e: (e[2], e[0])):
            if joined and joined[-1][2] == observer and first - joined[-1][1] <= gap:
                first = joined.pop()[0]
            joined.append((first, last, observer))
        events[k] = sorted(joined)
    return events


def read_light(events, ideal, scenario, trajectory):
    """read_events() completed by with_light(), from the stored rows of the ideal layer and the trajectory."""
    rows = []
    for truth in sorted(Path(ideal).glob('truth-*.npz')):
        with np.load(truth) as t, np.load(truth.with_name(truth.name.replace('truth-', 'l1-'))) as l:
            rows.append((t['instance_id'], l['observer'], l['frame'], t['apparent_mag']))
    who, observer, frame, mag = (np.concatenate(x) for x in zip(*rows)); geometry = IdealGeometry(scenario, TrajectoryReader(trajectory)); t = frame/scenario['fps']
    at = lambda entity: geometry.reader.sample(t, entity)[0]
    sun = sun_to_axis(geometry.cams, t, observer, at(np.full(len(t), geometry.sun)), at(geometry.N + observer)); geometry.reader.close(); order = np.argsort(who, kind='stable'); cut = np.searchsorted(who[order], sorted(events) + [np.inf])
    return {i: with_light(events[i], *(x[order[a:b]] for x in (observer, frame, mag, sun))) for i, a, b in zip(sorted(events), cut, cut[1:])}


def camera_tilts(observers):
    """Angle of every camera axis above the local horizontal at the epoch, deg."""
    out = []
    for o in observers:
        s = o['initial_state']; axis = quat_matrix(s['quaternion_body_to_world_xyzw']) @ quat_matrix(o['camera']['body_from_camera']['quaternion_xyzw'])[:, 2]
        out.append(math.degrees(math.asin(np.clip(local_axes(s['position_m'], s['velocity_m_s'])[2] @ axis, -1, 1))))
    return out


def evaluate(events, scenario, duration_s, cond):
    """{condition: {ok, actual, required}} for a finished world."""
    fps, mu, lim = scenario['fps'], scenario['dynamics']['gravity_mu_m3_s2'], cond['orbit']
    seen = {o['instance_id']: events.get(o['instance_id'], []) for o in scenario['objects']}
    facts = [event_facts(ev, cond, fps) for ev in seen.values() if len(ev) >= cond['eligible_min_events']]
    roles = [classify(ev, cond, fps) for ev in seen.values()]
    bystanders, strangers = roles.count('bystander'), roles.count('never_seen') + len(set(events) - set(seen))
    el = [_elements_from_state(o['initial_state']['position_m'], o['initial_state']['velocity_m_s'], mu) for o in scenario['objects']]
    apogee = [x['a_m']*(1 + x['e']) - R_EARTH if x['specific_energy_j_kg'] < 0 else math.inf for x in el]
    orbit = dict(classes=sorted({o.get('orbit_class') or 'missing' for o in scenario['objects']}), max_e=max(x['e'] for x in el),
                 min_perigee_alt_m=min(x['perigee_m'] for x in el) - R_EARTH, max_apogee_alt_m=max(apogee))
    lowest = lambda key: min((f[key] for f in facts), default=0)
    gap = max((f['max_gap_s'] for f in facts), default=0.0); ratio = bystanders/len(facts) if facts else 0.0
    out = {}
    def row(name, actual, ok, required):
        out[name] = dict(ok=bool(ok), actual=actual, required=required)
    n = len(scenario['observers'])
    row('observers', n, n == cond['observers'], cond['observers'])
    row('duration_s', duration_s, duration_s == scenario['duration_s'] == cond['duration_s'], cond['duration_s'])
    row('eligible_count', len(facts), cond['eligible_count'][0] <= len(facts) <= cond['eligible_count'][1], cond['eligible_count'])
    row('long_events', lowest('long_events'), facts and lowest('long_events') >= cond['min_long_events'], f'>= {cond["min_long_events"]}')
    row('long_event_observers', lowest('long_event_observers'), facts and lowest('long_event_observers') >= cond['min_long_event_observers'],
        f'>= {cond["min_long_event_observers"]}')
    row('max_gap_s', gap, facts and gap <= cond['max_gap_s'], f'<= {cond["max_gap_s"]}')
    row('bystander_ratio', ratio, ratio >= cond['min_bystander_ratio'], f'>= {cond["min_bystander_ratio"]}')
    row('leftovers', strangers, strangers == 0, 0)
    row('orbit', orbit, set(orbit['classes']) <= set(lim['orbit_classes']) and orbit['max_e'] <= lim['max_eccentricity']
        and orbit['min_perigee_alt_m'] >= lim['min_perigee_alt_m'] and orbit['max_apogee_alt_m'] <= lim['max_apogee_alt_m'], lim)
    if 'limiting_mag' in cond:
        faintest = max((e[3] for ev in events.values() for e in ev), default=math.inf); limits = sorted({o['camera'].get('limiting_mag', math.inf) for o in scenario['observers']})
        row('faintest_visible_mag', faintest, faintest <= cond['limiting_mag'] and limits == [cond['limiting_mag']], f'<= {cond["limiting_mag"]}')
        nearest = min((e[4] for ev in events.values() for e in ev), default=0.0); angles = {o['camera'].get('sun_exclusion_deg', 0) for o in scenario['observers']}; rule = cond.get('sun_exclusion_deg', 0)  # missing or 0: no rule
        row('sun_to_camera_axis_deg', nearest, nearest >= rule and angles == {rule}, f'>= {rule}')
        inside = lambda x, bounds: bounds[0] - 1e-6 <= min(x) and max(x) <= bounds[1] + 1e-6
        tilt = camera_tilts(scenario['observers']); row('camera_tilt_deg', [min(tilt), max(tilt)], inside(tilt, cond['camera_tilt_deg']), cond['camera_tilt_deg'])
        for key in ('size_m', 'albedo'):
            x = [o[key] for o in scenario['objects']]; row(key, [min(x), max(x)], inside(x, cond[key]), cond[key])
    return out


def sun_moon_track(kernel, epoch_utc, duration_s, fps):
    """Geocentric Sun and Moon at the trajectory knots; only used to find shadowed frames in the pool."""
    from adapter.solar_system import SolarSystem
    solar = SolarSystem(kernel, epoch_utc, require_centers=('sun', 'earth', 'moon')); out = []
    for k in range(round(duration_s/STEP_S) + 1):
        b = {x['body_id']: x for x in solar.snapshot(round(k*STEP_S*fps), fps)['bodies']}
        earth = np.array(b['earth']['position_m'] + b['earth']['velocity_m_s'])
        out.append([np.array(b[name]['position_m'] + b[name]['velocity_m_s']) - earth for name in ('sun', 'moon')])
    solar.close()
    return np.array(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--seed', type=int, required=True); ap.add_argument('--output', type=Path, required=True)
    ap.add_argument('--spec', type=Path, default=SPEC); ap.add_argument('--workers', type=int, default=4)
    ap.add_argument('--setup-cache', type=Path, default=ROOT/'.setup-cache', help='only needed in a git worktree, which has no .setup-cache')
    ap.add_argument('--allow-dirty', action='store_true', help='allow uncommitted code; recorded in the manifest')
    ap.add_argument('--release', type=Path, help='release record of the lab job; only for sealed seeds')
    a = ap.parse_args()
    from tools.release import check_seed
    check_seed(a.seed, a.release)
    started = time.monotonic(); cache = a.setup_cache.resolve(); output = a.output.resolve()
    if output.exists():
        raise SystemExit(f'{output} exists; use a new directory')
    sys.path.insert(0, str(cache/'schema-validator/installed')); os.environ.setdefault('BASTION_GMAT_ROOT', str(cache/'gmat/R2026a'))
    from adapter.provenance import git_state, require_clean, sha256_file
    from adapter.trajectory import build as build_trajectory
    from tools.build_scenario import build as build_scenario
    from tools.run_ideal_measurements import atomic_json, run as run_ideal
    commit = require_clean(git_state(ROOT.parent), a.allow_dirty)
    spec = json.loads(a.spec.read_text(encoding='utf-8')); world, cond = spec['scenario'], spec['conditions']

    source = ROOT/'scenarios'/world['observers']['source']; base = json.loads(source.read_text(encoding='utf-8'))
    profile_path = ROOT/'contracts/camera-profiles'/f'{world["camera_profile"]}.json'; profile = json.loads(profile_path.read_text(encoding='utf-8'))
    sky_path = (source.parent/base['environment']['starfield_manifest']).resolve()
    kernel = sky_path.parent/json.loads(sky_path.read_text(encoding='utf-8'))['astronomy']['kernel']
    model_path = next((source.parent/m['manifest']).resolve() for m in base['model_packages'] if m['model_id'] == world['target_model'])
    observers = camera_observers(base, world, profile)
    mu = base['dynamics']['gravity_mu_m3_s2']

    chosen, stats = find_objects(a.seed, spec, observers, mu, sun_moon_track(kernel, world['epoch_utc'], world['duration_s'], world['fps']), a.workers)
    pool_wall = time.monotonic() - started

    attitude = random.Random(f'{a.seed}-designed-world-attitude')
    axes = np.linalg.eigh(np.array(json.loads(model_path.read_text(encoding='utf-8'))['inertia_kg_m2']))[1]
    targets = [dict(r=c['r'], v=c['v'], quat=_random_unit_quat(attitude), omega=_spin_from_inertia(attitude, axes), orbit_class='bound', family='leo_mixed',
                    **{k: c[k] for k in ('size_m', 'albedo') if k in c}, elements=_elements_from_state(c['r'], c['v'], mu)) for c in chosen]
    build_scenario(dict(world, scenario_id=f'designed-world-v{spec["conditions_version"]}-seed-{a.seed}', seed=a.seed,
                        targets=[dict(family='leo_mixed', count=len(targets), **{k: spec['pool'][k] for k in ('size_m', 'albedo') if k in spec['pool']})]), output, check=False, targets=targets)
    build_trajectory(output/'scenario.json', output/'native', world['duration_s'] + TRUTH_TAIL_S, step=STEP_S)
    run_ideal(output/'scenario.json', output/'native/trajectory.bin', output/'measurements', world['duration_s'])

    scenario = json.loads((output/'scenario.json').read_text(encoding='utf-8')); events = read_events(output/'measurements/events.jsonl', world_gap_frames(cond, world['fps']))
    if 'bright_mag' in cond:
        events = read_light(events, output/'measurements/ideal', scenario, output/'native/trajectory.bin')
    result = evaluate(events, scenario, json.loads((output/'measurements/manifest.json').read_text(encoding='utf-8'))['duration_s'], cond)
    passed = all(x['ok'] for x in result.values())
    objects = [dict(instance_id=o['instance_id'], role=c['role'], shell=c['shell'], draw_index=c['index'],
                    **event_facts(events[o['instance_id']], cond, world['fps'])) if o['instance_id'] in events else
               dict(instance_id=o['instance_id'], role=c['role'], shell=c['shell'], draw_index=c['index'], events=0)
               for o, c in zip(scenario['objects'], chosen)]
    outputs = [output/'scenario.json', output/'elements.json', output/'native/trajectory.bin', output/'measurements/events.jsonl',
               *sorted((output/'measurements/ideal').glob('*.npz'))]
    name = lambda p: p.resolve().relative_to(ROOT).as_posix() if p.resolve().is_relative_to(ROOT) else p.name
    atomic_json(output/'designed-world.json', dict(
        contract='bastion.designed-world/1', status='passed' if passed else 'failed', seed=a.seed, commit=commit, spec=spec, conditions=result,
        bystanders=sum(c['role'] == 'bystander' for c in chosen), pool=stats,
        eligible_by_shell={s['name']: sum(c['role'] == 'eligible' and c['shell'] == s['name'] for c in chosen) for s in spec['pool']['shells']},
        objects_with_different_events_than_the_pool=sum([e[:3] for e in events.get(o['instance_id'], [])] != [e[:3] for e in c['events']] for o, c in zip(scenario['objects'], chosen)),
        objects_note='truth: for scoring and inspection only; an algorithm may not read it', objects=objects,
        inputs_sha256={name(p): sha256_file(p) for p in (a.spec, source, profile_path, sky_path, kernel, model_path)},
        outputs_sha256={p.relative_to(output).as_posix(): sha256_file(p) for p in outputs},
        wall_s=dict(pool=pool_wall, total=time.monotonic() - started), built_at=datetime.now(timezone.utc).isoformat()))
    for key, x in result.items():
        print(f'{"PASS" if x["ok"] else "FAIL"} {key}: {json.dumps(x["actual"])} (required {json.dumps(x["required"])})')
    print(f'{"PASS" if passed else "FAIL"} seed {a.seed}, {time.monotonic() - started:.0f} s, {output}')
    return 0 if passed else 1


if __name__ == '__main__':
    sys.exit(main())
