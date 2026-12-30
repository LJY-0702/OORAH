"""Independent check of a designed world (V2-08). Nothing here uses the generator to decide pass or fail.

    python -B tools/verify_designed_world.py                 # self-test on tiny worlds of every version (pure tier: no GMAT, no kernel)
    python -B tools/verify_designed_world.py --world <DIR>    # check a world made by build_designed_world.py

Events are rebuilt here from the stored per-frame rows (not from events.jsonl or the generator's table), orbits
from the initial states, and the limits come from the tracked spec of the world's conditions version, not from its manifest.
The self-test also breaks each condition on purpose and requires both judges to notice.
"""
import argparse, copy, hashlib, json, math, re, struct, sys, tempfile
from pathlib import Path
import numpy as np
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from od.data import PASS_GAP_S, world_gap_frames  # noqa: E402
SPECS = {v: ROOT/f'scenarios/specs/designed-world-v{v}.json' for v in (1, 2, 3)}
R_EARTH_M = 6378137.0


def events_from_rows(ideal_dir, merge_gap, light=None):
    """{instance_id: [(first, last, observer), ...]} from l1-/truth- files, joined by measurement_id;
    with light = (scenario, trajectory), the V of the faintest row and the smallest Sun angle follow in each event."""
    seen = {}
    for truth_path in sorted(Path(ideal_dir).glob('truth-*.npz')):
        with np.load(truth_path) as t, np.load(truth_path.with_name(truth_path.name.replace('truth-', 'l1-'))) as l:
            who = dict(zip(t['measurement_id'].tolist(), t['instance_id'].tolist()))
            mag = dict(zip(t['measurement_id'].tolist(), t['apparent_mag'].tolist())) if light else {}
            sun = sun_angles(*light, l['observer'], l['frame']) if light else np.zeros(len(l['frame']))
            for mid, frame, observer, angle in zip(l['measurement_id'].tolist(), l['frame'].tolist(), l['observer'].tolist(), sun.tolist()):
                seen.setdefault((who[mid], observer), []).append((frame, mag.get(mid, 0.0), angle))
    events = {}
    for (obj, observer), frames in seen.items():
        frames.sort(); (first, faint, near), last = frames[0], frames[0][0]
        done = lambda: events.setdefault(obj, []).append((first, last, observer) + ((faint, near) if light else ()))
        for f, m, s in frames[1:]:
            if f - last > merge_gap:
                done(); first, faint, near = f, m, s
            last, faint, near = f, m if math.isnan(m) else max(faint, m), min(near, s)
        done()
    return {k: sorted(v) for k, v in events.items()}


def orbit(state, mu):
    r, v = np.array(state['position_m'], float), np.array(state['velocity_m_s'], float)
    energy = v @ v/2 - mu/math.sqrt(r @ r); h = np.cross(r, v)
    if energy >= 0:
        return math.inf, -math.inf, math.inf
    a = -mu/(2*energy); e = math.sqrt(max(0.0, 1 + 2*energy*(h @ h)/mu**2))
    return e, a*(1 - e) - R_EARTH_M, a*(1 + e) - R_EARTH_M


def rotate(q, x):
    """Vector x turned by the xyzw quaternion q."""
    a, w = np.array(q[:3], float), float(q[3])
    return x + 2*np.cross(a, np.cross(a, x) + w*np.asarray(x, float))


