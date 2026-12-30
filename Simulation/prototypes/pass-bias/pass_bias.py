"""THROW-AWAY prototype (V3-P2): an unknown small rotation common to each pass, integrated out in M4 and M5. Patched in at import; no production file changes.

One tracklet = one pass. Its residuals e (2m, already divided by the independent sigma) have the covariance 1 + c^2 B B', B = d(e)/d(rotation), c = the common
error (rad, per axis, normal). With c B = U s V', the whitened residuals are e - U f U'e, f = 1 - 1/sqrt(1 + s^2). The same factor goes on the
Jacobians. All sums of squares, degrees of freedom, limits and evidences of M4 then stay as they are. To first order this equals solving for the three angles.
The determinant of the covariance is the same for "one object" and "different objects", so it cancels.

The size the method assumes comes from the environment variable BASTION_PASS_ARCSEC, because worker processes import this module again.
BASTION_DRIFT_ARCSEC: also an unknown linear change of that rotation from the start to the end of the pass, three more angles of this size. Default 0.
BASTION_SPAN_S: M4 searches pairs only within this time (s), to keep long runs short; later passes join through the ones between. Default: no limit, as M4 now.
BASTION_THIN=1: M2 (Python engine) thins without losing information, see thin().
"""
import os
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from od import fit, m2, m4, m5, native, orbit  # noqa: E402

COMMON = float(os.environ.get('BASTION_PASS_ARCSEC', '0'))*orbit.ARCSEC
DRIFT = float(os.environ.get('BASTION_DRIFT_ARCSEC', '0'))*orbit.ARCSEC
SPAN = float(os.environ.get('BASTION_SPAN_S', 'inf'))


def factor(t, u, e1, e2, sigma):
    """U (2m, 6), f (6,) of one pass; the rows are all of e1, then all of e2."""
    B = np.concatenate([np.cross(u, e1), np.cross(u, e2)])/np.r_[sigma, sigma][:, None]; x = (t - t[0])/max(t[-1] - t[0], 1e-3) - .5
    U, s, _ = np.linalg.svd(np.concatenate([COMMON*B, DRIFT*np.r_[x, x][:, None]*B], 1), full_matrices=False); return U, 1 - 1/np.sqrt(1 + s**2)


arc_residuals, track_init, pack_init = m4.arc_residuals, m4.Track.__init__, m4.Pack.__init__
residuals, final_orbit, search = fit.residuals, m5._orbit, m4._search
M5 = []         # factors of the passes that M5 is fitting now


def _track(self, tracklet, t_ref):
    track_init(self, tracklet, t_ref); self.U, self.f = factor(self.dt, self.u, self.b1, self.b2, self.sig)


def _arc_residuals(T, th):
    e, J = arc_residuals(T, th); Uf = T.U*T.f
    return e - (e @ T.U) @ Uf.T, J - np.einsum('ma,kac->kmc', Uf, np.einsum('ma,kmc->kac', T.U, J))


def _pack(self, tracks):
    pack_init(self, tracks); n, m = self.w.shape; self.U, self.f = np.zeros((n, 2*m, 6)), np.zeros((n, 6))
    for i, T in enumerate(tracks):
        k = len(T.dt); q = len(T.f); self.f[i, :q] = T.f; self.U[i, :k, :q], self.U[i, m:m + k, :q] = T.U[:k], T.U[k:]


