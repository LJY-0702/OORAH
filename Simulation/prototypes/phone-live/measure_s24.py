"""The measurement of the first S24+ test: unpacking, M1, M2 + M3, and one against two satellites. Today's app; nothing is built.

    python -B measure_s24.py --phone 8800
The same pictures go three times: A packed as usual (zlib level 1), B stored (level 0, nothing to unpack), C two satellites at once (their
threads take turns, because the app serves one connection). The phone's screen lists each job under its number (run_id): read there
"M1 x 秒" (unpacking + finding) and "M2 x 秒，M3 x 秒". Unpacking = M1 of A - M1 of B. This program prints the whole times seen by the laptop.
"""
import argparse
from pathlib import Path
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check  # noqa: E402
from onphone import OnPhone  # noqa: E402


def one(d, port, level, satellites, turns):
    boards = [OnPhone(d['optics'], d['stars'], d['flux'], d['false'], port=port, level=level, turns=turns, verbose=False) for _ in range(satellites)]
    s = d['stretches'][0]
    for board in boards:
        board.start_stretch()
        for x in s['warm']:
            board.remember(*x)
        for x in s['images']:
            board.picture(*x, d['states'], d['rate'])
    start = time.perf_counter()
    threads = [threading.Thread(target=board.end_stretch, args=(d['states'], d['rate'], True)) for board in boards]
    [t.start() for t in threads]; [t.join() for t in threads]
    wall = time.perf_counter() - start
    jobs = [j for board in boards for j in board.jobs]; state = [board.state for board in boards]
    [board.close() for board in boards]
    return wall, jobs, state


def main():
    q = argparse.ArgumentParser(); q.add_argument('--phone', type=int, required=True); q.add_argument('--pictures', default=check.PICTURES); q.add_argument('--place', type=int, default=1)
    q.add_argument('--seconds', type=int, default=60); q.add_argument('--parallel', action='store_true', help='only for a phone that serves two connections at once'); a = q.parse_args(); a.stretches = 1
    d = check.make_images(a); n = len(d['stretches'][0]['warm']) + len(d['stretches'][0]['images'])
    print(f'{n} pictures a job')
    for name, level, satellites in (('A packed, 1 satellite', 1, 1), ('B stored, 1 satellite', 0, 1), ('C packed, 2 satellites', 1, 2)):
        wall, jobs, state = one(d, a.phone, level, satellites, not a.parallel)
        print(f'{name}: {wall:.2f} s in all, phone {state}')
        for j in jobs:
            print(f'    job {j["run_id"]}: {j["up_bytes"]/1e6:.1f} MB sent, {j["seconds"]:.2f} s, {1e3*j["seconds"]/j["images"]:.1f} ms a picture with the cable')


if __name__ == '__main__':
    main()
