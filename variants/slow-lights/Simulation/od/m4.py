"""M4: decide which tracklets show the same object, with nonlinear orbit clouds (admissible regions).

Per tracklet: an adaptive mesh over (range, radial velocity); at every cell the other four numbers
(direction, angular rate) are fitted to the tracklet, so a cell is an orbit plus a local linear model.
Pairs: propagate the cells, keep those whose surface crosses the other tracklet's line of sight,
solve that crossing exactly, then compare the angular rate and finally fit all samples jointly.
Groups: Bayes factor of "same object" against "different objects", evidences by Laplace integration.

Array axes: K orbits or cells, m samples of a tracklet, 6 parameters. "Rest" are the parameters not eliminated.
"""
import math
from typing import NamedTuple

import numpy as np

from od import orbit
from od.data import Fit, Group, canonical_order, need_exact_positions
from od.fit import direction_rate, near_reference
from od.orbit import MU
from od.parallel import DEFAULT_WORKERS, pool_map

RHO_MIN, RHO_MAX = 50.0, 5e6            # m, shortest range searched; radius span of the prior ball
PRIOR_RADIUS = orbit.MIN_PERIGEE + RHO_MAX  # m, geocentric: the prior and the search of a lone tracklet end here; joint fits have no upper radius
V_INF = 8000.0                          # m/s, fastest hyperbolic excess considered (as in M3)
CELL = 4e5                              # m, largest half-size of a cell after propagation
EDGES = (300.0, 900.0, 1800.0, 3000.0, 4500.0, 7200.0, 14400.0, 1e9)  # s, |dt| buckets
GATE = 100.0                            # chi2 excess a crossing may have before the joint fit decides
MARGIN = 3.0                            # log odds that a merge must win by
CHI2_WINDOW = 40.0                      # profile chi2 above the best that a cell may have
SERIES = 0.1                            # sigma: an arc whose series leaves out more than this at any sample is propagated exactly


# --- one tracklet ----------------------------------------------------------------------------

class Track:
    """Measurements of one tracklet and the local frame at its reference sample."""

    def __init__(self, tracklet, t_ref, states=()):
        k = int(np.argmin(np.abs(tracklet.t - t_ref)))
        self.t = t_ref
        self.o, self.vo = tracklet.pos[k], tracklet.vel[k]
        self.l = tracklet.u[k] / np.linalg.norm(tracklet.u[k])
        e1, e2 = orbit.tangent_basis(self.l[None])
        self.e1, self.e2 = e1[0], e2[0]
        self.dt, self.u, self.pos, self.sig = tracklet.t - t_ref, tracklet.u, tracklet.pos, tracklet.sigma
        self.b1, self.b2 = orbit.tangent_basis(tracklet.u)
        near = near_reference(tracklet.t, k)
        rate, _ = direction_rate(tracklet.t[near], tracklet.u[near], tracklet.sigma[near], t_ref)
        self.rate = np.array([rate @ self.e1, rate @ self.e2])
        b = self.o @ self.l                       # ray length until the Earth blocks it
        disc = b * b - (self.o @ self.o - orbit.EARTH_RADIUS ** 2)
        # Where the ray leaves the prior ball: the search of a lone tracklet covers the same ranges as the prior.
        self.reach = max(-b + math.sqrt(max(b * b - (self.o @ self.o - PRIOR_RADIUS ** 2), 0)), 2 * RHO_MIN)
        self.smax = min(self.reach, -b - math.sqrt(disc)) if disc > 0 and b < 0 else self.reach
        self.dof4 = 2 * len(self.dt) - 4
        self.states = np.reshape(states, (-1, 6))       # orbits of M3 at t_ref, for a search that finds nothing itself


def to_state(T, th):
    """theta (K, 6) = log range, range rate / range, two direction offsets, two angular rates -> r, v.

    Short arcs fix range rate / range long before range itself, so the mesh is aligned with the uncertainty."""
    rho = np.exp(th[:, :1])
    r = T.o + rho * (T.l + th[:, 2:3] * T.e1 + th[:, 3:4] * T.e2)
    v = T.vo + rho * (th[:, 1:2] * T.l + th[:, 4:5] * T.e1 + th[:, 5:6] * T.e2)
    return r, v


def from_state(T, x):
    """The inverse of to_state, for states x (K, 6)."""
    d, v = x[:, :3] - T.o, x[:, 3:] - T.vo
    rho = d @ T.l
    return np.column_stack([np.log(rho), v @ T.l / rho, d @ T.e1 / rho, d @ T.e2 / rho, v @ T.e1 / rho, v @ T.e2 / rho])


def state_jac(T, th, r, v):
    """d(r, v)/d(theta), (K, 6, 6), at the states r, v of theta."""
    J = np.zeros((len(th), 6, 6))
    rho = np.exp(th[:, 0:1])
    J[:, :3, 0], J[:, 3:, 0] = r - T.o, v - T.vo
    J[:, 3:, 1] = rho * T.l
    J[:, :3, 2] = J[:, 3:, 4] = rho * T.e1
    J[:, :3, 3] = J[:, 3:, 5] = rho * T.e2
    return J


def series(r, v, dt):
    """f and g series over a short arc: r(dt) = f r + g v; also mu / |r|^3, |r|^2 and the size (m) of the first term left out."""
    r2 = np.sum(r * r, 1)
    u = (MU / r2 ** 1.5)[:, None]
    p = (np.sum(r * v, 1) / r2)[:, None]
    q = (np.sum(v * v, 1) / r2)[:, None] - u
    f = 1 - u * dt ** 2 / 2 + u * p * dt ** 3 / 2 + u * (3 * q - 15 * p * p + u) * dt ** 4 / 24 + u * p * (7 * p * p - 3 * q - u) * dt ** 5 / 8
    g = dt - u * dt ** 3 / 6 + u * p * dt ** 4 / 4 + u * (9 * q - 45 * p * p + u) * dt ** 5 / 120
    f6 = u * (210 * u * p * p - 945 * p ** 4 + 630 * p * p * q - 24 * u * q - u * u - 45 * q * q) / 720
    g6 = u * p * (14 * p * p - 6 * q - u) / 24
    return f, g, u, r2, (np.abs(f6) * np.sqrt(r2)[:, None] + np.abs(g6) * np.sqrt(np.sum(v * v, 1))[:, None]) * dt ** 6


