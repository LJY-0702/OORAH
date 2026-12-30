"""The same images through OnComputer and OnPhone (+ simulated phone), then the phone gone and back. Development world 1 only.

    python -B check.py --pictures <folder of pictures.py> [--place 1] [--seconds 40] [--stretches 2]
Two processes (this one and the simulated phone).
"""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
HERE = Path(__file__).resolve().parent
SIM = HERE.parents[1]
sys.path[:0] = [str(SIM), str(SIM/'prototypes/live-two-satellites'), str(HERE)]
import numpy as np  # noqa: E402
import engine  # noqa: E402
from adapter import sensor_scene  # noqa: E402
import pictures  # noqa: E402
from od import data, m1, star_removal  # noqa: E402
from onboard import OnComputer  # noqa: E402
from onphone import OnPhone  # noqa: E402

PICTURES = SIM / 'outputs/live/pictures-demo'


def make_images(a):
    """The first stretches of one satellite of a prepared set (pictures.py): warm-up pictures and pictures, as engine.Camera gives them to a board."""
    world = engine.load_world(a.pictures); k = a.place; sat = pictures.Satellite(world.folder, k, world.meta)
    scene = sensor_scene.SensorScene(world.scenario, world.path, dict(settings=world.settings, mesh_sphere_albedo={}), *world.stars, observer=k); q = scene.sensor

    def image(frame, offset, length):
        x = sat.read(offset, length); return x['image'], x['r'], frame/engine.FPS, x['bodies']

    stretches = []
    for stretch, (first, last) in sorted(sat.stretches.items())[:a.stretches]:
        frames = sorted(f for f, (_, _, s) in sat.main.items() if s == stretch and f < first + a.seconds*engine.FPS)
        stretches.append(dict(warm=[image(f, o, n) for f, o, n in sat.warm.get(stretch, [])], images=[image(f, *sat.main[f][:2]) for f in frames]))
    return dict(optics=star_removal.Optics(q.f, q.f, q.width/2, q.height/2, q.sigma, q.gain, q.top), stars=scene.stars, flux=scene.star_e/q.gain, false=m1.false_alarms_per_sr(q.f),
                states=data.ObserverStates(10., world.states[:, [world.N + k]]), rate=engine.FPS/world.every, stretches=stretches)


def run(board, d, stretch):
    board.start_stretch()
    for x in stretch['warm']:
        board.remember(*x)
    done, per_image = [], []
    for x in stretch['images']:
        a = time.perf_counter(); _, _, new, _ = board.picture(*x, d['states'], d['rate']); per_image.append(time.perf_counter() - a); done += new
    a = time.perf_counter(); done += board.end_stretch(d['states'], d['rate'], **({'wait': True} if isinstance(board, OnPhone) else {})); end_s = time.perf_counter() - a
    return done, float(np.median(per_image)) if per_image else 0., end_s


def compare(computer, phone_done):
    """Largest differences between the passes of the two, matched by start time and first direction."""
    out = dict(passes_computer=len(computer), passes_phone=len(phone_done), samples_equal=True, direction=0., state_m=0., candidates=[])
    left = list(phone_done)
    for y, c, _ in computer:
        k = next((k for k, (z, _, _) in enumerate(left) if z.t_start == y.t_start and np.linalg.norm(z.u[0] - y.u[0]) < 1e-3), None)
        if k is None:
            out['samples_equal'] = False; continue
        z, e, _ = left.pop(k)
        if z.n_detections != y.n_detections or len(z.t) != len(y.t):
            out['samples_equal'] = False; continue
        out['direction'] = max(out['direction'], float(np.abs(z.u - y.u).max())); out['candidates'].append([len(c.chi2), len(e.chi2)])
        if len(c.chi2) == len(e.chi2) and len(c.chi2):
            out['state_m'] = max(out['state_m'], float(np.abs(c.states[:, :3] - e.states[:, :3]).max()))
    out['samples_equal'] &= not left
    return out


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0)); return s.getsockname()[1]


def start_phone(program, port):
    p = subprocess.Popen([sys.executable, '-B', str(program), '--port', str(port), '--repeat'], stdout=subprocess.PIPE, text=True)
    p.stdout.readline()
    return p


