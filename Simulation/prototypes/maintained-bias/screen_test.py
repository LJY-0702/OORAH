"""THROW-AWAY prototype (#159): does the pair screen keep true pairs? Before and after install_screen, same passes (grouped by the truth).

    python -B screen_test.py <world.npz> --model pass [--common 15] [--drift 0] [--cameras 5] [--hours 8] [--pairs 24]
screen: the search of lookback.py gives at least one orbit for the two passes. fit: one of them also passes M4's joint fit (the model of the version).
Exit code 1 unless the screen loses a true pair before and keeps it after.
"""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bias
import numpy as np
from bias import base, lookback, m4, orbit  # noqa: E402


def main():
    q = argparse.ArgumentParser(); q.add_argument('world'); q.add_argument('--model', choices=('none', 'pass'), default='pass'); q.add_argument('--common', type=float, default=15.); q.add_argument('--drift', type=float, default=0.)
    q.add_argument('--cameras', type=int, default=5); q.add_argument('--hours', type=float, default=8.); q.add_argument('--pairs', type=int, default=24); a = q.parse_args()
    bias.TRUE[:] = a.common*orbit.ARCSEC, a.drift*orbit.ARCSEC
    with np.load(a.world) as f:
        z = {k: f[k] for k in ('t', 'camera', 'who', 'ra', 'dec', 'cameras')}
    chosen = np.sort(np.random.default_rng([7, 0]).permutation(z['cameras'].shape[1])[:a.cameras]); x, who = bias.measure_with_error(z, chosen, round(a.hours*3600), 42)
    if a.model == 'pass':
        bias.install_model(*bias.TRUE)
    mid = np.array([float(p.t[len(p.t)//2]) for p in x]); pairs = []
    for w in np.unique(who):                                    # the first two passes of each object that are less than 4 h apart
        mine = np.flatnonzero(who == w); near = [(i, j) for i, j in zip(mine[:-1], mine[1:]) if 0 < abs(mid[j] - mid[i]) < 4*3600]
        pairs += near[:1]
    pairs = pairs[:a.pairs]; tracks = [m4.Track(x[i], float(mid[i])) for pair in pairs for i in pair]; m4._init(tracks); P = m4.PACK['P']
    info = [m4._describe(k) for k in range(len(tracks))]; _, blur, rate, rcov = map(np.array, zip(*info))

    def run():
        out = []
        for n in range(len(pairs)):
            i, j = sorted((2*n, 2*n + 1), key=lambda k: blur[k])                      # the sharper one is searched, as lookback.py does
            _, js, th = lookback._blocks((i, np.array([j]), rate, rcov)); fit = False
            if len(js):
                fit = bool(np.isfinite(m4.score_groups(P, np.column_stack([np.full(len(js), i), js]), th)[3]).any())
            out.append((len(js) > 0, fit))
        return np.array(out)

    before = run(); bias.install_screen(*bias.TRUE, carried=a.model == 'pass'); after = run()
    for n, (b, c) in enumerate(zip(before, after)):
        print(f'pair {n}: {abs(mid[pairs[n][1]] - mid[pairs[n][0]])/60:.0f} min apart, screen {int(b[0])}->{int(c[0])}, fit {int(b[1])}->{int(c[1])}')
    got = int((~before[:, 0] & after[:, 0]).sum()); lost = int((before[:, 0] & ~after[:, 0]).sum())
    print(f'model {a.model}, common {a.common:g}, drift {a.drift:g}: {len(pairs)} true pairs; screen keeps {before[:, 0].sum()} -> {after[:, 0].sum()}, joint fit accepts {before[:, 1].sum()} -> {after[:, 1].sum()}; lost before and kept after {got}, the reverse {lost}')
    sys.exit(0 if got else 1)


if __name__ == '__main__':
    main()
