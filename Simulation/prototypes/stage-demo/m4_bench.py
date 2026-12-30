"""Score interchangeable M4 (association) methods on identical, cached M2+M3 results.

A method is a module next to this file with
    associate(tracklets, m3_results) -> [{"tracklet_indices": [...], "fit": dict | None}, ...]
returning each tracklet exactly once. `fit` has the shape od_chain._fit_joint_tracklets returns.
Methods never see truth: measurement ids are removed before the call.

    python m4_bench.py prepare                       # once; caches M2+M3 per case
    python m4_bench.py score --method m4_baseline    # dev cases
    python m4_bench.py score --method m4_x --holdout # final check only, never for tuning
"""
import argparse
import importlib
import json
import pickle
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))  # embedded Python ignores the script folder
import od_chain as o

BENCH = o.DEFAULT_OUTPUT_DIR / 'bench'
# name: (first hour, last hour, noise arcsec, seed)
DEV = {'dev-0': (0, 2, 0, 42), 'dev-1': (0, 2, 1, 42), 'dev-10': (0, 2, 10, 42), 'dev-10b': (0, 2, 10, 43), 'dev-50': (0, 2, 50, 42)}
HOLDOUT = {'hold-1': (2, 4, 1, 101), 'hold-10': (2, 4, 10, 102), 'hold-10b': (2, 4, 10, 103), 'hold-50': (2, 4, 50, 104)}
TARGET = {'found': 1.0, 'pair_precision': .95, 'pair_recall': .95, 'orbit_pass': .85}
LIMITS = {'pos_err_m': 100, 'vel_err_m_s': .1, 'sma_err_m': 100, 'ecc_err': 1e-4, 'inc_err_deg': .01,
          'raan_err_deg': .01, 'arg_lat_err_deg': .01, 'pos_3h_err_m': 1000}  # provisional, same as the stage page


def window(h0, h1, fps):
    """Folder holding only the measurements of [h0, h1); od_chain can only cut at the end."""
    if h0 == 0:
        return o.DEFAULT_IDEAL_DIR
    out = BENCH / f'ideal-{h0}-{h1}h'
    if not (out / 'done').exists():
        out.mkdir(parents=True, exist_ok=True)
        for path in sorted(o.DEFAULT_IDEAL_DIR.glob('l1-*.npz')):
            truth = path.with_name(path.name.replace('l1-', 'truth-'))
            with np.load(path) as a, np.load(truth) as b:
                keep = (a['frame'] >= h0 * 3600 * fps) & (a['frame'] < h1 * 3600 * fps)
                if keep.any():
                    n = len(keep)
                    for src, dst in ((a, path.name), (b, truth.name)):
                        np.savez(out / dst, **{k: src[k][keep] if src[k].shape[:1] == (n,) else src[k] for k in src.files})
        (out / 'done').touch()
    return out


def prepare(cases):
    BENCH.mkdir(parents=True, exist_ok=True)
    provider = o.ObserverProvider(o.DEFAULT_SCENARIO, o.DEFAULT_TRAJECTORY)
    for i, (name, (h0, h1, noise, seed)) in enumerate(cases.items(), 1):
        target = BENCH / f'{name}.pkl'
        if not target.exists():
            t = time.perf_counter()
            l1 = o.load_l1_measurements(window(h0, h1, provider.fps), h1, provider.fps)
            u, sigma = o.add_angle_noise(l1['ra_rad'], l1['dec_rad'], noise, seed=seed)
            tracklets = o.run_m2(l1, u, provider, noise, sigma)
            target.write_bytes(pickle.dumps((tracklets, o.run_m3(tracklets, provider))))
            print(f'  {name}: {len(tracklets)} tracklets, {time.perf_counter() - t:.0f} s')
        print(f'{100 * i // len(cases)}% {name}', flush=True)
    provider.close()


def score(method, cases):
    associate = importlib.import_module(method).associate
    rows = {}
    print(f'{"case":<9} {"found":>8} {"precision":>9} {"recall":>7} {"orbit":>7} {"pos_med_m":>9} {"wall_s":>7}')
    for name, (h0, h1, noise, seed) in cases.items():
        tracklets, m3 = pickle.loads((BENCH / f'{name}.pkl').read_bytes())
        blind = [{k: v for k, v in tr.items() if k != 'measurement_ids'} for tr in tracklets]
        t = time.perf_counter()
        groups = associate(blind, m3)
        wall = time.perf_counter() - t
        used = sorted(i for g in groups for i in g['tracklet_indices'])
        if used != list(range(len(tracklets))):
            raise SystemExit(f'{method} {name}: every tracklet must be returned exactly once')
        catalog = o.run_m5(tracklets, m3, groups)
        chain = {'noise_arcsec': noise, 'hours': h1, 'seed': seed, 'wall_s': {'M4': wall}, 'groups': catalog, 'tracklets': [
            {'observer': tr['observer'], 'arc_duration_s': tr['arc_duration_s'], 'measurement_ids': tr['measurement_ids'].tolist(),
             't_ref': m['t_ref'], 'range_constrained': m['range_constrained'], 'n_candidates': len(m['candidates']),
             'candidate_rhos_m': [c['rho_m'] for c in m['candidates']]} for tr, m in zip(tracklets, m3)]}
        path = BENCH / f'{method}-{name}-chain.json'
        path.write_text(json.dumps(o._sanitize_json(chain)), encoding='utf-8')
        r = o.evaluate(path, window(h0, h1, 30.0), o.DEFAULT_SCENARIO, o.DEFAULT_TRAJECTORY, BENCH / f'{method}-{name}.json')
        ok = sum(all(x[k] is not None and x[k] <= v for k, v in LIMITS.items()) for x in r['objects'])
        rows[name] = dict(eligible=r['eligible'], n_found=r['found'], found=r['found'] / r['eligible'], pair_precision=r['pair_precision'],
                          pair_recall=r['pair_recall'], orbit_pass=ok / r['eligible'], pos_med_m=r['orbit_errors_median']['pos_err_m'], wall_s=wall)
        x = rows[name]
        met = all((x[k] or 0) >= v for k, v in TARGET.items())
        print(f'{name:<9} {r["found"]:>4}/{r["eligible"]:<3} {100 * (x["pair_precision"] or 0):>8.1f}% {100 * (x["pair_recall"] or 0):>6.1f}% '
              f'{100 * x["orbit_pass"]:>6.1f}% {x["pos_med_m"] or float("nan"):>9.3g} {wall:>7.1f} {"PASS" if met else ""}', flush=True)
    kind = 'holdout' if cases is HOLDOUT or set(cases) <= set(HOLDOUT) else 'dev'
    (BENCH / f'score-{method}-{kind}.json').write_text(json.dumps(rows, indent=1), encoding='utf-8')


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('action', choices=['prepare', 'score'])
    ap.add_argument('--method', default='m4_baseline')
    ap.add_argument('--holdout', action='store_true')
    ap.add_argument('--case', nargs='*', help='only these cases')
    a = ap.parse_args()
    pool = HOLDOUT if a.holdout else DEV
    chosen = {k: pool[k] for k in a.case} if a.case else pool
    prepare({**DEV, **HOLDOUT}) if a.action == 'prepare' else score(a.method, chosen)