def exact_arcs(r, v, dt, pos, inexact):
    """For the rows of (r, v) with an inexact sample: rays from pos (R, m, 3) and their Jacobian to r and v (R, m, 3, 6)."""
    i = np.flatnonzero(inexact.any(1))
    m = pos.shape[-2]
    at, _, Phi = orbit.propagate(np.repeat(r[i], m, 0), np.repeat(v[i], m, 0), np.broadcast_to(dt, inexact.shape)[i].ravel(), stm=True)
    return i, at.reshape(-1, m, 3) - np.broadcast_to(pos, (len(r), m, 3))[i], Phi[:, :3].reshape(-1, m, 3, 6)


def gravity_gradient(r, u, r2):
    rh = r / np.sqrt(r2)[:, None]
    return u[..., None] * (3 * rh[:, :, None] * rh[:, None, :] - np.eye(3))


def push_out(c, behind):
    """Tangent offsets of directions on the wrong side of the sky, made larger than any real one."""
    return np.where(behind, np.where(c < 0, c - 1, c + 1), c)


def arc_residuals(T, th):
    """Weighted residuals over the tracklet's own short arc (K, 2m) and d/d(theta) (K, 2m, 6)."""
    r, v = to_state(T, th)
    dt = T.dt[None]
    f, g, u, r2, rest = series(r, v, dt)
    d = f[..., None] * r[:, None] + g[..., None] * v[:, None] - T.pos[None]
    n = np.maximum(np.linalg.norm(d, axis=2), 1e-3)
    exact, ray, Phi = exact_arcs(r, v, dt, T.pos, rest > SERIES * T.sig * n)
    d[exact], n[exact] = ray, np.maximum(np.linalg.norm(ray, axis=2), 1e-3)
    los = d / n[..., None]
    behind = np.einsum('kmi,mi->km', los, T.u) <= 0
    c1, c2 = (push_out(np.einsum('kmi,mi->km', los, b), behind) for b in (T.b1, T.b2))
    S = state_jac(T, th, r, v)
    G = gravity_gradient(r, u, r2)
    GR, GV = G @ S[:, :3], G @ S[:, 3:]
    ws = 1 / (n * T.sig)
    out = []
    for c, b in ((c1, T.b1), (c2, T.b2)):
        w = (b[None] - c[..., None] * los) * ws[..., None]
        out.append(w @ S[:, :3] + (0.5 * dt ** 2)[..., None] * (w @ GR) + dt[..., None] * (w @ S[:, 3:]) + (dt ** 3 / 6)[..., None] * (w @ GV))
        out[-1][exact] = np.einsum('kmi,kmij->kmj', w[exact], Phi) @ S[exact]
    return np.concatenate([c1 / T.sig, c2 / T.sig], 1), np.concatenate(out, 1)


def fit_cells(T, th, iters=5, k0=2):
    """Fit theta[k0:] with the numbers before it held (k0 = 2: direction and rate only); returns theta, chi2, H (6x6), g (6)."""
    th = th.copy()
    res, J = arc_residuals(T, th)
    c = np.sum(res * res, 1)
    lam = np.zeros(len(th))
    for _ in range(iters):
        A, y = J[:, :, k0:], res
        H = np.einsum('kma,kmb->kab', A, A)
        dg = np.einsum('kaa->ka', H)
        s = 1 / np.sqrt(np.maximum(dg, 1e-300))
        H = H * s[:, :, None] * s[:, None, :] + (1e-12 + lam)[:, None, None] * np.eye(6 - k0)
        step = -np.linalg.solve(H, (np.einsum('kma,km->ka', A, y) * s)[..., None])[..., 0] * s
        new = th.copy()
        new[:, k0:] += step
        r2, J2 = arc_residuals(T, new)
        c2 = np.sum(r2 * r2, 1)
        ok = c2 <= c
        done = np.all(np.abs(c2 - c) < 0.05)
        th[ok], res[ok], J[ok], c[ok] = new[ok], r2[ok], J2[ok], c2[ok]
        lam = np.where(ok, lam * 0.1, np.maximum(lam * 10, 0.1))
        if done:
            break
    return th, c, np.einsum('kma,kmb->kab', J, J), np.einsum('kma,km->ka', J, res)


def profile(H, g, k0=2):
    """Eliminate theta[k0:]: curvature and gradient of the rest, d(theta)/d(rest), covariance of the eliminated."""
    Hf = H[:, k0:, k0:]
    s = 1 / np.sqrt(np.einsum('kaa->ka', Hf))
    N = Hf * s[:, :, None] * s[:, None, :] + 1e-13 * np.eye(6 - k0)
    M = -np.linalg.solve(N, H[:, k0:, :k0] * s[:, :, None]) * s[:, :, None]
    m = -np.linalg.solve(N, (g[:, k0:] * s)[..., None])[..., 0] * s
    Hp = H[:, :k0, :k0] + np.einsum('kab,kac->kbc', H[:, k0:, :k0], M)
    gp = g[:, :k0] + np.einsum('kab,ka->kb', H[:, k0:, :k0], m)
    C = np.linalg.inv(N) * s[:, :, None] * s[:, None, :]
    return Hp, gp, np.concatenate([np.tile(np.eye(k0), (len(H), 1, 1)), M], 1), C


