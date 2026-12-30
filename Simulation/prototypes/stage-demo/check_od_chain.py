"""Self-checks for the orbit-chain prototype. Exit code 1 if any fails."""
import ast
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))  # embedded Python ignores the script folder
import od_chain as o

results = []


def check(name, value, limit, ok=None):
    ok = value < limit if ok is None else ok
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}: {value:.3g} (limit {limit:g})")


def main():
    scenario = json.loads(o.DEFAULT_SCENARIO.read_text(encoding='utf-8'))
    reader = o.TrajectoryReader(o.DEFAULT_TRAJECTORY)
    n = len(scenario['objects'])
    ids = np.arange(n)
    r0, v0 = reader.sample(np.zeros(n), ids)
    r1, v1 = reader.sample(np.full(n, 6000.0), ids)
    p1, w1, phi = o.propagate_two_body(r0, v0, 6000.0, compute_stm=True)
    check('propagator vs GMAT trajectory, 6000 s, max m', np.linalg.norm(p1 - r1, axis=1).max(), 1.0)
    back, _, _ = o.propagate_two_body(p1, w1, -6000.0)
    check('there and back, max m', np.linalg.norm(back - r0, axis=1).max(), 1e-3)

    # partial derivatives against central differences, first 20 objects
    k, worst = 20, 0.0
    for j in range(6):
        h = 10.0 if j < 3 else 0.01
        d = np.zeros(6); d[j] = h
        a = o.propagate_two_body(r0[:k] + d[:3], v0[:k] + d[3:], 3000.0)
        b = o.propagate_two_body(r0[:k] - d[:3], v0[:k] - d[3:], 3000.0)
        num = np.concatenate([a[0] - b[0], a[1] - b[1]], axis=1) / (2 * h)
        ana = o.propagate_two_body(r0[:k], v0[:k], 3000.0, compute_stm=True)[2][:, :, j]
        worst = max(worst, (np.linalg.norm(num - ana, axis=1) / np.linalg.norm(ana, axis=1)).max())
    check('state-transition matrix vs finite differences, max relative', worst, 1e-4)

    # line of sight recomputed from true states against the stored measurements
    with np.load(sorted(o.DEFAULT_IDEAL_DIR.glob('l1-*.npz'))[0]) as l1, np.load(sorted(o.DEFAULT_IDEAL_DIR.glob('truth-*.npz'))[0]) as tz:
        pick = np.linspace(0, len(l1['frame']) - 1, 2000).astype(int)
        t = l1['frame'][pick] / scenario['fps']
        index = {int(x['instance_id']): i for i, x in enumerate(scenario['objects'])}
        obj = np.array([index[int(i)] for i in tz['instance_id'][pick]])
        obs = l1['observer'][pick].astype(int) + n
        d = reader.sample(t, obj)[0] - reader.sample(t, obs)[0]
        u = o._radec_to_unit(l1['ra_rad'][pick], l1['dec_rad'][pick])
        ang = o._angle_between_units(d / np.linalg.norm(d, axis=1, keepdims=True), u) * o.RAD_TO_ARCSEC
    check('line of sight vs measurements, max arcsec', ang.max(), 0.01)
    reader.close()

    # nothing outside evaluate() may name the truth files
    tree = ast.parse(Path(o.__file__).read_text(encoding='utf-8'))
    doc = ast.get_docstring(tree, clean=False)
    leaks = [x.lineno for f in tree.body if getattr(f, 'name', '') not in ('evaluate',) for x in ast.walk(f)
             if isinstance(x, ast.Constant) and isinstance(x.value, str) and 'truth' in x.value and x.value != doc and '"""' not in x.value
             and not (isinstance(f, ast.FunctionDef) and x.value == ast.get_docstring(f, clean=False))]
    check(f'truth named outside evaluate(), lines {leaks}', len(leaks), 1)

    # noise-free long tracklets recover their range
    out = o.DEFAULT_OUTPUT_DIR / 'noise-0.json'
    m3 = json.loads(out.read_text(encoding='utf-8'))['m3_summary']
    for arc in ('20-60', '>60'):
        check(f'noise 0, {arc} s tracklets, p85 relative range error', m3[arc]['best_rel_range_err_p85'], 0.01)
    # known-answer negative: shuffled grouping must not fit
    provider = o.ObserverProvider(o.DEFAULT_SCENARIO, o.DEFAULT_TRAJECTORY)
    l1 = o.load_l1_measurements(o.DEFAULT_IDEAL_DIR, 1.0, provider.fps)
    u, s = o.add_angle_noise(l1['ra_rad'], l1['dec_rad'], 10.0)
    tr = o.run_m2(l1, u, provider, 10.0, s)
    provider.close()
    long = [i for i, x in enumerate(tr) if x['arc_duration_s'] > 20][:24]
    accepted = sum(o._fit_joint_tracklets(tr, [a, b, c], np.r_[r0[0], v0[0]], 0.0) is not None
                   for a, b, c in zip(long, long[1:], long[2:]))
    check('triples of unrelated consecutive tracklets accepted', accepted, 1)
    sys.exit(0 if all(results) else 1)


if __name__ == '__main__':
    main()
