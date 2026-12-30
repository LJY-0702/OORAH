"""Two-body orbit mathematics on arrays. SI units, geocentric inertial axes (GCRF), radians."""
import math

import numpy as np

MU = 398600441800000.0           # m^3/s^2
EARTH_RADIUS = 6378137.0         # m
MIN_PERIGEE = 6378000.0 + 1e5    # m, lower orbits do not survive
ARCSEC = math.pi / (180 * 3600)  # rad


def tangent_basis(u):
    """Two unit vectors perpendicular to each unit vector u (..., 3)."""
    ref = np.zeros_like(u)
    near_pole = np.abs(u[..., 2]) >= 0.9
    ref[~near_pole, 2] = 1.0
    ref[near_pole, 0] = 1.0
    e1 = np.cross(ref, u)
    e1 /= np.linalg.norm(e1, axis=-1, keepdims=True)
    e2 = np.cross(u, e1)
    e2 /= np.linalg.norm(e2, axis=-1, keepdims=True)
    return e1, e2


def direction(ra, dec):
    """Unit vectors from right ascension and declination."""
    return np.stack([np.cos(dec) * np.cos(ra), np.cos(dec) * np.sin(ra), np.sin(dec)], axis=-1)


def _stumpff(z):
    """Stumpff functions c2 and c3."""
    c2, c3 = np.empty_like(z), np.empty_like(z)
    small = np.abs(z) <= 0.1
    pos, neg = ~small & (z > 0), ~small & (z < 0)
    if np.any(small):
        x = z[small]
        c2[small] = 0.5 - x / 24.0 + x**2 / 720.0 - x**3 / 40320.0 + x**4 / 3628800.0 - x**5 / 479001600.0
        c3[small] = 1.0 / 6.0 - x / 120.0 + x**2 / 5040.0 - x**3 / 362880.0 + x**4 / 39916800.0 - x**5 / 6227020800.0
    if np.any(pos):
        x = z[pos]
        s = np.sqrt(x)
        c2[pos] = (1.0 - np.cos(s)) / x
        c3[pos] = (s - np.sin(s)) / (x * s)
    if np.any(neg):
        x = z[neg]
        s = np.minimum(np.sqrt(-x), 100.0)
        c2[neg] = (np.cosh(s) - 1.0) / (-x)
        c3[neg] = (np.sinh(s) - s) / ((-x) * s)
    return c2, c3


def _stumpff_45(z, c2, c3):
    """Stumpff functions c4 and c5 from c2 and c3."""
    c4, c5 = np.empty_like(z), np.empty_like(z)
    small = np.abs(z) <= 0.1
    x = z[small]
    c4[small] = 1.0 / 24.0 - x / 720.0 + x**2 / 40320.0 - x**3 / 3628800.0 + x**4 / 479001600.0 - x**5 / 87178291200.0
    c5[small] = 1.0 / 120.0 - x / 5040.0 + x**2 / 362880.0 - x**3 / 39916800.0 + x**4 / 6227020800.0 - x**5 / 1307674368000.0
    c4[~small] = (0.5 - c2[~small]) / z[~small]
    c5[~small] = (1.0 / 6.0 - c3[~small]) / z[~small]
    return c4, c5


