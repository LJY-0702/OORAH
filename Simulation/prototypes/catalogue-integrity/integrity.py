"""THROW-AWAY prototype (V3): a maintained catalogue that does not absorb wrong passes. Ideal measurements, the catalogue of PR 160 (long lookback).

    python -B integrity.py <world.npz> <cameras> <out folder> --variant base|margin|hold|recheck [--seeded] [--observers 10,18]
                             [--common 15 --drift 0 --model none|pass] [--hours 24] [catalogue.py options]

base    PR 157: the orbit with the best fit takes the pass if chi2 is inside 4.5 sigma and the second orbit is 8 worse (chi2 + log det).
margin  also: odds of `this orbit` against `an object not in the catalogue` above UNKNOWN * 99, and 99 : 1 against the second orbit.
hold    margin, but a pass in doubt is kept and tried again after every later update of an orbit.
recheck hold, and after every update each of the orbit's last 8 passes is tested against the fit of the others (older ones passed this test before);
        one that fails is taken out and held.
The error of a pass and its handling (--common, --drift, --model) are those of maintained-bias/bias.py (#159), imported, not copied.
--seeded: no search for new objects; an orbit is born from the first three passes of an object, GROUPED BY TRUTH. Only the updates are tested then.
Truth (`who`) is used to score (wrong updates, mixed orbits), and by --seeded.
"""
import json
import math
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1]), str(HERE.parent/'long-lookback'), str(HERE.parent/'rolling-catalogue'), str(HERE.parent/'maintained-bias')]
import numpy as np  # noqa: E402
import catalogue as base  # noqa: E402
import bias  # noqa: E402
import run as lookback_run  # noqa: E402
from od import orbit  # noqa: E402

CAMERA = json.loads((HERE.parents[1]/'contracts/camera-profiles/star_tracker.json').read_text(encoding='utf-8'))
FIELD = math.radians(CAMERA['horizontal_fov_deg'])**2*CAMERA['height']/CAMERA['width']                 # sr: where an unrelated object can appear
RATE = math.pi*math.radians(1.0)**2                             # (rad/s)^2: directions move up to about 1 deg/s (15 km/s at 900 km)
UNKNOWN = 100.                                                  # assumed number of objects not in the catalogue that could give this pass
SURE = 99.                                                      # wanted odds: 1 wrong in 100
VARIANT, SEEDED, LAST = 'base', False, []


def alone(p):
    """chi2 of the pass alone (a parabola per axis) and ln sqrt det of the covariance of direction and rate from it."""
    x = p.x; k = len(x.t)//2; E = np.stack(orbit.tangent_basis(x.u[k][None]), 1)[0]; y = (x.u @ E.T)/(x.u @ x.u[k])[:, None]; t = x.t - x.t[k]
    degree = min(2, len(t) - 2); chi = 0.; extra = getattr(base, 'EXTRA', 0.)          # the common error, when the model knows it
    for axis in range(2):
        c = np.polyfit(t, y[:, axis], degree, w=1/x.sigma); chi += float((((y[:, axis] - np.polyval(c, t))/x.sigma)**2).sum())
    n, s2, T = len(t), float(np.mean(x.sigma))**2, max(float(x.t[-1] - x.t[0]), 1.)
    return chi, math.log(s2/n + extra) + math.log(12*s2/(n*T*T))