def box_min(c, gp, Hp, h):
    """Minimum of the quadratic profile over the box |d| <= h (coordinate descent, vectorised)."""
    a = np.maximum(Hp[:, 0, 0], 1e-300)
    b = np.maximum(Hp[:, 1, 1], 1e-300)
    k = Hp[:, 0, 1]
    best = np.full(len(c), np.inf)
    for x0 in (-1, 0, 1):
        x = x0 * h[:, 0]
        for _ in range(12):
            y = np.clip(-(gp[:, 1] + k * x) / b, -h[:, 1], h[:, 1])
            x = np.clip(-(gp[:, 0] + k * y) / a, -h[:, 0], h[:, 0])
        best = np.minimum(best, c + 2 * (gp[:, 0] * x + gp[:, 1] * y) + a * x * x + 2 * k * x * y + b * y * y)
    return best


def allowed(r, v, slack=0.0):
    rn = np.linalg.norm(r, axis=1)
    en = 0.5 * np.sum(v * v, 1) - MU / rn
    h2 = np.sum(np.cross(r, v) ** 2, 1)
    e = np.sqrt(np.maximum(0, 1 + 2 * en * h2 / MU ** 2))
    return (h2 / (MU * (1 + e)) >= orbit.MIN_PERIGEE - slack) & (en <= 0.5 * V_INF ** 2) & (rn >= orbit.MIN_PERIGEE)


def spread(r, v, dr, dv, T):
    """Size (m) after |dt| = T of a small state difference, along-track drift included."""
    rn = np.linalg.norm(r, axis=1)
    a_inv = 2 / rn - np.sum(v * v, 1) / MU
    n = np.sqrt(MU) * np.maximum(a_inv, 0) ** 1.5
    dvn = np.linalg.norm(dv, axis=1)
    dE = np.abs(np.sum(v * dv, 1) + MU / rn ** 3 * np.sum(r * dr, 1))
    drift = 3 * np.sqrt(np.maximum(a_inv, 0) / MU) * dE / np.maximum(a_inv, 1e-9) * T  # 1.5 n T da
    free = np.minimum(T, 1 / np.maximum(n, 1e-9))
    return np.linalg.norm(dr, axis=1) + 1.5 * dvn * free + np.where(a_inv > 0, np.minimum(drift, dvn * T * 6), 0)


