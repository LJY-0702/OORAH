"""M4 by Lambert pair search: two ranges -> orbit -> compare with both measured angular rates and curvatures.

compress each tracklet to 3 whitened nodes about a reference orbit -> Lambert grid + Gauss-Newton in
(log rho_i, log rho_j) for every pair -> 6-state fit of surviving pairs -> grow every pair hypothesis
with third tracklets -> pick disjoint groups by total evidence.
"""
import math
import os
from concurrent.futures import ProcessPoolExecutor

for _v in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")
import numpy as np

import od_chain as o

MU = o.MU_EARTH
WORKERS = 6
SIGMA_FLOOR = 0.2 * o.ARCSEC_TO_RAD  # search only; the final joint fit uses the real sigma
RHO_GRID = np.geomspace(1e3, 8e6, 11)
CHI2_PAIR = 200.  # Lambert-stage residual (8 numbers, linearised noise): loose
OWN_ORBIT_M = 5e3
T_MIN_PERIOD = 2 * math.pi * math.sqrt(o.MIN_PERIGEE_M ** 3 / MU)


def _dot(a, b):
    return np.einsum('...i,...i->...', a, b)


def _unit(a):
    return a / np.linalg.norm(a, axis=-1, keepdims=True)


# ---------------------------------------------------------------- tracklet compression

def _frame(l, z):
    a = _unit(np.cross(z, l))
    return a, np.cross(l, a)


def compress(tr, m3):
    """Quadratic fit of (measured - reference orbit) in a smooth frame: exact enough because the reference already
    carries every higher-order term."""
    t, u, op = tr['t'], tr['u'], tr['obs_pos']
    sig = np.maximum(tr['sigma'], SIGMA_FLOOR)
    k = len(t) // 2
    tm = 0.5 * (t[0] + t[-1])
    half = max(0.5 * (t[-1] - t[0]), 1e-3)
    ld = m3['l_dot']
    starts = []
    for rho in (3e4, 1.5e5, 4e5, 8e5, 1.6e6, 4e6):
        vp = tr['obs_vel'][k] - np.dot(tr['obs_vel'][k], u[k]) * u[k] + rho * ld
        starts.append(np.r_[op[k] + rho * u[k], vp + np.dot(tr['obs_vel'][k], u[k]) * u[k]])
    x, c2, _ = o._fit_states_lm_batch(np.array(starts), t[k], t, op, u, tr['e1'], tr['e2'], sig, max_iter=25, lambda_floor=1e-7)
    rho = np.linalg.norm(x[:, :3] - op[k], axis=1)
    c2 = np.where((rho > 1e4) & (rho < 2e7), c2, c2 + 1e3)
    ref = x[int(np.argmin(c2))]

    tau = t - tm
    nodes = np.array([-.8, 0., .8]) * half
    fd = min(0.5, 0.1 * half)
    extra = np.r_[tm + nodes, tm + fd * np.array([-2, -1, 1, 2])]
    ts = np.r_[t, extra]
    obk = int(np.argmin(np.abs(t - tm)))
    ob_r, ob_v, _ = o.propagate_two_body(op[obk], tr['obs_vel'][obk], 0.0)
    oq = []
    for tt in extra:
        j = int(np.argmin(np.abs(t - tt)))
        r_, v_, _ = o.propagate_two_body(op[j], tr['obs_vel'][j], tt - t[j])
        oq.append(np.r_[r_[0], v_[0]])
    oq = np.array(oq)
    ops = np.vstack([op, oq[:, :3]])
    rr, _, _ = o.propagate_two_body(np.repeat(ref[None, :3], len(ts), 0), np.repeat(ref[None, 3:], len(ts), 0), ts - t[k])
    lr = _unit(rr - ops)
    n = len(t)
    z = np.cross(lr[n], lr[n + 2])
    if np.linalg.norm(z) < 1e-6:
        z = o._orthonormal_tangent_basis(lr[n + 1][None])[0][0]
    z = _unit(z)
    ea, eb = _frame(lr, z)
    d = np.stack([_dot(u, ea[:n]), _dot(u, eb[:n])], 1) / _dot(u, lr[:n])[:, None]
    q = tau / half
    X = np.stack([np.ones(n), q, q * q], 1)
    A = X / sig[:, None]
    if n < 3:
        A = np.vstack([A, [0, 0, 1e3]])
        d = np.vstack([d, [0, 0]])
        y = np.vstack([d[:n] / sig[:, None], [0, 0]])
    else:
        y = d / sig[:, None]
    C = np.linalg.inv(A.T @ A)
    coef = C @ (A.T @ y)
    chi2 = float(np.sum((y - A @ coef) ** 2))
    V = np.stack([np.ones(3), nodes / half, (nodes / half) ** 2], 1)
    dn = V @ coef
    W = np.linalg.inv(np.linalg.cholesky(V @ C @ V.T))

    def lm(j, tt):
        s = (tt - tm) / half
        dd = np.array([1, s, s * s]) @ coef
        return _unit(lr[j] + dd[0] * ea[j] + dd[1] * eb[j])
    l0 = lm(n + 1, tm)
    a2, a1, b1, b2 = (lm(n + 3 + q_, extra[3 + q_]) for q_ in range(4))
    l1 = (8 * (b1 - a1) - (b2 - a2)) / (12 * fd)
    l2 = (16 * (a1 + b1) - (a2 + b2) - 30 * l0) / (12 * fd ** 2)
    B = C[1:, 1:] / np.outer([half, half ** 2 / 2], [half, half ** 2 / 2])
    return dict(obs=tr['observer'], tm=tm, half=half, rm=oq[1, :3], vm=oq[1, 3:], l=l0, l1=l1, l2=l2, ea=ea[n + 1], eb=eb[n + 1],
                sig0=math.sqrt(C[0, 0]), B=B, nt=tm + nodes, no=oq[:3, :3], nl=lr[n:n + 3], nea=ea[n:n + 3], neb=eb[n:n + 3],
                nd=dn, W=W, chi2=chi2, dof=2 * n - 6)