class Protected(lookback_run.LongCatalogue):
    def __init__(self, *args):
        super().__init__(*args); self.held = []; self.log.update(doubt=0, taken_out=0, taken_out_right=0); LAST[:] = [self]; self.busy = False

    def add(self, i):
        if VARIANT == 'base':
            return super().add(i)
        p = self.passes[i]; self.to(p.t); hits = []
        if len(self.X):
            d = self.X[:, :3] - p.o; rho = np.linalg.norm(d, axis=1); along = d @ p.u; E = np.stack(orbit.tangent_basis(p.u[None]), 1)[0]; y = (d @ E.T)/rho[:, None]
            S = E @ self.P[:, :3, :3] @ E.T/(rho**2)[:, None, None] + (p.sigma**2 + 1e-10 + getattr(base, 'EXTRA', 0.))*np.eye(2); m = np.einsum('ki,kij,kj->k', y, np.linalg.inv(S), y)
            for k in np.flatnonzero((m < 60) & (along > 0)):
                z = base.update(self.X[k], self.P[k], p)
                if z is not None and z[2] < base.bound(2*len(p.x.t)):
                    hits.append((z[2] + z[3], k, z))
        if not hits:
            return False
        hits.sort(key=lambda h: h[0]); score, k, z = hits[0]; chi0, lndet = alone(p)
        # ln p(pass | orbit k) - ln p(pass | unrelated object, uniform in the field and in rate)
        odds = -0.5*(z[2] - chi0) - 0.5*z[3] - (2*math.log(2*math.pi) + lndet) + math.log(FIELD*RATE)
        second = len(hits) > 1 and hits[1][0] - score < 2*math.log(SURE)
        if second or odds < math.log(UNKNOWN*SURE):
            self.log['doubt'] += 1
            if VARIANT == 'margin':
                return True                                                # used for nothing
            if i not in self.held:
                self.held.append(i)
            return True
        self.X[k], self.P[k] = z[0], z[1]; self.members[k].append(i); self.log['updates'] += 1; self.log['wrong'] += self.who[i] != self.label(k)
        if i in self.held:
            self.held.remove(i)
        if VARIANT == 'recheck':
            self.recheck(k)
        if VARIANT in ('hold', 'recheck') and not self.busy:                  # the orbit is sharper now
            self.busy = True; now = self.t
            for j in list(self.held):
                self.held.remove(j)
                if not self.add(j):
                    self.pool.append(j)
            self.to(now); self.busy = False
        return True

    def discover(self, now):
        if not SEEDED:
            return super().discover(now)
        have = {self.label(k) for k in range(len(self.X))}; self.pool = [i for i in self.pool if self.passes[i].t > now - self.a.pool*3600]
        for w in sorted({int(self.who[i]) for i in self.pool} - have):
            m = [i for i in self.pool if self.who[i] == w]
            if len(m) < 3:
                continue
            s = self.truth[int(now//60), w]; r, v, _ = orbit.propagate(s[:3], s[3:], now - 60*int(now//60))
            X, P, chi = base.refit(np.r_[r[0], v[0]][None], now, [[self.passes[i] for i in m]])
            if np.isfinite(chi[0]) and chi[0] < base.bound(2*sum(len(self.passes[i].x.t) for i in m) - 6):
                self.to(now); self.X = np.concatenate([self.X, X]); self.P = np.concatenate([self.P, P]); self.members.append(m); self.born.append(now); self.B.append(None); self.pool = [i for i in self.pool if i not in m]

    def recheck(self, k):
        """Leave one out: does each pass agree with the orbit of all the others?"""
        m = sorted(self.members[k], key=lambda i: self.passes[i].t)
        if len(m) < 4:
            return
        tested = m[-8:]; groups = [[self.passes[i] for i in m]] + [[self.passes[i] for i in m if i != j] for j in tested]; X, P, chi = base.refit(np.repeat(self.X[k][None], len(groups), 0), self.t, groups)
        if not np.isfinite(chi[0]):
            return
        excess = np.array([chi[0] - chi[1 + n] - base.bound(2*len(self.passes[j].x.t)) if np.isfinite(chi[1 + n]) else -np.inf for n, j in enumerate(tested)]); n = int(excess.argmax())
        if excess[n] <= 0:
            return
        j = tested[n]; self.log['taken_out'] += 1; self.log['taken_out_right'] += self.who[j] == self.label(k)
        self.members[k].remove(j); self.X[k], self.P[k] = X[1 + n], P[1 + n]; self.held.append(j)


if __name__ == '__main__':
    if '--variant' in sys.argv:
        i = sys.argv.index('--variant'); VARIANT = sys.argv[i + 1]; del sys.argv[i:i + 2]
    if '--seeded' in sys.argv:
        SEEDED = True; sys.argv.remove('--seeded')
    if '--observers' in sys.argv:
        i = sys.argv.index('--observers'); observers = np.array(sorted(map(int, sys.argv[i + 1].split(',')))); del sys.argv[i:i + 2]; drawn = bias.measure
        bias.measure = lambda z, chosen, *rest: drawn(z, observers, *rest)
    lookback_run.LongCatalogue = Protected; bias.main(); C = LAST[0]
    err, _ = C.errors(C.t); best = {}
    for k in range(len(C.X)):
        w = C.label(k)
        if w not in best or len(C.members[k]) > len(C.members[best[w]]):
            best[w] = k
    row = dict(variant=VARIANT, seeded=SEEDED, common_arcsec=bias.TRUE[0]/orbit.ARCSEC, model_pass=bias.COMMON > 0, updates=C.log['updates'], wrong=int(C.log['wrong']), passes_used=sum(map(len, C.members)), orbits=len(C.X), objects=len(best),
               within_100m=int(sum(err[k] <= 100 for k in best.values())), mixed=sum(len(set(C.who[m].tolist())) > 1 for m in C.members), held=len(C.held), doubt=C.log['doubt'], taken_out=C.log['taken_out'], taken_out_right=C.log['taken_out_right'])
    print('RESULT', json.dumps(row), flush=True)
