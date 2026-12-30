"""THROW-AWAY prototype: which observers of a world, by viewing geometry only (no orbit result). Uses truth about who is in view.

    python -B cameras.py <world.npz> <count> [<count> ...]
Pair: the rule of pick_pair.py of PR 161, fixed there before any orbit was computed: most objects with 3 or more passes of the pair together
(counted per satellite) and at least one pass in each, in the first 6 hours; then most passes; then the lowest numbers. A pass counts from 4 sightings on.
More than 2 (an extension of that rule made here): from the chosen pair, add one observer at a time, the one that gives most objects with 3 or more
passes of the set and seen by 2 or more of it; then most passes; then the lowest number.
"""
import itertools
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import numpy as np  # noqa: E402
from od import data  # noqa: E402


def chosen(z, count, hours=6.):
    ok = z['t'] < hours*3600; t, cam, who = z['t'][ok], z['camera'][ok], z['who'][ok]; order = np.lexsort((t, who, cam)); t, cam, who = t[order], cam[order], who[order]
    cut = np.flatnonzero(np.r_[True, (np.diff(cam) != 0) | (np.diff(who) != 0) | data.new_pass(np.diff(t)), True]); spans = [{} for _ in range(z['cameras'].shape[1])]
    for a, b in zip(cut, cut[1:]):
        if b - a >= 4:
            spans[cam[a]].setdefault(int(who[a]), []).append((int(cam[a]), float(t[a]), float(t[b - 1])))

    def score(group):
        objects = set().union(*[spans[c] for c in group])
        good = sum(sum(w in spans[c] for c in group) >= 2 and data.count_spans(sorted(x for c in group for x in spans[c].get(w, []))) >= 3 for w in objects)
        return good, sum(len(v) for c in group for v in spans[c].values())

    group = max(itertools.combinations(range(len(spans)), 2), key=lambda g: (*score(g), -g[0], -g[1])); group = list(group)
    while len(group) < count:
        group.append(max((c for c in range(len(spans)) if c not in group), key=lambda c: (*score(group + [c]), -c)))
    return sorted(group)


if __name__ == '__main__':
    with np.load(sys.argv[1]) as f:
        world = {k: f[k] for k in ('t', 'camera', 'who', 'cameras')}
    for n in map(int, sys.argv[2:]):
        print(n, chosen(world, n))