def _compress_chunk(a):
    return [compress(*x) for x in a]


# ---------------------------------------------------------------- Lambert (Izzo), vectorised

def _tof(x, ll, M):
    E = x * x - 1
    z = np.sqrt(np.maximum(1 + ll * ll * E, 0))
    y = np.sqrt(np.abs(E))
    g = x * z - ll * E
    d = np.where(E < 0, M * math.pi + np.arccos(np.clip(g, -1, 1)), np.log(np.maximum(y * (z - ll * x) + g, 1e-300)))
    T = (x - ll * z - d / np.maximum(y, 1e-300)) / np.where(E == 0, 1e-300, E)
    near = np.abs(x - 1) < 0.02
    if M == 0 and near.any():
        xn, ln, zn = x[near], ll[near], z[near]
        eta = zn - ln * xn
        S = 0.5 * (1 - ln - xn * eta)
        term = np.ones_like(S)
        F = term.copy()
        for j in range(14):
            term = term * S * (3 + j) * (1 + j) / ((2.5 + j) * (1 + j))
            F = F + term
        T[near] = 0.5 * (eta ** 3 * 4 / 3 * F + 4 * ln * eta)
    return T


def lambert(r1, r2, tof, way, branch):
    """branch 0: zero rev; (M, side) encoded as 2M-1 / 2M for the low / high root. way = +1 short, -1 long."""
    M = (branch + 1) // 2
    R1, R2 = np.linalg.norm(r1, axis=-1), np.linalg.norm(r2, axis=-1)
    c = np.linalg.norm(r2 - r1, axis=-1)
    s = 0.5 * (R1 + R2 + c)
    ll = way * np.sqrt(np.clip(1 - c / s, 0, 1 - 1e-12))
    T = np.sqrt(2 * MU / s ** 3) * tof
    l2 = ll * ll
    if M == 0:
        T00 = np.arccos(ll) + ll * np.sqrt(1 - l2)
        T1 = 2 / 3 * (1 - ll ** 3)
        x = np.where(T >= T00, -(T - T00) / (T - T00 + 4),
                     np.where(T <= T1, 1 + 2.5 * T1 * (T1 - T) / (T * (1 - ll ** 5)), np.exp(math.log(2) * np.log(T / T00) / np.log(T1 / T00)) - 1))
    else:
        w = ((M + 1) * math.pi / (8 * T)) ** (2 / 3) if branch % 2 else (8 * T / (M * math.pi)) ** (2 / 3)
        x = (w - 1) / (w + 1)
    for _ in range(4 if M == 0 else 7):
        F = _tof(x, ll, M)
        y2 = np.maximum(1 - l2 * (1 - x * x), 1e-14)
        y = np.sqrt(y2)
        um = 1 - x * x
        um = np.where(np.abs(um) < 1e-9, 1e-9, um)
        l3 = ll ** 3
        d1 = (3 * F * x - 2 + 2 * l3 * x / y) / um
        d2 = (3 * F + 5 * x * d1 + 2 * (1 - l2) * l3 / (y * y2)) / um
        d3 = (7 * x * d2 + 8 * d1 - 6 * (1 - l2) * l3 * l2 * x / (y * y2 * y2)) / um
        f = F - T
        x = x - f * (d1 * d1 - f * d2 / 2) / (d1 * (d1 * d1 - f * d2) + d3 * f * f / 6)
        x = np.maximum(x, -.9999) if M == 0 else np.clip(x, -.9999, .9999)
    ok = np.abs(_tof(x, ll, M) - T) < 1e-5 * T
    g = np.sqrt(MU * s / 2)
    p = (R1 - R2) / c
    y = np.sqrt(np.maximum(1 - l2 + l2 * x * x, 0))
    vr1 = g * ((ll * y - x) - p * (ll * y + x)) / R1
    vr2 = -g * ((ll * y - x) + p * (ll * y + x)) / R2
    vt = g * np.sqrt(np.maximum(1 - p * p, 0)) * (y + ll * x)
    i1, i2 = r1 / R1[..., None], r2 / R2[..., None]
    h = way * _unit(np.cross(i1, i2))
    v1 = vr1[..., None] * i1 + (vt / R1)[..., None] * np.cross(h, i1)
    v2 = vr2[..., None] * i2 + (vt / R2)[..., None] * np.cross(h, i2)
    return v1, v2, ok


