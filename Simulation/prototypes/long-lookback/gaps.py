"""THROW-AWAY prototype: gaps (h) between neighbouring passes of each object with 3 or more passes. Uses truth; diagnosis only.
    python -B gaps.py <world.npz>"""
from pathlib import Path
import sys
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1]), str(HERE.parent/'rolling-catalogue')]
import numpy as np  # noqa: E402
from catalogue import measure  # noqa: E402
if __name__ == '__main__':
    with np.load(sys.argv[1]) as f:
        z = {k: f[k] for k in f.files}
    for n in (1, 2, 3, 5):
        chosen = np.sort(np.random.default_rng([7, 0]).permutation(z['cameras'].shape[1])[:n]); x, who = measure(z, chosen, 86400, 42)
        t = np.array([(y.t_start + y.t_end)/2 for y in x])/3600; gaps = [np.diff(np.sort(t[who == i])) for i in np.unique(who) if (who == i).sum() >= 3]; small = np.sort([g.min() for g in gaps])
        print(n, chosen, len(x), 'passes', len(gaps), 'objects with 3+; smallest gap h', np.round(np.quantile(small, [0, .25, .5, .75, .9, 1]), 2), 'below 1/2/4/6/12 h', [(small < h).sum() for h in (1, 2, 4, 6, 12)],
              'span h', np.round(np.quantile([g.sum() for g in gaps], [0, .25, .5, 1]), 1), 'samples', np.quantile([len(y.t) for y in x], [0, .5, 1]), 'length s', np.quantile([y.t_end - y.t_start for y in x], [0, .1, .5, 1]))
