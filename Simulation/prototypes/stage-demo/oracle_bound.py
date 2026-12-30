"""Upper bound, uses truth: how good are the orbits if association were perfect?

Separates "the angles do not hold enough information" from "the simplest M4 loses pairs".
Never part of the chain. Writes oracle-<S>.json next to the noise-<S>.json files.
"""
import argparse
import collections
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))  # embedded Python ignores the script folder
import od_chain as o

NEEDED = 3


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--noise-arcsec', type=float, required=True)
    ap.add_argument('--hours', type=float, default=2.0)
    ap.add_argument('--output', type=Path, default=o.DEFAULT_OUTPUT_DIR)
    a = ap.parse_args()
    provider = o.ObserverProvider(o.DEFAULT_SCENARIO, o.DEFAULT_TRAJECTORY)
    l1 = o.load_l1_measurements(o.DEFAULT_IDEAL_DIR, a.hours, provider.fps)
    u, sigma = o.add_angle_noise(l1['ra_rad'], l1['dec_rad'], a.noise_arcsec)
    tracklets = o.run_m2(l1, u, provider, a.noise_arcsec, sigma)
    truth = {}
    for path in sorted(o.DEFAULT_IDEAL_DIR.glob('truth-*.npz')):
        with np.load(path) as z:
            truth.update(zip(z['measurement_id'].tolist(), z['instance_id'].tolist()))
    scenario = json.loads(o.DEFAULT_SCENARIO.read_text(encoding='utf-8'))
    index = {int(x['instance_id']): i for i, x in enumerate(scenario['objects'])}
    groups = collections.defaultdict(list)
    for i, t in enumerate(tracklets):
        ids = collections.Counter(truth[m] for m in t['measurement_ids'].tolist())
        groups[ids.most_common(1)[0][0]].append(i)
    errors, failed = [], []
    for iid, members in sorted(groups.items()):
        if len(members) < NEEDED:
            continue
        t0 = float(tracklets[members[0]]['t'][0])
        r, v = provider._reader.sample(np.array([t0]), np.array([index[iid]]))
        fit = o._fit_joint_tracklets(tracklets, members, np.r_[r[0], v[0]], t0)
        if fit is None:
            failed.append(iid)
            continue
        true, _, _ = o.propagate_two_body(r, v, fit['t_epoch'] - t0)
        errors.append(float(np.linalg.norm(true[0] - fit['state'][:3])))
    provider.close()
    out = {'noise_arcsec': a.noise_arcsec, 'hours': a.hours, 'objects': len(errors) + len(failed), 'fitted': len(errors),
           'pos_err_m': {'median': float(np.median(errors)), 'p85': float(np.percentile(errors, 85)), 'max': max(errors)}}
    (a.output / f'oracle-{o._format_noise_tag(a.noise_arcsec)}.json').write_text(json.dumps(out, indent=1), encoding='utf-8')
    print(json.dumps(out))


if __name__ == '__main__':
    main()