class Cloud:
    """Orbits that fit one tracklet: cells with centre theta, two axes `ax` (6x2, already times the half-size),
    a quadratic chi2 model in cell units (c, G, Q) and the covariance C4 of direction and rate."""

    def __init__(self, T):
        self.T = T
        self.limit = T.dof4 + CHI2_WINDOW + 3 * math.sqrt(2 * T.dof4)
        self.cmin = np.inf
        y, h, th = self._rows()
        self.set(np.empty((0, 6)), np.empty((0, 6, 2)), np.empty(0), np.empty((0, 2)), np.empty((0, 2, 2)), np.empty((0, 4, 4)))
        if len(y):
            self._tile(th, h)

    def _rows(self):
        """Adaptive 1-D search over log range with everything else fitted.

        A pass over a large part of an orbit fixes its range so sharply that no row may come near it. Then start at the orbits of M3."""
        T = self.T
        d = math.log(RHO_MAX / RHO_MIN) / 46      # row spacing; the last row ends exactly at the ray's reach
        y = np.r_[np.arange(math.log(RHO_MIN), math.log(T.reach), d), math.log(T.reach)]
        h = 0.5 * np.diff(y)
        y = 0.5 * (y[1:] + y[:-1])
        th = np.column_stack([y, -(T.vo @ T.l) / np.exp(y), 0 * y, 0 * y, 0 * y + T.rate[0], 0 * y + T.rate[1]])
        rows = self._halve(th, h)
        if self.cmin > self.limit and len(T.states):
            th = from_state(T, T.states[(T.states[:, :3] - T.o) @ T.l > RHO_MIN])
            th, c, H, g = fit_cells(T, th, 25, k0=0)
            H1 = profile(H, g, 1)[0][:, 0, 0]
            h, keep = np.sqrt(self.limit / np.maximum(H1, 1e-300)), []
            for i in np.argsort(c):         # one row for each orbit that fits; the same orbit can come twice
                if c[i] <= self.limit and all(abs(th[i, 0] - th[j, 0]) > h[i] + h[j] for j in keep):
                    keep.append(i)
            if keep:
                rows = self._halve(th[keep], h[keep])
        return rows

    def _halve(self, th, h):
        """Halve rows of half-size h in log range until chi2 is quadratic in each, and drop those that cannot fit."""
        T, out = self.T, []
        for level in range(18):
            th, c, H, g = fit_cells(T, th, 25 if level == 0 else 8, k0=1)
            H1, g1, M, _ = profile(H, g, 1)
            H1, g1, M = H1[:, 0, 0], g1[:, 0], M[:, :, 0]
            x = np.clip(-g1 / np.maximum(H1, 1e-300), -1.5 * h, 1.5 * h)
            low = c + 2 * g1 * x + H1 * x * x
            self.cmin = min(self.cmin, float(c.min()))
            keep = low - 0.1 * (c - low) <= self.limit + max(0, self.cmin - T.dof4) * (level > 8)
            if self.cmin > self.limit:                          # nothing fits yet: follow the best rows down
                keep[np.argsort(low)[:4]] = keep[np.argsort(c)[:4]] = True
            split = keep & (np.abs(2 * g1 * h) + H1 * h * h > 30)
            if level == 17:
                split[:] = False
            out.append((th[keep & ~split], h[keep & ~split]))
            if not split.any():
                break
            h = np.repeat(h[split] / 2, 2)
            d = h * np.tile([-1, 1], split.sum())
            th = np.repeat(th[split], 2, 0) + np.repeat(M[split], 2, 0) * d[:, None]
        th, h = [np.concatenate(z) for z in zip(*out)]
        return th[:, 0], h, th

    def _tile(self, th, h):
        """Turn rows into cells across range rate."""
        T = self.T
        _, c, H, g = fit_cells(T, th, 0, k0=2)
        Hp, gp, _, _ = profile(H, g)
        k, w = th[:, 1], np.sqrt(self.limit * 1.5 / np.maximum(Hp[:, 1, 1], 1e-300))
        rho = np.exp(th[:, 0])
        k0 = -(T.vo @ T.l) / rho
        lo, hi = np.maximum(k - w, k0 - 15000 / rho), np.minimum(k + w, k0 + 15000 / rho)
        n = np.ceil(np.maximum(hi - lo, 0) * rho / 1200).astype(int)
        i = np.repeat(np.arange(len(th)), n)
        j = np.arange(len(i)) - np.repeat(np.cumsum(n) - n, n)
        hk = ((hi - lo) / np.maximum(n, 1) / 2)[i]
        kk = lo[i] + (2 * j + 1) * hk
        slope = np.where(np.isfinite(w), -Hp[:, 0, 1] / np.maximum(Hp[:, 1, 1], 1e-300), 0)[i]
        slope = np.where(w[i] * rho[i] > 3000, 0, slope)     # weakly known range rate: plain rectangles
        start = th[i].copy()
        start[:, 1] = kk
        start, c, H, g = fit_cells(T, start, 8, k0=2)
        Hp, gp, M, C4 = profile(H, g)
        B = np.zeros((len(i), 2, 2))
        B[:, 0, 0], B[:, 1, 0], B[:, 1, 1] = h[i], slope * h[i], hk
        self.set(start, M @ B, c, np.einsum('kab,ka->kb', B, gp), np.swapaxes(B, 1, 2) @ Hp @ B, C4)
        self._cut()

    def all(self):
        return self.th, self.ax, self.c, self.G, self.Q, self.C4

    def set(self, th, ax, c, G, Q, C4):
        self.th, self.ax, self.c, self.G, self.Q, self.C4 = th, ax, c, G, Q, C4

    def _cut(self):
        """Drop cells whose chi2 is too large everywhere or that hold no admissible orbit."""
        n = len(self.th)
        low = box_min(self.c, self.G, self.Q, np.full((n, 2), 1.3))
        fit = low <= self.limit + max(0, self.cmin - self.T.dof4)
        ok = np.zeros(n, bool)
        for a in (-1, 0, 1):
            for b in (-1, 0, 1):
                ok |= allowed(*to_state(self.T, self.th + self.ax @ np.array([a, b])), slack=5e4)
        self.set(*[x[fit & ok] for x in self.all()])

    def steps(self):
        """State changes for: one half-size along each cell axis, one sigma along each of two angular rates."""
        S = state_jac(self.T, self.th, *to_state(self.T, self.th))
        L = np.linalg.cholesky(self.C4[:, 2:, 2:] + 1e-30 * np.eye(2))
        return S @ self.ax, S[:, :, 4:] @ L

    def refine(self, tmax):
        """Halve cells until none is larger than CELL after |dt| = tmax."""
        done = []
        for _ in range(14):
            if not len(self.th):
                break
            r, v = to_state(self.T, self.th)
            A, _ = self.steps()
            s = np.column_stack([spread(r, v, A[:, :3, a], A[:, 3:, a], tmax) for a in (0, 1)]) > CELL
            todo = s.any(1)
            done.append([x[~todo] for x in self.all()])
            if not todo.any():
                break
            s = s[todo]
            th, ax, c, G, Q, C4 = [x[todo] for x in self.all()]
            f = np.where(s, 0.5, 1.0)
            parts = []
            for a in (-1, 1):
                for b in (-1, 1):
                    i = np.flatnonzero((s[:, 0] | (a == 1)) & (s[:, 1] | (b == 1)))
                    d = np.where(s[i], 0.5, 0) * np.array([a, b])
                    Gd = G[i] + np.einsum('kab,kb->ka', Q[i], d)
                    parts.append((th[i] + np.einsum('kab,kb->ka', ax[i], d), ax[i] * f[i][:, None, :], c[i] + np.sum((G[i] + Gd) * d, 1),
                                  Gd * f[i], Q[i] * f[i][:, :, None] * f[i][:, None, :], C4[i]))
            self.set(*[np.concatenate(z) for z in zip(*parts)])
            self._cut()
        self.set(*[np.concatenate(z) for z in zip(*done)] if done else self.all())

    def log_evidence(self):
        """log of the integral of exp(-chi2 / 2) over position and velocity (SI units)."""
        w, V = np.linalg.eigh(self.Q)
        w = np.maximum(w, 1e-12)
        G = np.einsum('kab,ka->kb', V, self.G)
        x = np.linspace(-1, 1, 41)
        cell = 0.0
        for a in (0, 1):   # one-dimensional integrals along the principal axes, narrow peaks in closed form
            mid, sd = -G[:, a] / w[:, a], 1 / np.sqrt(w[:, a])
            grid = np.log(np.mean(np.exp(-0.5 * w[:, a, None] * (x - mid[:, None]) ** 2), 1) * 2 + 1e-300)
            peak = np.log(sd * math.sqrt(2 * math.pi))
            cell = cell + np.where(sd < 0.15, np.where(np.abs(mid) < 1, peak, -300 * (np.abs(mid) > 1 + 3 * sd)), grid) + 0.5 * w[:, a] * mid ** 2
        area = np.log(np.abs(np.linalg.det(self.ax[:, :2])))
        ln = cell + area - 0.5 * self.c + 2 * math.log(2 * math.pi) + 0.5 * np.linalg.slogdet(self.C4)[1] + 6 * self.th[:, 0]
        return float(np.logaddexp.reduce(ln)) if len(ln) else -math.inf


# --- several tracklets -----------------------------------------------------------------------

class Pack:
    """All tracklets as padded arrays, so that fits of many different groups run as one batch."""

    def __init__(self, tracks):
        n, m = len(tracks), max(len(T.dt) for T in tracks)
        self.n = n
        self.dt, self.w = np.zeros((n, m)), np.zeros((n, m))
        self.pos, self.u, self.b1, self.b2 = np.zeros((4, n, m, 3))
        for i, T in enumerate(tracks):
            k = len(T.dt)
            self.dt[i, :k], self.w[i, :k] = T.dt, 1 / T.sig
            self.pos[i, :k], self.u[i, :k], self.b1[i, :k], self.b2[i, :k] = T.pos, T.u, T.b1, T.b2
            self.pos[i, k:] = T.o - 1e7 * T.l
        for name in ('t', 'o', 'vo', 'l', 'e1', 'e2', 'smax'):
            setattr(self, name, np.array([getattr(T, name) for T in tracks]))
        self.count = np.array([len(T.dt) for T in tracks])