def _universal_anomaly(rn, sigma, alpha, dt):
    """Solve Kepler's equation in universal variables: Newton steps kept inside a bracket."""
    sq_mu = math.sqrt(MU)
    chi = np.where(alpha > 1e-12, sq_mu * alpha * dt, sq_mu * dt / rn)
    chi = np.where(dt == 0.0, 0.0, chi)
    moving = dt != 0.0
    if not np.any(moving):
        return chi

    def equation(x):
        z = alpha * x * x
        c2, c3 = _stumpff(z)
        u0 = 1.0 - z * c2
        u1 = x * (1.0 - z * c3)
        u2 = x * x * c2
        u3 = x * x * x * c3
        return rn * u1 + sigma * u2 + u3 - sq_mu * dt, rn * u0 + sigma * u1 + u2

    bound = np.maximum(np.abs(chi) * 4.0, sq_mu * np.abs(dt) / rn * 4.0 + 1.0)
    lo = np.where(dt >= 0.0, 0.0, -bound)
    hi = np.where(dt >= 0.0, bound, 0.0)
    for _ in range(25):
        short = moving & (dt > 0.0) & (equation(hi)[0] < 0.0)
        if not np.any(short):
            break
        hi = np.where(short, hi * 2.0 + 1.0, hi)
    for _ in range(25):
        short = moving & (dt < 0.0) & (equation(lo)[0] > 0.0)
        if not np.any(short):
            break
        lo = np.where(short, lo * 2.0 - 1.0, lo)

    result = np.clip(chi, lo, hi)
    rows = np.flatnonzero(moving)       # not yet solved; all arrays below hold only these, because a few rows take many more steps
    chi, lo, hi, rn, sigma, alpha, dt = (x[rows] for x in (result, lo, hi, rn, sigma, alpha, dt))
    for _ in range(45):
        f, df = equation(chi)
        hi = np.where(f > 0.0, chi, hi)
        lo = np.where(f <= 0.0, chi, lo)
        new = chi - np.divide(f, df, out=np.zeros_like(f), where=df > 0.0)
        outside = (new <= lo) | (new >= hi) | ~np.isfinite(new)
        new = np.where(outside, 0.5 * (lo + hi), new)
        tol = 1e-13 * np.maximum(1.0, np.abs(new))
        result[rows] = new
        more = ~((np.abs(new - chi) <= tol) | ((hi - lo) <= tol))
        if not np.any(more):
            break
        rows = rows[more]
        chi, lo, hi, rn, sigma, alpha, dt = (x[more] for x in (new, lo, hi, rn, sigma, alpha, dt))
    return result


def propagate(r0, v0, dt, stm=False):
    """States after dt seconds: r0, v0 (N, 3) or (3,), dt (N,) or a number.

    Returns r (N, 3), v (N, 3) and, with stm, d(r, v)/d(r0, v0) (N, 6, 6), else None."""
    r0 = np.atleast_2d(np.asarray(r0, dtype=np.float64))
    v0 = np.atleast_2d(np.asarray(v0, dtype=np.float64))
    n = len(r0)
    if n == 0:
        return np.empty((0, 3)), np.empty((0, 3)), np.empty((0, 6, 6)) if stm else None
    dt = np.broadcast_to(np.asarray(dt, dtype=np.float64), (n,)).copy()
    sq_mu = math.sqrt(MU)
    r0n = np.linalg.norm(r0, axis=1)
    sigma = np.sum(r0 * v0, axis=1) / sq_mu
    alpha = 2.0 / r0n - np.sum(v0 * v0, axis=1) / MU
    chi = _universal_anomaly(r0n, sigma, alpha, dt)

    z = alpha * chi * chi
    c2, c3 = _stumpff(z)
    u1 = chi * (1.0 - z * c3)
    u2 = chi * chi * c2
    f = 1.0 - u2 / r0n
    g = (r0n * u1 + sigma * u2) / sq_mu
    r1 = f[:, None] * r0 + g[:, None] * v0
    r1n = np.linalg.norm(r1, axis=1)
    fd = -sq_mu / (r1n * r0n) * u1
    gd = 1.0 - u2 / r1n
    v1 = fd[:, None] * r0 + gd[:, None] * v0
    if not stm:
        return r1, v1, None

    # Chain rule through alpha and chi; the names read d<what>_d<by>.
    c4, c5 = _stumpff_45(z, c2, c3)
    u0 = 1.0 - z * c2
    u3 = chi * chi * chi * c3
    u4 = chi**4 * c4
    u5 = chi**5 * c5
    r0hat = r0 / r0n[:, None]
    dalpha_dr = -2.0 * r0 / (r0n[:, None] ** 3)
    dalpha_dv = -2.0 * v0 / MU
    dF_dalpha = 0.5 * (r0n * (u3 - chi * u2) + sigma * (2.0 * u4 - chi * u3) + (3.0 * u5 - chi * u4))
    dchi_dr = -(u1[:, None] * r0hat + u2[:, None] * (v0 / sq_mu) + dF_dalpha[:, None] * dalpha_dr) / r1n[:, None]
    dchi_dv = -(u2[:, None] * (r0 / sq_mu) + dF_dalpha[:, None] * dalpha_dv) / r1n[:, None]
    du2_dalpha = 0.5 * (2.0 * u4 - chi * u3)
    du1_dalpha = 0.5 * (u3 - chi * u2)
    du2_dr = u1[:, None] * dchi_dr + du2_dalpha[:, None] * dalpha_dr
    du2_dv = u1[:, None] * dchi_dv + du2_dalpha[:, None] * dalpha_dv
    du1_dr = u0[:, None] * dchi_dr + du1_dalpha[:, None] * dalpha_dr
    du1_dv = u0[:, None] * dchi_dv + du1_dalpha[:, None] * dalpha_dv
    df_dr = -du2_dr / r0n[:, None] + (u2 / r0n**2)[:, None] * r0hat
    df_dv = -du2_dv / r0n[:, None]
    dg_dr = (u1[:, None] * r0hat + r0n[:, None] * du1_dr + (v0 / sq_mu) * u2[:, None] + sigma[:, None] * du2_dr) / sq_mu
    dg_dv = (r0n[:, None] * du1_dv + (r0 / sq_mu) * u2[:, None] + sigma[:, None] * du2_dv) / sq_mu

    def block(scalar, da, db):   # d(a r0 + b v0) where scalar is the factor of the identity part
        return scalar[:, None, None] * np.eye(3)[None] + r0[:, :, None] * da[:, None, :] + v0[:, :, None] * db[:, None, :]

    phi = np.empty((n, 6, 6))
    phi[:, :3, :3] = block(f, df_dr, dg_dr)
    phi[:, :3, 3:] = block(g, df_dv, dg_dv)
    r1hat = r1 / r1n[:, None]
    dr1n_dr = np.einsum('ni,nij->nj', r1hat, phi[:, :3, :3])
    dr1n_dv = np.einsum('ni,nij->nj', r1hat, phi[:, :3, 3:])
    w1 = u1 / (r1n * r0n)
    dfd_dr = -sq_mu * (du1_dr / (r1n * r0n)[:, None] - (w1 / r1n)[:, None] * dr1n_dr - (w1 / r0n)[:, None] * r0hat)
    dfd_dv = -sq_mu * (du1_dv / (r1n * r0n)[:, None] - (w1 / r1n)[:, None] * dr1n_dv)
    w2 = u2 / r1n
    dgd_dr = -du2_dr / r1n[:, None] + (w2 / r1n)[:, None] * dr1n_dr
    dgd_dv = -du2_dv / r1n[:, None] + (w2 / r1n)[:, None] * dr1n_dv
    phi[:, 3:, :3] = block(fd, dfd_dr, dgd_dr)
    phi[:, 3:, 3:] = block(gd, dfd_dv, dgd_dv)
    return r1, v1, phi