def sun_angles(scenario, trajectory, observer, frame):
    """Angle between camera axis and Sun for every row, deg: the axis turns about the body rate, then with the body."""
    from blocks.trajectory_reader import TrajectoryReader
    reader = TrajectoryReader(trajectory); n, out = len(scenario['objects']), np.zeros(len(frame)); observer = observer.astype(np.int64)
    for m in np.unique(observer):
        k = observer == m; t = frame[k]/scenario['fps']; o = scenario['observers'][m]; s = o['initial_state']
        rate = np.array(s['angular_velocity_body_rad_s'], float); speed = np.linalg.norm(rate); n_hat = rate/speed if speed else np.array([0, 0, 1.0])
        z = rotate(o['camera']['body_from_camera']['quaternion_xyzw'], [0, 0, 1.0]); a = (speed*t)[:, None]
        axis = rotate(s['quaternion_body_to_world_xyzw'], z*np.cos(a) + np.cross(n_hat, z)*np.sin(a) + n_hat*(n_hat @ z)*(1 - np.cos(a)))
        d = reader.sample(t, np.full(len(t), n + len(scenario['observers'])))[0] - reader.sample(t, np.full(len(t), n + m))[0]
        out[k] = np.degrees(np.arctan2(np.linalg.norm(np.cross(axis, d), axis=1), np.einsum('ij,ij->i', axis, d)))
    reader.close(); return out


def tilt_deg(observer):
    """Elevation of the camera axis above the plane at right angles to the position vector."""
    s = observer['initial_state']; axis = rotate(s['quaternion_body_to_world_xyzw'], rotate(observer['camera']['body_from_camera']['quaternion_xyzw'], [0, 0, 1.0]))
    p = np.array(s['position_m'], float)
    return 90 - math.degrees(math.atan2(np.linalg.norm(np.cross(axis, p)), axis @ p))


def judge(events, scenario, duration_s, cond):
    """{condition: (ok, actual)}"""
    fps = scenario['fps']; objects = scenario['objects']
    eligible, bystanders, leftovers = [], [], []
    for o in objects:
        ev = events.get(o['instance_id'], [])
        if len(ev) >= cond['eligible_min_events']:
            eligible.append(ev)
        elif cond['bystander_events'][0] <= len(ev) <= cond['bystander_events'][1]:
            bystanders.append(ev)
        else:
            leftovers.append(o['instance_id'])
    n_long, n_obs, gaps = [], [], []
    for ev in eligible:
        long = [x for x in ev if (x[1] - x[0])/fps >= cond['long_event_min_s'] and not ('bright_mag' in cond and not x[3] < cond['bright_mag'])]
        n_long.append(len(long)); n_obs.append(len({x[2] for x in long}))
        for k in range(1, len(ev)):
            gaps.append(max(0, ev[k][0] - max(x[1] for x in ev[:k]))/fps)
    orbits = [orbit(o['initial_state'], scenario['dynamics']['gravity_mu_m3_s2']) for o in objects]
    lim = cond['orbit']; e, lo, hi = max(x[0] for x in orbits), min(x[1] for x in orbits), max(x[2] for x in orbits)
    classes = sorted({o.get('orbit_class') or 'missing' for o in objects})
    ratio = len(bystanders)/len(eligible) if eligible else 0.0
    unknown = sorted(set(events) - {o['instance_id'] for o in objects})
    out = dict(
        observers=(len(scenario['observers']) == cond['observers'], len(scenario['observers'])),
        duration_s=(duration_s == cond['duration_s'] == scenario['duration_s'], duration_s),
        eligible_count=(cond['eligible_count'][0] <= len(eligible) <= cond['eligible_count'][1], len(eligible)),
        long_events=(bool(eligible) and min(n_long) >= cond['min_long_events'], min(n_long, default=0)),
        long_event_observers=(bool(eligible) and min(n_obs) >= cond['min_long_event_observers'], min(n_obs, default=0)),
        max_gap_s=(bool(gaps) and max(gaps) <= cond['max_gap_s'], max(gaps, default=0.0)),
        bystander_ratio=(ratio >= cond['min_bystander_ratio'], ratio),
        leftovers=(not leftovers and not unknown, len(leftovers) + len(unknown)),
        orbit=(set(classes) <= set(lim['orbit_classes']) and e <= lim['max_eccentricity'] and lo >= lim['min_perigee_alt_m']
               and hi <= lim['max_apogee_alt_m'], dict(classes=classes, max_e=e, min_perigee_alt_m=lo, max_apogee_alt_m=hi)))
    if cond.get('limiting_mag') is not None:
        faint = [x[3] for ev in events.values() for x in ev]; limit = cond['limiting_mag']
        out['faintest_visible_mag'] = (all(m <= limit for m in faint) and all(o['camera'].get('limiting_mag') == limit for o in scenario['observers']), max(faint, default=math.inf))
        near = min((x[4] for ev in events.values() for x in ev), default=0.0); limit = cond.get('sun_exclusion_deg') or 0  # missing or 0: this camera has no Sun rule
        out['sun_to_camera_axis_deg'] = (near >= limit and all((o['camera'].get('sun_exclusion_deg') or 0) == limit for o in scenario['observers']), near)
        for name, x in dict(camera_tilt_deg=[tilt_deg(o) for o in scenario['observers']], size_m=[o['size_m'] for o in objects], albedo=[o['albedo'] for o in objects]).items():
            out[name] = (all(cond[name][0] - 1e-6 <= a <= cond[name][1] + 1e-6 for a in x), [min(x), max(x)])
    return out


