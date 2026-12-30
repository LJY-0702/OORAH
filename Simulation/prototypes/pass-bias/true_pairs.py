"""THROW-AWAY prototype (V3-P2, E1): does M4 accept the pairs that are really one object? No search: fits start at the true orbit.

    set BASTION_PASS_ARCSEC=<assumed common error>;  python -B true_pairs.py <world> <seed> <common> <independent told to the method>
Prints how many true pairs pass the limits on chi2 and win by more than MARGIN, and the odds they get. False pairs need the search: run.py.
"""
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pass_bias  # noqa: E402
import common
import numpy as np
from od import data, ideal, m2, m4, native, orbit, scoring

if __name__ == '__main__':
    W, seed, c, told = Path(sys.argv[1]), int(sys.argv[2]), float(sys.argv[3]), float(sys.argv[4]); clock = time.time(); common.install(c)
    fps, no, nc = ideal.read_scenario(W/'scenario.json'); z = ideal.read_measurements(W/'measurements/ideal', 0, 7200*fps, fps, 10.6, seed)
    z.sigma[:] = told*orbit.ARCSEC; T = m2.link(z, ideal.read_observers(W/'native/trajectory.bin', no, nc, 7200., ideal.read_satellites(W/'scenario.json')), fps)[0]
    truth = scoring.Truth(W/'measurements/ideal', W/'scenario.json', W/'native/trajectory.bin'); who = truth.shown(T, 0.); good = common.eligible(truth, 7200)
    tracks = [m4.Track(x, x.t[len(x.t)//2]) for x in T]; m4._init(tracks); P = m4.PACK['P']
    single = np.array([m4.Cloud(x).log_evidence() for x in tracks]); step = m4.log_prior_volume() - np.log(len(T))
    mem = np.array([(a, b) for a in range(len(T)) for b in range(a + 1, len(T)) if who[a] == who[b] and who[a] in good])
    r, v = truth.states([who[a] for a in mem[:, 0]], P.t[mem[:, 0]]); F = m4.Frame(P, mem[:, 0]); d = r - F.o; rho = np.einsum('ki,ki->k', d, F.l); w = v - F.vo
    dot = lambda a, b: np.einsum('ki,ki->k', a, b)/rho; th = np.column_stack([np.log(rho), dot(w, F.l), dot(d, F.e1), dot(d, F.e2), dot(w, F.e1), dot(w, F.e2)])
    parts = [m4.score_groups(P, mem[a:a + 200], th[a:a + 200]) for a in range(0, len(mem), 200)]; tot, ev = (np.concatenate([p[k] for p in parts]) for k in (1, 3))
    odds = ev - single[mem[:, 0]] - single[mem[:, 1]] + step; dof = 2*P.count[mem].sum(1) - 6; fits = np.isfinite(ev); red = tot/dof
    print(f'seed {seed} common {c} told {told} assumed common {pass_bias.COMMON/orbit.ARCSEC:.1f}: {len(T)} tracklets, {len(mem)} true pairs; chi2 within limits {fits.mean():.1%}; joined {np.mean(fits & (odds > m4.MARGIN)):.1%}; '
          f'chi2/dof median {np.median(red):.2f}, 95 % {np.percentile(red, 95):.2f}; log odds of those that fit: 1 % {np.percentile(odds[fits], 1):.1f}, 5 % {np.percentile(odds[fits], 5):.1f}, median {np.median(odds[fits]):.1f}   ({time.time() - clock:.0f} s)', flush=True)
    # all tracklets of an object together: what the merging must reach in the end
    whole = []
    for i in sorted(good):
        m = [a for a in range(len(T)) if who[a] == i]
        if len(m) < 3:
            continue
        s = truth.states([i], [P.t[m[0]]]); f = m4.Frame(P, np.array([m[0]])); d = s[0] - f.o; rho = np.einsum('ki,ki->k', d, f.l); w = s[1] - f.vo
        th = np.column_stack([np.log(rho), dot(w, f.l), dot(d, f.e1), dot(d, f.e2), dot(w, f.e1), dot(w, f.e2)]); _, tot, _, ev = m4.score_groups(P, np.array([m]), th)
        whole.append((len(m), np.isfinite(ev[0]), tot[0]/(2*P.count[m].sum() - 6), ev[0] - single[m].sum() + (len(m) - 1)*step))
    n, ok, red, odds = np.array(whole).T; ok = ok > 0
    print(f'   whole objects: {len(n)} with 3 to {n.max():.0f} tracklets; chi2 within limits {ok.mean():.1%}; chi2/dof median {np.median(red):.2f}, worst {red.max():.2f}; log odds per merge of those that fit: smallest {np.min(odds[ok]/(n[ok] - 1)) if ok.any() else np.nan:.1f}   ({time.time() - clock:.0f} s)', flush=True)
