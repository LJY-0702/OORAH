"""THROW-AWAY prototype: the rolling catalogue of PR 157 with lookback.py in place of M3 + M4 for new objects. Same measurements, same scoring.

    python -B run.py <world.npz> <cameras> <out folder> --pool 24 --every 2 --late 3 --workers 1 [--pair 4] [--hours 24]
All options are those of catalogue.py; --pair: longest time difference (h) of the first two passes (24: the second method).
--observers 10,18: these observers instead of a drawn set (give their number as <cameras>). --plain: the catalogue of PR 157, unchanged.
Beside the result JSON, <name>.state.pkl keeps the end state: t, X, P, members, born, pool, and the tracklets the members point to.
"""
import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import pickle
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1]), str(HERE), str(HERE.parent/'rolling-catalogue')]
import numpy as np  # noqa: E402
import catalogue as base  # noqa: E402
from lookback import Lookback  # noqa: E402
from od import orbit  # noqa: E402

PAIR, LAST = 4., []


def peak_mb():
    """Largest working set of this process so far (Windows)."""
    class Counters(ctypes.Structure):
        _fields_ = [('cb', wintypes.DWORD), ('faults', wintypes.DWORD)] + [(n, ctypes.c_size_t) for n in ('peak', 'now', 'a', 'b', 'c', 'd', 'e', 'f')]
    c = Counters(); c.cb = ctypes.sizeof(c); k = ctypes.windll.kernel32; k.GetCurrentProcess.restype = wintypes.HANDLE
    f = ctypes.windll.psapi.GetProcessMemoryInfo; f.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]; f(k.GetCurrentProcess(), ctypes.byref(c), c.cb); return c.peak/1e6


class LongCatalogue(base.Catalogue):
    """Only discover() differs."""

    def __init__(self, passes, who, truth, a):
        super().__init__(passes, who, truth, a); self.finder = Lookback([p.x for p in passes], a.workers, PAIR, a.pool); LAST[:] = [self]; self.log.update(mixed_found=0)

    def discover(self, now):
        self.pool = [i for i in self.pool if self.passes[i].t > now - self.a.pool*3600]; key = tuple(self.pool)
        if len(key) < 3 or key == self.tried:
            return
        clock = time.perf_counter(); found = self.finder.find(key, now)
        if found:
            starts = [np.concatenate(orbit.propagate(f.state[:3], f.state[3:], now - f.t)[:2], 1)[0] for f in found]; X, P, chi = base.refit(starts, now, [[self.passes[i] for i in f.members] for f in found]); self.to(now)
            for f, s, c, q in zip(found, X, P, chi):
                if np.isfinite(q) and q < base.bound(2*sum(len(self.passes[i].x.t) for i in f.members) - 6):
                    self.X = np.concatenate([self.X, s[None]]); self.P = np.concatenate([self.P, c[None]]); self.members.append(list(f.members)); self.born.append(now); self.B.append(None); self.pool = [i for i in self.pool if i not in f.members]
                    self.log['mixed_found'] += len(set(self.who[list(f.members)].tolist())) > 1          # score only
                else:
                    self.log['dropped'] += 1
        self.seconds['M4'] += time.perf_counter() - clock; f = self.finder; print(f'  {now/3600:.1f} h: pool {len(key)}, new {len(found)}', {k: round(v, 1) for k, v in f.seconds.items()}, f.log, f'{peak_mb():.0f} MB', flush=True)
        if found:                                                                 # the new orbits may explain more of the pool
            old, self.pool = self.pool, []
            for i in old:
                if not self.add(i):
                    self.pool.append(i)
            self.to(now)
        self.tried = tuple(self.pool)


class Plain(base.Catalogue):
    def __init__(self, *args):
        super().__init__(*args); LAST[:] = [self]


if __name__ == '__main__':
    plain, observers = '--plain' in sys.argv, None
    if plain:
        sys.argv.remove('--plain')
    if '--observers' in sys.argv:
        k = sys.argv.index('--observers'); observers = sorted(map(int, sys.argv[k + 1].split(','))); del sys.argv[k:k + 2]; drawn = base.measure
        base.measure = lambda z, chosen, *rest: drawn(z, np.array(observers), *rest)
    if '--pair' in sys.argv:
        k = sys.argv.index('--pair'); PAIR = float(sys.argv[k + 1]); del sys.argv[k:k + 2]
    base.Catalogue = Plain if plain else LongCatalogue; base.main(); C = LAST[0]
    name = f'cameras-{C.a.cameras}-draw-{C.a.draw}-seed-{C.a.seed}'
    if observers:                                                                 # catalogue.py wrote the drawn set
        r = json.loads((C.a.out/f'{name}.json').read_text(encoding='utf-8')); r['chosen'] = observers; (C.a.out/f'{name}.json').write_text(json.dumps(r), encoding='utf-8')
    (C.a.out/f'{name}.state.pkl').write_bytes(pickle.dumps(dict(t=C.t, X=C.X, P=C.P, members=C.members, born=C.born, pool=C.pool, observers=observers, tracklets=[p.x for p in C.passes])))
    who = C.who; missed = []
    for i in np.unique(who):                                                      # which objects with 3+ passes are missing, and the gaps between their passes
        t = np.sort([C.passes[k].t for k in np.flatnonzero(who == i)])/3600
        if len(t) >= 3 and i not in [C.label(k) for k in range(len(C.X))]:
            missed.append((int(i), np.round(t, 1).tolist()))
    print('missed', missed); print('peak MB of the main process', round(peak_mb()))
    if not plain:
        print(json.dumps(dict(pair=PAIR, finder_s=C.finder.seconds, finder=C.finder.log)))
