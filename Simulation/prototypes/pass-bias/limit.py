"""THROW-AWAY prototype (V3-P2; copy of limit.py at 138fc11 with the sizes used here): how good can orbits be with an error common to each pass, if every pair is right?

    python -B limit.py <world folder>
Linear error calculation around the true orbits of the eligible objects, two hours of ideal measurements. Reads truth: a calculation about the
method, not part of it. "present" = weights of independent errors, as M5 has now; "best" = the common rotation of each pass is estimated
as well, with its true size as prior. No pairing, no false starts: the real chain cannot do better than this on average.
"""
import json
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from blocks.trajectory_reader import TrajectoryReader  # noqa: E402
from od import data, orbit, scoring  # noqa: E402

DRAWS = 100


def main(world):
    world = Path(world); truth = scoring.Truth(world/'measurements/ideal', world/'scenario.json', world/'native/trajectory.bin')
    config = json.loads((Path(__file__).resolve().parents[2]/'contracts/od-scoring-default.json').read_text(encoding='utf-8')); limits = config['limits']
    seen = truth.sightings(0, np.rint(7200*truth.rates)); ids = sorted(i for i, n in seen.items() if n >= config['min_sightings']); parts = []
    reader = TrajectoryReader(truth.trajectory)
    for i in ids:
        rows = np.flatnonzero((truth.instance == i) & (truth.t < 7200)); rows = rows[np.lexsort((truth.t[rows], truth.observer[rows]))]
        t, o = truth.t[rows], truth.observer[rows]; label = np.cumsum(np.r_[True, (np.diff(o) != 0) | data.new_pass(np.diff(t))]) - 1
        epoch = (t.min() + t.max())/2; r, v = (x[0] for x in truth.states([i], [epoch])); later = truth.states([i], [t.max() + scoring.PREDICTION_S])[0][0]
        x, _, phi = orbit.propagate(np.repeat(r[None], len(t), 0), np.repeat(v[None], len(t), 0), t - epoch, stm=True)
        camera, _ = reader.sample(t, len(truth.index) + o); d = x - camera; rho = np.linalg.norm(d, axis=1); u = d/rho[:, None]
        assert np.linalg.norm(u - truth.u[rows], axis=1).max() < 1e-5, i
        E = np.stack(orbit.tangent_basis(u), 1); scale = np.r_[np.full(3, 1e3), np.full(3, 1.)]
        H = E @ phi[:, :3]/rho[:, None, None]*scale; B = np.cross(u[:, None], E)              # E.(turn x u) = turn.(u x E)
        parts.append((H, B, label, r, v, later, epoch, t.max(), scale))
    reader.close(); print(f'{len(ids)} eligible objects, passes per object: median {np.median([p[2].max() + 1 for p in parts]):.0f}')
    for independent, commons in ((10.6, (0., 3., 8., 15.)), (15.9, (0., 3., 8., 15.))):
        for common in commons:
            for best in ((False, True) if common else (False,)):
                rng = np.random.default_rng(7); s, c = independent*orbit.ARCSEC, common*orbit.ARCSEC; good, errors, single = [], [], []
                for H, B, label, r, v, later, epoch, last, scale in parts:
                    N, extra, info = np.einsum('nki,nkj->ij', H, H)/s**2, np.zeros((6, 6)), np.zeros((6, 6))
                    for k in range(label.max() + 1):
                        h, b = H[label == k], B[label == k]; hh, hb, bb = (np.einsum('nki,nkj->ij', p, q)/s**2 for p, q in ((h, h), (h, b), (b, b)))
                        extra += c*c*hb @ hb.T; info += hh - (hb @ np.linalg.solve(bb + np.eye(3)/c**2, hb.T) if c else 0)
                    P = np.linalg.inv(info if best else N); cov = P if best else P + P @ extra @ P
                    for e in rng.multivariate_normal(np.zeros(6), (cov + cov.T)/2, DRAWS, method='eigh')*scale:
                        x = scoring._errors(dict(state=np.r_[r, v] + e, t_epoch_s=epoch, t_last_s=last), r, v, later); errors.append([x[n] for n in ('pos_err_m', 'pos_3h_err_m')]); good.append([x[n] is not None and x[n] <= l for n, l in limits.items()])
                good = np.array(good); m = np.median(np.array(errors, float), axis=0); w = good.mean(0).argmin()
                print(f'independent {independent:5.1f}  common {common:5.1f}  {"best   " if best else "present"}  orbit pass {good.all(1).mean():6.1%}  worst parameter {list(limits)[w]} {good[:, w].mean():.1%}  median position {m[0]:7.1f} m, after 3 h {m[1]:7.1f} m', flush=True)


if __name__ == '__main__':
    main(sys.argv[1])
