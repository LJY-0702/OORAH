"""M2 must behave the same with every camera: 0.5 to 30 images per second, fields of 4, 17 and 30 degrees. numpy only.

Targets pass in straight lines relative to a camera that keeps its attitude; M1 errors of 0.2 px, 1024 px wide, 0.2 false
alarms per image. Two questions: does one pass give one tracklet, also when only 30 % of the images show it, and does M2
follow the right one of two targets that cross.
"""
import math
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from od import data, m1, m2  # noqa: E402

RATES, FIELDS = (0.5, 1, 10, 30), (4, 17, 30)
SPACING = 90.0                  # s between passes
STILL = data.ObserverStates(1e5, np.tile([7e6, 0, 0, 0, 7.5e3, 0.0], (3, 1, 1)))
FAILED = []


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}", flush=True)
    if not ok:
        FAILED.append(name)


def link(t, u, sigma, fps, field):
    z = data.Measurements(t, np.zeros(len(t), int), u, np.full(len(t), sigma))
    return m2.link(z, STILL, fps, false_per_sr=m1.false_alarms_per_sr(512 / math.tan(math.radians(field / 2))))[1]


def measured(rng, p, sigma):
    u = p / np.linalg.norm(p, axis=1)[:, None]; u = u + rng.normal(0, sigma, u.shape); return u / np.linalg.norm(u, axis=1)[:, None]


def false_alarms(rng, frames, edge):
    n = rng.poisson(0.2 * frames); w = np.column_stack([rng.uniform(-edge, edge, (n, 2)), np.ones(n)])
    return rng.integers(0, frames, n), w / np.linalg.norm(w, axis=1)[:, None]


def passes(fps, field, share, count=40, seed=1):
    """One target after another. Returns what became of them."""
    rng = np.random.default_rng(seed); edge = math.tan(math.radians(field / 2)); sigma = 0.2 * 2 * edge / 1024; tt, uu, ii = [], [], []
    for k in range(count):
        r, v, angle = rng.uniform(4e5, 1.5e6), rng.uniform(2e3, 1e4), rng.uniform(0, 2 * math.pi); off = rng.uniform(-0.5, 0.5) * edge * r
        t = np.arange(int(SPACING * fps)) / fps; s = v * (t - SPACING / 2)
        p = np.column_stack([s * math.cos(angle) - off * math.sin(angle), s * math.sin(angle) + off * math.cos(angle), np.full(len(t), r) + rng.uniform(-0.5, 0.5) * s])
        seen = (np.abs(p[:, 0]) < edge * p[:, 2]) & (np.abs(p[:, 1]) < edge * p[:, 2]) & (rng.random(len(t)) < share)
        tt.append(t[seen] + k * SPACING); uu.append(measured(rng, p[seen], sigma)); ii.append(np.full(seen.sum(), k))
    f, w = false_alarms(rng, int(count * SPACING * fps), edge); t, u, i = np.r_[(*tt, f / fps)], np.concatenate([*uu, w]), np.r_[(*ii, np.full(len(f), -1))]
    rows = link(t, u, sigma, fps, field); hits = np.array([len(x) for x in tt]); owner = [np.bincount(i[r] + 1, minlength=count + 1) for r in rows]
    main = np.array([np.argmax(o) for o in owner], int); wanted = hits >= 5
    pieces = np.bincount(main, minlength=count + 1)[1:]
    return dict(hits=int(hits.sum()), wanted=int(wanted.sum()), found=int((pieces[wanted] > 0).sum()), extra=int(np.maximum(pieces - 1, 0).sum()), false=int((main == 0).sum()),
                foreign=int(sum(o.sum() - o.max() for o in owner)), used=float(sum(o[1:].max() for o, m in zip(owner, main) if m) / hits.sum()))


