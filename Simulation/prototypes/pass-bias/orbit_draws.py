"""THROW-AWAY prototype (V3-P2): orbit pass rate of the real M2 and M5 over many noise seeds, with the pairing given by the truth.

    python -B orbit_draws.py <world> <hours> <common> <assumed> <seeds> [--independent 10.6] [--drift 0] [--assumed-drift 0]      (BASTION_THIN=1: thinning of pass_bias.py)
One run of the whole chain has 65 objects, so chance alone moves its orbit pass rate by about 6 points. This tells chance from a real gap to limit.py. 4 processes.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
if __name__ == '__main__':
    ap = argparse.ArgumentParser(); ap.add_argument('world', type=Path)
    for name in ('hours', 'common', 'assumed'):
        ap.add_argument(name, type=float)
    ap.add_argument('seeds', type=int); ap.add_argument('--independent', type=float, default=10.6); ap.add_argument('--drift', type=float, default=0.); ap.add_argument('--assumed-drift', type=float, default=0.); a = ap.parse_args(); os.environ['BASTION_DRIFT_ARCSEC'] = str(a.assumed_drift); os.environ['BASTION_PASS_ARCSEC'] = str(a.assumed)
import pass_bias  # noqa: E402, F401
import common  # noqa: E402
import numpy as np  # noqa: E402
import run  # noqa: E402
from od import data, ideal, m2, m5, native, scoring  # noqa: E402


def one(job):
    a, seed = job; W = a.world; common.install(a.common, a.drift); fps, no, nc = ideal.read_scenario(W/'scenario.json'); end = a.hours*3600
    link = (lambda *x: m2.link(*x)[0]) if os.environ.get('BASTION_THIN') == '1' else native.link
    T = link(ideal.read_measurements(W/'measurements/ideal', 0, end*fps, fps, a.independent, seed), ideal.read_observers(W/'native/trajectory.bin', no, nc, end, ideal.read_satellites(W/'scenario.json')), fps)
    truth = scoring.Truth(W/'measurements/ideal', W/'scenario.json', W/'native/trajectory.bin'); who = truth.shown(T, 0.); groups = []
    for i in sorted(set(who) - {None}):
        m = tuple(k for k in range(len(T)) if who[k] == i); t = T[m[0]].t_start; r, v = truth.states([i], [t]); groups.append(data.Group(m, data.Fit(t, np.r_[r[0], v[0]], np.eye(6), 0.)))
    groups += [data.Group((k,), None) for k, i in enumerate(who) if i is None]
    cat = dict(orbits=m5.refine(T, groups), provenance=dict(settings=dict(window_s=[0., end]))); s = scoring.score(cat, T, truth, json.loads((common.SIM/'contracts/od-scoring-default.json').read_text(encoding='utf-8')))
    return s['orbit_pass'], s['error_median']['pos_err_m'], run.inside(cat, s, truth)[0], [(o['passes'], not o['failed'], o['pos_err_m']) for o in s['objects']]


if __name__ == '__main__':
    native.library()
    with ProcessPoolExecutor(4) as pool:
        x = list(pool.map(one, [(a, 1000 + k) for k in range(a.seeds)]))
    p, e, c = (np.array([y[k] for y in x]) for k in range(3)); q = np.array([o for y in x for o in y[3]], float)
    print(f'DRAWS hours {a.hours:g} common {a.common:g} assumed {a.assumed:g} drift {a.drift:g} assumed {a.assumed_drift:g} thin {os.environ.get("BASTION_THIN", 0)}, {len(x)} seeds, {len(x[0][3])} objects: orbits {p.mean():.1%} (seeds {p.min():.0%} to {p.max():.0%}, sd {p.std(ddof=1):.1%}); within 100 m {np.mean(q[:, 2] <= 100):.1%}; position median {np.median(q[:, 2]):.0f} m; truth inside 95 % region {c.mean():.1%}')
    print('   by passes ' + '  '.join(f'{x}-{y - 1}: {q[k, 1].mean():.0%} ({k.sum()/len(p):.0f})' for x, y in ((3, 5), (5, 8), (8, 12), (12, 18), (18, 25), (25, 99)) if (k := (q[:, 0] >= x) & (q[:, 0] < y)).any()), flush=True)
