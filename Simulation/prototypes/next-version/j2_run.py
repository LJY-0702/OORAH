"""THROW-AWAY prototype (draft 09, section 6, check 2): production tools with J2 patched in. Workers import this file again, so they are patched too.

    python -B j2_run.py check                                   the propagator and the quick search against GMAT
    python -B j2_run.py world <arguments of build_designed_world.py>  [--eligible N --bystanders N]     a world with J2 truth from GMAT
    python -B j2_run.py run_od|score_od <arguments of that tool>      M2 to M5, or the score, with the J2 propagator
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]
import j2  # noqa: E402

j2.install()


def pool_motion(r, v, mu, t):
    """build_designed_world.propagate with J2: states (len(t), n, 6) on an even grid from 0."""
    r, v = np.array(r, float), np.array(v, float); out = [np.concatenate([r, v], 1)]
    for a, b in zip(t[:-1], t[1:]):
        r, v = j2._step(r, v, np.full(len(r), b - a), (2, 4)); out.append(np.concatenate([r, v], 1))
    return np.array(out)


MODE = os.environ.setdefault('BASTION_J2_MODE', sys.argv[1] if len(sys.argv) > 1 else '')
if MODE == 'world':
    from tools import build_designed_world
    build_designed_world.propagate = pool_motion


def world(argv):
    sys.path.insert(0, str(Path(argv[argv.index('--setup-cache') + 1])/'schema-validator/installed'))       # as build_designed_world.main does
    from adapter import trajectory
    trajectory.GmatOrbits = j2.gmat_class(); spec = json.loads(build_designed_world.SPEC.read_text(encoding='utf-8')); n = {}
    for name in ('eligible', 'bystanders'):
        k = argv.index(f'--{name}'); n[name] = int(argv[k + 1]); del argv[k:k + 2]
    spec['selection'] = n; spec['conditions']['eligible_count'][0] = n['eligible']
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)/'spec.json'; path.write_text(json.dumps(spec), encoding='utf-8'); sys.argv = ['build_designed_world.py', *argv, '--spec', str(path)]
        return build_designed_world.main()


def check():
    from od import m4, orbit
    rng = np.random.default_rng(5); n = 40; mu = orbit.MU; r, v = [], []
    for _ in range(n):
        a, e = rng.uniform(6.95e6, 8.2e6), rng.uniform(0, .05); q = np.linalg.qr(rng.normal(size=(3, 3)))[0]; r.append(a*(1 - e)*q[0]); v.append(np.sqrt(mu/a*(1 + e)/(1 - e))*q[1])
    r, v = np.array(r), np.array(v); g = j2.gmat_class()([('body', i, dict(position_m=a.tolist(), velocity_m_s=b.tolist()), None) for i, (a, b) in enumerate(zip(r, v))], '2026-10-12T00:00:00Z', mu)
    for t in (60., 3600., 7200., 18000.):
        while g.time < t - 1e-6:
            s = np.array(g.step(2.))
        x, w, _ = j2.propagate(r, v, t); y = j2.two_body(r, v, t)[0]; z = m4.Kepler(r, v).at(np.array([t]), slice(None))[:, 0]; f = lambda d: f'{np.linalg.norm(d, axis=1).max():.4g}'
        print(f't {t:6.0f} s, largest of {n}: numerical J2 {f(x - s[:, :3])} m, {f(w - s[:, 3:])} m/s; quick search {f(z - s[:, :3])} m; point mass {f(y - s[:, :3])} m')
    big = np.repeat(r, 500, 0), np.repeat(v, 500, 0); t = time.perf_counter(); j2.propagate(*big, 7200.); print(f'{(time.perf_counter() - t)/len(big[0])*1e6:.1f} us per orbit over 2 h')


if __name__ == '__main__':
    rest = sys.argv[2:]
    if MODE == 'check':
        check(); raise SystemExit
    if MODE == 'world':
        raise SystemExit(world(rest))
    from tools import run_od, score_od
    raise SystemExit(dict(run_od=run_od, score_od=score_od)[MODE].main(rest))
