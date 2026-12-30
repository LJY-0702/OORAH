"""The pair search of M4 on a graphics card: the cells of od/m4.py are refined and tested there (gpu_kernels/m4.cu), the few that cross the line
of sight of another tracklet are solved by od/m4.py itself. Same formulas in double precision, same order of the results."""
import functools
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from od import gpu, m4, orbit

KERNELS = Path(__file__).with_name('gpu_kernels')/'m4.cu'
CELL_ROW, ORBIT_ROW = 25, 42
_ROOM = [1 << 20]       # hits per call; grows when there are more


@functools.cache
def _kernels():
    return gpu.module(KERNELS, (('MU', float(orbit.MU)), ('CELL', float(m4.CELL)), ('MIN_PERIGEE', float(orbit.MIN_PERIGEE)), ('V_INF', float(m4.V_INF))))


def _refine(cells, root, frame, limit, tmax):
    """Cloud.refine()."""
    cp, k = gpu.cupy(), _kernels(); done = []
    for _ in range(14):
        n = len(cells)
        if not n:
            break
        flag = cp.empty(n, cp.uint8); gpu.run(k, 'too_large', n, cells, n, frame, tmax, flag); todo = cp.flatnonzero(flag); m = len(todo); rest = cp.flatnonzero(flag == 0); done.append((cells[rest], root[rest]))
        if not m:
            break
        parts, keep = cp.empty((4*m, CELL_ROW)), cp.empty(4*m, cp.uint8); gpu.run(k, 'split', 4*m, cells, todo, flag, m, frame, limit, parts, keep); keep = cp.flatnonzero(keep); cells, root = parts[keep], root[todo[keep % m]]
    return tuple(map(cp.concatenate, zip(*done))) if done else (cells, root)


def _crossings(orbits, tracks):
    """(cell, tracklet) in the order of numpy.nonzero()."""
    cp, k = gpu.cupy(), _kernels(); n = len(orbits)*len(tracks)
    while True:
        hit, found = cp.empty(_ROOM[0], cp.int64), cp.zeros(1, cp.int32); gpu.run(k, 'crossings', n, orbits, len(orbits), tracks, len(tracks), hit, _ROOM[0], found, block=256); count = int(found[0])
        if count <= _ROOM[0]:
            return np.divmod(cp.sort(hit[:count]).get(), len(tracks))
        _ROOM[0] = 2*count


def search(args):
    """m4._search()."""
    i, js, rate, rcov, cloud = args; T, P = m4.PACK['T'][i], m4.PACK['P']; C = m4.Cloud(T, cloud); cp, kernels = gpu.cupy(), _kernels(); dts = np.abs(P.t[js] - T.t); found = []; n = len(C.th)
    cells = cp.asarray(np.column_stack([C.th, C.ax.reshape(n, 12), C.c, C.G, C.Q.reshape(n, 4)])); root = cp.arange(n, dtype=cp.int32); C4 = cp.asarray(C.C4.reshape(n, 16)); frame = cp.asarray(np.concatenate([T.o, T.vo, T.l, T.e1, T.e2]))
    limit = C.limit + max(0, C.cmin - T.dof4); lo = 0.0
    for hi in m4.EDGES:
        sel = js[(dts >= lo) & (dts < hi)]; lo = hi
        if not len(sel) or not len(cells):
            continue
        tmax = float(np.abs(P.t[sel] - T.t).max()); cells, root = _refine(cells, root, frame, limit, tmax); n = len(cells)
        if not n:
            break
        orbits = cp.empty((n, ORBIT_ROW)); gpu.run(kernels, 'prepare', n, cells, root, C4, n, frame, tmax, orbits)
        k, u = _crossings(orbits, cp.asarray(np.column_stack([P.t[sel] - T.t, P.o[sel], P.l[sel], P.smax[sel]]))); j = sel[u]
        for a in range(0, len(k), 40000):       # to the CPU: only the cells that hit
            part = cp.asarray(k[a:a + 40000]); c, q, w = cells[part].get(), orbits[part].get(), C.C4[root[part].get()]; m = len(c); s = np.sqrt(np.einsum('kaa->ka', w))
            hits = SimpleNamespace(th=c[:, :6], ax=c[:, 6:18].reshape(m, 6, 2), c=c[:, 18], G=c[:, 19:21], Q=c[:, 21:].reshape(m, 2, 2), cmin=C.cmin)
            L = np.linalg.cholesky(w*(1/np.sqrt(np.einsum('kaa,kbb->kab', w, w))) + 1e-12*np.eye(4))*s[:, :, None]
            out = m4._solve(T, P, hits, L, q[:, 11:14], q[:, 14:17], q[:, 17:29].reshape(m, 6, 2), q[:, 29:41].reshape(m, 6, 2), np.arange(m), j[a:a + 40000], rate, rcov)
            if out is not None:
                found.append(out)
    if not found:
        return i, np.empty(0, int), np.empty((0, 6))
    return i, *[np.concatenate(x) for x in zip(*found)]
