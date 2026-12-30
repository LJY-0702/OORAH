"""What the error of M1 that stays the same during a pass does to the orbits (V2-05). Scorer side: reads truth.

    python -B Simulation/tools/image_bias_study.py --run <run_image_chain output> --noise clean --world <designed world>

Runs M2-M5 on three versions of the spots of one run and prints the scores side by side:
  measured    as M1 gave them
  no bias     the mean error of each pass taken out of the spots of that pass; the frame-to-frame error stays
  bias only   true directions plus that mean error; the frame-to-frame error is gone
False alarms and spots of passes with fewer than five spots stay as they are. The mean error of a pass of n spots also holds
1/sqrt(n) of the random error; losses.json lists how much that is. Writes <run>/<noise>/bias-study.json.
"""
import argparse
import json
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # embedded Python ignores the script folder
from adapter.provenance import git_state, progress  # noqa: E402
from od import data, m2, m3, m4, m5, orbit, scoring  # noqa: E402
from od.data import Measurements  # noqa: E402
from tools import run_od  # noqa: E402
from tools.score_image_chain import runs  # noqa: E402
from tools.score_od import DEFAULT_CONFIG  # noqa: E402

LEAST = 5       # spots of a pass for a mean error


def pass_errors(z, truth, rows):
    """(row of z, true direction, mean error of its pass) of every spot that belongs to a pass with enough spots. rows: observer, frame, instance of found targets."""
    fps = truth.fps; at = {}
    for k, key in enumerate(zip(z.observer.tolist(), np.rint(z.t * fps).astype(int).tolist())):
        at.setdefault(key, []).append(k)
    true = {(int(o), int(i), int(f)): u for o, i, f, u in zip(truth.observer, truth.instance, truth.frame, truth.u)}
    passes = {}
    for o, f, i in rows.tolist():
        u = true.get((o, i, f))
        if u is not None:
            k = min(at[o, f], key=lambda k: np.linalg.norm(z.u[k] - u)); passes.setdefault((o, i), []).append((f, k, u))
    out, taken = [], set()
    for x in passes.values():
        x.sort(key=lambda y: y[0]); f = np.array([y[0] for y in x])
        for a, b in runs(f, data.pass_gap_frames(fps)):
            part = [y for y in x[a:b + 1] if y[1] not in taken]
            if len(part) >= LEAST:
                mean = np.mean([z.u[k] - u for _, k, u in part], axis=0); taken |= {y[1] for y in part}
                out += [(k, u, mean) for _, k, u in part]
    k, u, mean = zip(*out)
    return np.array(k), np.array(u), np.array(mean)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--run', type=Path, required=True); ap.add_argument('--noise', choices=['clean', 'noisy'], required=True)
    ap.add_argument('--world', type=Path, required=True); ap.add_argument('--config', type=Path, default=DEFAULT_CONFIG); ap.add_argument('--workers', type=int, default=5)
    a = ap.parse_args(argv); target = a.run / a.noise / 'bias-study.json'
    if target.exists():
        ap.error(f'{target} exists; move it away first')
    files = dict(scenario=a.world / 'scenario.json', trajectory=a.world / 'native/trajectory.bin')
    z, observers, rate, provenance = run_od.load_measurements(argparse.Namespace(detections=a.run / a.noise / 'detections.npz', observers=None, **files))
    truth = scoring.Truth(a.world / 'measurements/ideal', files['scenario'], files['trajectory']); config = json.loads(a.config.read_text(encoding='utf-8'))
    with np.load(a.run / 'truth-images.npz') as x:
        rows = x['truth'][x['truth'][:, 8 + 4 * x['noises'].tolist().index(a.noise)] > 0][:, :3].astype(np.int64)
    k, u, mean = pass_errors(z, truth, rows); e1, e2 = orbit.tangent_basis(u)
    size = np.hypot((mean * e1).sum(1), (mean * e2).sum(1)) / orbit.ARCSEC
    print(f'{len(k)} of {len(z.t)} spots in passes with a mean error; its size: median {np.median(size):.2f}", 90 % below {np.percentile(size, 90):.2f}"', flush=True)
    versions = {'measured': z.u.copy(), 'no bias': z.u.copy(), 'bias only': z.u.copy()}; versions['no bias'][k] -= mean; versions['bias only'][k] = u + mean; result = {}
    def show(done, name):
        progress('M1 誤差比較', done, len(versions), name)

    for n, (name, w) in enumerate(versions.items()):
        show(n, name)
        w = w / np.linalg.norm(w, axis=1)[:, None]
        tracklets, _ = m2.link(Measurements(z.t, z.observer, w, z.sigma), observers, rate, false_per_sr=run_od.false_alarm_density(files['scenario']))
        candidates = m3.find_candidates(tracklets, workers=a.workers, progress=lambda x: show(n + 0.4 * x, name))
        orbits = m5.refine(tracklets, m4.associate(tracklets, candidates, workers=a.workers, progress=lambda x: show(n + 0.4 + 0.55 * x, name)))
        s = scoring.score(dict(orbits=orbits, provenance=provenance), tracklets, truth, config)
        result[name] = {key: s[key] for key in ('eligible', 'found', 'pair_precision', 'orbit_pass', 'parameter_pass', 'error_median', 'error_p85')}
        result[name]['errors'] = {str(x['instance_id']): [x['pos_err_m'], x['pos_3h_err_m']] for x in s['objects']}
        show(n + 1, name)
        print(f'{name:<10} found {s["found"]}/{s["eligible"]}, orbits within limits {round(s["orbit_pass"] * s["eligible"])}, median error {s["error_median"]["pos_err_m"]:.1f} m, '
              f'after 3 h {s["error_median"]["pos_3h_err_m"]:.0f} m', flush=True)
    common = set.intersection(*(set(r['errors']) for r in result.values())); out = dict(provenance=git_state(ROOT.parent), detections=provenance['inputs'][0], bias_arcsec=dict(median=float(np.median(size)), p90=float(np.percentile(size, 90))), common_objects=len(common), versions=result)
    for name, r in result.items():
        r['common_median'] = np.median([r['errors'][i] for i in common], axis=0).tolist() if common else None
        print(f'{name:<10} same {len(common)} objects: median error ' + (f'{r["common_median"][0]:.1f} m, after 3 h {r["common_median"][1]:.0f} m' if common else 'none'))
    target.write_text(json.dumps(out, indent=1, allow_nan=False), encoding='utf-8')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