def _batch_arc(P, i, r, v):
    """m4.batch_arc with whitened residuals."""
    dt = P.dt[i]; f, g, u, r2 = m4.series(r, v, dt)
    d = f[..., None]*r[:, None] + g[..., None]*v[:, None] - P.pos[i]; n = np.maximum(np.sqrt(np.einsum('kmi,kmi->km', d, d)), 1e-3); los = d/n[..., None]
    b1, b2, w = P.b1[i], P.b2[i], P.w[i]; behind = np.einsum('kmi,kmi->km', los, P.u[i]) <= 0; G = m4.gravity_gradient(r, u, r2); ws = (w/n)[..., None]; e, J = [], []
    for b in (b1, b2):
        c = m4.push_out(np.einsum('kmi,kmi->km', los, b), behind); a = (b - c[..., None]*los)*ws; aG = a @ G
        e.append(c*w); J.append(np.concatenate([a + 0.5*dt[..., None]**2*aG, dt[..., None]*a + dt[..., None]**3/6*aG], 2))
    e, J = np.concatenate(e, 1), np.concatenate(J, 1); U, q = P.U[i], P.f[i]; Ue, UJ = np.einsum('kma,km->ka', U, e), np.swapaxes(U, 1, 2) @ J
    # with W = 1 - U f U': W'W = 1 - U (2f - f^2) U', so chi2, H and g need no whitened copy
    q = 2*q - q*q; qJ = q[..., None]*UJ
    return np.sum(e*e, 1) - np.sum(q*Ue*Ue, 1), np.swapaxes(J, 1, 2) @ J - np.swapaxes(UJ, 1, 2) @ qJ, np.einsum('kma,km->ka', J, e) - np.einsum('kca,kc->ka', qJ, Ue)


def _residuals(x, epoch, s, jacobian=True):
    chi2, res, jac = residuals(x, epoch, s, jacobian)
    if M5:
        a = 0
        for U, f in M5:
            m = len(U)//2; k = np.r_[a:a + 2*m:2, a + 1:a + 2*m:2]; a += 2*m; Uf = U*f
            res[:, k] -= (res[:, k] @ U) @ Uf.T
            if jacobian:
                jac[:, k] -= np.einsum('ma,kac->kmc', Uf, np.einsum('ma,kmc->kac', U, jac[:, k]))
        chi2 = np.where(chi2 < 1e29, np.sum(res*res, 1), chi2)
    return chi2, res, jac


def _search(args):
    i, js, rate, rcov = args; t = m4.PACK['P'].t
    return search((i, js[np.abs(t[js] - t[i]) <= SPAN], rate, rcov))


def _final_orbit(members, start, epoch):
    M5[:] = [factor(x.t, x.u, *orbit.tangent_basis(x.u), x.sigma) for x in members]
    try:
        return final_orbit(members, start, epoch)
    finally:
        M5.clear()


def thin(t, u, sigma, bent=False):
    """m2._thin takes the middle of a parabola through each bin, which has 9/4 of the variance of the mean: 56 % of the information is lost.
    Here: the mean of the bin, corrected with the curvature of the three bins around it, which adds under 1 % of variance."""
    if len(t) <= 4*m2.MAX_SAMPLES:
        return thin_now(t, u, sigma, bent)
    out, bins = [], np.array_split(np.arange(len(t)), m2.MAX_SAMPLES)
    for k, i in enumerate(bins):
        w = np.concatenate(bins[max(0, min(k - 1, len(bins) - 3)):][:3]); mid = t[i].mean(); c = u[i].mean(0); c /= np.linalg.norm(c); e1, e2 = (e[0] for e in orbit.tangent_basis(c[None]))
        size = np.abs(t[w] - mid).max(); x = (t[w] - mid)/size; a = np.polyfit(x, np.column_stack([u[w] @ e1, u[w] @ e2]), 3)[1]/size**2
        d = u[i].mean(0); xy = np.array([d @ e1, d @ e2]) - a*np.mean((t[i] - mid)**2); v = c + xy[0]*e1 + xy[1]*e2; out.append((mid, v/np.linalg.norm(v), np.sqrt(np.mean(sigma[i]**2)/len(i))))
    return tuple(map(np.array, zip(*out)))


thin_now = m2._thin
if os.environ.get('BASTION_THIN') == '1':
    m2._thin = thin; native.link = lambda *x, **k: m2.link(*x, **k)[0]        # the C++ core has its own thinning; its M3 can still be used
if COMMON > 0:
    m4.Track.__init__, m4.Pack.__init__, m4.arc_residuals, m4.batch_arc = _track, _pack, _arc_residuals, _batch_arc
    fit.residuals, m5._orbit = _residuals, _final_orbit
if np.isfinite(SPAN):
    m4._search = _search
