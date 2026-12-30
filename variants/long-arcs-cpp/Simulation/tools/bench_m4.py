"""Time and equality of M4 and M5 (Simulation/od) on a finished tracks file; made for the speed work of #49.

    python Simulation/tools/run_od.py --measurements ... --engine cpp --tracks-only --output <tracks folder>     # once per world
    python Simulation/tools/bench_m4.py run <tracks folder>/tracks.bin --output <new folder> [--workers 4] [--engine cpp]
    python Simulation/tools/bench_m4.py compare <old folder> <new folder>       # exit code 1 when the groups differ
    python Simulation/tools/bench_m4.py profile <tracks.bin> [--every 16]       # one process, Python version: time and count per step

run writes catalogue.json and tracks.bin (as run_od.py --tracks, so score_od.py reads the folder), timing.json and pairs.npz: the
evidence of every lone tracklet and every admissible joint fit of two, before the merging. compare lists every difference of them.
There is no truth input. profile takes every n-th tracklet of the pair search and scales by the number of cells-times-partners jobs.
"""
import argparse
import collections
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # embedded Python ignores the script folder
import numpy as np

from od import data, m4
from tools import run_od


def run(a):
    seen, merge = {}, m4._merge

    def spy(G, pairs, n):
        rows = [(*key, s.score, s.first, s.chi2, *s.theta) for key, sols in sorted(pairs.items()) for s in sols]
        t = time.perf_counter()
        groups = merge(G, pairs, n)
        seen.update(single=G.single, step=G.step, pairs=np.array(rows, float).reshape(-1, 11), merge_s=time.perf_counter() - t)
        return groups

    m4._merge = spy
    try:
        code = run_od.main(['--tracks', str(a.tracks), '--output', str(a.output), '--workers', str(a.workers), *(['--engine', a.engine] if a.engine else [])])
    finally:
        m4._merge = merge
    if not code:
        np.savez(a.output / 'pairs.npz', **seen)
        print((a.output / 'timing.json').read_text(), f'merging alone {seen["merge_s"]:.2f} s')
    return code


def largest(x, y):
    d = np.abs(np.asarray(x, float) - np.asarray(y, float))
    d = d[np.isfinite(d)]
    return float(d.max()) if d.size else 0.0


def compare(a):
    """Lists the differences; the groups decide the exit code."""
    (p, q), (x, y) = ([np.load(f / 'pairs.npz') for f in (a.old, a.new)], [data.read_catalogue(f / 'catalogue.json')['orbits'] for f in (a.old, a.new)])
    times = [json.loads((f / 'timing.json').read_text())['wall_s'] for f in (a.old, a.new)]
    for name in ('M4', 'M5'):
        print(f'{name} {times[0][name]:.3f} s -> {times[1][name]:.3f} s: {times[0][name] / times[1][name]:.2f} times')
    if len({data.pack_tracks(*data.read_tracks(f / 'tracks.bin')[:2], {}) for f in (a.old, a.new)}) != 1:
        raise SystemExit('the two folders are results of different tracklets')
    print(f'lone evidence: {len(p["single"])} tracklets, bit-identical {int(np.sum(p["single"] == q["single"]))}, largest difference {largest(p["single"], q["single"]):.3g}'
          f', infinite in only one {int(np.sum(np.isfinite(p["single"]) != np.isfinite(q["single"])))}')
    best = []
    for z in (p, q):
        d = {}
        for row in z['pairs']:
            key = tuple(row[:2].astype(int).tolist())
            if key not in d or row[2] > d[key][2]:
                d[key] = row
        best.append(d)
    b, c = best
    both = sorted(b.keys() & c.keys())
    print(f'admissible joint fits {len(p["pairs"])} -> {len(q["pairs"])}; pairs {len(b)} -> {len(c)}, in both {len(both)}')
    for name, only in (('old', b.keys() - c.keys()), ('new', c.keys() - b.keys())):
        rows = sorted(((b if name == 'old' else c)[k][2], k) for k in only)[::-1]
        print(f'  only {name}: {len(rows)}, above the merge margin {sum(s >= m4.MARGIN for s, _ in rows)}', [(k, round(float(s), 2)) for s, k in rows[:5]])
    d = np.array([abs(b[k][2] - c[k][2]) for k in both])
    if len(d):
        print(f'  best score of a pair: bit-identical {int(np.sum(d == 0))}, differences > 1e-6: {int(np.sum(d > 1e-6))}, > 0.01: {int(np.sum(d > 0.01))}, largest {d.max():.3g}')
        flips = [k for k in both if (b[k][2] >= m4.MARGIN) != (c[k][2] >= m4.MARGIN)]
        print(f'  pairs on another side of the margin: {len(flips)}', flips[:5])
    groups = [{tuple(sorted(o['tracklets'])): o for o in z} for z in (x, y)]
    same = groups[0].keys() == groups[1].keys()
    print(f'groups {len(x)} -> {len(y)}: {"the same" if same else "DIFFERENT"}')
    if not same:
        print('  only old', sorted(groups[0].keys() - groups[1].keys())[:10], '\n  only new', sorted(groups[1].keys() - groups[0].keys())[:10])
    exact, metres, speed, chi, sigma, none = 0, [0.0], [0.0], [0.0], [0.0], 0
    for key in groups[0].keys() & groups[1].keys():
        u, v = groups[0][key], groups[1][key]
        if u['state'] is None or v['state'] is None:
            none += (u['state'] is None) != (v['state'] is None)
            continue
        exact += u == v
        e = np.array(u['state']) - np.array(v['state'])
        metres.append(np.linalg.norm(e[:3])), speed.append(np.linalg.norm(e[3:])), chi.append(largest(u['chi2'] or 0, v['chi2'] or 0))
        if len(key) > 1:
            C = data.unpack_cov(u['cov_upper'])
            sigma.append(float(np.max(np.abs(e) / np.sqrt(np.diag(C)))))
    print(f'  orbits bit-identical {exact}, largest difference {max(metres):.3g} m, {max(speed):.3g} m/s, chi2 {max(chi):.3g}, share of its own sigma {max(sigma):.3g} (joined groups), orbit in only one {none}')
    return 0 if same else 1


