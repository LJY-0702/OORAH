"""Weighted least squares of orbits against measured directions, shared by M3, M4 and M5."""
import math
from typing import NamedTuple

import numpy as np

from od import orbit

SCALE = np.array([1e5] * 3 + [1e3] * 3)     # m, m/s: one step size for all axes, range is the weakly observed one
PRIOR = np.array([2e6] * 3 + [5e3] * 3)     # m, m/s: keeps the covariance finite when the range is unknown
SETTLED = 1e-6      # chi2 above the minimum, by the linear model: a thousandth of a standard deviation; the rounding of chi2 is as large


class Sightings(NamedTuple):
    """Directions u seen from pos at times t, with tangent axes e1, e2 and standard deviation sigma per axis."""
    t: np.ndarray
    pos: np.ndarray
    u: np.ndarray
    e1: np.ndarray
    e2: np.ndarray
    sigma: np.ndarray

    @classmethod
    def of(cls, tracklets):
        u = np.concatenate([x.u for x in tracklets])
        t, pos, sigma = (np.concatenate([getattr(x, k) for x in tracklets]) for k in ('t', 'pos', 'sigma'))
        return cls(t, pos, u, *orbit.tangent_basis(u), sigma)

    def take(self, index):
        return Sightings(*[x[index] for x in self])


def residuals(x, epoch, s, jacobian=True):
    """States x (K, 6) at epoch against M sightings: chi2 (K,), weighted residuals (K, 2M), Jacobian (K, 2M, 6) or None."""
    k, m = len(x), len(s.t)
    r, _, phi = orbit.propagate(np.repeat(x[:, :3], m, axis=0), np.repeat(x[:, 3:], m, axis=0), np.tile(s.t - epoch, k), stm=jacobian)
    r = r.reshape(k, m, 3)
    ray = r - s.pos[None]
    dist = np.linalg.norm(ray, axis=2)
    valid = dist > 1.0
    dist = np.where(valid, dist, 1.0)
    los = ray / dist[:, :, None]
    c1 = np.sum(los * s.e1[None], axis=2)
    c2 = np.sum(los * s.e2[None], axis=2)
    behind = np.sum(los * s.u[None], axis=2) <= 0.0
    if np.any(behind):      # use the full angle there, so that chi2 keeps growing away from the measurement
        angle = 2.0 * np.arcsin(np.clip(0.5 * np.linalg.norm(los - s.u[None], axis=-1), 0.0, 1.0))
        size = np.maximum(np.hypot(c1, c2), 1e-12)
        c1 = np.where(behind, (c1 / size) * angle, c1)
        c2 = np.where(behind, (c2 / size) * angle, c2)
    weight = 1.0 / s.sigma[None]
    res = np.empty((k, 2 * m))
    res[:, 0::2] = c1 * weight
    res[:, 1::2] = c2 * weight
    res = np.where(np.isfinite(res), res, 1e12)
    chi2 = np.where(np.all(valid, axis=1) & np.all(np.isfinite(r), axis=(1, 2)), np.sum(res * res, axis=1), 1e30)
    if not jacobian:
        return chi2, res, None
    dr = phi[:, :3, :].reshape(k, m, 3, 6)
    jac = np.empty((k, 2 * m, 6))
    for a, (c, e) in enumerate(((c1, s.e1), (c2, s.e2))):
        w = (e[None] - c[:, :, None] * los) / (dist * s.sigma[None])[:, :, None]
        jac[:, a::2, :] = np.einsum('kmi,kmij->kmj', w, dr)
    return chi2, res, np.where(np.isfinite(jac), jac, 0.0)


def _solve(A, b):
    """Solutions (K, 6) of A (K, 6, 6) x = b (K, 6)."""
    try:
        return np.linalg.solve(A, b[:, :, None])[..., 0]
    except np.linalg.LinAlgError:
        return np.array([np.linalg.lstsq(p, q, rcond=1e-12)[0] for p, q in zip(A, b)])