class Frame:
    """Local frames of a batch of tracklets; stands in for Track in to_state and state_jac."""

    def __init__(self, P, i):
        self.o, self.vo, self.l, self.e1, self.e2 = P.o[i], P.vo[i], P.l[i], P.e1[i], P.e2[i]


def batch_arc(P, i, r, v):
    """chi2 of state (r, v) at the reference time of tracklet i, with H and g with respect to (r, v)."""
    dt = P.dt[i]
    f, g, u, r2, rest = series(r, v, dt)
    d = f[..., None] * r[:, None] + g[..., None] * v[:, None] - P.pos[i]
    n = np.maximum(np.sqrt(np.einsum('kmi,kmi->km', d, d)), 1e-3)
    exact, ray, Phi = exact_arcs(r, v, dt, P.pos[i], rest * P.w[i] > SERIES * n)
    d[exact], n[exact] = ray, np.maximum(np.linalg.norm(ray, axis=2), 1e-3)
    los = d / n[..., None]
    b1, b2, w = P.b1[i], P.b2[i], P.w[i]
    behind = np.einsum('kmi,kmi->km', los, P.u[i]) <= 0
    c1, c2 = (push_out(np.einsum('kmi,kmi->km', los, b), behind) for b in (b1, b2))
    chi2 = np.sum((c1 * w) ** 2 + (c2 * w) ** 2, 1)
    G = gravity_gradient(r, u, r2)
    ws = (w / n)[..., None]
    H, grad = 0.0, 0.0
    for c, b in ((c1, b1), (c2, b2)):
        a = (b - c[..., None] * los) * ws
        aG = a @ G
        J = np.concatenate([a + 0.5 * dt[..., None] ** 2 * aG, dt[..., None] * a + dt[..., None] ** 3 / 6 * aG], 2)
        J[exact] = np.einsum('kmi,kmij->kmj', a[exact], Phi)
        H = H + np.swapaxes(J, 1, 2) @ J
        grad = grad + np.einsum('kma,km->ka', J, c * w)
    return chi2, H, grad


def group_eval(P, mem, th):
    """chi2 per member (K, g), and H, g of the sum with respect to theta at the first member."""
    F = Frame(P, mem[:, 0])
    r0, v0 = to_state(F, th)
    S = state_jac(F, th, r0, v0)
    K, g = mem.shape
    c, H, G = np.zeros((K, g)), np.zeros((K, 6, 6)), np.zeros((K, 6))
    for a in range(g):
        if a == 0:
            r, v, J = r0, v0, S
        else:
            r, v, Phi = orbit.propagate(r0, v0, P.t[mem[:, a]] - P.t[mem[:, 0]], stm=True)
            J = Phi @ S
        c[:, a], h, gr = batch_arc(P, mem[:, a], r, v)
        H += np.swapaxes(J, 1, 2) @ h @ J
        G += np.einsum('kab,ka->kb', J, gr)
    return np.where(np.isfinite(c), c, 1e30), H, G


def group_fit(P, mem, th, iters=25):
    """Batched Levenberg-Marquardt over all samples of each group; returns theta, chi2 per member, H."""
    mem, th = np.asarray(mem), np.array(th, float)
    c, H, G = group_eval(P, mem, th)
    lam = np.full(len(th), 1e-3)
    act = np.arange(len(th))
    for _ in range(iters):
        if not len(act):
            break
        Ha = H[act]
        s = 1 / np.sqrt(np.maximum(np.einsum('kaa->ka', Ha), 1e-300))
        A = np.nan_to_num(Ha * s[:, :, None] * s[:, None, :]) + (lam[act] + 1e-13)[:, None, None] * np.eye(6)
        step = -np.linalg.solve(A, np.nan_to_num(G[act] * s)[..., None])[..., 0] * s
        step *= np.minimum(1, 0.5 / np.maximum(np.abs(step[:, 0]), 1e-12))[:, None]
        new = th[act] + step
        new[:, 0] = np.clip(new[:, 0], 2.0, 18.0)
        cn, Hn, Gn = group_eval(P, mem[act], new)
        old, now = c[act].sum(1), cn.sum(1)
        ok = now < old
        gain = np.where(ok, old - now, np.inf)
        i = act[ok]
        th[i], c[i], H[i], G[i] = new[ok], cn[ok], Hn[ok], Gn[ok]
        lam[act] = np.where(ok, lam[act] * 0.1, np.maximum(lam[act] * 8, 1e-6))
        end = (ok & (gain < 1e-3 * np.maximum(1, 0.01 * now)) & (lam[act] < 1e-3)) | (lam[act] > 1e6)
        act = act[~end]
    return th, c, H


def log_evidence_fit(th, chi2, H):
    s = 1 / np.sqrt(np.maximum(np.einsum('kaa->ka', H), 1e-300))
    N = H * s[:, :, None] * s[:, None, :] + 1e-14 * np.eye(6)
    return -0.5 * chi2 + 3 * math.log(2 * math.pi) - 0.5 * np.linalg.slogdet(N)[1] + np.sum(np.log(s), 1) + 6 * th[:, 0]


# --- pair search -----------------------------------------------------------------------------

