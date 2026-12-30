"""THROW-AWAY prototype: new objects from passes of the last 24 h, with little memory.

    finder = Lookback(tracklets)            # list of od.data.Tracklet; may grow at its end, positions in it never change
    found = finder.find(pool, now)          # pool: positions of the passes that fit no known orbit
    -> [Found(members, t, state, cov, score)], every pass in at most one of them

1. PAIRS less than `pair_h` hours apart: the search of M4 (same cells, same crossing test, same joint fit). Every pair is searched once and kept.
   Cells are refined piece by piece and time block by time block, so the memory does not grow with the time difference.
2. GROW: a pair orbit with its covariance is moved to every other pass up to `back_h` hours away. Direction and angular rate must fit; the prediction must be
   sharper than `MAX_BLUR`. What remains gets the joint fit and test of M4 with all samples (score_groups, unchanged limits).
3. CHOOSE: groups of 3 grow by joining groups that share a pass. A group must beat every contradicting group by M4's MARGIN, otherwise it waits.
pair_h = back_h = 24 is the second method compared in the README: M4's own pair search over the whole time, in blocks.
"""
from pathlib import Path
import math
import sys
import time
from typing import NamedTuple

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1]), str(HERE), str(HERE.parent/'rolling-catalogue')]
import numpy as np  # noqa: E402
import j2  # noqa: E402
j2.install()
from od import data, m4, orbit  # noqa: E402
from od.parallel import pool_map  # noqa: E402

BLOCKS = (300., 900., 1800., 3000., 4500., 7200., 14400., 21600., 32400., 43200., 64800., 1e9)   # s, |dt| of a pair
MOST_CELLS = 2000                                # cells refined at once
MAX_BLUR = 1e6                                   # m, 1 sigma of the predicted position across the line of sight
GATE4 = 45.                                      # chi2 of direction and rate (4 numbers) before the joint fit decides
GRID = 60.


class Found(NamedTuple):
    members: tuple
    t: float
    state: np.ndarray
    cov: np.ndarray
    score: float


