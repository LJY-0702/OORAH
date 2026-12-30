"""THROW-AWAY prototype (V3-P1, #130): a catalogue that is never finished. Every pass is first compared with the known orbits.

    python -B catalogue.py <world.npz of world.py> <cameras> <out folder> [--draw 0] [--hours 24] [--pool 6] [--every 0.5] [--late 2] [--workers 4]
Pass fits one known orbit: update it (method A: filter; method B: refit of the last 12 h, once an hour). No fit: it waits in the pool; every
`every` hours (`late` hours after the first two) the production M3, M4 look for new objects in the pool (passes of the last `pool` hours). A new object needs 3 passes: provisional; 4: confirmed.
The method reads directions, times and camera states only. Truth (`who`, `truth`) is used after the decision, to score.
Assumed: 10 arcsec independent noise per image at 10 images/s, no error common to a pass, M1 and M2 perfect (a pass is one tracklet of one object),
camera positions exact, same force (point mass + J2) in the world and in the method.
"""
import argparse
import json
import math
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1]), str(HERE)]
import numpy as np  # noqa: E402
import j2  # noqa: E402
j2.install()                                                    # the workers of M4 import this file again, so they are patched too
from od import data, m3, m4, m5, orbit  # noqa: E402

NOISE, FPS, MOST = 10., 10, 40                                  # arcsec per image, images per second, samples kept per pass
SCALE = np.r_[np.full(3, 1e3), np.full(3, 1.)]
STEP = np.r_[np.full(3, 10.), np.full(3, .01)]
SNAP, GRID, WINDOW = 300, 60., 12*3600.
CONFIRMED = 4


def bound(dof, z=4.5):
    """Upper limit of chi2, about `z` sigma (Wilson-Hilferty)."""
    return dof*(1 - 2/(9*dof) + z*math.sqrt(2/(9*dof)))**3


def radius95(P):
    """Radius of the sphere around the estimate with 95 % of a normal distribution of covariance P (n, 3, 3)."""
    w = np.maximum(np.linalg.eigvalsh(P), 1e-12); k = w.sum(-1)**2/(w*w).sum(-1)
    return np.sqrt(w.sum(-1)*(1 - 2/(9*k) + 1.645*np.sqrt(2/(9*k)))**3)


def measure(z, chosen, seconds, seed):
    """Tracklets of the chosen cameras in order of their end, and the true object of each (for the score only)."""
    ok = np.isin(z['camera'], chosen) & (z['t'] < seconds); t, cam, who = z['t'][ok], z['camera'][ok], z['who'][ok]; u = orbit.direction(z['ra'][ok], z['dec'][ok])
    order = np.lexsort((t, who, cam)); new = np.r_[True, (np.diff(cam[order]) != 0) | (np.diff(who[order]) != 0) | data.new_pass(np.diff(t[order]))]
    states = data.ObserverStates(10., z['cameras']); found = []
    for i in np.split(order, np.flatnonzero(new)[1:]):
        if len(i) < 3:
            continue
        n = len(i)*FPS; k = i[np.unique(np.round(np.linspace(0, len(i) - 1, min(len(i), MOST))).astype(int))]; c = int(cam[k[0]])
        rng = np.random.default_rng([seed, c, int(t[k[0]]), int(who[k[0]])]); s = NOISE*orbit.ARCSEC/math.sqrt(n/len(k)); a, b = orbit.tangent_basis(u[k]); e = rng.normal(0, s, (2, len(k), 1))
        x = u[k] + e[0]*a + e[1]*b; x /= np.linalg.norm(x, axis=1, keepdims=True); pos, vel = states.at(t[k], np.full(len(k), c))
        found.append((data.Tracklet(c, n, t[k[0]], t[k[-1]], t[k], x, np.full(len(k), s), pos, vel, c, np.zeros(len(k))), int(who[k[0]])))
    found.sort(key=lambda y: (y[0].t_end, y[0].observer, y[0].t_start)); return [y[0] for y in found], np.array([y[1] for y in found])