def profile(a):
    """Inclusive time of the steps, with counts of cells and of cell-partner tests."""
    spent, count, depth = collections.Counter(), collections.Counter(), []

    def timed(owner, name, label=None, sizes=lambda *x: ()):
        inner, label = getattr(owner, name), label or name

        def outer(*args, **kw):
            for key, n in sizes(*args):
                count[key] += n
            depth.append(label)
            t = time.perf_counter()
            try:
                return inner(*args, **kw)
            finally:
                spent[' > '.join(depth)] += time.perf_counter() - t
                count[' > '.join(depth)] += 1
                depth.pop()
        setattr(owner, name, outer)

    tracklets, candidates, _ = data.read_tracks(a.tracks)
    order = data.canonical_order(tracklets)
    tracks = [m4.Track(tracklets[i], candidates[i].t_ref) for i in order]
    n = len(tracks)
    m4._init(tracks)
    t = time.perf_counter()
    info = [m4._describe(i) for i in range(n)]
    print(f'{n} tracklets; clouds of all, once: {time.perf_counter() - t:.1f} s', flush=True)
    cells = [x[4] for x in info]
    single, blur, rate, rcov = map(np.array, zip(*[x[:4] for x in info]))
    rank = np.empty(n, int)
    rank[np.argsort(blur, kind='stable')] = np.arange(n)
    jobs = [(i, np.flatnonzero(rank > rank[i]), rate, rcov, cells[i]) for i in np.argsort(-rank)]
    jobs = [x for x in jobs if len(x[1])]
    some = jobs[a.every // 2::a.every]
    timed(m4.Cloud, '__init__', 'cloud')
    timed(m4.Cloud, 'refine')
    timed(m4.Cloud, '_cut', sizes=lambda c: [('cells cut-tested', len(c.th))])
    timed(m4, 'box_min')
    timed(m4, 'allowed')
    timed(m4.Cloud, 'steps')
    timed(m4, 'spread', sizes=lambda r, *_: [('cells spread-tested', len(r))])
    timed(m4.Kepler, 'may_meet', sizes=lambda K, rows, size, o, l, smax: [('line-of-sight tests', len(K.e[rows]) * len(o)), ('cells line-of-sight', len(K.e[rows]))])
    timed(m4.Kepler, 'at', sizes=lambda K, dt, rows: [('Kepler equations', len(rows))])
    timed(m4, '_solve', sizes=lambda T, P, C, L, r, v, A, B, k, *_: [('hits solved', len(k))])
    timed(m4.orbit, 'propagate')
    t = time.perf_counter()
    found = [m4._search(x) for x in some]
    total = time.perf_counter() - t
    scale = len(jobs) / len(some)
    mem = np.concatenate([np.column_stack([np.full(len(j), i), j]) for i, j, _ in found])
    th = np.concatenate([x for _, _, x in found])
    print(f'search of {len(some)} of {len(jobs)} tracklets: {total:.1f} s; estimate for all {total * scale:.0f} s in one process')
    t = time.perf_counter()
    for k in range(0, len(mem), 200):
        m4.score_groups(m4.PACK['P'], mem[k:k + 200], th[k:k + 200])
    print(f'joint fits: {len(mem)} in {time.perf_counter() - t:.2f} s; estimate for all {(time.perf_counter() - t) * scale:.1f} s')
    for key, s in sorted(spent.items()):
        print(f'{s * scale:8.1f} s {100 * s / total:5.1f} %  {count[key]:7d} calls  {key}')
    for key in ('cells cut-tested', 'cells spread-tested', 'cells line-of-sight', 'line-of-sight tests', 'Kepler equations', 'hits solved'):
        print(f'{count[key] * scale:14.4g}  {key} (estimate for all)')
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='action', required=True)
    p = sub.add_parser('run')
    p.add_argument('tracks', type=Path)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--workers', type=int, default=4)
    p.add_argument('--engine')
    p = sub.add_parser('compare')
    p.add_argument('old', type=Path)
    p.add_argument('new', type=Path)
    p = sub.add_parser('profile')
    p.add_argument('tracks', type=Path)
    p.add_argument('--every', type=int, default=16)
    a = ap.parse_args(argv)
    return dict(run=run, compare=compare, profile=profile)[a.action](a)


if __name__ == '__main__':
    raise SystemExit(main())