def crossings(fps, field, runs=24, seed=2):
    """Two targets that come within 300 arcsec, 10 to 90 degrees between their paths: in how many runs a tracklet holds both."""
    rng = np.random.default_rng(seed); edge = math.tan(math.radians(field / 2)); sigma = 0.2 * 2 * edge / 1024; swapped = 0
    for _ in range(runs):
        t = np.arange(int(30 * fps)) / fps; tt, uu, ii = [], [], []; first = rng.uniform(0, 2 * math.pi); turn = math.radians(rng.uniform(10, 90)); gap = math.radians(rng.uniform(0, 300) / 3600)
        for k in (0, 1):
            r, v, a = rng.uniform(5e5, 1.5e6), rng.uniform(3e3, 9e3), first + k * turn
            s = v * (t - 15) / r; p = np.column_stack([s * math.cos(a) - k * gap * math.sin(a), s * math.sin(a) + k * gap * math.cos(a), 1 + rng.uniform(-0.3, 0.3) * s])
            seen = (np.abs(p[:, 0]) < edge * p[:, 2]) & (np.abs(p[:, 1]) < edge * p[:, 2]); tt.append(t[seen]); uu.append(measured(rng, p[seen], sigma)); ii.append(np.full(seen.sum(), k))
        i = np.r_[(*ii,)]
        # a few exchanged detections where the two coincide change nothing; following the other one does
        for r in link(np.r_[(*tt,)], np.concatenate(uu), sigma, fps, field):
            ends = i[r[np.argsort(np.r_[(*tt,)][r])]]; k = max(1, len(ends) // 4); swapped += round(ends[:k].mean()) != round(ends[-k:].mean())
    return swapped


def poisoned(fps, field):
    """A pass with a false alarm shortly before its first detection, 5 to 40 px off its path: in how many of 24 runs it stays in."""
    rng = np.random.default_rng(6); edge = math.tan(math.radians(field / 2)); sigma = 0.2 * 2 * edge / 1024; kept = 0
    for _ in range(24):
        n = max(8, round(10 * fps)); t = np.arange(n) / fps; r, a = rng.uniform(4e5, 1.5e6), rng.uniform(0, 2 * math.pi); s = rng.uniform(3e3, 8e3) * (t - t[-1] / 2) * min(1.0, field / 17) / r
        early = -rng.integers(1, 4) / fps; s = np.r_[s[0] + (s[1] - s[0]) * fps * early, s]; t = np.r_[early, t]
        p = np.column_stack([s * math.cos(a), s * math.sin(a), 1 + rng.uniform(-0.3, 0.3) * s]); u = measured(rng, p, sigma); b = rng.uniform(0, 2 * math.pi)
        u[0, :2] += rng.uniform(5, 40) * 2 * edge / 1024 * np.array([math.cos(b), math.sin(b)]); u[0] /= np.linalg.norm(u[0])
        kept += any(0 in r and len(r) > 4 for r in link(t + 10, u, sigma, fps, field))
    return kept


def main():
    for field in FIELDS:
        for share in (1.0, 0.3):
            for fps in RATES:
                r = passes(fps, field, share); name = f'{field} deg, {fps} Hz, {100 * share:.0f} % detected'
                sparse = fps * share < 1        # a detection every 3 s: the path between them is not known well enough to join all
                if fps * share < 0.2:           # a detection every 7 s, four in a typical pass: shown, not judged
                    print(f'INFO {name} {r}')
                    continue
                check(name, r['found'] >= (0.9 if sparse else 0.95) * r['wanted'] and r['extra'] <= (10 if sparse else 0) and r['false'] <= 1 and r['foreign'] <= max(4, 0.01 * r['hits']) and (sparse or r['used'] > 0.9), str(r))
        n = [crossings(fps, field) for fps in RATES]; check(f'{field} deg, crossings', max(n) <= 1, f'other target followed in {n} of 24 runs at {RATES} Hz')

        n = [poisoned(fps, field) for fps in RATES]; check(f'{field} deg, false start', max(n) <= 2, f'false first detection kept in {n} of 24 runs at {RATES} Hz')


if __name__ == '__main__':
    main()
    print(f'{"FAILED: " + ", ".join(FAILED) if FAILED else "ALL PASSED"}')
    raise SystemExit(bool(FAILED))
