"""THROW-AWAY prototype (#159): the run of long-lookback/run.py with a pointing error common to each pass and a drift inside it.

    python -B bias.py <world.npz> <cameras> <out folder> --common 8 --drift 1 --model pass --pool 24 --every 2 --late 3 --workers 1 [--hours 24]
    python -B bias.py <world.npz> <cameras> <out folder> --common 8 --drift 1 --model pass --check [--hours 6]     (code test, no run)
--common: arcsec per axis, one small rotation per pass. --drift: arcsec per axis, linear change of that rotation from the start to the end of the pass.
--model none: the update as it is (10 arcsec independent noise only). --model pass: three unknown angles per pass for the common error and three for the
drift, with the TRUE sizes as prior, integrated out by whitening the residuals of the pass (the method of pass-bias, PR 154). Other options: catalogue.py.
"""
import argparse
import dataclasses
import inspect
from pathlib import Path
import sys
import textwrap

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1]), str(HERE), str(HERE.parent/'rolling-catalogue'), str(HERE.parent/'long-lookback')]
import numpy as np  # noqa: E402
import catalogue as base  # noqa: E402  (installs J2 first; the patches below go on top of it)
import lookback  # noqa: E402
import run as longrun  # noqa: E402
from od import m4, orbit  # noqa: E402

COMMON = DRIFT = 0.                      # rad, what the method assumes; 0: nothing is patched
TRUE = [0., 0.]                          # rad, what the measurements carry


def factor(t, u, e1, e2, sigma):
    """U (2m, 6), f (6,) of one pass, rows all of e1 then all of e2: W = 1 - U f U' whitens residual/sigma."""
    B = np.concatenate([np.cross(u, e1), np.cross(u, e2)])/np.r_[sigma, sigma][:, None]; x = (t - t[0])/max(t[-1] - t[0], 1e-3) - .5
    U, s, _ = np.linalg.svd(np.concatenate([COMMON*B, DRIFT*np.r_[x, x][:, None]*B], 1), full_matrices=False); return U, 1 - 1/np.sqrt(1 + s**2)


def of_pass(p):
    """factor() of a catalogue Pass, rows as Pass.rest orders them (e1, e2 of each sample in turn)."""
    if not hasattr(p, 'W'):
        n = len(p.x.t); U, f = factor(p.x.t, p.x.u, p.E[:, 0], p.E[:, 1], p.x.sigma); p.W = U[np.arange(2*n).reshape(2, n).T.ravel()], f
    return p.W


def whiten_pass(p, y, H):
    U, f = of_pass(p); Uf = U*f; return y - Uf @ (U.T @ y), None if H is None else H - Uf @ (U.T @ H)


def whiten_group(group, y, H):
    """The same for the rows of several passes, one after the other (catalogue.refit)."""
    a = 0
    for p in group:
        k = slice(a, a + 2*len(p.x.t)); y[k], H[k] = whiten_pass(p, y[k], H[k]); a = k.stop
    return y, H


def patch(owner, name, old, new, space):
    """Replace one piece of the source of owner.name; `space` are its globals."""
    text = textwrap.dedent(inspect.getsource(getattr(owner, name)))
    if text.count(old) != 1:
        raise RuntimeError(f'{name} has changed; this prototype no longer fits')
    out = {}; exec(compile(text.replace(old, new), f'<bias {name}>', 'exec'), space, out); setattr(owner, name, out[name])