def same(a, b):
    if isinstance(a, list):
        return len(a) == len(b) and all(map(same, a, b))
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    return math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-6) if isinstance(a, float) or isinstance(b, float) else a == b


def sha256(path):
    with open(path, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def verify_world(world, spec_path=None):
    world = Path(world); manifest = json.loads((world/'designed-world.json').read_text(encoding='utf-8'))
    spec = json.loads(Path(spec_path or SPECS[manifest['spec']['conditions_version']]).read_text(encoding='utf-8')); cond = spec['conditions']
    scenario = json.loads((world/'scenario.json').read_text(encoding='utf-8'))
    with (world/'native/trajectory.bin').open('rb') as f:
        _, _, entities, _, _, trajectory_s = struct.unpack('<8sIIQdd', f.read(40))
    ideal_s = json.loads((world/'measurements/manifest.json').read_text(encoding='utf-8'))['duration_s']
    light = (scenario, world/'native/trajectory.bin') if 'bright_mag' in cond else None
    result = judge(events_from_rows(world/'measurements/ideal', world_gap_frames(cond, scenario['fps']), light), scenario, ideal_s, cond)
    profile = json.loads((ROOT/f'contracts/camera-profiles/{spec["scenario"]["camera_profile"]}.json').read_text(encoding='utf-8'))
    failures = []
    for name, (ok, actual) in result.items():
        print(f'{"PASS" if ok else "FAIL"} {name}: {json.dumps(actual)}')
        if not ok:
            failures.append(name)
        if not same(actual, manifest['conditions'][name]['actual']):
            failures.append(f'{name}: manifest says {manifest["conditions"][name]["actual"]}')
    listed = set(manifest['outputs_sha256'])
    needed = {'scenario.json', 'native/trajectory.bin'} | {p.relative_to(world).as_posix() for p in (world/'measurements/ideal').glob('*.npz')}
    checks = dict(spec_is_the_tracked_spec=manifest['spec'] == spec, light_is_the_spec=scenario.get('photometry') == spec['scenario'].get('photometry'),
                  outputs_unchanged=needed <= listed and all(sha256(world/p) == h for p, h in manifest['outputs_sha256'].items()),
                  entity_count=entities == len(scenario['objects']) + len(scenario['observers']) + 2,
                  truth_covers_3h_prediction=trajectory_s >= ideal_s + 3*3600,
                  camera_is_the_profile=scenario['fps'] == profile['fps'] and all(o['camera'][k] == profile[k] for o in scenario['observers']
                                                                                 for k in ('width', 'height', 'horizontal_fov_deg')),
                  seed_matches=manifest['seed'] == scenario['seed'], manifest_completed=manifest['status'] == 'passed')
    for name, ok in checks.items():
        print(f'{"PASS" if ok else "FAIL"} {name}')
        if not ok:
            failures.append(name)
    print(f'{"FAIL" if failures else "PASS"} designed world {world}' + (f': {failures}' if failures else ''))
    return not failures


def tiny_spec(version):
    """Same rules, small numbers: 50 observers, 20 min, 2 sightings instead of 3."""
    spec = json.loads(SPECS[version].read_text(encoding='utf-8'))
    spec['scenario']['duration_s'] = 1200
    spec['conditions'].update(duration_s=1200, eligible_min_events=2, eligible_count=[2, 6], min_long_events=2,
                              max_gap_s=900, bystander_events=[1, 1])
    spec['pool'].update(chunk=100, max_candidates=1500); spec['selection'] = dict(eligible=4, bystanders=4)
    return spec


def stated_limits():
    """(V limit, Sun angle, V of a bright event) as written in the condition table of 07, the text the user approved."""
    text = next(ROOT.parent.glob('07_*.md')).read_text(encoding='utf-8')
    return tuple(float(re.search(p, text).group(1)) for p in (r'看得到的影格 \|[^|]*V ≤ ([\d.]+)', r'看得到的影格 \|[^|]*光軸 ≥ ([\d.]+)°', r'每個合格物體 \|[^|]*每一幀都 V < ([\d.]+)'))


def stated_gap():
    """Seconds without a sighting that one observation may hold, in the acceptance definition of 07."""
    return float(re.search(r'一次經過＝同一顆觀測衛星看到它，中間沒有超過 (\d+) 秒的空檔', next(ROOT.parent.glob('07_*.md')).read_text(encoding='utf-8')).group(1))


def gap_test(fps):
    """Gaps just under, at and just over 10 s: generator (pool and finished world), this checker, scorer and streak tables must split alike."""
    from types import SimpleNamespace
    from blocks.ideal_geometry import EventTracker
    from od.data import count_passes
    from od.scoring import Truth
    from tools import build_designed_world as g
    from tools.streak_conditions import World
    cond = json.loads(SPECS[3].read_text(encoding='utf-8'))['conditions']; limit = 10*fps; seconds = 60; total = seconds*fps
    gaps = {0: limit - 1, 1: limit, 2: limit + 1}; expected = {0: 1, 1: 1, 2: 3}    # object: frames from one visible run to the next, sightings
    rows = sorted((f, 0, obj) for obj, gap in gaps.items() for run in range(3) for f in range(5 + run*(gap + 4), 5 + run*(gap + 4) + 5))    # runs of 5 frames
    frame, observer, instance = map(np.array, zip(*rows)); order = lambda ev: {k: len(v) for k, v in ev.items()}

    class Rows:     # stands in for the geometry of the pool, batch by batch
        def __init__(self, *_): self.cams = None
        def evaluate(self, t0, s, _):
            k = (frame >= t0*fps) & (frame < (t0 + s)*fps)
            return dict(frame=frame[k], observer=observer[k], instance_id=instance[k]) if k.any() else None
    real = g.IdealGeometry, g.visible, g.propagate; g.IdealGeometry, g.visible, g.propagate = Rows, lambda r, _: np.ones(len(r['frame']), bool), lambda r, v, mu, t: np.zeros((len(t), len(r), 6))
    try:
        knots = int(seconds/g.STEP_S) + 1; plain = {k: v for k, v in cond.items() if k != 'bright_mag'}
        pool = dict(enumerate(g.chunk_events([dict(r=[0]*3, v=[0]*3)]*3, [], np.zeros((knots, 0, 6)), np.zeros((knots, 2, 6)), 1.0, plain, fps)))
    finally:
        g.IdealGeometry, g.visible, g.propagate = real
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp); ids = np.arange(len(frame)); np.savez(tmp/'truth-0000.npz', measurement_id=ids, instance_id=instance)
        np.savez(tmp/'l1-0000.npz', measurement_id=ids, frame=frame, observer=observer, ra_rad=np.zeros(len(ids)), dec_rad=np.zeros(len(ids)))
        (tmp/'scenario.json').write_text(json.dumps(dict(fps=fps, objects=[dict(instance_id=i) for i in gaps], observers=[{}])), encoding='utf-8')
        tracker = EventTracker(total); tracker.update(frame, observer, instance, total); (tmp/'events.jsonl').write_text('\n'.join(map(json.dumps, tracker.finish())), encoding='utf-8')
        gap = world_gap_frames(cond, fps); world, checker, scorer = g.read_events(tmp/'events.jsonl', gap), events_from_rows(tmp, gap), dict(Truth(tmp, tmp/'scenario.json', None).sightings(0, total))
    streaks = World.__new__(World); streaks.frame, streaks.observer, streaks.target, streaks.geometry = frame, observer, instance, SimpleNamespace(fps=fps)
    passes = {}
    for k in streaks.passes():
        passes[int(instance[k[0]])] = passes.get(int(instance[k[0]]), 0) + 1
    seen = dict(pool=order(pool), world=order(world), checker=order(checker), scorer=scorer, streaks=passes)
    eligible = [{k for k, n in x.items() if n >= cond['eligible_min_events']} for x in seen.values()]
    # tracklets carry seconds, not frames: two pieces of one satellite, the first ending on every frame of 2 h
    pieces = lambda f, gap: [SimpleNamespace(satellite=0, t_start=a/fps, t_end=a/fps) for a in (f, f + gap)]
    wrong = {gap: n for gap, wanted in ((limit - 1, 1), (limit, 1), (limit + 1, 2)) if (n := sum(count_passes(pieces(f, gap)) != wanted for f in range(7200*fps - gap)))}
    ok = all(x == expected for x in seen.values()) and pool == world == checker and all(x == {2} for x in eligible) and not wrong
    print(f'{"PASS" if ok else "FAIL"} gap of 10 s at {fps} fps ({limit - 1}, {limit}, {limit + 1} frames): {seen}; tracklets counted wrongly {wrong}')
    return ok


