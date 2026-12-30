"""od/fit.py fit_states() and the chi2 of residuals() for many independent problems at once on a graphics card (gpu_kernels/fit.cu)."""
import functools
from pathlib import Path

import numpy as np

from od import gpu, orbit

KERNELS = Path(__file__).with_name('gpu_kernels')/'fit.cu'
AT_ONCE = 8192          # states per call: far below the time after which Windows stops a card that also draws the screen


@functools.cache
def _kernels():
    return gpu.module(KERNELS, (('MU', float(orbit.MU)), ('EARTH_RADIUS', float(orbit.EARTH_RADIUS))))


def answer(requests):
    """requests: list of od/m3.py Request. Returns the answers of od/fit.py, in the same order."""
    cp = gpu.cupy(); sights, first, at, seen = [], [], 0, {}
    for q in requests:
        s = q.s; key = id(s), q.epoch
        if key not in seen:
            seen[key] = at, len(s.t); sights.append(np.column_stack([s.t - q.epoch, s.pos, s.u, s.e1, s.e2, s.sigma])); at += len(s.t)
        first.append(seen[key])
    number = [len(q.x) for q in requests]; where = np.repeat(np.array(first).reshape(-1, 2), number, axis=0); rule = np.repeat(np.array([q.rule for q in requests], float).reshape(-1, 3), number, axis=0); n = len(where)
    state = cp.asarray(np.concatenate([q.x for q in requests])); chi2, info = cp.empty(n), cp.zeros((n, 36)); first, count, rule, sight = cp.asarray(where[:, 0].astype(np.int32)), cp.asarray(where[:, 1].astype(np.int32)), cp.asarray(rule), cp.asarray(np.concatenate(sights))
    for a in range(0, n, AT_ONCE):
        m = min(AT_ONCE, n - a); gpu.run(_kernels(), 'fit_states', m, state, chi2, info, first, count, rule, sight, a, m, block=64); cp.cuda.get_current_stream().synchronize()
    state, chi2, info = state.get(), chi2.get(), info.get().reshape(n, 6, 6); cuts = np.cumsum(number)[:-1]
    return [c if q.rule[0] == 0 else (x, c, i) for q, x, c, i in zip(requests, *(np.split(y, cuts) for y in (state, chi2, info)))]