class Kepler:
    """Orbits prepared for quick propagation to many times (position only, good to well under a cell)."""

    def __init__(self, r, v):
        rn = np.linalg.norm(r, axis=1)
        ai = 2 / rn - np.sum(v * v, 1) / MU
        ai = np.where(np.abs(ai) < 1e-10, 1e-10, ai)
        self.a = 1 / ai
        ev = (np.sum(v * v, 1) / MU - 1 / rn)[:, None] * r - (np.sum(r * v, 1) / MU)[:, None] * v
        self.e = np.maximum(np.linalg.norm(ev, axis=1), 1e-6)
        h = np.cross(r, v)
        P = np.where(self.e[:, None] > 1e-6, ev / self.e[:, None], r / rn[:, None])
        Q = np.cross(h / np.linalg.norm(h, axis=1)[:, None], P)
        self.ell = self.a > 0
        self.n = np.sqrt(MU / np.abs(self.a) ** 3)
        x, y = np.sum(r * P, 1), np.sum(r * Q, 1)
        b = np.sqrt(np.abs(1 - self.e ** 2)) * np.abs(self.a)
        E = np.arctan2(y / b, x / self.a + self.e)
        F = np.arcsinh(y / b)
        self.M = np.where(self.ell, E - self.e * np.sin(E), self.e * np.sinh(F) - F)
        self.P, self.Q = (P * self.a[:, None]), (Q * b[:, None])

    def at(self, dt, rows):
        """Positions (K, U, 3) of the orbits in the slice `rows` after dt (U,)."""
        a_ell, ecc, P, Q = self.ell[rows], self.e[rows], self.P[rows], self.Q[rows]
        out = np.empty((len(ecc), len(dt), 3))
        M = self.M[rows, None] + self.n[rows, None] * dt
        for sel, ell in ((a_ell, True), (~a_ell, False)):
            if not sel.any():
                continue
            m, e = M[sel], ecc[sel, None]
            if ell:
                m = np.remainder(m + np.pi, 2 * np.pi) - np.pi
                E = m + e * np.sin(m) / (1 - np.sin(np.abs(m) + e) + np.sin(np.abs(m))).clip(0.2)
                for _ in range(4):
                    sn, cs = np.sin(E), np.cos(E)
                    E -= (E - e * sn - m) / (1 - e * cs)
                sn, cs = np.sin(E), np.cos(E)
            else:
                E = np.arcsinh(m / e)
                for _ in range(6):
                    sn, cs = np.sinh(E), np.cosh(E)
                    E -= np.clip((e * sn - E - m) / np.maximum(e * cs - 1, 1e-3), -1.5, 1.5)
                    E = np.clip(E, -40, 40)
                sn, cs = np.sinh(E), np.cosh(E)
            out[sel] = (cs - e)[..., None] * P[sel][:, None] + sn[..., None] * Q[sel][:, None]
        return out


PACK = {}      # every process: T = list of Track, P = the same as one Pack


def _init(tracks):
    PACK['T'] = tracks
    PACK['P'] = Pack(tracks)


def _describe(i):
    """Summary of one cloud: evidence, blur from the angular rate, and the angular rate with its covariance."""
    T = PACK['T'][i]
    C = Cloud(T)
    if not len(C.th):
        return -math.inf, math.inf, np.r_[T.rate], np.eye(2)
    r, v = to_state(T, C.th)
    _, B = C.steps()
    blur = np.hypot(*[spread(r, v, B[:, :3, a], B[:, 3:, a], 3600.0) for a in (0, 1)])
    good = C.c <= C.c.min() + 12      # C.cmin can belong to an orbit that was cut as not admissible
    k = np.argmin(np.where(good, C.c, np.inf))
    d = C.th[good, 4:] - C.th[k, 4:]
    return C.log_evidence(), float(np.median(blur)), C.th[k, 4:], C.C4[k, 2:, 2:] + d.T @ d / len(d)