def self_test(version):
    from blocks.trajectory_reader import write_trajectory
    from dynamics.orbit_families import kepler
    from tools import build_designed_world as g
    from tools.run_ideal_measurements import run as run_ideal
    from od.scoring import Truth
    spec = tiny_spec(version); cond = spec['conditions']; checks = {}

    # Event splitting by hand: a gap of 10 frames merges, 11 splits; observers never merge.
    with tempfile.TemporaryDirectory() as tmp:
        rows = [(0, 1), (10, 1), (21, 1), (21, 2)]
        np.savez(Path(tmp)/'truth-0000.npz', measurement_id=np.arange(4), instance_id=np.full(4, 7))
        np.savez(Path(tmp)/'l1-0000.npz', measurement_id=np.arange(4), frame=np.array([r[0] for r in rows]), observer=np.array([r[1] for r in rows]))
        checks['event_split_rule'] = events_from_rows(tmp, 10) == {7: [(0, 10, 1), (21, 21, 1), (21, 21, 2)]}

    base = json.loads((ROOT/'scenarios'/spec['scenario']['observers']['source']).read_text(encoding='utf-8'))
    profile = json.loads((ROOT/f'contracts/camera-profiles/{spec["scenario"]["camera_profile"]}.json').read_text(encoding='utf-8'))
    observers, mu, fps = g.camera_observers(base, spec['scenario'], profile), base['dynamics']['gravity_mu_m3_s2'], spec['scenario']['fps']
    draw = g.candidates(5, spec, mu)
    sample = [next(draw) for _ in range(8)]
    r, v = np.array([c['r'] for c in sample]), np.array([c['v'] for c in sample])
    states = g.propagate(r, v, mu, np.array([0.0, 555.0, 7200.0]))
    worst = max(np.linalg.norm(states[k, i, :3] - np.array(kepler(r[i], v[i], mu, t)[0]))
                for i in range(8) for k, t in enumerate([0.0, 555.0, 7200.0]))
    checks['pool_propagation_matches_universal_kepler'] = bool(worst < 1e-2)

    knots = np.arange(0, 1201, 2.0); sun = np.zeros((len(knots), 2, 6)); sun[:, 0, 0] = 1.5e11; sun[:, 1, 1] = 3.8e8
    chosen, stats = g.find_objects(5, spec, observers, mu, sun, workers=1, log=lambda *_: None)
    again, _ = g.find_objects(5, spec, observers, mu, sun, workers=1, log=lambda *_: None)
    other, _ = g.find_objects(6, spec, observers, mu, sun, workers=1, log=lambda *_: None)
    checks['same_seed_same_objects'] = [c['r'] for c in chosen] == [c['r'] for c in again] != [c['r'] for c in other]
    scenario = dict(copy.deepcopy(base), duration_s=1200, seed=5, fps=fps, observers=observers, objects=[dict(instance_id=10001 + i, model_id='x', orbit_class='bound',
                    initial_state=dict(position_m=c['r'], velocity_m_s=c['v']), **{k: c[k] for k in ('size_m', 'albedo') if k in c}) for i, c in enumerate(chosen)])
    scenario.update({k: spec['scenario'][k] for k in ('photometry',) if k in spec['scenario']})
    everyone = scenario['objects'] + observers
    pos = np.array([o['initial_state']['position_m'] for o in everyone]); vel = np.array([o['initial_state']['velocity_m_s'] for o in everyone])
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp); (tmp/'scenario.json').write_text(json.dumps(scenario), encoding='utf-8')
        write_trajectory(tmp/'trajectory.bin', np.concatenate([g.propagate(pos, vel, mu, knots), sun], axis=1), 2.0, 1200.0)
        run_ideal(tmp/'scenario.json', tmp/'trajectory.bin', tmp/'run', 1200)
        bright = 'bright_mag' in cond; mine = events_from_rows(tmp/'run/ideal', world_gap_frames(cond, fps), (scenario, tmp/'trajectory.bin') if bright else None)
        theirs = g.read_events(tmp/'run/events.jsonl', world_gap_frames(cond, fps))
        if bright:
            theirs = g.read_light(theirs, tmp/'run/ideal', scenario, tmp/'trajectory.bin')
        scored = Truth(tmp/'run/ideal', tmp/'scenario.json', tmp/'trajectory.bin').sightings(0, 1200*fps)
    if version >= 3:
        needed = cond['eligible_min_events']; checks['scorer_has_the_same_eligible_objects'] = {k for k, n in scored.items() if n >= needed} == {k for k, e in theirs.items() if len(e) >= needed} != set()
        checks['gap_is_a_pass'] = cond['event_merge_gap_s'] == PASS_GAP_S == stated_gap()
    checks['events_match_generator'] = mine.keys() == theirs.keys() and all(same([list(map(float, e)) for e in mine[k]], [list(map(float, e)) for e in sorted(theirs[k])]) for k in mine)
    good, claimed = judge(mine, scenario, 1200, cond), g.evaluate(theirs, scenario, 1200, cond)
    checks['tiny_world_passes'] = all(ok for ok, _ in good.values())
    checks['actual_values_match_generator'] = all(claimed[k]['ok'] == ok and same(actual, claimed[k]['actual']) for k, (ok, actual) in good.items())

    # Break one condition at a time.
    target = next(k for k, e in mine.items() if len(e) >= 2); lone = next(k for k, e in mine.items() if len(e) == 1)
    def broken(name, edit, why=''):
        ev, sc, box = copy.deepcopy(mine), copy.deepcopy(scenario), dict(duration=1200)
        edit(ev, sc, box)
        checks[f'detects_{name}{why}'] = (not judge(ev, sc, box['duration'], cond)[name][0]) and not g.evaluate(ev, sc, box['duration'], cond)[name]['ok']
    def first_object(sc): return sc['objects'][0]
    broken('observers', lambda ev, sc, box: sc['observers'].pop())
    broken('duration_s', lambda ev, sc, box: box.update(duration=1198))
    broken('eligible_count', lambda ev, sc, box: [ev.__setitem__(k, e[:1]) for k, e in ev.items() if k != target])
    broken('long_events', lambda ev, sc, box: ev.__setitem__(target, [(f, f + 10*fps - 1, *x) for f, _, *x in ev[target]]))
    broken('long_event_observers', lambda ev, sc, box: ev.__setitem__(target, [(f, l, 0, *x) for f, l, _, *x in ev[target]]))
    broken('max_gap_s', lambda ev, sc, box: ev.__setitem__(target, [(0, 400, 1, 5.0, 90.0), (400 + 900*fps + 1, 1000*fps, 2, 5.0, 90.0)]))
    broken('bystander_ratio', lambda ev, sc, box: [ev.pop(k) for k in [k for k, e in ev.items() if len(e) == 1]])
    broken('leftovers', lambda ev, sc, box: ev.pop(lone))
    broken('orbit', lambda ev, sc, box: first_object(sc)['initial_state'].update(velocity_m_s=[1.5*x for x in first_object(sc)['initial_state']['velocity_m_s']]))
    if bright:
        def dim(ev, mag): ev[target] = [(*e[:3], mag, e[4]) for e in ev[target]]
        broken('long_events', lambda ev, sc, box: dim(ev, cond['bright_mag']), ':too_faint')
        broken('faintest_visible_mag', lambda ev, sc, box: dim(ev, cond['limiting_mag'] + .01))
        broken('faintest_visible_mag', lambda ev, sc, box: sc['observers'][3]['camera'].pop('limiting_mag'), ':camera_without_limit')
        broken('sun_to_camera_axis_deg', lambda ev, sc, box: ev.__setitem__(target, [(*e[:4], cond['sun_exclusion_deg'] - .01) for e in ev[target]]))
        broken('sun_to_camera_axis_deg', lambda ev, sc, box: sc['observers'][3]['camera'].pop('sun_exclusion_deg'), ':camera_without_limit')
        # A camera without a Sun rule: key missing or 0, in the conditions and in the cameras, all mean the same.
        def no_rule(box, value):
            return {k: v for k, v in box.items() if k != 'sun_exclusion_deg'} | ({} if value is None else dict(sun_exclusion_deg=value))
        for a in (None, 0):
            for b in (None, 0):
                free = no_rule(cond, a); sc = dict(scenario, observers=[dict(o, camera=no_rule(o['camera'], b)) for o in scenario['observers']]); name = f'no_sun_rule:{a}/{b}'
                try:
                    one, two = judge(mine, sc, 1200, free), g.evaluate(theirs, sc, 1200, free)
                    checks[name] = one.keys() == two.keys() and all(ok and two[k]['ok'] and same(x, two[k]['actual']) for k, (ok, x) in one.items())
                except KeyError:
                    checks[name] = False
        checks['spec_limits_are_the_ones_in_07'] = tuple(float(cond[k]) for k in ('limiting_mag', 'sun_exclusion_deg', 'bright_mag')) == stated_limits()
        broken('camera_tilt_deg', lambda ev, sc, box: sc['observers'][3]['camera']['body_from_camera'].update(quaternion_xyzw=[0, 0, 0, 1]))
        broken('size_m', lambda ev, sc, box: first_object(sc).update(size_m=cond['size_m'][1]*1.01))
        broken('albedo', lambda ev, sc, box: first_object(sc).update(albedo=cond['albedo'][1]*1.01))
    checks['every_condition_has_a_negative_test'] = {k[8:].split(':')[0] for k in checks if k.startswith('detects_')} == set(good)
    print(json.dumps(dict(status='PASS' if all(checks.values()) else 'FAIL', conditions_version=version, candidates=stats['candidates'],
                          actual={k: a for k, (_, a) in good.items()}, checks=checks), indent=1))
    return all(checks.values())


if __name__ == '__main__':
    a = argparse.ArgumentParser()
    a.add_argument('--world', type=Path); a.add_argument('--spec', type=Path, help='default: the tracked spec of the same conditions version')
    a = a.parse_args()
    sys.exit(0 if (verify_world(a.world, a.spec) if a.world else all([gap_test(fps) for fps in (10, 24, 30)] + [self_test(v) for v in SPECS])) else 1)