# ---------------------------------------------------------------- pair search

def stack(cs):
    S = {k: np.array([c[k] for c in cs]) for k in cs[0]}
    S['ao'] = -MU * S['rm'] / np.linalg.norm(S['rm'], axis=1)[:, None] ** 3
    return S


def _rate_res(S, i, rho, r, v, dt):
    """Whitened (rate, curvature) mismatch of state (r, v) with tracklet i, shape (..., 4)."""
    l, l1 = S['l'][i], S['l1'][i]
    dv = v - S['vm'][i]
    rd = _dot(dv, l)
    da = -MU * r / np.linalg.norm(r, axis=-1)[..., None] ** 3 - S['ao'][i]
    p1 = dv / rho[..., None] - l1
    p2 = (da - 2 * rd[..., None] * l1) / rho[..., None] - S['l2'][i]
    B = S['B'][i]
    s1 = np.sqrt(B[..., 0, 0] + 2 * (S['sig0'][i] / dt) ** 2)
    s2 = np.sqrt(B[..., 1, 1])  # rate and curvature are uncorrelated at mid-arc
    return np.stack([_dot(p1, S['ea'][i]) / s1, _dot(p1, S['eb'][i]) / s1, _dot(p2, S['ea'][i]) / s2, _dot(p2, S['eb'][i]) / s2], -1)


def _pair_res(S, i, j, q, way, br):
    ri, rj = np.exp(q[..., 0]), np.exp(q[..., 1])
    r1 = S['rm'][i] + ri[..., None] * S['l'][i]
    r2 = S['rm'][j] + rj[..., None] * S['l'][j]
    dt = S['tm'][j] - S['tm'][i]
    v1, v2, ok = lambert(r1, r2, dt, way, br)
    res = np.concatenate([_rate_res(S, i, ri, r1, v1, dt), _rate_res(S, j, rj, r2, v2, dt)], -1)
    # keep the search inside loosely physical orbits
    h2 = np.sum(np.cross(r1, v1) ** 2, -1)
    R1 = np.linalg.norm(r1, axis=-1)
    e = np.sqrt(np.maximum(1 + h2 / MU ** 2 * (_dot(v1, v1) - 2 * MU / R1), 0))
    peri = h2 / MU / (1 + e)
    bad = ~ok | ~np.isfinite(res).all(-1) | (peri < 5.8e6) | (np.minimum(R1, np.linalg.norm(r2, axis=-1)) < 6.3e6)
    return np.where(bad[..., None], 1e6, res), r1, v1


