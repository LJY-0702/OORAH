"""THROW-AWAY prototype (#159): a catalogue as it would stand at the start of the shown part, made BEFOREHAND from ideal measurements
(true directions plus 10 arcsec of noise per image; no pictures, no M1, no M2). The page labels it so.

    python -B prepare.py --pictures <folder> --out <prepared.pkl>      (up to the start of the pictures, for their satellites)
New objects are searched for every 10 simulated minutes with the search of the live run (lookback.py).
"""
import argparse
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from engine import Live, find_new, load_world, rolling, rolling_world, write_state  # noqa: E402
import numpy as np  # noqa: E402
from od import native  # noqa: E402

if __name__ == '__main__':
    q = argparse.ArgumentParser(); q.add_argument('--pictures', type=Path, required=True); q.add_argument('--out', type=Path, required=True); a = q.parse_args(); clock = time.time()
    w = load_world(a.pictures); T, n = w.t0, len(w.satellites); index = {o['instance_id']: k for k, o in enumerate(w.scenario['objects'])}
    rows = rolling_world.piece((w.scenario, w.states, 0, 0, T, T)); z = dict(t=rows[:, 0], camera=rows[:, 1].astype(int), who=np.array([index[int(i)] for i in rows[:, 2]]), ra=rows[:, 3], dec=rows[:, 4], cameras=w.states[:, w.N:w.N + n])
    tracklets, who = rolling.measure(z, list(range(n)), T, 42); found = native.find_candidates(tracklets, 1)
    C = Live(None, 24.); due = 600; sent = 0

    def search(now):                                                      # the same search for new objects as in the live run
        upto = len(C.passes); key = C.waiting(now)
        if len(key) < 3:
            return False
        found, _ = find_new(sent, [p.x for p in C.passes[sent:]], key, now); C.accept(found, now, now)
        return upto
    for x, c, k in zip(tracklets, found, who):
        while x.t_end > due:
            sent = search(due) or sent; due += 600
            if due % 1800 == 0:
                print(f'{due/3600:g} h: {len(C.X)} orbits, pool {len(C.pool)}, {time.time() - clock:.0f} s', flush=True)
        C.new_pass(x, c, int(k))
    search(T); C.to(T); C.prepared = len(C.passes); C.number = list(range(1, len(C.X) + 1)); C.updates = [[] for _ in C.number]
    C.prepared_log = dict(C.log, **C.counts()); C.prepared_orbits = len(C.X); C.log = {k: 0 for k in C.log}; C.joins = []                                        # the page counts what happens with pictures only
    write_state(a.out, dict(until=T, satellites=list(w.satellites), catalogue=C))
    print(f'{C.prepared} passes, {len(C.X)} orbits, {len(C.pool)} waiting, {time.time() - clock:.0f} s')
