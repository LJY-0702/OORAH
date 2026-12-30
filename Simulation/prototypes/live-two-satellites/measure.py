"""THROW-AWAY prototype (#159): how many satellites does this computer keep up with? Nothing is rendered here.

    python -B measure.py --pictures <folder> [--satellites 1 2 4 8] [--count 150] [--out <file.json>]
K satellites work at the same time, each in its own thread on its own state: read the picture from disk, M1, M2, and M3 when a pass is
over (onboard.py). All K read the SAME stretch of pictures (the busiest satellite's), so every one of them has a target in view all the
time: a worst case for M2/M3. Not counted: the catalogue, M4, the pictures for the page. A satellite taking r pictures a second is kept up
with if K satellites together get through at least K*r pictures a second.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from engine import FPS, Camera, OnComputer, load_world, m1, sensor_scene, star_removal  # noqa: E402
import numpy as np  # noqa: E402


def main():
    q = argparse.ArgumentParser(); q.add_argument('--pictures', type=Path, required=True); q.add_argument('--satellites', type=int, nargs='+', default=[1, 2, 4, 8]); q.add_argument('--count', type=int, default=150, help='pictures each satellite works through'); q.add_argument('--out', type=Path); a = q.parse_args()
    w = load_world(a.pictures); scene = sensor_scene.SensorScene(w.scenario, w.path, dict(settings=w.settings, mesh_sphere_albedo={}), *w.stars, observer=0); s = scene.sensor
    optics = star_removal.Optics(s.f, s.f, s.width/2, s.height/2, s.sigma, s.gain, s.top); false = m1.false_alarms_per_sr(s.f); rate = FPS/w.every

    def board():
        return OnComputer(optics, scene.stars, scene.star_e/s.gain, false)
    sizes = [len(Camera(w, k, board()).pictures.main) for k in range(len(w.satellites))]; best = int(np.argmax(sizes)); rows = []
    for n in a.satellites:
        cameras = [Camera(w, best, board()) for _ in range(n)]; frames = sorted(cameras[0].pictures.main)[:a.count]; each = [[] for _ in cameras]

        def work(i):
            for f in frames:
                t = time.perf_counter(); x = cameras[i].step(f, rate, None, 0, False); each[i].append(dict(x['ms'], all=1e3*(time.perf_counter() - t)))
        with ThreadPoolExecutor(n) as pool:
            clock = time.perf_counter(); list(pool.map(work, range(n))); wall = time.perf_counter() - clock
        total = n*len(frames)/wall; ms = {k: round(float(np.median([x[k] for e in each for x in e])), 1) for k in ('all', 'read', 'm1', 'm2')}
        rows.append(dict(satellites=n, pictures=n*len(frames), wall_s=round(wall, 1), pictures_per_s=round(total, 1), keeps_up={str(r): bool(total >= n*r) for r in (1, 2, 5, 10)}, median_ms=ms))
        print(json.dumps(rows[-1]), flush=True)
    top = max(r['pictures_per_s'] for r in rows); out = dict(cores=os.cpu_count(), satellite_of_the_pictures=w.satellites[best], every=w.every, rows=rows, most_satellites={str(r): int(top//r) for r in (1, 2, 5, 10)})
    print('best throughput', top, 'pictures a second ->', out['most_satellites'], '(satellites at 1, 2, 5, 10 pictures a second; beyond the largest tried K this is a division, not a run)')
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True); a.out.write_text(json.dumps(out), encoding='utf-8')


if __name__ == '__main__':
    main()