def _search(args):
    """Orbits of tracklet i that also cross the line of sight of tracklets js with the right angular rate."""
    i, js, rate, rcov = args
    T, P = PACK['T'][i], PACK['P']
    C = Cloud(T)
    dts = P.t[js] - T.t
    found = []
    lo = 0.0
    for hi in EDGES:
        sel = js[(np.abs(dts) >= lo) & (np.abs(dts) < hi)]
        lo = hi
        if not len(sel) or not len(C.th):
            continue
        tmax = float(np.abs(P.t[sel] - T.t).max())
        C.refine(tmax)
        if not len(C.th):
            break
        r, v = to_state(T, C.th)
        A, B = C.steps()
        size = 1.4 * sum(spread(r, v, A[:, :3, a], A[:, 3:, a], tmax) for a in (0, 1))
        size = np.minimum(size, 2.8 * CELL) + 5 * np.hypot(*[spread(r, v, B[:, :3, a], B[:, 3:, a], tmax) for a in (0, 1)]) + 3e4
        L = np.linalg.cholesky(C.C4 * (1 / np.sqrt(np.einsum('kaa,kbb->kab', C.C4, C.C4))) + 1e-12 * np.eye(4)) * np.sqrt(np.einsum('kaa->ka', C.C4))[:, :, None]
        K = Kepler(r, v)
        block = max(1, 400000 // len(sel))
        ks, us = [], []
        for a in range(0, len(r), block):
            b = slice(a, a + block)
            d = K.at(P.t[sel] - T.t, b) - P.o[sel]
            s = np.einsum('kui,ui->ku', d, P.l[sel])
            near = np.clip(s, 0, P.smax[sel])
            hit = np.einsum('kui,kui->ku', d, d) - 2 * s * near + near * near <= size[b, None] ** 2
            k, u = np.nonzero(hit)
            ks.append(k + a)
            us.append(u)
        k, j = np.concatenate(ks), sel[np.concatenate(us)]
        for a in range(0, len(k), 40000):
            out = _solve(T, P, C, L, r, v, A, B, k[a:a + 40000], j[a:a + 40000], rate, rcov)
            if out is not None:
                found.append(out)
    if not found:
        return i, np.empty(0, int), np.empty((0, 6))
    return i, *[np.concatenate(x) for x in zip(*found)]


def _solve(T, P, C, L, r, v, A, B, k, j, rate, rcov):
    """Refine the hits (cell k, tracklet j) to orbits that match both; returns the tracklets and theta that remain."""
    def ahead(r1, j):
        d = r1 - P.o[j]
        return np.sum(d * P.l[j], 1), np.column_stack([np.sum(d * P.e1[j], 1), np.sum(d * P.e2[j], 1)])

    def flat(M, j):   # rows of a position Jacobian across the line of sight
        return np.stack([np.einsum('ki,kia->ka', P.e1[j], M), np.einsum('ki,kia->ka', P.e2[j], M)], 1)

    r1, v1, Phi = orbit.propagate(r[k], v[k], P.t[j] - T.t, stm=True)
    s, nu = ahead(r1, j)
    A1, B1 = flat(Phi[:, :3] @ A[k], j), flat(Phi[:, :3] @ B[k], j)
    S = A1 @ np.swapaxes(A1, 1, 2) + B1 @ np.swapaxes(B1, 1, 2) + 1e8 * np.eye(2)
    y = -np.linalg.solve(S, nu[..., None])
    z, w = (np.swapaxes(A1, 1, 2) @ y)[..., 0], (np.swapaxes(B1, 1, 2) @ y)[..., 0]
    keep = (np.abs(z).max(1) <= 1.5) & (np.abs(w).max(1) <= 6)
    k, j, z, w = k[keep], j[keep], z[keep], w[keep]
    if not len(k):
        return None
    # Gauss-Newton: cell coordinates z and whitened direction/rate q against direction and rate of tracklet j
    q = np.zeros((len(k), 4))
    q[:, 2:] = w
    y = np.concatenate([z, q], 1)
    base, Ax = C.th[k], np.zeros((len(k), 6, 6))
    Ax[:, :, :2], Ax[:, 2:, 2:] = C.ax[k], L[k]
    W2 = np.linalg.cholesky(np.linalg.inv(rcov[j] + 1e-16 * np.eye(2)))
    Hq = np.zeros((len(k), 6, 6))
    Hq[:, :2, :2] = C.Q[k]
    Hq[:, 2:, 2:] = np.eye(4)
    g0 = np.zeros((len(k), 6))
    g0[:, :2] = C.G[k]
    sp = 1e-5        # direction tolerance; the joint fit uses the true noise
    for it in range(5):
        th = base + np.einsum('kab,kb->ka', Ax, y)
        th[:, 0] = np.clip(th[:, 0], 2, 17)
        r0, v0 = to_state(T, th)
        r1, v1, Phi = orbit.propagate(r0, v0, P.t[j] - T.t, stm=True)
        s, nu = ahead(r1, j)
        sa = np.maximum(np.abs(s), 1e3)
        dv = v1 - P.vo[j]
        slide = np.column_stack([np.sum(dv * P.e1[j], 1), np.sum(dv * P.e2[j], 1)])
        res1 = nu / sa[:, None] / sp
        res2 = np.einsum('kba,kb->ka', W2, slide / sa[:, None] - rate[j])
        chi = C.c[k] + 2 * np.sum(g0 * y, 1) + np.einsum('ka,kab,kb->k', y, Hq, y) + np.sum(res1 ** 2, 1) + np.sum(res2 ** 2, 1)
        if it == 4:
            break
        J = Phi @ state_jac(T, th, r0, v0) @ Ax
        ds = np.einsum('ki,kia->ka', P.l[j], J[:, :3])
        J1 = (flat(J[:, :3], j) - (nu / sa[:, None])[:, :, None] * ds[:, None]) / sa[:, None, None] / sp
        J2 = np.swapaxes(W2, 1, 2) @ ((flat(J[:, 3:], j) - (slide / sa[:, None])[:, :, None] * ds[:, None]) / sa[:, None, None])
        H = Hq + np.swapaxes(J1, 1, 2) @ J1 + np.swapaxes(J2, 1, 2) @ J2
        g = g0 + np.einsum('kab,kb->ka', Hq, y) + np.einsum('kab,ka->kb', J1, res1) + np.einsum('kab,ka->kb', J2, res2)
        d = 1 / np.sqrt(np.einsum('kaa->ka', H))
        step = -np.linalg.solve(np.nan_to_num(H * d[:, :, None] * d[:, None, :]) + 1e-10 * np.eye(6), np.nan_to_num(g * d)[..., None])[..., 0] * d
        y = y + step * np.minimum(1, 4 / np.maximum(np.abs(step[:, :2]).max(1), 1e-9))[:, None]
    ok = np.isfinite(chi) & (s > 10) & (s < 1.1 * P.smax[j]) & (np.abs(y[:, :2]).max(1) < 8)
    ok &= chi - C.cmin <= GATE
    return j[ok], th[ok]


# --- grouping --------------------------------------------------------------------------------

def log_prior_volume():
    """log of the position-velocity volume of all admissible orbits inside the prior ball."""
    r = np.linspace(orbit.MIN_PERIGEE + 1, PRIOR_RADIUS, 60)
    vmax = np.sqrt(2 * MU / r + V_INF ** 2)
    x = (np.arange(60) + 0.5) / 60
    sp, ca = np.meshgrid(x, 2 * x - 1, indexing='ij')
    tot = np.zeros(len(r))
    for k in range(len(r)):
        v = (sp * vmax[k]).ravel()
        c = ca.ravel()
        vec = np.column_stack([v * c, v * np.sqrt(1 - c * c), 0 * v])
        pos = np.tile([r[k], 0.0, 0.0], (len(v), 1))
        tot[k] = np.mean(allowed(pos, vec) * v ** 2) * 4 * math.pi * vmax[k]
    return math.log(np.trapezoid(4 * math.pi * r ** 2 * tot, r))


def _fit_task(args):
    mem, th = args
    return score_groups(PACK['P'], mem, th)


def score_groups(P, mem, th):
    """Joint fits with the log evidence of each; -inf when the orbit is not admissible or the data do not fit."""
    mem = np.asarray(mem)
    th, c, H = group_fit(P, mem, th)
    r, v = to_state(Frame(P, mem[:, 0]), th)
    tot, dof = c.sum(1), 2 * P.count[mem].sum(1) - 6
    k = 2 * P.count[mem]
    ok = (tot <= dof + 5 * np.sqrt(2 * dof) + 16) & np.all(c <= k + 5 * np.sqrt(2 * k) + 12, 1) & allowed(r, v)
    return th, tot, H, np.where(ok, log_evidence_fit(th, tot, H), -np.inf)


class Joint(NamedTuple):
    """Joint orbit of a set of tracklets."""
    score: float            # log odds of "one object" against "all different"
    first: int              # tracklet whose frame theta refers to
    theta: np.ndarray
    chi2: float
    H: np.ndarray           # information matrix of theta


class Grouper:
    """Joint fits of sets of tracklets, each computed once."""

    def __init__(self, P, single, step):
        self.P, self.single, self.step = P, single, step   # step: log prior odds term added per merge
        self.cache = {}

    def fit(self, members, starts):
        """Best joint orbit, or None; starts = [(tracklet, theta at that tracklet)]."""
        key = tuple(sorted(members))
        if key in self.cache:
            return self.cache[key]
        best = None
        for first, th in starts:
            mem = np.array([[first] + [m for m in key if m != first]])
            t, tot, H, ev = score_groups(self.P, mem, th[None])
            if np.isfinite(ev[0]):
                s = float(ev[0]) - sum(self.single[m] for m in key) + (len(key) - 1) * self.step
                if best is None or s > best.score:
                    best = Joint(s, first, t[0], float(tot[0]), H[0])
        if best is not None:
            self.cache[key] = best
        return best


def associate(tracklets, candidates, workers=DEFAULT_WORKERS, progress=None):
    """data.Group list holding every tracklet exactly once. The order of the tracklets does not matter.

    candidates: M3 results in the order of the tracklets; they give the
    reference time, and the orbit of tracklets that stay alone."""
    if not tracklets:
        return []
    need_exact_positions(tracklets)
    report = progress or (lambda fraction: None)
    order = canonical_order(tracklets)
    tracklets, candidates = [tracklets[i] for i in order], [candidates[i] for i in order]
    n = len(tracklets)
    tracks = [Track(x, c.t_ref, c.states) for x, c in zip(tracklets, candidates, strict=True)]
    with pool_map(workers, _init, (tracks,)) as run:
        info = run(_describe, range(n), lambda x: report(0.1 * x), chunk=8)
        single, blur, rate, rcov = map(np.array, zip(*info))
        rank = np.empty(n, int)
        rank[np.argsort(blur, kind='stable')] = np.arange(n)     # the sharper tracklet of a pair is propagated
        jobs = [(i, np.flatnonzero(rank > rank[i]), rate, rcov) for i in np.argsort(-rank)]
        found = run(_search, [x for x in jobs if len(x[1])], lambda x: report(0.1 + 0.8 * x))
        mem = np.concatenate([np.empty((0, 2), int)] + [np.column_stack([np.full(len(j), i), j]) for i, j, _ in found])
        th = np.concatenate([np.empty((0, 6))] + [t for _, _, t in found])
        fits = run(_fit_task, [(mem[a:a + 200], th[a:a + 200]) for a in range(0, len(mem), 200)], lambda x: report(0.9 + 0.08 * x))
    P = Pack(tracks)
    step = log_prior_volume() - math.log(n)
    pairs = {}
    if fits:
        th, tot, H, ev = [np.concatenate(x) for x in zip(*fits)]
        s = ev - single[mem[:, 0]] - single[mem[:, 1]] + step
        for a in np.flatnonzero(np.isfinite(s)):
            key = tuple(sorted(mem[a].tolist()))
            pairs.setdefault(key, []).append(Joint(float(s[a]), int(mem[a, 0]), th[a], float(tot[a]), H[a]))
    G = Grouper(P, single, step)
    for key, sols in pairs.items():
        sols.sort(key=lambda x: -x.score)
        G.cache[key] = sols[0]
    groups = [Group(tuple(order[m] for m in members), _alone(candidates[members[0]]) if joint is None else _state(P, joint))
              for members, joint in _merge(G, pairs, n)]
    report(1.0)
    return groups


def _merge(G, pairs, n):
    """Repeatedly take the merge of two groups with the largest gain in log odds; returns [(members, Joint or None)]."""
    group = {i: ((i,), None) for i in range(n)}

    def score(joint):
        return 0.0 if joint is None else joint.score

    def gain(a, b):
        (ma, ja), (mb, jb) = group[a], group[b]
        joint = G.fit(ma + mb, [(j.first, j.theta) for j in (ja, jb) if j is not None])
        if joint is None:       # start from the pair orbits between the two groups instead
            extra = [p for x in ma for y in mb for p in pairs.get((min(x, y), max(x, y)), [])[:2]]
            joint = G.fit(ma + mb, [(p.first, p.theta) for p in sorted(extra, key=lambda p: -p.score)[:6]])
        return (-math.inf, None) if joint is None else (joint.score - score(ja) - score(jb), joint)

    link = {key: gain(*key) for key in pairs}
    while link:
        (a, b), (best, joint) = max(link.items(), key=lambda x: x[1][0])
        if best < MARGIN:
            break
        group[a] = (group[a][0] + group[b][0], joint)
        del group[b]
        near = {x for key in link for x in key if a in key or b in key} - {a, b}
        link = {key: x for key, x in link.items() if a not in key and b not in key}
        for x in near:
            key = (min(a, x), max(a, x))
            link[key] = gain(*key)
    return list(group.values())


def _alone(candidates):
    """Orbit of a tracklet without a partner: its best candidate."""
    if not len(candidates.chi2):
        return None
    return Fit(candidates.t_ref, candidates.states[0], candidates.covs[0], float(candidates.chi2[0]))


def _state(P, joint):
    F, th = Frame(P, np.array([joint.first])), joint.theta[None]
    r, v = to_state(F, th)
    S = state_jac(F, th, r, v)[0]
    s = 1 / np.sqrt(np.diag(joint.H))
    cov = S @ (np.linalg.inv(joint.H * np.outer(s, s) + 1e-14 * np.eye(6)) * np.outer(s, s)) @ S.T
    return Fit(float(P.t[joint.first]), np.r_[r[0], v[0]], 0.5 * (cov + cov.T), joint.chi2)