def energy(r, v):
    """Specific orbital energy, J/kg; not negative means unbound."""
    return 0.5 * np.sum(v * v, axis=1) - MU / np.linalg.norm(r, axis=1)


def elements(r, v):
    """Osculating elements of states (N, 3), (N, 3) as a dict of arrays. Angles are NaN where they are undefined."""
    r, v = np.atleast_2d(r), np.atleast_2d(v)
    rn = np.linalg.norm(r, axis=1)
    v2 = np.sum(v * v, axis=1)
    eps = energy(r, v)
    h = np.cross(r, v)
    hn = np.linalg.norm(h, axis=1)
    e = np.linalg.norm(((v2 - MU / rn)[:, None] * r - np.sum(r * v, axis=1)[:, None] * v) / MU, axis=1)
    with np.errstate(divide='ignore', invalid='ignore'):
        a = np.where(np.abs(eps) > 1e-9, -MU / (2.0 * eps), np.nan)
    h_hat = np.divide(h, hn[:, None], out=np.zeros_like(h), where=hn[:, None] > 0.0)
    node = np.stack([-h[:, 1], h[:, 0], np.zeros(len(r))], axis=1)
    node_n = np.linalg.norm(node, axis=1)
    raan, arg_lat = np.full((2, len(r)), np.nan)
    ok = (node_n > 1e-12) & (hn > 1e-12)
    if np.any(ok):
        n_hat = node[ok] / node_n[ok, None]
        m_hat = np.cross(h_hat[ok], n_hat)
        raan[ok] = np.mod(np.arctan2(n_hat[:, 1], n_hat[:, 0]), math.tau)
        arg_lat[ok] = np.mod(np.arctan2(np.sum(r[ok] * m_hat, axis=1), np.sum(r[ok] * n_hat, axis=1)), math.tau)
    return dict(a_m=a, e=e, inc_rad=np.arccos(np.clip(h_hat[:, 2], -1.0, 1.0)), raan_rad=raan, arg_lat_rad=arg_lat,
                perigee_m=hn * hn / MU / np.maximum(1.0 + e, 1e-12))