def fit_states(x0, epoch, s, max_iter, damping, min_damping, polish=False):
    """Levenberg-Marquardt from each start x0 (K, 6). Returns states, chi2 (K,) and information matrices (K, 6, 6).

    polish: a state within SETTLED of the minimum takes one full step there and is done. Without it the steps go on until rounding
    decides whether chi2 still falls, which costs many rejected steps and ends no closer."""
    x = np.atleast_2d(x0).copy()
    chi2, res, jac = residuals(x, epoch, s)
    lam = np.full(len(x), float(damping))
    active = np.ones(len(x), bool)
    for _ in range(max_iter):
        act = np.flatnonzero(active)
        if len(act) == 0:
            break
        J = jac[act] * SCALE[None, None]
        N = np.einsum('kmi,kmj->kij', J, J)
        g = np.einsum('kmi,km->ki', J, res[act])
        if polish:
            full = _solve(N + min_damping * np.eye(6)[None], -g)
            drop = -np.sum(g * full, axis=1)
            near = (drop >= 0.0) & (drop <= SETTLED)
            if np.any(near):
                i = act[near]
                x[i] += full[near] * SCALE[None]
                chi2[i], res[i], jac[i] = residuals(x[i], epoch, s)
                active[i] = False
                act, N, g = act[~near], N[~near], g[~near]
                if len(act) == 0:
                    break
        step = _solve(N + lam[act, None, None] * np.eye(6)[None], -g) * SCALE[None]
        size = np.maximum(np.linalg.norm(step[:, :3], axis=1), 1e-12)
        step *= np.minimum(1.0, 0.3 * np.linalg.norm(x[act, :3], axis=1) / size)[:, None]

        new = x[act] + step
        rn = np.linalg.norm(new[:, :3], axis=1)
        sane = (rn > 0.5 * orbit.EARTH_RADIUS) & (rn < 1e10) & (np.linalg.norm(new[:, 3:], axis=1) < 5e5) & np.all(np.isfinite(new), axis=1)
        new_chi2 = np.full(len(act), 1e30)
        if np.any(sane):
            new_chi2[sane] = residuals(new[sane], epoch, s, jacobian=False)[0]
        better = new_chi2 < chi2[act]
        i, worse = act[better], act[~better]
        if len(i):
            gain = chi2[i] - new_chi2[better]
            x[i], chi2[i] = new[better], new_chi2[better]
            _, res[i], jac[i] = residuals(x[i], epoch, s)
            lam[i] = np.maximum(lam[i] * 0.1, min_damping)
            # A small gain means convergence only once damping is off; before that it is just a short step.
            active[i] = ~((gain <= 1e-4) & (lam[i] <= 10.0 * min_damping))
        lam[worse] *= 6.0
        active[worse] = lam[worse] <= 1e10
    return x, chi2, np.einsum('kmi,kmj->kij', jac, jac)


def covariance(info):
    """Inverse of an information matrix (6, 6) with a weak prior; eigenvalues because it spans over 16 decades."""
    info = info + np.diag(1.0 / PRIOR**2)
    d = 1.0 / np.sqrt(np.diag(info))
    w, U = np.linalg.eigh(info * d[:, None] * d[None])
    w = np.maximum(w, w[-1] * 1e-15)
    P = (U / w) @ U.T * d[:, None] * d[None]
    return 0.5 * (P + P.T)


def direction_rate(t, u, sigma, t_ref):
    """Angular rate vector (rad/s) at t_ref and its uncertainty, from a weighted parabola (line for < 4 samples)."""
    dt = t - t_ref
    w = 1.0 / np.maximum(sigma, 1e-12)
    span = float(t[-1] - t[0])
    if len(t) >= 4 and span > 0.0:
        unit = max(float(np.max(np.abs(dt))), 1e-6)
        x = dt / unit
        X = np.column_stack([np.ones(len(t)), x, x * x])
        rate_sigma = float(np.mean(sigma)) / max(0.25 * span, 0.03)
    else:
        unit = 1.0
        X = np.column_stack([np.ones(len(t)), dt])
        rate_sigma = float(np.mean(sigma)) / math.sqrt(max(float(np.sum(dt * dt)), 1e-6))
    coef = np.linalg.lstsq(X * w[:, None], u * w[:, None], rcond=None)[0]
    c0, c1 = coef[0], coef[1] / unit
    n = float(np.linalg.norm(c0))
    u0 = c0 / n
    return (c1 - float(np.dot(c1, u0)) * u0) / n, rate_sigma


def near_reference(t, k):
    """Samples within 5 s of sample k, or its neighbours when there are fewer than three."""
    near = np.abs(t - t[k]) <= 5.0
    if np.count_nonzero(near) < 3:
        near[:] = False
        near[max(0, k - 1):k + 2] = True
    return near
