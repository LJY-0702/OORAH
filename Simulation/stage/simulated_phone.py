"""A stand-in for the phone app (V2-07): its own process, reached only through the link of phone.py.

    python Simulation/stage/simulated_phone.py [--fault slow|disconnect|silent|corrupt|wrong-world] [--delay 60] [--repeat]

Prints `port N`, serves one job and ends; with --repeat it serves one after the other until it is stopped, as the app does. It computes M1 (when it gets images), M2 and M3 from the received bytes; it is not told where the world is.
"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # embedded Python ignores the script folder

import numpy as np

from od import data, m1, m2, m3, star_removal
from stage import phone_data
from stage.phone import PROTOCOL, SPOTS_PROTOCOL, job_mark

FAULTS = {'none': '', 'slow': 'answers --delay seconds late', 'disconnect': 'goes away in the middle of M3',
          'silent': 'stops answering, line stays open', 'corrupt': 'one damaged byte', 'wrong-world': 'a file made from another scenario'}
DEVICE = '模擬手機（這台筆電上的另一個程式）'
ACCEPT_S = 60


def find_spots(z, observers, images):
    """M1 on every image."""
    optics = [star_removal.Optics(*x[2:]) for x in z['optics'].tolist()]
    memory, rows = [star_removal.SkyMemory(o) for o in optics], [np.zeros((0, 6))]
    for x in images:
        k = x.camera
        if not 0 <= k < len(optics) or x.counts.shape[::-1] != tuple(z['optics'][k, :2]):
            raise ValueError('image does not belong to a camera of this job')
        sky = memory[k]
        while sky.frames and sky.frames[0].t < x.forget_before:
            sky.frames.popleft()
        if x.search:
            s = star_removal.by_both(x.counts, x.attitude, x.t, optics[k], z['star_direction'], z['star_counts'][k], sky, x.bodies)
            keep = s['kind'] == m1.TARGET
            rows.append(np.column_stack([np.full(keep.sum(), observers[k]), np.full(keep.sum(), x.t), s['direction'][keep], s['sigma_rad'][keep]]))
        if x.remember:
            sky.add(x.counts, x.attitude, x.t, x.bodies)
    rows = np.concatenate(rows)
    return data.Measurements(rows[:, 1], rows[:, 0].astype(np.int64), rows[:, 2:5], rows[:, 5])


def compute(job, payload, progress, images=None):
    """tracks.bin of the job, as (tracklets, candidates, metadata). images: phone_data.Image one after the other, or None."""
    with np.load(io.BytesIO(payload), allow_pickle=False) as z:
        measurements = data.Measurements(z['t'], z['observer'], z['u'], z['sigma']) if images is None else find_spots(z, job['observers'], images)
        states = np.zeros((len(z['states']), max(job['observers']) + 1, 6))
        states[:, job['observers']] = z['states']
        satellite = np.arange(states.shape[1])
        satellite[job['observers']] = z['satellite']
        observers = data.ObserverStates(float(z['step']), states, satellite)
    rate, density = (values if values is None else np.ones(len(satellite)) for values in (job['rates_hz'], job['false_per_sr']))
    rate[job['observers']] = job['rates_hz']
    if density is not None:
        density[job['observers']] = job['false_per_sr']
    tracklets, _ = m2.link(measurements, observers, rate, false_per_sr=density)
    progress(0, len(tracklets))
    candidates = m3.find_candidates(tracklets, workers=1, progress=lambda f: progress(round(f * len(tracklets)), len(tracklets)))
    return tracklets, candidates, dict(provenance=job['provenance'], job=job_mark(job, payload), device=DEVICE)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--port', type=int, default=0, help='default: any free one')
    ap.add_argument('--fault', choices=FAULTS, default='none', help='; '.join(f'{k}: {v}' for k, v in FAULTS.items() if v))
    ap.add_argument('--delay', type=float, default=60.0, help='seconds, for --fault slow')
    ap.add_argument('--repeat', action='store_true')
    a = ap.parse_args(argv)
    with socket.create_server(('127.0.0.1', a.port)) as server:
        print(f'port {server.getsockname()[1]}', flush=True)
        server.settimeout(None if a.repeat else ACCEPT_S)
        while True:
            line, _ = server.accept()
            try:
                code = serve(line, a)
            except Exception:       # the laptop has closed the line, or sent nonsense
                code = 1
            if not a.repeat:
                return code
            try:
                line.shutdown(socket.SHUT_RDWR)     # ends the heartbeat too
            except OSError:
                pass
            line.close()


def serve(line, a):
    line.settimeout(None)
    stream, lock, state, quiet = line.makefile('rb'), threading.Lock(), dict(done=0, total=None), threading.Event()

    def send(message, content=b''):
        with lock:
            line.sendall(json.dumps(message, ensure_ascii=False).encode() + b'\n' + content)

    def heartbeat():
        while not quiet.wait(1.0):
            try:
                send(dict(type='progress', **state))
            except OSError:
                return          # the laptop has closed the line; the main thread sees it too

    def progress(done, total):
        state.update(done=done, total=total)
        send(dict(type='progress', **state))
        if a.fault == 'disconnect' and done:
            os._exit(1)
        if a.fault == 'silent' and done:
            quiet.set()
            stream.read()       # until the laptop gives up
            os._exit(1)

    job = json.loads(stream.readline())
    payload = stream.read(job['bytes'])
    if job.get('protocol') not in (PROTOCOL, SPOTS_PROTOCOL):     # before any other field is used: another version may have other fields
        send(dict(type='error', message=f'筆電用 {job.get("protocol")}，手機用 {SPOTS_PROTOCOL} 或 {PROTOCOL[-2:]}'))
        line.shutdown(socket.SHUT_WR)
        stream.read()
        return 1
    send(dict(type='hello', device=DEVICE))
    threading.Thread(target=heartbeat, daemon=True).start()
    summed = hashlib.sha256()
    with_images = job['protocol'] == PROTOCOL
    count = job['images']['count'] if with_images else 0

    def images():
        for k in range(count):
            message = json.loads(stream.readline())
            content = stream.read(message['bytes'])
            summed.update(content)
            yield phone_data.read_image(content, message['raw'])
            state.update(images=k + 1)
    try:
        tracklets, candidates, meta = compute(job, payload, progress, images() if with_images else None)
        if with_images and summed.hexdigest() != job['images']['sha256']:
            raise ValueError('checksum differs')
    except ValueError as error:
        quiet.set()
        send(dict(type='error', message=f'收到的影像不對：{error}'))
        line.shutdown(socket.SHUT_WR)
        stream.read()
        return 1
    if a.fault == 'wrong-world':
        meta = json.loads(json.dumps(meta))
        next(x for x in meta['provenance']['inputs'] if x['file'] == 'scenario.json')['sha256'] = '0' * 64
    if a.fault == 'slow':
        time.sleep(a.delay)
    with tempfile.TemporaryDirectory(prefix='bastion-phone-') as folder:
        path = Path(folder) / 'tracks.bin'
        data.write_tracks(path, tracklets, candidates, meta)
        content = bytearray(path.read_bytes())
    if a.fault == 'corrupt':
        content[len(content) // 2] ^= 1
    quiet.set()
    send(dict(type='tracks', bytes=len(content)), bytes(content))
    line.shutdown(socket.SHUT_WR)
    stream.read()               # keep the line until the laptop has everything
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
