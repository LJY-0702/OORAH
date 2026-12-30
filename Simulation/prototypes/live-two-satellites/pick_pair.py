"""THROW-AWAY prototype (#159): which two observers of development world 1 share most objects. Viewing geometry only, no orbit result.

    python -B pick_pair.py <world.npz of ../rolling-catalogue/world.py> [--hours 6]
RULE, fixed before any orbit was computed: most objects with at least 3 passes of the pair together (counted per satellite, as in
od/data.count_passes) and at least one pass in each camera, in the first `hours` hours; then most passes; then the lowest numbers.
A pass counts from 3 s on.
"""
import argparse
import itertools
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1])]
import numpy as np  # noqa: E402
from od import data  # noqa: E402


def spans(z, seconds):
    ok = z['t'] < seconds; t, cam, who = z['t'][ok], z['camera'][ok], z['who'][ok]; order = np.lexsort((t, who, cam)); t, cam, who = t[order], cam[order], who[order]
    cut = np.flatnonzero(np.r_[True, (np.diff(cam) != 0) | (np.diff(who) != 0) | data.new_pass(np.diff(t)), True]); out = {}
    for a, b in zip(cut, cut[1:]):
        if b - a >= 4:
            out.setdefault(int(cam[a]), {}).setdefault(int(who[a]), []).append((int(cam[a]), float(t[a]), float(t[b - 1])))
    return out


def rank(z, hours):
    s = spans(z, hours*3600); rows = []
    for a, b in itertools.combinations(range(z['cameras'].shape[1]), 2):
        x, y = s.get(a, {}), s.get(b, {}); both = set(x) & set(y); three = [w for w in both if data.count_spans(sorted(x[w] + y[w])) >= 3]
        alone = [w for w in set(x) | set(y) if data.count_spans(sorted(x.get(w, []) + y.get(w, []))) >= 3]
        rows.append(dict(pair=(a, b), shared3=len(three), any3=len(alone), shared=len(both), seen=len(set(x) | set(y)), passes=sum(map(len, x.values())) + sum(map(len, y.values()))))
    return sorted(rows, key=lambda r: (-r['shared3'], -r['passes'], r['pair']))


if __name__ == '__main__':
    q = argparse.ArgumentParser(); q.add_argument('world'); q.add_argument('--hours', type=float, default=6); a = q.parse_args()
    with np.load(a.world) as f:
        z = {k: f[k] for k in ('t', 'camera', 'who', 'cameras')}
    rows = rank(z, a.hours); three = np.array([r['shared3'] for r in rows]); print(f'{a.hours:g} h, {len(rows)} pairs: median shared3 {np.median(three):g}, max {three.max()}, pairs with 0: {(three == 0).sum()}')
    for r in rows[:6]:
        print(json.dumps(r))
