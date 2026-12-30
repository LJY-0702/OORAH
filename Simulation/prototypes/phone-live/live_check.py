"""One prepared world twice: every satellite on the computer, then one or two of them on the (simulated) phone. Every pass, and the object
the score names it, must be the same; the phone's may come later, but all of them before the world ends.

    python -B live_check.py --pictures <folder of pictures.py> [--places 1,2] [--parallel]
Two processes (this one with the simulated phone as a thread, and the search for new objects).
"""
import argparse
import os
from pathlib import Path
import sys
import threading
import time

os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent/'live-two-satellites')]
import engine  # noqa: E402
import live_phone  # noqa: E402
import sim_native  # noqa: E402


def one(cls, a):
    clock = time.perf_counter(); said = []
    E = cls(engine.load_world(a.pictures), lambda e: said.extend(s['text'] for s in e.get('said') or [] if s['kind'] == 'phone'), speed=0, show=0)
    E.run(); passes = sorted((p['camera'], round(p['t'], 2), p['n'], p['who']) for p in E.passes_said)
    return E, passes, dict(seconds=round(time.perf_counter() - clock), pictures=E.images, false_tracks=int(E.false_tracks), orbits=len(E.C.X), said=said[:8])


def main():
    q = argparse.ArgumentParser(); q.add_argument('--pictures', type=Path, required=True); q.add_argument('--places', default='1,2'); q.add_argument('--port', type=int, default=8799)
    q.add_argument('--parallel', action='store_true'); a = q.parse_args()
    serve = (lambda: sim_native.parallel(a.port)) if a.parallel else (lambda: sim_native.phone.main(['--port', str(a.port), '--repeat']))
    threading.Thread(target=serve, daemon=True).start()
    _, computer, info = one(engine.Engine, a); print('computer', info, flush=True)
    P = live_phone.PhoneEngine; P.on_phone, P.port, P.turns = {int(k) for k in a.places.split(',')}, a.port, not a.parallel
    E, phone, info = one(P, a); print('phone', info, flush=True)
    for k, b in E.phones.items():
        print(f'  place {k}: {b.state}, {len(b.jobs)} jobs, {sum(j["images"] for j in b.jobs)} pictures sent, {sum(j["seconds"] for j in b.jobs):.1f} s in jobs, owed {b.waiting()}, dropped {b.dropped}')
    print('passes computer', len(computer), 'phone', len(phone), 'SAME' if computer == phone else 'DIFFERENT')
    if computer != phone:
        print(' only computer', sorted(set(computer) - set(phone)), '\n only phone', sorted(set(phone) - set(computer)))


if __name__ == '__main__':
    main()
