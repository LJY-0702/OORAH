"""A stand-in for the phone app (V2-07): its own process, reached only through the link of phone.py.

    python Simulation/stage/simulated_phone.py [--fault slow|disconnect|silent|corrupt|wrong-world] [--delay 60]

Prints `port N`, serves one job and ends. It computes M2 and M3 from the received bytes; it is not told where the world is.
"""
import argparse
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

from od import data, m2, m3
from stage.phone import PROTOCOL, job_mark

FAULTS = {'none': '', 'slow': 'answers --delay seconds late', 'disconnect': 'goes away in the middle of M3',
          'silent': 'stops answering, line stays open', 'corrupt': 'one damaged byte', 'wrong-world': 'a file made from another scenario'}
DEVICE = '模擬手機（這台筆電上的另一個程式）'
ACCEPT_S = 60


def compute(job, payload, progress):
    """tracks.bin of the job, as (tracklets, candidates, metadata)."""
    with np.load(io.BytesIO(payload), allow_pickle=False) as z:
        measurements = data.Measurements(z['t'], z['observer'], z['u'], z['sigma'])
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
    a = ap.parse_args(argv)
    with socket.create_server(('127.0.0.1', a.port)) as server:
        print(f'port {server.getsockname()[1]}', flush=True)
        server.settimeout(ACCEPT_S)
        line, _ = server.accept()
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
                os._exit(0)     # the laptop has closed the line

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
    if job.get('protocol') != PROTOCOL:     # before any other field is used: another version may have other fields
        send(dict(type='error', message=f'筆電用 {job.get("protocol")}，手機用 {PROTOCOL}'))
        line.shutdown(socket.SHUT_WR)
        stream.read()
        return 1
    send(dict(type='hello', device=DEVICE))
    threading.Thread(target=heartbeat, daemon=True).start()
    tracklets, candidates, meta = compute(job, payload, progress)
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