def install_model(common, drift):
    """Every place that weighs a pass: match gate, update, refit of the catalogue; gate, pair search and joint fit of the lookback."""
    global COMMON, DRIFT
    COMMON, DRIFT = common, drift; extra = common**2 + (drift/2)**2
    base.EXTRA = lookback.EXTRA = extra; base.whiten = whiten_group
    patch(base.Catalogue, 'add', '(p.sigma**2 + 1e-10)', '(p.sigma**2 + 1e-10 + EXTRA)', vars(base))
    patch(base, 'refit', '; A = H.T @ H', '; y, H = whiten(groups[k], y, H); A = H.T @ H', vars(base))
    patch(lookback.Lookback, '_grow_some', 'S[:, 0, 0] += 1e-10; S[:, 1, 1] += 1e-10;', 'S[:, 0, 0] += 1e-10 + EXTRA; S[:, 1, 1] += 1e-10 + EXTRA;', vars(lookback))
    rest = base.Pass.rest
    base.Pass.rest = lambda p, x, jacobian=True: whiten_pass(p, *rest(p, x, jacobian))
    arc_residuals, track_init, pack_init = m4.arc_residuals, m4.Track.__init__, m4.Pack.__init__

    def track(self, tracklet, t_ref):
        track_init(self, tracklet, t_ref); self.U, self.f = factor(self.dt, self.u, self.b1, self.b2, self.sig)

    def arc(T, th):
        e, J = arc_residuals(T, th); Uf = T.U*T.f
        return e - (e @ T.U) @ Uf.T, J - np.einsum('ma,kac->kmc', Uf, np.einsum('ma,kmc->kac', T.U, J))

    def pack(self, tracks):
        pack_init(self, tracks); n, m = self.w.shape; self.U, self.f = np.zeros((n, 2*m, 6)), np.zeros((n, 6))
        for i, T in enumerate(tracks):
            k = len(T.dt); q = len(T.f); self.f[i, :q] = T.f; self.U[i, :k, :q], self.U[i, m:m + k, :q] = T.U[:k], T.U[k:]

    def batch(P, i, r, v):
        """m4.batch_arc with J2 (as j2.install) and whitened residuals."""
        dt = P.dt[i]; f, g, u, r2 = m4.series(r, v, dt)
        d = f[..., None]*r[:, None] + g[..., None]*v[:, None] + m4._arc_shift(r, v, dt) - P.pos[i]; n = np.maximum(np.sqrt(np.einsum('kmi,kmi->km', d, d)), 1e-3); los = d/n[..., None]
        b1, b2, w = P.b1[i], P.b2[i], P.w[i]; behind = np.einsum('kmi,kmi->km', los, P.u[i]) <= 0; G = m4.gravity_gradient(r, u, r2); ws = (w/n)[..., None]; e, J = [], []
        for b in (b1, b2):
            c = m4.push_out(np.einsum('kmi,kmi->km', los, b), behind); a = (b - c[..., None]*los)*ws; aG = a @ G
            e.append(c*w); J.append(np.concatenate([a + 0.5*dt[..., None]**2*aG, dt[..., None]*a + dt[..., None]**3/6*aG], 2))
        e, J = np.concatenate(e, 1), np.concatenate(J, 1); U, q = P.U[i], P.f[i]; Ue, UJ = np.einsum('kma,km->ka', U, e), np.swapaxes(U, 1, 2) @ J
        q = 2*q - q*q; qJ = q[..., None]*UJ                     # W'W = 1 - U (2f - f^2) U'
        return np.sum(e*e, 1) - np.sum(q*Ue*Ue, 1), np.swapaxes(J, 1, 2) @ J - np.swapaxes(UJ, 1, 2) @ qJ, np.einsum('kma,km->ka', J, e) - np.einsum('kca,kc->ka', qJ, Ue)

    m4.Track.__init__, m4.Pack.__init__, m4.arc_residuals, m4.batch_arc = track, pack, arc, batch


def install_screen(common, drift, carried):
    """The pair screen of the search (m4._solve) gets the error sizes, in BOTH versions of the update. It tests whether the orbit of a cell of pass i
    points at pass j within `sp` and has its angular rate within rcov. carried: the cells and rcov already hold the errors (model pass, whitened fits),
    so only the direction of pass j is widened here; otherwise the direction and the drift in the rate of both passes. No error: unchanged."""
    m4.SCREEN_SP = float(np.sqrt(1e-10 + (1 if carried else 2)*common**2))
    patch(m4, '_solve', 'sp = 1e-5 ', 'sp = SCREEN_SP ', vars(m4))
    if drift and not carried:
        solve = m4._solve

        def with_drift(T, P, C, L, r, v, A, B, k, j, rate, rcov):
            span = P.dt.max(1) - P.dt.min(1); own = max(float(np.ptp(T.dt)), 1.)
            return solve(T, P, C, L, r, v, A, B, k, j, rate, rcov + (drift**2*(1/np.maximum(span, 1.)**2 + 1/own**2))[:, None, None]*np.eye(2))

        m4._solve = with_drift


def add_error(x, who, seed):
    """Rotate the directions of every pass: common part and linear drift. The same normal numbers for every size, so the grid is paired."""
    out = []
    for p, w in zip(x, who):
        n = np.random.default_rng([seed, 9, int(p.observer), int(p.t_start), int(w)]).standard_normal((2, 3)); frac = (p.t - p.t[0])/max(p.t[-1] - p.t[0], 1e-3) - .5
        u = p.u + np.cross(TRUE[0]*n[0] + TRUE[1]*frac[:, None]*n[1], p.u); out.append(dataclasses.replace(p, u=u/np.linalg.norm(u, axis=1, keepdims=True)))
    return out