def main():
    q = argparse.ArgumentParser(); q.add_argument('--pictures', type=Path, default=PICTURES, help='folder written by pictures.py'); q.add_argument('--place', type=int, default=1, help='satellite of the set')
    q.add_argument('--seconds', type=int, default=40)
    q.add_argument('--stretches', type=int, default=2); q.add_argument('--phone', type=int, help='port of a real phone after adb forward; no simulated phone and no gone/back part'); q.add_argument('--every-s', type=float, default=None); q.add_argument('--python-phone', action='store_true', help='also the unchanged simulated_phone.py')
    a = q.parse_args(); clock = time.perf_counter()
    d = make_images(a); print('images', [len(s['images']) for s in d['stretches']], f'ready after {time.perf_counter() - clock:.0f} s', flush=True)
    args = d['optics'], d['stars'], d['flux'], d['false']
    computer = OnComputer(*args); reference = [run(computer, d, s) for s in d['stretches']]
    print('computer passes', [len(r[0]) for r in reference], flush=True)
    result = {}
    if a.phone:
        board = OnPhone(*args, port=a.phone, every_s=a.every_s); got = [run(board, d, s) for s in d['stretches']]
        result = dict(device=board.device, state=board.state, stretches=[compare(r[0], g[0]) for r, g in zip(reference, got)], end_stretch_s=[round(g[2], 2) for g in got], jobs=board.jobs)
        print(json.dumps(result, ensure_ascii=False, indent=1)); print(f'total {time.perf_counter() - clock:.0f} s'); board.close(); return
    programs = [('native', HERE/'sim_native.py')] + ([('python', SIM/'stage/simulated_phone.py')] if a.python_phone else [])
    for name, program in programs:
        port = free_port(); phone = start_phone(program, port)
        try:
            board = OnPhone(*args, port=port, every_s=a.every_s)
            got = [run(board, d, s) for s in d['stretches']]
            result[name] = dict(state=board.state, stretches=[compare(r[0], g[0]) for r, g in zip(reference, got)], end_stretch_s=[round(g[2], 2) for g in got], picture_ms=[round(1e3*g[1], 1) for g in got], jobs=board.jobs)
            board.close()
        finally:
            phone.kill(); phone.wait()
    # two satellites on one phone: the same stretch twice at the same time
    port = free_port(); phone = start_phone(HERE/'sim_native.py', port)
    try:
        boards = [OnPhone(*args, port=port) for _ in range(2)]; s = d['stretches'][0]
        for board in boards:
            board.start_stretch()
            for x in s['warm']:
                board.remember(*x)
            for x in s['images']:
                board.picture(*x, d['states'], d['rate'])
        t = time.perf_counter()
        for board in boards:
            board.end_stretch(d['states'], d['rate'])
        returned = time.perf_counter() - t; got = [board.finish() for board in boards]
        result['two_on_one_phone'] = dict(end_stretch_returned_s=round(returned, 3), both_done_s=round(time.perf_counter() - t, 2), stretches=[compare(reference[0][0], g) for g in got], states=[b.state for b in boards])
        for board in boards:
            board.close()
    finally:
        phone.kill(); phone.wait()
    # gone and back: stretch 1 with no phone, then the phone again
    port = free_port(); board = OnPhone(*args, port=port, retry_s=0.5); gone = run(board, d, d['stretches'][0]); state_gone, waiting = board.state, board.waiting()
    phone = start_phone(HERE/'sim_native.py', port)
    try:
        back_done = []; end = time.monotonic() + 60
        while board.waiting() and time.monotonic() < end:
            time.sleep(0.2)
        back_done = board.end_stretch(d['states'], d['rate'])
        result['gone_and_back'] = dict(state_gone=state_gone, passes_while_gone=len(gone[0]), waiting=waiting, end_stretch_s=round(gone[2], 1), state_back=board.state,
                                       late=compare(reference[0][0], back_done), dropped=board.dropped, news=board.take_news())
        board.close()
    finally:
        phone.kill(); phone.wait()
    print(json.dumps(result, ensure_ascii=False, indent=1)); print(f'total {time.perf_counter() - clock:.0f} s')


if __name__ == '__main__':
    main()