def move(X, P, dt):
    """States (K, 6) and covariances after dt seconds; partial derivatives by differences, J2 included."""
    K = len(X)
    if not K or dt == 0:
        return X, P
    Y = np.repeat(X[:, None], 13, 1); Y[:, 1:7] += np.diag(STEP); Y[:, 7:] -= np.diag(STEP); r, v, _ = orbit.propagate(Y.reshape(-1, 6)[:, :3], Y.reshape(-1, 6)[:, 3:], dt)
    Y = np.concatenate([r, v], 1).reshape(K, 13, 6); F = np.swapaxes((Y[:, 1:7] - Y[:, 7:])/(2*STEP[:, None]), 1, 2); P = F @ P @ np.swapaxes(F, 1, 2)
    return Y[:, 0], .5*(P + np.swapaxes(P, 1, 2))


class Pass:
    def __init__(self, x):
        self.x, self.t, k = x, float(x.t[len(x.t)//2]), len(x.t)//2; self.o, self.u, self.sigma = x.pos[k], x.u[k], x.sigma[k]; a, b = orbit.tangent_basis(x.u); self.E = np.stack([a, b], 1)

    def rest(self, x, jacobian=True):
        """Residual / sigma of state x at self.t, and its partial derivatives."""
        n = len(self.x.t); r, _, phi = orbit.propagate(np.repeat(x[None, :3], n, 0), np.repeat(x[None, 3:], n, 0), self.x.t - self.t, stm=jacobian)
        d = r - self.x.pos; rho = np.linalg.norm(d, axis=1); y = -np.einsum('nki,ni->nk', self.E, d/rho[:, None])/self.x.sigma[:, None]
        return y.ravel(), (self.E @ phi[:, :3]/(rho*self.x.sigma)[:, None, None]).reshape(-1, 6) if jacobian else None


def update(x0, P, p):
    """Iterated Kalman update of one orbit with one pass: state, covariance, chi2, log determinant."""
    x = x0; Q = P/np.outer(SCALE, SCALE)
    for _ in range(8):
        y, H = p.rest(x); H = H*SCALE; S = H @ Q @ H.T + np.eye(len(y)); e = y - H @ ((x0 - x)/SCALE)
        try:
            L = np.linalg.cholesky(S)
        except np.linalg.LinAlgError:
            return None
        w = np.linalg.solve(L, np.c_[e, H @ Q]); new = x0 + SCALE*(w[:, 1:].T @ w[:, 0]); step = np.abs((new - x)/STEP).max(); x = new
        if not np.isfinite(step) or np.linalg.norm(x[:3]) < 6.3e6:
            return None
        if step < 1e-3:
            break
    Q = Q - w[:, 1:].T @ w[:, 1:]; return x, .5*(Q + Q.T)*np.outer(SCALE, SCALE), float(w[:, 0] @ w[:, 0]), 2*np.log(np.diag(L)).sum()


def refit(X, T, groups):
    """Method B and new objects: least squares of each orbit (state X[k] at time T) to its passes, no prior. Returns states, covariances, chi2 (nan: failed)."""
    X = np.array(X, float); K = len(X); n = int(math.ceil((T - min(p.x.t[0] for g in groups for p in g))/GRID)) + 1; P = np.full((K, 6, 6), np.nan); chi = np.full(K, np.nan); h = np.full(K*13, -GRID)
    active = np.ones(K, bool)
    for _ in range(6):
        Y = np.repeat(X[:, None], 13, 1); Y[:, 1:7] += np.diag(STEP); Y[:, 7:] -= np.diag(STEP); Y = Y.reshape(-1, 6); nodes = np.empty((n + 1, K*13, 9)); r, v = Y[:, :3], Y[:, 3:]
        for k in range(n + 1):
            nodes[k] = np.concatenate([r, v, j2.acceleration(r)], 1)
            if k < n:
                r, v = j2._step(r, v, h, (2, 4, 6))
        nodes = nodes.reshape(n + 1, K, 13, 9)
        for k in np.flatnonzero(active):
            t = np.concatenate([p.x.t for p in groups[k]]); q = (T - t)/GRID; i = np.clip(np.floor(q).astype(int), 0, n - 1); s = (q - i)[:, None, None]; a, b = nodes[i, k], nodes[i + 1, k]
            v0, v1, a0, a1 = -GRID*a[..., 3:6], -GRID*b[..., 3:6], GRID**2*a[..., 6:], GRID**2*b[..., 6:]; D = b[..., :3] - a[..., :3] - v0 - a0/2; E, F = v1 - v0 - a0, a1 - a0
            r = a[..., :3] + s*(v0 + s*(a0/2 + s*(10*D - 4*E + F/2 + s*(-15*D + 7*E - F + s*(6*D - 3*E + F/2)))))                      # quintic between the nodes
            d = r - np.concatenate([p.x.pos for p in groups[k]])[:, None]; d /= np.linalg.norm(d, axis=2, keepdims=True); f = np.einsum('nki,nji->nkj', np.concatenate([p.E for p in groups[k]]), d)/np.concatenate([p.x.sigma for p in groups[k]])[:, None, None]
            y = -f[..., 0].ravel(); H = ((f[..., 1:7] - f[..., 7:])/(2*STEP)*SCALE).reshape(-1, 6); A = H.T @ H; w = 1/np.sqrt(np.diag(A)); C = np.linalg.pinv(A*np.outer(w, w), 1e-14)*np.outer(w, w); step = SCALE*(C @ (H.T @ y))
            new = float(y @ y)
            if not np.isfinite(new) or np.linalg.norm(X[k, :3] + step[:3]) < 6.3e6:
                active[k] = False; chi[k] = np.nan; continue
            P[k] = C*np.outer(SCALE, SCALE); X[k] += step
            if np.isfinite(chi[k]) and abs(chi[k] - new) < 1e-3*max(1, new) or np.abs(step/STEP).max() < 1e-2:
                active[k] = False
            chi[k] = new
        if not active.any():
            break
    return X, .5*(P + np.swapaxes(P, 1, 2)), chi


class Catalogue:
    def __init__(self, passes, who, truth, a):
        self.passes, self.who, self.truth, self.a = passes, who, truth, a; self.t = 0.; self.X, self.P = np.empty((0, 6)), np.empty((0, 6, 6)); self.members, self.born, self.B = [], [], []
        self.pool, self.candidates, self.tried = [], {}, None; self.seconds = dict(match=0., A=0., B=0., M4=0.); self.log = dict(updates=0, ambiguous=0, dropped=0, wrong=0)

    def to(self, t):
        self.X, self.P = move(self.X, self.P, t - self.t); self.t = t

    def add(self, i):
        p = self.passes[i]; clock = time.perf_counter(); self.to(p.t); hits = []
        if len(self.X):
            d = self.X[:, :3] - p.o; rho = np.linalg.norm(d, axis=1); along = d @ p.u; E = np.stack(orbit.tangent_basis(p.u[None]), 1)[0]; y = (d @ E.T)/rho[:, None]
            S = E @ self.P[:, :3, :3] @ E.T/(rho**2)[:, None, None] + (p.sigma**2 + 1e-10)*np.eye(2); m = np.einsum('ki,kij,kj->k', y, np.linalg.inv(S), y)
            for k in np.flatnonzero((m < 60) & (along > 0)):
                c0 = time.perf_counter(); z = update(self.X[k], self.P[k], p); self.seconds['A'] += time.perf_counter() - c0
                if z is not None and z[2] < bound(2*len(p.x.t)):
                    hits.append((z[2] + z[3], k, z))
        self.seconds['match'] += time.perf_counter() - clock
        if not hits:
            return False
        hits.sort(key=lambda h: h[0]); self.log['updates'] += 1
        if len(hits) > 1 and hits[1][0] - hits[0][0] < 8:
            self.log['ambiguous'] += 1; return True                          # two orbits explain it: use it for neither
        _, k, z = hits[0]; self.X[k], self.P[k] = z[0], z[1]; self.members[k].append(i); self.log['wrong'] += self.who[i] != self.label(k); return True

    def label(self, k):
        n = np.bincount(self.who[self.members[k]]); return int(n.argmax())

    def discover(self, now):
        self.pool = [i for i in self.pool if self.passes[i].t > now - self.a.pool*3600]; key = tuple(self.pool)
        if len(key) < 3 or key == self.tried:
            return
        clock = time.perf_counter(); new = [i for i in key if i not in self.candidates]
        for i, c in zip(new, m3.find_candidates([self.passes[i].x for i in new], self.a.workers)):
            self.candidates[i] = c
        x = [self.passes[i].x for i in key]; groups = [g for g in m4.associate(x, [self.candidates[i] for i in key], self.a.workers) if g.fit is not None and data.count_passes([x[j] for j in g.tracklets]) >= 3]
        if groups:
            starts = []
            for g, o in zip(groups, m5.refine(x, groups)):
                s = np.array(o['state'], float); r, v, _ = orbit.propagate(s[:3], s[3:], now - o['t_epoch_s']); starts.append(np.r_[r[0], v[0]])
            mine = [[key[j] for j in g.tracklets] for g in groups]; X, P, chi = refit(starts, now, [[self.passes[i] for i in m] for m in mine]); self.to(now)
            for m, s, c, q in zip(mine, X, P, chi):
                if np.isfinite(q) and q < bound(2*sum(len(self.passes[i].x.t) for i in m) - 6):
                    self.X = np.concatenate([self.X, s[None]]); self.P = np.concatenate([self.P, c[None]]); self.members.append(sorted(m)); self.born.append(now); self.B.append(None); self.pool = [i for i in self.pool if i not in m]
                else:
                    self.log['dropped'] += 1
        self.seconds['M4'] += time.perf_counter() - clock
        if groups:                                                            # the new orbits may explain more of the pool
            old, self.pool = self.pool, []
            for i in old:
                if not self.add(i):
                    self.pool.append(i)
            self.to(now)
        self.tried = tuple(self.pool)

    def window(self, now):
        """Method B: refit of the passes of the last 12 h (at least the last 8)."""
        clock = time.perf_counter(); self.to(now)
        if len(self.X):
            g = []
            for m in self.members:
                m = sorted(m, key=lambda i: self.passes[i].t); recent = [i for i in m if self.passes[i].t > now - WINDOW]; g.append([self.passes[i] for i in (recent if len(recent) >= 8 else m[-8:])])
            starts = [self.X[k] if b is None else np.concatenate(orbit.propagate(b[1][:3], b[1][3:], now - b[0])[:2], 1)[0] for k, b in enumerate(self.B)]
            X, P, chi = refit(starts, now, g); self.B = [(now, X[k], P[k]) if np.isfinite(chi[k]) else self.B[k] for k in range(len(X))]
        self.seconds['B'] += time.perf_counter() - clock

    def errors(self, t, method='A', ahead=0):
        """Error of the position (m) and 95 % radius of every orbit at t + ahead, truth used here."""
        if not len(self.X):
            return np.empty(0), np.empty(0)
        if method == 'A':
            X, P = move(self.X, self.P, t + ahead - self.t)
        else:
            X, P = np.array([b[1] if b else np.full(6, 7e6) for b in self.B]), np.array([b[2] if b else np.eye(6)*1e12 for b in self.B]); X, P = move(X, P, t + ahead - self.t)
        return np.linalg.norm(X[:, :3] - self.truth[round((t + ahead)/60), [self.label(k) for k in range(len(X))], :3], axis=1), radius95(P[:, :3, :3])


def main():
    q = argparse.ArgumentParser(); q.add_argument('world'); q.add_argument('cameras', type=int); q.add_argument('out', type=Path); q.add_argument('--draw', type=int, default=0)
    for name, value in (('hours', 24.), ('pool', 6.), ('every', .5), ('late', 2.)):
        q.add_argument(f'--{name}', type=float, default=value)
    q.add_argument('--workers', type=int, default=4); q.add_argument('--seed', type=int, default=42); a = q.parse_args(); clock = time.time()
    with np.load(a.world) as f:
        z = {k: f[k] for k in f.files}
    M = z['cameras'].shape[1]; order = np.random.default_rng([7, a.draw]).permutation(M); chosen = np.sort(order[:a.cameras]); seconds = round(a.hours*3600)
    x, who = measure(z, chosen, seconds, a.seed); passes = [Pass(y) for y in x]; N = z['truth'].shape[1]; C = Catalogue(passes, who, z['truth'], a)
    ends = np.array([p.x.t_end for p in passes]); print(f'{a.cameras} cameras {chosen.tolist() if a.cameras < 9 else ""}: {len(x)} passes of {len(set(who.tolist()))} objects', flush=True)
    snaps, hourly, done = [], [], 0
    for t in range(SNAP, seconds + 1, SNAP):
        while done < len(passes) and ends[done] <= t:
            if not C.add(done):
                C.pool.append(done)
            done += 1
        if t % round((a.every if t <= 7200 else a.late)*3600) == 0:
            C.discover(t)
        C.to(t); e, s = C.errors(t); snaps.append([(C.label(k), len(C.members[k]), float(e[k]), float(s[k])) for k in range(len(e))])
        if t % 3600 == 0:
            C.window(t); b, bs = C.errors(t, 'B'); count = np.bincount(who[:done], minlength=N); label = [C.label(k) for k in range(len(e))]; best = np.full(N, np.inf); bestB = best.copy()
            for k, i in enumerate(label):                                      # two orbits of one object: the one with more passes counts
                if C.members[k] == max((C.members[j] for j in range(len(label)) if label[j] == i), key=len):
                    best[i], bestB[i] = e[k], b[k]
            ok = count >= 3; found = np.isfinite(best); row = dict(hour=t//3600, seen=int((count > 0).sum()), eligible=int(ok.sum()), four=int((count >= 4).sum()), found=int((found & ok).sum()), orbits=len(e), confirmed=int(sum(len(m) >= CONFIRMED for m in C.members)),
                good_A=int((best[ok] <= 100).sum()), good_B=int((bestB[ok] <= 100).sum()), good4_A=int((best[count >= 4] <= 100).sum()), median_A=float(np.median(best[found])) if found.any() else None, median_B=float(np.median(bestB[found])) if found.any() else None,
                inside_A=float(np.mean(e <= s)) if len(e) else None, inside_B=float(np.mean(b <= bs)) if len(e) else None, mixed=int(sum(len(set(who[m].tolist())) > 1 for m in C.members)), double=len(label) - len(set(label)), pool=len(C.pool), run_s=round(time.time() - clock, 1))
            hourly.append(row); print(' '.join(f'{k} {v:.3g}' if isinstance(v, float) else f'{k} {v}' for k, v in row.items()), flush=True)
    later = {}
    for h in (0, 12, 24):
        if round((seconds + h*3600)/60) < len(z['truth']):
            later[h] = {m: [[C.label(k), len(C.members[k]), float(e), float(s)] for k, (e, s) in enumerate(zip(*C.errors(seconds, m, h*3600)))] for m in 'AB'}
    a.out.mkdir(parents=True, exist_ok=True); name = f'cameras-{a.cameras}-draw-{a.draw}-seed-{a.seed}'
    result = dict(cameras=a.cameras, chosen=chosen.tolist(), draw=a.draw, seed=a.seed, options={k: getattr(a, k) for k in ('hours', 'pool', 'every', 'late')}, objects=N, hourly=hourly, later=later, seconds=C.seconds, log=C.log, run_s=time.time() - clock,
        snaps=snaps, passes=[[float(p.x.t[0]), float(p.x.t[-1]), int(w), int(p.x.observer)] for p, w in zip(passes, who)])
    (a.out/f'{name}.json').write_text(json.dumps(result, default=float), encoding='utf-8'); print(C.seconds, C.log, f'{time.time() - clock:.0f} s -> {name}.json')


if __name__ == '__main__':
    main()
