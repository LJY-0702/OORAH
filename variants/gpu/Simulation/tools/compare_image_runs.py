"""Two runs of run_image_chain.py that differ only in the random numbers of the noise: is the camera the same? (#49)

    python -B Simulation/tools/compare_image_runs.py <run A> <run B> [--noise noisy] [--report JSON]

Both must hold the same images of the same world. Per brightness: share of targets found, position error (mean and spread per axis), stated
sigma, error divided by stated sigma; and false alarms and fixed lights per image. The truth is the same in both runs, so a difference comes from
the noise alone. The found shares are compared in pairs: only targets that one run found and the other did not count (McNemar). Every
difference is given in standard deviations with its 95 % interval; `largest` is what to look at, with the number of comparisons beside it.
"""
import argparse
import json
import math
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.image_spots import TRUTH_COLUMNS  # noqa: E402

STEP, LEAST = 0.25, 200         # magnitudes per row, targets in a row


def load(run, noise):
    truth, images, fixed = [], [], 0; names = json.loads((run/'chain.json').read_text(encoding='utf-8'))['settings']['sensors']; k = sorted(names).index(noise); first = len(TRUTH_COLUMNS) + 4*k
    for path in sorted((run/'parts').glob('*.npz')):
        with np.load(path) as z:
            truth.append(np.column_stack([z['truth'][:, :len(TRUTH_COLUMNS)], z['truth'][:, first:first + 4]])); images.append(z['images'][:, [0, 1, 3 + k]]); fixed += len(z[f'fixed_{noise}'])
    return np.concatenate(truth), np.concatenate(images), fixed


def compare(a, b):
    """a, b: from load(). Returns the table."""
    (ta, ia, fa), (tb, ib, fb) = a, b
    if not (np.array_equal(ia[:, :2], ib[:, :2]) and np.array_equal(ta[:, :3], tb[:, :3])):
        raise ValueError('the runs do not hold the same images and targets')
    rows, z = [], []

    def differ(row, name, x, y, sd):
        row[name] = [x, y]; row[name + '_difference_95'] = [y - x - 1.96*sd, y - x + 1.96*sd]; score = (y - x)/sd if sd > 0 else 0.0; row[name + '_z'] = score; z.append((abs(score), row.get('mag', 'all'), name))
    mag = ta[:, TRUTH_COLUMNS.index('mag')]; bins = np.floor(mag/STEP).astype(int); hit = np.stack([ta[:, 8] > 0, tb[:, 8] > 0])
    for k in [k for k in np.unique(bins) if (bins == k).sum() >= LEAST]:
        w = bins == k; n = int(w.sum()); row = dict(mag=[k*STEP, (k + 1)*STEP], targets=n); only = [int((hit[0] & ~hit[1] & w).sum()), int((hit[1] & ~hit[0] & w).sum())]; differ(row, 'found', *(float(h[w].mean()) for h in hit), math.sqrt(sum(only))/n); rows.append(row)
        x, y = (t[w & h][:, 9:12] for t, h in zip((ta, tb), hit))
        if min(len(x), len(y)) < LEAST:
            continue
        for axis, name in ((0, 'u'), (1, 'v')):
            p, q = x[:, axis], y[:, axis]; differ(row, f'mean_error_{name}_px', p.mean(), q.mean(), math.sqrt(p.var()/len(p) + q.var()/len(q)))
        for name, f in (('squared_error_px2', lambda s: (s[:, :2]**2).mean(1)), ('sigma_px', lambda s: s[:, 2]), ('squared_error_over_sigma', lambda s: (s[:, :2]**2).mean(1)/s[:, 2]**2)):
            p, q = f(x), f(y); differ(row, name, p.mean(), q.mean(), math.sqrt(p.var()/len(p) + q.var()/len(q)))
    everything = dict(images=len(ia), targets=len(ta), found=[int(h.sum()) for h in hit]); differ(everything, 'false_alarms_per_image', ia[:, 2].mean(), ib[:, 2].mean(), math.sqrt(ia[:, 2].var() + ib[:, 2].var())/math.sqrt(len(ia)))
    differ(everything, 'fixed_lights_per_image', fa/len(ia), fb/len(ia), math.sqrt(fa + fb)/len(ia)); share = [np.bincount(np.minimum(i[:, 2], 4), minlength=5) for i in (ia, ib)]; everything['images_with_0_1_2_3_more_false_alarms'] = [s.tolist() for s in share]
    worst = max(z); return dict(all=everything, by_magnitude=rows, comparisons=len(z), largest=dict(z=worst[0], at=worst[1], of=worst[2]), beyond_2_sigma=sum(x[0] > 1.96 for x in z), expected_beyond_2_sigma=0.05*len(z))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); ap.add_argument('runs', type=Path, nargs=2); ap.add_argument('--noise', default='noisy'); ap.add_argument('--report', type=Path); a = ap.parse_args()
    t = compare(*(load(r, a.noise) for r in a.runs)); e = t['all']; print(json.dumps(e))
    for r in t['by_magnitude']:
        x = f'V {r["mag"][0]:5.2f}  {r["targets"]:7d} targets  found {r["found"][0]:.4f} {r["found"][1]:.4f} ({r["found_z"]:+.1f})'
        if 'sigma_px' in r:
            x += ''.join(f'  {label} {math.sqrt(r[k][0]):.4f} {math.sqrt(r[k][1]):.4f} ({r[k + "_z"]:+.1f})' for label, k in (('error px', 'squared_error_px2'), ('error/sigma', 'squared_error_over_sigma'))) + f'  sigma {r["sigma_px"][0]:.4f} {r["sigma_px"][1]:.4f} ({r["sigma_px_z"]:+.1f})'
        print(x)
    print(f'{t["comparisons"]} comparisons, largest {t["largest"]["z"]:.1f} sigma ({t["largest"]["of"]} at {t["largest"]["at"]}); beyond 1.96 sigma: {t["beyond_2_sigma"]}, expected {t["expected_beyond_2_sigma"]:.1f}')
    if a.report:
        a.report.write_text(json.dumps(t, indent=1, default=float) + '\n', encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
