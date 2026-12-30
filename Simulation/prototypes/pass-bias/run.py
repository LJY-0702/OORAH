"""THROW-AWAY prototype (V3-P2, E2 to E5): M2 to M5 with an error common to each pass, scored by the official scorer.

    python -B run.py <world> <output folder> --common 15 [--assumed 15] [--drift 0] [--assumed-drift 0] [--hours 2] [--seed 42] [--workers 4] [--span-hours 2] [--engine cpp]
common: true size of the common error (arcsec per axis); assumed: size the method uses, default the same. Prints the scores, and how often the truth lies inside the 95 % region of the orbit.
"""
import argparse
import json
import math
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
if __name__ == '__main__':
    ap = argparse.ArgumentParser(); ap.add_argument('world', type=Path); ap.add_argument('output', type=Path)
    for name, value in (('common', 15.), ('assumed', None), ('drift', 0.), ('assumed-drift', 0.), ('hours', 2.), ('independent', 10.6)):
        ap.add_argument(f'--{name}', type=float, default=value)
    ap.add_argument('--span-hours', type=float); ap.add_argument('--engine', default='python'); ap.add_argument('--seed', type=int, default=42); ap.add_argument('--workers', type=int, default=4); a = ap.parse_args()
    os.environ['BASTION_PASS_ARCSEC'] = str(a.common if a.assumed is None else a.assumed)        # before pass_bias is imported, here and in the workers
    os.environ['BASTION_DRIFT_ARCSEC'] = str(a.assumed_drift)
    if a.span_hours:
        os.environ['BASTION_SPAN_S'] = str(a.span_hours*3600)
import pass_bias  # noqa: E402
import common  # noqa: E402
import numpy as np  # noqa: E402
from od import data, orbit, scoring  # noqa: E402
from tools import run_od  # noqa: E402


def inside(catalogue, result, truth):
    """Fraction of the found orbits with the truth inside their own 95 % region, all six numbers together (chi2 with 6 degrees of freedom: 12.59)."""
    d2 = []
    for o in result['objects']:
        e = catalogue['orbits'][o['orbit']]; r, v = truth.states([o['instance_id']], [e['t_epoch_s']]); x = np.array(e['state']) - np.r_[r[0], v[0]]
        P = data.unpack_cov(np.array(e['cov_upper'])); s = np.sqrt(np.diag(P)); d2.append(x/s @ np.linalg.solve(P/np.outer(s, s), x/s))
    return np.mean(np.array(d2) < 12.59), np.median(d2)


def main():
    common.install(a.common, a.drift); W = a.world; files = ['--scenario', str(W/'scenario.json'), '--trajectory', str(W/'native/trajectory.bin')]
    code = run_od.main(['--measurements', str(W/'measurements/ideal'), *files, '--noise-arcsec', str(a.independent), '--seed', str(a.seed), '--to-hour', str(a.hours), '--workers', str(a.workers), '--engine', a.engine, '--output', str(a.output)])
    if code:
        return code
    truth = scoring.Truth(W/'measurements/ideal', W/'scenario.json', W/'native/trajectory.bin'); config = json.loads((common.SIM/'contracts/od-scoring-default.json').read_text(encoding='utf-8'))
    cat = data.read_catalogue(a.output/'catalogue.json'); T = data.read_tracks(a.output/'tracks.bin')[0]; s = scoring.score(cat, T, truth, config); (a.output/'score.json').write_text(json.dumps(s), encoding='utf-8')
    cover, middle = inside(cat, s, truth); p = s['pairs']['eligible']; time_s = json.loads((a.output/'timing.json').read_text(encoding='utf-8'))['wall_s']; m = s['error_median']; q = np.array([(o['passes'], not o['failed']) for o in s['objects']])
    print(f'\nRESULT seed {a.seed} hours {a.hours:g} common {a.common:g} assumed {pass_bias.COMMON/orbit.ARCSEC:g} drift {a.drift:g} assumed {a.assumed_drift:g}: found {s["found"]}/{s["eligible"]}; precision {s["pair_precision"]:.2%}; missed {json.dumps(p)[:160]}; orbits {s["orbit_pass"]:.1%}; '
          f'position median {m["pos_err_m"]:.0f} m, after 3 h {m["pos_3h_err_m"]:.0f} m; truth inside 95 % region {cover:.1%} (median d2 {middle:.1f}, expected 5.3)')
    print('   by passes ' + '  '.join(f'{x}-{y - 1}: {q[k, 1].mean():.0%} of {k.sum()}' for x, y in ((3, 5), (5, 8), (8, 12), (12, 18), (18, 25), (25, 99)) if (k := (q[:, 0] >= x) & (q[:, 0] < y)).any()) + f';  worst {min(s["parameter_pass"].items(), key=lambda x: x[1])};  time {time_s}', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
