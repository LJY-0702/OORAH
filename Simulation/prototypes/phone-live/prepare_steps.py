"""live-two-satellites/prepare.py in pieces: the same steps in the same order, saved after each, for a computer that may only run a short time.

    python -B prepare_steps.py --pictures <folder> --out <prepared.pkl>      (again until it says done; exit 2: not finished)
"""
import argparse
from pathlib import Path
import pickle
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent/'live-two-satellites'))
from engine import Live, load_world, rolling, rolling_world, write_state  # noqa: E402
import numpy as np  # noqa: E402
from od import native  # noqa: E402


def main():
    q = argparse.ArgumentParser(); q.add_argument('--pictures', type=Path, required=True); q.add_argument('--out', type=Path, required=True); q.add_argument('--budget', type=float, default=120.); a = q.parse_args()
    clock = time.time(); part = a.out.with_suffix('.steps')

    def keep(s):
        part.with_suffix('.tmp').write_bytes(pickle.dumps(s)); part.with_suffix('.tmp').replace(part)

    w = load_world(a.pictures); T, n = w.t0, len(w.satellites)
    if part.is_file():
        s = pickle.loads(part.read_bytes())                                 # our own file
    else:
        index = {o['instance_id']: k for k, o in enumerate(w.scenario['objects'])}
        rows = rolling_world.piece((w.scenario, w.states, 0, 0, T, T)); z = dict(t=rows[:, 0], camera=rows[:, 1].astype(int), who=np.array([index[int(i)] for i in rows[:, 2]]), ra=rows[:, 3], dec=rows[:, 4], cameras=w.states[:, w.N:w.N + n])
        tracklets, who = rolling.measure(z, list(range(n)), T, 42); s = dict(tracklets=tracklets, who=who, found=[], C=Live(None, 6.), next=0, due=9000); keep(s)
        print(f'{len(tracklets)} passes measured, {time.time() - clock:.0f} s', flush=True)
    while len(s['found']) < len(s['tracklets']):
        if time.time() - clock > a.budget:
            keep(s); print(f'orbit candidates {len(s["found"])}/{len(s["tracklets"])}', flush=True); return 2
        s['found'] += native.find_candidates(s['tracklets'][len(s['found']):len(s['found']) + 5], 1)
    C = s['C']
    while s['next'] < len(s['tracklets']):
        x, c, k = s['tracklets'][s['next']], s['found'][s['next']], s['who'][s['next']]
        while x.t_end > s['due']:
            if time.time() - clock > a.budget:
                keep(s); print(f'catalogue at pass {s["next"]}/{len(s["tracklets"])}', flush=True); return 2
            C.discover(s['due']); print(f'{s["due"]/3600:g} h: {len(C.X)} orbits, pool {len(C.pool)}, {time.time() - clock:.0f} s', flush=True); s['due'] += 3600; keep(s)
        C.new_pass(x, c, int(k)); s['next'] += 1
    if time.time() - clock > a.budget:
        keep(s); return 2
    C.discover(T); C.to(T); C.prepared = len(C.passes); C.number = list(range(1, len(C.X) + 1)); C.updates = [[] for _ in C.number]
    write_state(a.out, dict(until=T, satellites=list(w.satellites), catalogue=C))
    part.unlink(); print(f'done: {C.prepared} passes, {len(C.X)} orbits, {len(C.pool)} waiting'); return 0


if __name__ == '__main__':
    raise SystemExit(main())
