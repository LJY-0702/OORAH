"""Production M2-M5 and scoring (Simulation/od) against the step-05 prototype on the benchmark cases.

    python Simulation/tools/bench_inputs.py              # once per checkout
    python Simulation/tools/verify_od_prototype.py [--case hold-10] [--report <json>] [--fresh]

Both sides start from the same measurement files. For every case: the same tracklets, the same groups, catalogue
states within TOLERANCE_M / TOLERANCE_M_S, and the same scores. The holdout cases are only a regression reference here.

Two cases run at a time, three processes each. The prototype side is kept in outputs/od-prototype-cache under a hash of
its source, this file, the numpy version and the SHA-256 of the measurement, scenario and trajectory files; --fresh ignores it.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import contextlib
import hashlib
import json
import os
from pathlib import Path
import pickle
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'prototypes' / 'stage-demo')]
import od  # sets one thread per process before numpy is loaded
import numpy as np

import m4_bench
import m4_cloud
import od_chain as proto
from adapter.provenance import progress
from od import data, ideal, m2, scoring
from tools import run_od, score_od

CASES = ('dev-10', 'dev-50', 'hold-10', 'hold-50')
AT_ONCE, WORKERS = 2, 3         # six processes in all
CACHE = ROOT / 'outputs' / 'od-prototype-cache'
TOLERANCE_M, TOLERANCE_M_S = 1e-6, 1e-9         # far below the metres of orbit error; 0 is expected on one computer
TOLERANCE_SCORE = 1e-6                          # relative, for error statistics


def run_prototype(case, folder):
    h0, h1, noise, seed = {**m4_bench.DEV, **m4_bench.HOLDOUT}[case]
    provider = proto.ObserverProvider(proto.DEFAULT_SCENARIO, proto.DEFAULT_TRAJECTORY)
    l1 = proto.load_l1_measurements(m4_bench.window(h0, h1, provider.fps), h1, provider.fps)
    u, sigma = proto.add_angle_noise(l1['ra_rad'], l1['dec_rad'], noise, seed=seed)
    wall, t = {}, time.perf_counter()

    def lap(name):
        nonlocal t
        wall[name], t = time.perf_counter() - t, time.perf_counter()

    tracklets = proto.run_m2(l1, u, provider, noise, sigma)
    lap('M2')
    m3 = proto.run_m3(tracklets, provider)
    lap('M3')
    provider.close()
    groups = m4_cloud.associate(tracklets, m3)
    lap('M4')
    catalogue = proto.run_m5(tracklets, m3, groups)
    lap('M5')
    chain = dict(noise_arcsec=noise, hours=h1, seed=seed, wall_s=wall, groups=catalogue, tracklets=[
        dict(observer=a['observer'], arc_duration_s=a['arc_duration_s'], measurement_ids=a['measurement_ids'].tolist(), t_ref=b['t_ref'],
             range_constrained=b['range_constrained'], n_candidates=len(b['candidates']), candidate_rhos_m=[c['rho_m'] for c in b['candidates']])
        for a, b in zip(tracklets, m3)])
    (folder / 'chain.json').write_text(json.dumps(proto._sanitize_json(chain)), encoding='utf-8')
    result = proto.evaluate(folder / 'chain.json', m4_bench.window(h0, h1, 30.0), proto.DEFAULT_SCENARIO, proto.DEFAULT_TRAJECTORY, folder / 'eval.json')
    result['orbit_pass'] = sum(all(x[k] is not None and x[k] <= v for k, v in m4_bench.LIMITS.items()) for x in result['objects']) / result['eligible']
    return tracklets, m3, catalogue, result, wall


def cached_prototype(case, folder, inputs, fresh):
    """run_prototype, or its stored result when nothing it depends on has changed."""
    h = hashlib.sha256(json.dumps([case, np.__version__, sys.version, sorted((x['file'], x['sha256']) for x in inputs)]).encode())
    for path in (proto.__file__, m4_cloud.__file__, m4_bench.__file__, __file__, ROOT / 'blocks' / 'trajectory_reader.py'):
        h.update(Path(path).read_bytes())
    stored = CACHE / f'{case}-{h.hexdigest()[:32]}.pkl'
    if stored.exists() and not fresh:
        return (*pickle.loads(stored.read_bytes()), True)
    result = run_prototype(case, folder)
    CACHE.mkdir(parents=True, exist_ok=True)
    partial = stored.with_suffix(f'.{os.getpid()}')
    partial.write_bytes(pickle.dumps(result))
    partial.replace(stored)
    return (*result, False)


def run_production(case, folder):
    h0, h1, noise, seed = {**m4_bench.DEV, **m4_bench.HOLDOUT}[case]
    world = ['--scenario', str(proto.DEFAULT_SCENARIO), '--trajectory', str(proto.DEFAULT_TRAJECTORY)]
    ideal = str(proto.DEFAULT_IDEAL_DIR)
    with contextlib.redirect_stdout(None):
        if run_od.main(['--measurements', ideal, *world, '--noise-arcsec', str(noise), '--seed', str(seed), '--from-hour', str(h0),
                        '--to-hour', str(h1), '--workers', str(WORKERS), '--output', str(folder / 'run')]) or \
                score_od.main(['--run', str(folder / 'run'), '--truth', ideal, *world]):
            raise SystemExit(f'{case}: production run failed')
    run = folder / 'run'
    return (*data.read_tracks(run / 'tracks.bin')[:2], data.read_catalogue(run / 'catalogue.json'),
            json.loads((run / 'score.json').read_text(encoding='utf-8')), json.loads((run / 'timing.json').read_text(encoding='utf-8'))['wall_s'])


def detections(case, tracklets):
    """Measurement ids of each tracklet, and the object most of them show. M2 is run again: a run does not store its rows."""
    h0, h1, noise, seed = {**m4_bench.DEV, **m4_bench.HOLDOUT}[case]
    fps, n_objects, n_observers = ideal.read_scenario(proto.DEFAULT_SCENARIO)
    a, b = h0 * 3600 * fps, h1 * 3600 * fps
    z = ideal.read_measurements(proto.DEFAULT_IDEAL_DIR, a, b, fps, noise, seed)
    again, rows = m2.link(z, ideal.read_observers(proto.DEFAULT_TRAJECTORY, n_objects, n_observers, h1 * 3600.0), fps)
    if len(again) != len(tracklets) or not all(np.array_equal(x.u, y.u) for x, y in zip(again, tracklets)):
        raise SystemExit(f'{case}: M2 is not repeatable')
    ids, shown = [], []
    for path in sorted(proto.DEFAULT_IDEAL_DIR.glob('l1-*.npz')):
        with np.load(path) as f, np.load(path.with_name(path.name.replace('l1-', 'truth-'))) as t:
            keep = (f['frame'] >= a) & (f['frame'] < b)
            ids.append(f['measurement_id'][keep])
            shown.append(t['instance_id'][keep])
    ids, shown = np.concatenate(ids), np.concatenate(shown)
    return [ids[r] for r in rows], [scoring._majority(shown[r].tolist())[0] for r in rows]


def worst(pairs):
    return max((float(np.abs(np.asarray(a) - np.asarray(b)).max(initial=0)) for a, b in pairs), default=0.0)


def compare(case, folder, fresh):
    new_t, new_m3, catalogue, new_score, new_wall = run_production(case, folder)
    new_cat = catalogue['orbits']
    old_t, old_m3, old_cat, old_score, old_wall, cached = cached_prototype(case, folder, catalogue['provenance']['inputs'], fresh)
    new_ids, objects = detections(case, new_t)
    truth = scoring.Truth(proto.DEFAULT_IDEAL_DIR, proto.DEFAULT_SCENARIO, proto.DEFAULT_TRAJECTORY)
    out = dict(case=case, prototype_cached=cached, same_objects=[truth.shown(x) for x in new_t] == objects,
               tracklets=len(new_t), prototype_s=round(sum(old_wall.values()), 1), production_s=round(sum(new_wall.values()), 1),
               prototype_wall=old_wall, production_wall=new_wall)
    # Everything is compared through the detections of a tracklet, never through its number.
    place = {tuple(sorted(x.tolist())): i for i, x in enumerate(new_ids)}
    match = [place.get(tuple(sorted(x['measurement_ids'].tolist()))) for x in old_t]
    out['same_tracklets'] = None not in match and len(old_t) == len(new_t)
    if not out['same_tracklets']:
        return out
    out['sample_diff'] = worst((a[k], getattr(new_t[i], n)) for a, i in zip(old_t, match) for k, n in (('t', 't'), ('u', 'u'), ('sigma', 'sigma'), ('obs_pos', 'pos'), ('obs_vel', 'vel')))
    out['same_candidate_count'] = all(len(a['candidates']) == len(new_m3[i].chi2) for a, i in zip(old_m3, match))
    out['candidate_diff'] = worst((np.array([c['state'] for c in a['candidates']]), new_m3[i].states) for a, i in zip(old_m3, match)
                                  if a['candidates']) if out['same_candidate_count'] else None
    old = {frozenset(match[i] for i in g['tracklet_indices']): g for g in old_cat}
    new = {frozenset(o['tracklets']): o for o in new_cat}
    out['groups'], out['same_groups'] = len(new), old.keys() == new.keys()
    if not out['same_groups']:
        return out
    pairs = [(old[k], new[k]) for k in old]
    out['same_missing'] = all((a['state'] is None) == (b['state'] is None) for a, b in pairs)
    known = [(a, b) for a, b in pairs if a['state'] is not None and b['state'] is not None]
    out['position_diff_m'] = worst((a['state'][:3], b['state'][:3]) for a, b in known)
    out['velocity_diff_m_s'] = worst((a['state'][3:], b['state'][3:]) for a, b in known)
    out['epoch_diff_s'] = worst((a['t_epoch_s'], b['t_epoch_s']) for a, b in known)
    numbers = [(old_score[k], new_score[k]) for k in ('eligible', 'found', 'pair_precision', 'orbit_pass')]
    recall = 1 - new_score['pairs']['eligible']['missed'] / new_score['pairs']['eligible']['total']
    numbers += [(old_score['pair_recall'], recall)] + [(old_score['orbit_errors_median'][k], v) for k, v in new_score['error_median'].items()]
    out['same_scores'] = all(abs(a - b) <= TOLERANCE_SCORE * max(abs(a), 1e-12) for a, b in numbers)
    out['score'] = {k: new_score[k] for k in ('eligible', 'found', 'pair_precision', 'orbit_pass', 'parameter_pass', 'pairs')}
    return out


def run_case(case, fresh):
    m4_cloud.WORKERS = WORKERS
    proto.os.cpu_count = lambda: WORKERS        # the prototype's M3 takes min(8, cpu_count) processes
    with tempfile.TemporaryDirectory(prefix='verify_od_prototype_') as tmp:
        m4_bench.BENCH = Path(tmp)              # time windows are cut into this folder, not into outputs/
        r = compare(case, Path(tmp), fresh)
    r['ok'] = bool(r['same_tracklets'] and r['same_objects'] and r['same_candidate_count'] and r['candidate_diff'] <= TOLERANCE_M and r.get('same_groups')
                   and r['same_missing'] and r['same_scores'] and r['epoch_diff_s'] == 0 and r['position_diff_m'] <= TOLERANCE_M
                   and r['velocity_diff_m_s'] <= TOLERANCE_M_S)
    return r


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--case', nargs='*', choices=CASES, default=CASES)
    ap.add_argument('--report', type=Path)
    ap.add_argument('--fresh', action='store_true', help='run the prototype even when its result is stored')
    ap.add_argument('--child', type=Path, help=argparse.SUPPRESS)       # one case; result to this file
    a = ap.parse_args()
    if a.child:
        a.child.write_text(json.dumps(run_case(a.case[0], a.fresh)), encoding='utf-8')
        return 0
    results = []
    with tempfile.TemporaryDirectory(prefix='verify_od_prototype_') as tmp, ThreadPoolExecutor(AT_ONCE) as pool:
        def child(case):
            out = Path(tmp) / f'{case}.json'
            done = subprocess.run([sys.executable, '-X', 'utf8', '-B', __file__, '--case', case, '--child', str(out), *['--fresh'] * a.fresh],
                                  capture_output=True, text=True, encoding='utf-8', errors='replace')
            return json.loads(out.read_text(encoding='utf-8')) if done.returncode == 0 else dict(case=case, ok=False, error=done.stderr[-3000:])
        for r in pool.map(child, a.case):
            results.append(r)
            print(f'{"PASS" if r["ok"] else "FAIL"}: {r["case"]}  ' + '  '.join(f'{n}={r[n]}' for n in (
                'tracklets', 'same_tracklets', 'same_objects', 'sample_diff', 'candidate_diff', 'groups', 'same_groups', 'position_diff_m',
                'velocity_diff_m_s', 'same_scores', 'prototype_s', 'prototype_cached', 'production_s', 'error') if n in r))
            progress('和原型比對', len(results), len(a.case))
    if a.report:
        a.report.write_text(json.dumps(results, indent=1), encoding='utf-8')
    print(f'{sum(r["ok"] for r in results)}/{len(results)} cases equal to the prototype')
    return 0 if all(r['ok'] for r in results) else 1


if __name__ == '__main__':
    raise SystemExit(main())