measure = base.measure


def measure_with_error(z, chosen, seconds, seed):
    x, who = measure(z, chosen, seconds, seed); return add_error(x, who, seed), who


def check(a, hours):
    """chi2 per degree of freedom of every pass at the TRUE state (no fit): near 1 if the assumed errors are the real ones."""
    with np.load(a.world) as f:
        z = {k: f[k] for k in ('t', 'camera', 'who', 'ra', 'dec', 'cameras', 'truth')}
    chosen = np.sort(np.random.default_rng([7, 0]).permutation(z['cameras'].shape[1])[:a.cameras]); x, who = measure_with_error(z, chosen, round(hours*3600), 42)
    passes = [base.Pass(p) for p in x]; chi, track = [], []
    for p, w in zip(passes, who):
        node = round(p.t/60); s = z['truth'][node, w]; r, v, _ = orbit.propagate(s[:3], s[3:], p.t - 60*node); y, _ = p.rest(np.r_[r[0], v[0]], False); chi.append(y @ y/len(y))
        T = m4.Track(p.x, p.t); tr = m4.Pack([T]); c = m4.batch_arc(tr, np.array([0]), r, v)[0]; track.append(c[0]/len(y))
    print(f'CHECK {len(passes)} passes; chi2/dof at truth: catalogue median {np.median(chi):.2f} mean {np.mean(chi):.2f}; search (m4) median {np.median(track):.2f}')
    # the refit and the update of the catalogue, with the passes grouped by the truth: orbit of all but the last pass, then update with the last
    groups = [[passes[i] for i in np.flatnonzero(who == w)] for w in np.unique(who) if (who == w).sum() >= 4]; names = [w for w in np.unique(who) if (who == w).sum() >= 4]
    if not groups:
        return print('CHECK no object with 4 passes')
    before = [g[:-1] for g in groups]; ratio, taken, inside = [], [], []
    for g, w, last in zip(before, names, [g[-1] for g in groups]):
        node = int(np.ceil(g[-1].x.t[-1]/60)); s = z['truth'][node, w]; X, P, q = base.refit(s[None], 60.*node, [g])
        if not np.isfinite(q[0]):
            continue
        ratio.append(q[0]/(2*sum(len(p.x.t) for p in g) - 6)); X, P = base.move(X, P, last.t - 60*node); out = base.update(X[0], P[0], last); taken.append(out is not None and out[2] < base.bound(2*len(last.x.t)))
        if taken[-1]:
            end = round(last.t/60); Y, Q = base.move(out[0][None], out[1][None], 60*end - last.t); inside.append(np.linalg.norm(Y[0, :3] - z['truth'][end, w, :3]) <= base.radius95(Q[:, :3, :3])[0])
    print(f'CHECK {len(groups)} objects with 4+ passes: refit chi2/dof median {np.median(ratio):.2f}; update with the last pass accepted {sum(taken)}/{len(taken)}; truth inside 95 % after it {sum(inside)}/{len(inside)}')


def main():
    q = argparse.ArgumentParser(add_help=False); q.add_argument('--common', type=float, default=0.); q.add_argument('--drift', type=float, default=0.); q.add_argument('--model', choices=('none', 'pass'), default='none'); q.add_argument('--check', action='store_true')
    a, rest = q.parse_known_args(); TRUE[:] = a.common*orbit.ARCSEC, a.drift*orbit.ARCSEC; base.measure = measure_with_error
    if a.model == 'pass' and any(TRUE):
        install_model(*TRUE)
    if any(TRUE):
        install_screen(*TRUE, carried=a.model == 'pass')
    print(f'error common {a.common:g} drift {a.drift:g} arcsec, model {a.model}', flush=True)
    if a.check:
        r = argparse.ArgumentParser(); r.add_argument('world'); r.add_argument('cameras', type=int); r.add_argument('out'); r.add_argument('--hours', type=float, default=6.); b = r.parse_args(rest); return check(b, b.hours)
    sys.argv[1:] = rest; base.Catalogue = longrun.LongCatalogue; base.main()


if __name__ == '__main__':
    main()
