"""THROW-AWAY prototype (#159): the engine without a page, for numbers.   python -B run.py --pictures <folder> --speed 0 --out <file.json>"""
import argparse
import json
from pathlib import Path
import signal
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from engine import Engine, load_world  # noqa: E402


def options(q):
    q.add_argument('--pictures', type=Path, required=True, help='folder written by pictures.py'); q.add_argument('--hours', type=float, default=None, help='stop at this simulated hour; without it: when the pictures end')
    q.add_argument('--speed', type=float, default=1., help='times real time; 0: as fast as it goes'); q.add_argument('--view', type=int, default=640); q.add_argument('--show', type=int, default=2, help='so many satellites send their picture to the page')
    q.add_argument('--threads', type=int, default=0, help='satellites worked on at the same time; 0: one each, at most the cores less 2')
    q.add_argument('--machine', help='what it is computed on, shown on the page, e.g. 筆電')
    q.add_argument('--state', type=Path, help='keep the catalogue in this file: go on from it, save it regularly'); q.add_argument('--prepared', type=Path, help='catalogue made beforehand by prepare.py from ideal measurements')


def build(a, publish):
    return Engine(load_world(a.pictures), publish, a.speed, a.view, limit_s=None if a.hours is None else round(a.hours*3600), threads=a.threads, show=a.show, prepared=a.prepared, state=a.state, machine=a.machine)


def stop_on_interrupt(engine):
    """Ctrl+C, Ctrl+Break, closing: finish the picture in work, save, end."""
    def stop(*_):
        engine.stop = True
    for s in ('SIGINT', 'SIGBREAK', 'SIGTERM'):
        if hasattr(signal, s):
            signal.signal(getattr(signal, s), stop)


if __name__ == '__main__':
    q = argparse.ArgumentParser(); options(q); q.set_defaults(speed=0., show=0, view=0); q.add_argument('--out', type=Path); a = q.parse_args()

    def show(e):
        for s in e.get('said') or []:
            print(f'{s["t"]/3600:6.3f} h  {s["text"]}', flush=True)
    E = build(a, show); stop_on_interrupt(E); E.run(); s = E.score(); s.update(wall_s=E.wall)
    print(json.dumps({k: v for k, v in s.items() if k != 'objects'}, default=lambda x: x.item())); [print(x) for x in s['objects'] if x['passes_possible'] >= 3 or 'orbit' in x]
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True); a.out.write_text(json.dumps(s, default=lambda x: x.item()), encoding='utf-8')