def _pair_chunk(a):
    """Best Lambert solutions of each pair: rows (i, j, way, branch, chi2, x at tm_i)."""
    S, I, J = a
    out = []
    G = len(RHO_GRID)
    lg = np.log(RHO_GRID)
    q0 = np.stack(np.meshgrid(lg, lg, indexing='ij'), -1).reshape(-1, 2)
    with np.errstate(all='ignore'):
        for way in (1., -1.):
            dt = S['tm'][J] - S['tm'][I]
            for br in range(2 * int(dt.max() / T_MIN_PERIOD) + 1):  # every revolution count that fits
                k = np.flatnonzero(dt > max((br + 1) // 2 * T_MIN_PERIOD, 1.0))
                if not len(k):
                    continue
                i, j = I[k], J[k]
                r, _, _ = _pair_res(S, np.repeat(i, G * G), np.repeat(j, G * G), np.tile(q0, (len(k), 1)), way, br)
                c = np.sum(np.minimum(np.abs(r), 1e6) ** 2, -1).reshape(len(k), G, G)
                pad = np.pad(c, ((0, 0), (1, 1), (1, 1)), constant_values=np.inf)
                mn = np.min([pad[:, 1 + a:G + 1 + a, 1 + b:G + 1 + b] for a in (-1, 0, 1) for b in (-1, 0, 1)], 0)
                c = np.where((c <= mn) & (c < 1e12), c, np.inf).reshape(len(k), -1)
                top = np.argsort(c, 1)[:, :3]
                a_, b_ = np.nonzero(np.isfinite(np.take_along_axis(c, top, 1)))
                if not len(a_):
                    continue
                i, j, q = i[a_], j[a_], q0[top[a_, b_]].copy()
                cur, r1, v1 = _pair_res(S, i, j, q, way, br)
                f = np.sum(cur ** 2, -1)
                lam = np.full(len(q), 1e-2)
                for it in range(14):
                    Jm = np.stack([(_pair_res(S, i, j, q + np.eye(2)[m] * 1e-5, way, br)[0] - cur) / 1e-5 for m in (0, 1)], -1)
                    H = np.einsum('nki,nkj->nij', Jm, Jm)
                    g_ = np.einsum('nki,nk->ni', Jm, cur)
                    D = H + (lam[:, None] * np.einsum('nii->ni', H))[:, :, None] * np.eye(2) + 1e-9 * np.eye(2)
                    det = D[:, 0, 0] * D[:, 1, 1] - D[:, 0, 1] ** 2
                    st = -np.stack([D[:, 1, 1] * g_[:, 0] - D[:, 0, 1] * g_[:, 1], D[:, 0, 0] * g_[:, 1] - D[:, 0, 1] * g_[:, 0]], -1) / det[:, None]
                    st = np.where(np.isfinite(st), np.clip(st, -.7, .7), 0)
                    qn = np.clip(q + st, math.log(50.), math.log(3e7))
                    new, rn, vn = _pair_res(S, i, j, qn, way, br)
                    fn = np.sum(new ** 2, -1)
                    up = fn < f
                    q, cur, r1, v1 = (np.where(up[:, None], n_, o_) for n_, o_ in ((qn, q), (new, cur), (rn, r1), (vn, v1)))
                    f = np.where(up, fn, f)
                    lam = np.where(up, lam * .2, lam * 8)
                    if it == 6:  # drop the hopeless ones half way
                        s = f < 1e5
                        i, j, q, cur, r1, v1, f, lam = (z[s] for z in (i, j, q, cur, r1, v1, f, lam))
                # one observer seeing "something" at range ~0 twice is its own orbit, not an object
                own = (S['obs'][i] == S['obs'][j]) & (np.exp(q).max(1) < OWN_ORBIT_M)
                s = (f < CHI2_PAIR) & ~own
                out.append(np.column_stack([i, j, np.full(len(i), way), np.full(len(i), br), f, r1, v1, q])[s])
    return np.vstack(out) if out else np.empty((0, 13))


# ---------------------------------------------------------------- 6-state fit on compressed nodes

def node_res(S, idx, x, tx, jac=True):
    """idx (N, m) tracklets, x (N, 6) at time tx (N). Whitened residual (N, 6m) and Jacobian."""
    N, m = idx.shape
    nt = S['nt'][idx]  # N m 3
    rep = np.repeat(np.arange(N), 3 * m)
    r, _, P = o.propagate_two_body(x[rep, :3], x[rep, 3:], (nt - tx[:, None, None]).ravel(), compute_stm=jac)
    d = r.reshape(N, m, 3, 3) - S['no'][idx]
    rho = np.maximum(np.linalg.norm(d, axis=-1), 1.0)
    l = d / rho[..., None]
    ea, eb, W, nd = S['nea'][idx], S['neb'][idx], S['W'][idx], S['nd'][idx]
    cz = _dot(l, S['nl'][idx])
    pa, pb = _dot(l, ea), _dot(l, eb)
    big = cz < 0.2
    cc = np.where(big, 0.2, cz)
    ra = np.einsum('nmab,nmb->nma', W, pa / cc - nd[..., 0])
    rb = np.einsum('nmab,nmb->nma', W, pb / cc - nd[..., 1])
    bad = big.any(-1)
    ra = np.where(bad[..., None], 1e5, ra)
    res = np.nan_to_num(np.concatenate([ra, rb], -1).reshape(N, 6 * m), nan=1e6, posinf=1e6, neginf=-1e6)
    if not jac:
        return res, None
    P = P[:, :3].reshape(N, m, 3, 3, 6)
    nl = S['nl'][idx]
    ga = (ea - (pa / cc)[..., None] * nl) / (cc * rho)[..., None]  # gradient of the gnomonic coordinate
    gb = (eb - (pb / cc)[..., None] * nl) / (cc * rho)[..., None]
    ga, gb = (g - _dot(g, l)[..., None] * l for g in (ga, gb))
    Ja = np.einsum('nmab,nmbi,nmbij->nmaj', W, ga, P)
    Jb = np.einsum('nmab,nmbi,nmbij->nmaj', W, gb, P)
    return res, np.nan_to_num(np.concatenate([Ja, Jb], 2).reshape(N, 6 * m, 6), nan=0., posinf=0., neginf=0.)


SC = np.array([1e5] * 3 + [1e2] * 3)
PRIOR = np.diag((SC / np.array([1e7] * 3 + [1e4] * 3)) ** 2)


def node_fit(S, idx, x, tx, iters=12):
    """Batched LM. Returns x, chi2, information matrix (scaled by SC)."""
    x = x.copy()
    res, J = node_res(S, idx, x, tx)
    f = np.sum(res ** 2, 1)
    lam = np.full(len(x), 1e-3)
    act = np.ones(len(x), bool)
    for _ in range(iters):
        k = np.flatnonzero(act)
        if not len(k):
            break
        Js = J[k] * SC
        H = np.einsum('nki,nkj->nij', Js, Js)
        g = np.einsum('nki,nk->ni', Js, res[k])
        D = H + np.einsum('n,nii,ij->nij', lam[k], H, np.eye(6)) + 1e-10 * np.eye(6)
        try:
            st = -np.linalg.solve(D, g[..., None])[..., 0] * SC
        except np.linalg.LinAlgError:
            st = -np.einsum('nij,nj->ni', np.linalg.pinv(D), g) * SC
        st = np.nan_to_num(st)
        st *= np.minimum(1, 1e6 / np.maximum(np.linalg.norm(st[:, :3], axis=1), 1))[:, None]
        st *= np.minimum(1, 1e3 / np.maximum(np.linalg.norm(st[:, 3:], axis=1), 1))[:, None]
        xn = x[k] + st
        rn, Jn = node_res(S, idx[k], xn, tx[k])
        fn = np.sum(rn ** 2, 1)
        up = fn < f[k]
        ku = k[up]
        done = up & (f[k] - fn < 1e-3) & (lam[k] < 1e-4)
        x[ku], res[ku], J[ku], f[ku] = xn[up], rn[up], Jn[up], fn[up]
        lam[k] = np.where(up, np.maximum(lam[k] * .1, 1e-12), lam[k] * 10)
        act[k] = ~done & (lam[k] < 1e8)
    Js = J * SC
    return x, f, np.einsum('nki,nkj->nij', Js, Js)


def perigee(x):
    return o.orbital_elements(x[:, :3], x[:, 3:])['perigee_m']


def _fit_chunk(a):
    S, idx, x, tx = a
    with np.errstate(all='ignore'):
        return node_fit(S, idx, x, tx)


def pmap(pool, f, S, arrs, size):
    n = len(arrs[0])
    if not n:
        return []
    return list(pool.map(f, [(S, *(a[k:k + size] for a in arrs)) for k in range(0, n, size)]))


def pair_stage(pool, S):
    """Every plausible two-tracklet orbit, one row per Lambert solution (columns as in _pair_chunk)."""
    order = np.argsort(S['tm'])
    a, b = np.triu_indices(len(order), 1)
    return np.vstack(pmap(pool, _pair_chunk, S, (order[a], order[b]), 400))


# ---------------------------------------------------------------- evidence, growth, selection

LOG_PRIOR_X = -math.log(1.5e21 * 5.6e12)  # LEO shell volume times velocity ball
LOG_2PI = math.log(2 * math.pi)
MARGIN = 5.0           # evidence needed above the chance of picking one of n tracklets


def chi2_max(dof):
    return dof + 5 * np.sqrt(2 * dof) + 8


def log_background(S):
    """log density of each tracklet's whitened nodes when its object is unknown: the orbit prior integrated over
    range and range rate, so groups and singles are judged by one and the same prior."""
    n = len(S['tm'])
    rho = np.geomspace(1e2, 2e7, 160)
    rd = np.linspace(-1.5e4, 1.5e4, 241)
    cell = np.log(rho[1] / rho[0]) * (rd[1] - rd[0])
    out = np.empty(n)
    for i in range(n):
        r = S['rm'][i] + rho[:, None] * S['l'][i]
        R = np.linalg.norm(r, axis=1)
        v = (S['vm'][i] + rho[:, None] * S['l1'][i])[:, None] + rd[:, None] * S['l'][i]
        h2 = np.sum(np.cross(r[:, None], v) ** 2, -1)
        v2 = _dot(v, v)
        e = np.sqrt(np.maximum(1 + h2 / MU ** 2 * (v2 - 2 * MU / R[:, None]), 0))
        ok = (h2 / MU / (1 + e) > o.MIN_PERIGEE_M) & (v2 < 1.21e8) & (R[:, None] < 8.5e6)
        da = -MU * r / R[:, None] ** 3 - S['ao'][i]
        p2 = (da[:, None] - 2 * rd[:, None] * S['l1'][i]) / rho[:, None, None] - S['l2'][i]
        var = S['B'][i, 1, 1] + (0.5 * (rd[1] - rd[0]) * 2 * np.linalg.norm(S['l1'][i]) / rho[:, None]) ** 2  # grid step
        lg = -(_dot(p2, S['ea'][i]) ** 2 + _dot(p2, S['eb'][i]) ** 2) / (2 * var) - np.log(2 * math.pi * var)
        w = np.where(ok, lg + 5 * np.log(rho)[:, None], -np.inf)
        top = w.max()
        out[i] = LOG_PRIOR_X + (top + math.log(np.sum(np.exp(w - top)) * cell) if np.isfinite(top) else 5 * math.log(1e6) + 20)
    V = np.abs(np.linalg.det(np.array([[1, -.8, .64], [1, 0, 0], [1, .8, .64]])))
    jac = math.log(V) + np.log(S['half'] ** 3 / 2) + np.linalg.slogdet(S['W'])[1]
    return out - 2 * jac


def evidence(S, idx, chi2, H):
    """log Bayes factor: one common orbit against unrelated tracklets, minus the choice penalty."""
    m = idx.shape[1]
    ld = np.linalg.slogdet(H + PRIOR)[1] - 2 * np.sum(np.log(SC))
    e = LOG_PRIOR_X + 3 * LOG_2PI - ld / 2 - chi2 / 2 - 3 * m * LOG_2PI - np.sum(S['bg'][idx], 1)
    return e - (m - 1) * math.log(len(S['tm']))


def _grow_chunk(a):
    """Best next tracklets of each hypothesis: rows (hypothesis row, tracklet, gain)."""
    S, idx, x, tx, H, row = a
    n, N = len(S['tm']), len(idx)
    out = []
    with np.errstate(all='ignore'):
        cov = np.linalg.pinv(H + PRIOR, hermitian=True) * np.outer(SC, SC)
        for h in range(N):
            free = np.setdiff1d(np.arange(n), idx[h])
            u = len(free)
            r, J = node_res(S, free[:, None], np.repeat(x[h:h + 1], u, 0), np.full(u, tx[h]))
            C = np.eye(6) + J @ cov[h] @ np.swapaxes(J, 1, 2)
            C = C + 1e-12 * np.einsum('nii->n', C)[:, None, None] * np.eye(6)
            d2 = _dot(r, np.linalg.solve(C, r[..., None])[..., 0])
            gain = -d2 / 2 - np.linalg.slogdet(C)[1] / 2 - 3 * LOG_2PI - S['bg'][free] - math.log(n)
            k = np.flatnonzero((d2 < 80) & (gain > -15))
            k = k[np.argsort(-gain[k])][:4]
            out += [(row[h], free[q], gain[q]) for q in k]
    return np.array(out).reshape(-1, 3)


def hypotheses(pool, S, rows, log=None):
    """All accepted groups: list of (evidence, index tuple, x, tx, chi2)."""
    idx, x, tx = rows[:, :2].astype(int), rows[:, 5:11], S['tm'][rows[:, 0].astype(int)]
    done, seen = [], set()
    while len(idx):
        parts = pmap(pool, _fit_chunk, S, (idx, x, tx), 60)
        x, f, H = (np.concatenate(z) for z in zip(*parts))
        m = idx.shape[1]
        ev = evidence(S, idx, f, H)
        ok = (f < chi2_max(max(6 * m - 6, 1))) & (perigee(x) > o.MIN_PERIGEE_M) & np.isfinite(ev)
        keep = []
        for k in np.argsort(-np.where(ok, ev, -np.inf)):
            key = tuple(sorted(idx[k]))
            if ok[k] and key not in seen:
                seen.add(key)
                keep.append(k)
        if log is not None:
            log.append((m, len(idx), len(keep)))
        if not keep:
            break
        idx, x, tx, f, H, ev = (z[keep] for z in (idx, x, tx, f, H, ev))
        done += [(ev[k], tuple(sorted(idx[k].tolist())), x[k], tx[k], f[k]) for k in range(len(idx))]
        g = pmap(pool, _grow_chunk, S, (idx, x, tx, H, np.arange(len(idx))), 12)
        g = np.vstack(g) if g else np.empty((0, 3))
        new, use = [], set()
        for h, j, _ in g[np.argsort(-g[:, 2])]:
            key = tuple(sorted([*idx[int(h)], int(j)]))
            if key not in use and key not in seen:
                use.add(key)
                new.append((int(h), int(j)))
        if not new:
            break
        h, j = np.array(new).T
        idx, x, tx = np.column_stack([idx[h], j]), x[h], tx[h]
    return done


def select(hyps, n):
    """Disjoint groups with the largest total evidence: greedy, then one-for-many exchanges."""
    hyps = sorted((h for h in hyps if h[0] > MARGIN), key=lambda h: -h[0])
    chosen = []
    for _ in range(4):
        changed = False
        for h in hyps:
            if any(h is c for c in chosen):
                continue
            clash = [c for c in chosen if set(c[1]) & set(h[1])]
            if h[0] > sum(c[0] for c in clash) + 1e-9:
                chosen = [c for c in chosen if not any(c is q for q in clash)] + [h]
                changed = True
        if not changed:
            break
    return chosen


def _final(a):
    trs, x, tx = a
    return o._fit_joint_tracklets(trs, list(range(len(trs))), x, tx, max_iter=60, lambda_floor=1e-12)


def associate(tracklets, m3_results, debug=None):
    n = len(tracklets)
    with ProcessPoolExecutor(WORKERS) as pool:
        items = list(zip(tracklets, m3_results))
        cs = [c for ch in pool.map(_compress_chunk, [items[k:k + 10] for k in range(0, n, 10)]) for c in ch]
        S = stack(cs)
        S['bg'] = log_background(S)
        rows = pair_stage(pool, S)
        log = []
        hyps = hypotheses(pool, S, rows, log)
        chosen = select(hyps, n)
        fits = list(pool.map(_final, [([tracklets[i] for i in c[1]], c[2], float(c[3])) for c in chosen]))
    if debug is not None:
        debug.update(S=S, rows=rows, hyps=hyps, chosen=chosen, fits=fits, log=log)
    groups, used = [], set()
    for c, fit in zip(chosen, fits):
        if fit is not None:
            groups.append(dict(tracklet_indices=list(c[1]), fit=fit, provisional=len(c[1]) == 2))
            used |= set(c[1])
    for i in range(n):
        if i not in used:
            m = m3_results[i]
            c0 = m['candidates'][0] if m['candidates'] else None
            groups.append(dict(tracklet_indices=[i], fit=c0 and dict(
                t_epoch=m['t_ref'], state=c0['state'], cov=c0['cov'], chi2=c0['chi2'],
                dof=max(1, 2 * len(tracklets[i]['t']) - 6), is_hyperbolic=c0['is_hyperbolic'])))
    return groups