def _blocks(args):
    """m4._search, depth first: a piece of the cloud is refined, searched and forgotten before the next one."""
    i, js, rate, rcov = args; T, P = m4.PACK['T'][i], m4.PACK['P']; whole = m4.Cloud(T); dts = np.abs(P.t[js] - T.t); found = []

    def piece(cells):
        C = m4.Cloud.__new__(m4.Cloud); C.T, C.limit, C.cmin = T, whole.limit, whole.cmin; C.set(*cells); return C

    def walk(C, b):
        while b < len(BLOCKS) and len(C.th):
            sel = js[(dts >= (BLOCKS[b - 1] if b else 0)) & (dts < BLOCKS[b])]; b += 1
            if not len(sel):
                continue
            tmax = float(np.abs(P.t[sel] - T.t).max())
            for t in (tmax/16, tmax/8, tmax/4, tmax/2, tmax):               # in stages, split in between: one step could make a million cells
                if len(C.th) > MOST_CELLS:
                    for a in range(0, len(C.th), MOST_CELLS):
                        walk(piece([x[a:a + MOST_CELLS].copy() for x in C.all()]), b - 1)
                    return
                C.refine(t)
            if not len(C.th):
                return
            r, v = m4.to_state(T, C.th); A, B = C.steps()
            size = 1.4*sum(m4.spread(r, v, A[:, :3, a], A[:, 3:, a], tmax) for a in (0, 1))
            size = np.minimum(size, 2.8*m4.CELL) + 5*np.hypot(*[m4.spread(r, v, B[:, :3, a], B[:, 3:, a], tmax) for a in (0, 1)]) + 9e4       # 9e4: as j2.install
            L = np.linalg.cholesky(C.C4*(1/np.sqrt(np.einsum('kaa,kbb->kab', C.C4, C.C4))) + 1e-12*np.eye(4))*np.sqrt(np.einsum('kaa->ka', C.C4))[:, :, None]
            K = m4.Kepler(r, v); step = max(1, 200000//len(sel))
            for a in range(0, len(r), step):
                rows = slice(a, a + step); d = K.at(P.t[sel] - T.t, rows) - P.o[sel]; s = np.einsum('kui,ui->ku', d, P.l[sel]); near = np.clip(s, 0, P.smax[sel])
                k, u = np.nonzero(np.einsum('kui,kui->ku', d, d) - 2*s*near + near*near <= size[rows, None]**2)
                for c in range(0, len(k), 20000):
                    out = m4._solve(T, P, C, L, r, v, A, B, k[c:c + 20000] + a, sel[u[c:c + 20000]], rate, rcov)
                    if out is not None:
                        found.append(out)
    walk(whole, 0)
    return (i, *[np.concatenate(x) for x in zip(*found)]) if found else (i, np.empty(0, int), np.empty((0, 6)))


def to_theta(F, x):
    """Inverse of m4.to_state for states x (K, 6) in the frames F."""
    d, w = x[:, :3] - F.o, x[:, 3:] - F.vo; s = np.maximum(np.sum(d*F.l, 1), 50.); dot = lambda a, b: np.sum(a*b, 1)/s
    return np.column_stack([np.log(s), dot(w, F.l), dot(d, F.e1), dot(d, F.e2), dot(w, F.e1), dot(w, F.e2)])


def covariance(S, H):
    s = 1/np.sqrt(np.maximum(np.einsum('kaa->ka', H), 1e-300)); C = np.linalg.inv(H*s[:, :, None]*s[:, None] + 1e-13*np.eye(6))*s[:, :, None]*s[:, None]
    return S @ C @ np.swapaxes(S, 1, 2)


class Lookback:
    def __init__(self, tracklets, workers=1, pair_h=4., back_h=24.):
        self.x, self.workers, self.pair, self.back = tracklets, workers, pair_h*3600, back_h*3600
        self.track, self.info, self.searched, self.pairs = {}, {}, set(), {}     # pairs: (i, j) -> [(theta at i, ln evidence, chi2, H, state, cov)]
        self.grown, self.triples = set(), {}                                     # triples: sorted key -> (ln evidence, first, theta, H)
        self.chosen, self.gave = set(), False
        self.prior = m4.log_prior_volume(); self.seconds = dict(describe=0., pairs=0., grow=0., choose=0.); self.log = dict(pairs=0, pair_orbits=0, tested=0, blurred=0, fits=0, triples=0, waiting=0)

    def find(self, pool, now):
        ids = sorted(i for i in pool if self.x[i].t_end > now - self.back); live = set(ids)
        for d in (self.pairs, self.triples):                                     # passes that found their orbit or are too old
            for key in [k for k in d if not live.issuperset(k)]:
                del d[key]
        self.grown = {g for g in self.grown if g[0] in self.pairs and g[1] in live}; self.searched = {s for s in self.searched if live.issuperset(s)}
        if len(ids) < 3:
            return []
        for i in ids:
            if i not in self.track:
                self.track[i] = m4.Track(self.x[i], float(self.x[i].t[len(self.x[i].t)//2]))
        for i in [i for i in self.track if i not in live]:
            del self.track[i]; self.info.pop(i, None)
        self._pairs(ids); P = m4.Pack([self.track[i] for i in ids]); at = {i: k for k, i in enumerate(ids)}
        clock = time.perf_counter(); self._grow(ids, P, at); self.seconds['grow'] += time.perf_counter() - clock
        clock = time.perf_counter(); seen = {(k, v[0]) for k, v in self.triples.items()}                     # a call without anything new chooses nothing new
        out = self._choose(ids, P, at) if seen != self.chosen or self.gave else []; self.chosen, self.gave = seen, bool(out); self.seconds['choose'] += time.perf_counter() - clock
        return out

    def _pairs(self, ids):
        clock = time.perf_counter()
        with pool_map(self.workers, m4._init, ([self.track[i] for i in ids],)) as run:
            new = [k for k, i in enumerate(ids) if i not in self.info]
            for k, d in zip(new, run(m4._describe, new, chunk=4)):
                self.info[ids[k]] = d
            now = time.perf_counter(); self.seconds['describe'] += now - clock; clock = now
            _, blur, rate, rcov = map(np.array, zip(*[self.info[i] for i in ids])); rank = np.empty(len(ids), int); rank[np.argsort(blur, kind='stable')] = np.arange(len(ids)); jobs = []
            t = np.array([self.track[i].t for i in ids])
            for k, i in enumerate(ids):
                js = [j for j in np.flatnonzero((np.abs(t - t[k]) < self.pair) & (rank > rank[k])) if (i, ids[j]) not in self.searched and (ids[j], i) not in self.searched]
                self.searched.update((i, ids[j]) for j in js); self.log['pairs'] += len(js)
                if js:
                    jobs.append((k, np.array(js), rate, rcov))
            found = [f for f in run(_blocks, jobs) if len(f[1])]
            if found:
                mem = np.concatenate([np.column_stack([np.full(len(j), i), j]) for i, j, _ in found]); th = np.concatenate([x[2] for x in found]); fits = run(m4._fit_task, [(mem[a:a + 200], th[a:a + 200]) for a in range(0, len(mem), 200)])
        if found:
            th, tot, H, ev = [np.concatenate(x) for x in zip(*fits)]; P = m4.Pack([self.track[i] for i in ids]); good = np.flatnonzero(np.isfinite(ev)); good = good[np.argsort(-ev[good])]
            F = m4.Frame(P, mem[good, 0]); r, v = m4.to_state(F, th[good]); cov = covariance(m4.state_jac(F, th[good], r, v), H[good])
            for n, a in enumerate(good):
                have = self.pairs.setdefault((ids[mem[a, 0]], ids[mem[a, 1]]), [])
                if not any(abs(h[0][0] - th[a, 0]) < 1e-3 and np.abs(h[4][3:] - v[n]).max() < 1. for h in have):       # many cells end in the same orbit
                    have.append((th[a], float(ev[a]), float(tot[a]), H[a], np.r_[r[n], v[n]], cov[n])); self.log['pair_orbits'] += 1
        self.seconds['pairs'] += time.perf_counter() - clock

    def _grow(self, ids, P, at):
        t = np.array([self.track[i].t for i in ids]); jobs = {}
        for key, orbits in self.pairs.items():
            js = [j for j, i in enumerate(ids) if i not in key and (key, i) not in self.grown and max(abs(t[j] - t[at[k]]) for k in key) < self.back]
            self.grown.update((key, ids[j]) for j in js)
            if js:
                jobs[key] = js
        flat = [(key, h, js) for key, js in jobs.items() for h in self.pairs[key]]
        for a in range(0, len(flat), 400):
            self._grow_some(flat[a:a + 400], ids, t, P, at)

    def _grow_some(self, flat, ids, t, P, at):
        X = np.array([h[4] for _, h, _ in flat]); C = np.array([h[5] for _, h, _ in flat]); T0 = np.array([t[at[key[0]]] for key, _, _ in flat]); used = np.unique([j for _, _, js in flat for j in js])
        # exact path of every orbit over the whole time, quintic between nodes
        first, last = t[used].min(), t[used].max(); n = int((last - first)//GRID) + 1; r, v, _ = orbit.propagate(X[:, :3], X[:, 3:], first - T0); place = np.empty((len(X), len(used), 3)); h = np.full(len(X), GRID)
        a = j2.acceleration(r); slot = np.floor((t[used] - first)/GRID).astype(int)
        for k in range(n):
            r1, v1 = j2._step(r, v, h, (2, 4, 6)); a1 = j2.acceleration(r1); v0, w1, a0, b1 = GRID*v, GRID*v1, GRID**2*a, GRID**2*a1; D = r1 - r - v0 - a0/2; E, F = w1 - v0 - a0, b1 - a0
            for u in np.flatnonzero(slot == k):
                s = (t[used[u]] - first)/GRID - k; place[:, u] = r + s*(v0 + s*(a0/2 + s*(10*D - 4*E + F/2 + s*(-15*D + 7*E - F + s*(6*D - 3*E + F/2)))))
            r, v, a = r1, v1, a1
        want = np.zeros((len(X), len(used)), bool); col = {j: u for u, j in enumerate(used)}
        for k, (_, _, js) in enumerate(flat):
            want[k, [col[j] for j in js]] = True
        k, u = np.nonzero(want); j = used[u]; self.log['tested'] += len(k); d = place[k, u] - P.o[j]; along = np.sum(d*P.l[j], 1); ok = (along > 0) & (along < 1.1*P.smax[j]); k, j, d, along = k[ok], j[ok], d[ok], along[ok]
        if not len(k):
            return
        phi = j2.two_body(X[k, :3], X[k, 3:], t[j] - T0[k], True)[2]; Q = phi @ C[k] @ np.swapaxes(phi, 1, 2); E = np.stack([P.e1[j], P.e2[j]], 1)
        y = np.einsum('kai,ki->ka', E, d); S = E @ Q[:, :3, :3] @ np.swapaxes(E, 1, 2)*1.05 + 25e6*np.eye(2); m = np.einsum('ka,kab,kb->k', y, np.linalg.inv(S), y); sharp = np.linalg.eigvalsh(S)[:, 1] < MAX_BLUR**2
        self.log['blurred'] += int((~sharp).sum()); ok = sharp & (m < GATE4); k, j, Q, E, phi = k[ok], j[ok], Q[ok], E[ok], phi[ok]
        if not len(k):
            return
        # direction and rate together, at the exact state
        r, v, _ = orbit.propagate(X[k, :3], X[k, 3:], t[j] - T0[k]); d, w = r - P.o[j], v - P.vo[j]; rho = np.sum(d*P.l[j], 1); rate = np.array([self.info[i][2] for i in ids])[j]; rcov = np.array([self.info[i][3] for i in ids])[j]
        c = np.einsum('kai,ki->ka', E, d)/rho[:, None]; q = np.einsum('kai,ki->ka', E, w)/rho[:, None]; El = P.l[j][:, None]; rd = np.sum(w*P.l[j], 1)/rho
        Hc = (E - c[..., None]*El)/rho[:, None, None]; J = np.zeros((len(k), 4, 6)); J[:, :2, :3] = Hc; J[:, 2:, 3:] = Hc
        # the measured rate is that of M4's frame: v = vo + rho (.. + rate), so q itself is compared
        J[:, 2:, :3] = -q[..., None]*El/rho[:, None, None]; y = np.concatenate([c, q - rate], 1); S = J @ Q @ np.swapaxes(J, 1, 2)*1.05; S[:, 0, 0] += 1e-10; S[:, 1, 1] += 1e-10; S[:, 2:, 2:] += rcov + 1e-14*np.eye(2)
        z = np.linalg.solve(S, y[..., None])[..., 0]; m = np.sum(y*z, 1); ok = np.isfinite(m) & (m < GATE4) & (rho > 0); k, j, z = k[ok], j[ok], z[ok]
        if not len(k):
            return
        G = C[k] @ np.swapaxes(phi[ok], 1, 2) @ np.swapaxes(J[ok], 1, 2); start = X[k] - np.einsum('kab,kb->ka', G, z)
        mem = np.array([[at[flat[a][0][0]], at[flat[a][0][1]], b] for a, b in zip(k, j)]); self.log['fits'] += len(k)
        for a in range(0, len(mem), 500):
            part = mem[a:a + 500]; F = m4.Frame(P, part[:, 0]); begin = np.concatenate([to_theta(F, start[a:a + 500]), to_theta(F, X[k[a:a + 500]])]); part = np.concatenate([part, part])
            fit, _, H, ev = m4.score_groups(P, part, begin)                      # from the corrected and from the plain pair orbit
            for row in np.flatnonzero(np.isfinite(ev)):
                self._keep(tuple(sorted(ids[q] for q in part[row])), ids[part[row, 0]], fit[row], H[row], float(ev[row]))

    def _keep(self, key, first, th, H, ev):
        if data.count_passes([self.x[i] for i in key]) >= 3 and (key not in self.triples or self.triples[key][0] < ev):
            self.log['triples'] += key not in self.triples; self.triples[key] = (ev, first, th, H)

    def _choose(self, ids, P, at):
        step = self.prior - math.log(len(ids)); single = {i: self.info[i][0] for i in ids}; score = lambda key, ev: ev - sum(single[i] for i in key) + (len(key) - 1)*step
        best = {tuple(sorted(k)): max(0., score(k, max(h[1] for h in v))) for k, v in self.pairs.items()}
        rows = []
        for key, (ev, first, th, H) in self.triples.items():
            s = score(key, ev); parts = max([best.get(p, 0.) for p in (key[:2], key[1:], (key[0], key[2]))])
            if s - parts >= m4.MARGIN:                                           # each merge of M4 must win by MARGIN; the same here
                rows.append([s, key, first, th, H])
        rows.sort(key=lambda r: (-r[0], r[1])); out, taken = [], set()

        def join(group, extra):
            """Joint fit of all passes of both, or None."""
            key = tuple(sorted(set(group[1]) | set(extra[1]))); top = None
            for s, _, first, th, _ in (group, extra):
                mem = np.array([[at[first]] + [at[i] for i in key if i != first]]); th, _, H, ev = m4.score_groups(P, mem, th[None])
                if np.isfinite(ev[0]) and (top is None or score(key, ev[0]) > top[0]):
                    top = [score(key, float(ev[0])), key, first, th[0], H[0]]
            return top

        for row in rows:
            if taken & set(row[1]):
                continue
            group, rivals, again = row, [], True
            near = [r for r in rows if r is not row and not taken & set(r[1])]
            while again:
                again, rivals = False, []
                for r in near:
                    if set(r[1]) <= set(group[1]) or not set(r[1]) & set(group[1]):
                        continue
                    top = join(group, r)
                    if top is not None and top[0] >= group[0] + m4.MARGIN:
                        group, again = top, True; break
                    rivals.append(r[0])
            if rivals and group[0] < max(rivals) + m4.MARGIN:
                self.log['waiting'] += 1; continue                               # two answers: take neither, wait for another pass
            taken |= set(group[1]); s, key, first, th, H = group; F = m4.Frame(P, np.array([at[first]])); r, v = m4.to_state(F, th[None])
            out.append(Found(key, self.track[first].t, np.r_[r[0], v[0]], covariance(m4.state_jac(F, th[None], r, v), H[None])[0], s))
        return out
