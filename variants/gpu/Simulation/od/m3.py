"""M3: candidate orbits of one tracklet, from a grid over range and radial velocity (admissible region)."""
import math
from typing import NamedTuple

import numpy as np

from od import orbit
from od.data import Candidates, need_exact_positions
from od.fit import Sightings, covariance, direction_rate, fit_states, near_reference, residuals
from od.parallel import DEFAULT_WORKERS, pool_map

RANGES = np.geomspace(1e3, 5e6, 24)     # m
RADIAL_STEPS = 9
V_INF_MAX = 8000.0                      # m/s, fastest hyperbolic excess considered
TOGETHER = 256                          # tracklets whose fits a graphics card does at once


class Request(NamedTuple):
    """States x at epoch to fit to the sightings s. rule: (max_iter, damping, min_damping) of fit_states(); (0, 0, 0): only their chi2."""
    x: np.ndarray
    epoch: float
    s: Sightings
    rule: tuple


def _answer(q):
    return fit_states(q.x, q.epoch, q.s, *q.rule) if q.rule[0] else residuals(q.x, q.epoch, q.s, jacobian=False)[0]


def _starts(o, vo, l, rate, rate_sigma):
    """Grid states that can be orbits, and the range index of each."""
    v_across = vo - float(np.dot(vo, l)) * l
    states, bins = [], []
    for k, rho in enumerate(RANGES):
        r = o + rho * l
        rn = float(np.linalg.norm(r))
        if rn < orbit.MIN_PERIGEE:
            continue
        v2_max = 2.0 * orbit.MU / rn + V_INF_MAX**2
        v_perp = v_across + rho * rate
        speed = float(np.linalg.norm(v_perp))
        if max(0.0, speed - rho * 4.0 * rate_sigma) ** 2 >= v2_max:
            continue
        v_par = math.sqrt(max(1.0e6, v2_max - min(speed * speed, 0.9 * v2_max)))
        for w in np.linspace(-v_par, v_par, RADIAL_STEPS):
            states.append(np.concatenate([r, v_perp + w * l]))
            bins.append(k)
    if not states:      # a noisy rate can rule out every range: start at rest relative to the observer
        for k, rho in enumerate(RANGES[:12]):
            r = o + rho * l
            if np.linalg.norm(r) >= orbit.MIN_PERIGEE:
                states.append(np.concatenate([r, vo]))
                bins.append(k)
    return np.array(states), np.array(bins)


def _screen(x, bins, t_ref, s):
    """The two best starts per range and the twelve best overall, judged on six samples."""
    if len(x) <= 48:
        return x
    few = np.round(np.linspace(0, len(s.t) - 1, min(len(s.t), 6))).astype(np.int64)
    chi2 = yield Request(x, t_ref, s.take(few), (0, 0, 0))
    chosen = []
    for k in np.unique(bins):
        i = np.flatnonzero(bins == k)
        chosen += i[np.argsort(chi2[i])[:2]].tolist()
    chosen += np.argsort(chi2)[:12].tolist()
    return x[list(dict.fromkeys(chosen))]


def _distinct(x, o, dr_min, dr_rel, dv_min, most=None):
    """Indices of states that differ from every earlier kept one in position or velocity."""
    kept = []
    for i, xi in enumerate(x):
        near = max(dr_min, dr_rel * float(np.linalg.norm(xi[:3] - o)))
        if not any(np.linalg.norm(xi[:3] - x[j][:3]) < near and np.linalg.norm(xi[3:] - x[j][3:]) < dv_min for j in kept):
            kept.append(i)
        if len(kept) == most:
            break
    return kept


def _steps(tracklet):
    """The method for one tracklet: yields each Request, gets its answer, returns the Candidates."""
    s = Sightings.of([tracklet])
    m = len(s.t)
    k = m // 2          # the reference is a real sample: a parabola over a long arc misses by arcminutes
    t_ref, o = float(s.t[k]), s.pos[k]
    near = near_reference(s.t, k)
    rate, rate_sigma = direction_rate(s.t[near], s.u[near], s.sigma[near], t_ref)
    x, bins = _starts(o, tracklet.vel[k], s.u[k], rate, rate_sigma)
    none = Candidates(t_ref, np.empty((0, 6)), np.empty((0, 6, 6)), np.empty(0))
    if not len(x):
        return none
    x = yield from _screen(x, bins, t_ref, s)
    damping = 1e-2
    if m > 12:          # coarse fit on ten samples first, then only the distinct results on all samples
        few = np.round(np.linspace(0, m - 1, 10)).astype(np.int64)
        x, chi2, _ = yield Request(x, t_ref, s.take(few), (12, 1e-2, 1e-5))
        good = np.flatnonzero((orbit.elements(x[:, :3], x[:, 3:])['perigee_m'] >= orbit.MIN_PERIGEE) & np.isfinite(chi2))
        best = good[np.argsort(chi2[good])] if len(good) else np.argsort(chi2)[:12]
        x = x[best]
        x = x[_distinct(x, o, 5e3, 0.03, 15.0, most=32)]
        damping = 1e-3
    x, chi2, info = yield Request(x, t_ref, s, (30, damping, 1e-9))

    good = np.flatnonzero((orbit.elements(x[:, :3], x[:, 3:])['perigee_m'] >= orbit.MIN_PERIGEE)
                          & np.isfinite(chi2) & np.all(np.isfinite(x), axis=1))
    if not len(good):
        return none
    good = good[np.argsort(chi2[good])]
    dof = max(1, 2 * m - 6)
    limit = max(16.0, dof + 5.0 * math.sqrt(2.0 * dof) + 12.0)
    lowest = chi2[good[0]]
    # If even the best does not fit, keep the best three.
    good = good[chi2[good] <= min(limit, lowest + 25.0)] if lowest <= limit else good[:3]
    good = good[_distinct(x[good], o, 5e3, 0.05, 20.0)]
    return Candidates(t_ref, x[good], np.array([covariance(info[i]) for i in good]), chi2[good])


def _one(tracklet):
    steps, answer = _steps(tracklet), None
    while True:
        try:
            answer = _answer(steps.send(answer))
        except StopIteration as end:
            return end.value


def _together(tracklets, answer_all):
    """The same for many tracklets, whose requests are answered in one call."""
    steps, out, answers = [_steps(x) for x in tracklets], [None] * len(tracklets), dict.fromkeys(range(len(tracklets)))
    while answers:
        requests = {}
        for i, answer in answers.items():
            try:
                requests[i] = steps[i].send(answer)
            except StopIteration as end:
                out[i] = end.value
        answers = dict(zip(requests, answer_all(list(requests.values())))) if requests else {}
    return out


def find_candidates(tracklets, workers=DEFAULT_WORKERS, progress=None, answer_all=None):
    """data.Candidates of each tracklet, in the same order. answer_all: od/fit_gpu.py answer() to fit on a graphics card, in this process."""
    need_exact_positions(tracklets)
    if answer_all:
        out = []
        for a in range(0, len(tracklets), TOGETHER):
            out += _together(tracklets[a:a + TOGETHER], answer_all)
            if progress:
                progress(len(out) / len(tracklets))
        return out
    with pool_map(workers) as run:
        return run(_one, tracklets, progress, chunk=4)
