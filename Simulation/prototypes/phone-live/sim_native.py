"""The simulated phone of stage/simulated_phone.py with M1 to M3 of the C++ core, which is what the real app runs. Same options, same link."""
from pathlib import Path
import socket
import sys
import threading
from types import SimpleNamespace

SIM = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SIM))
from od import native, star_removal  # noqa: E402
from stage import simulated_phone as phone  # noqa: E402


class SkyMemory(native.SkyMemory):
    frames = ()          # the jobs of OnPhone never ask to forget by time


phone.star_removal = SimpleNamespace(Optics=star_removal.Optics, SkyMemory=SkyMemory, by_both=native.by_both)
phone.m2 = SimpleNamespace(link=lambda z, observers, rate, false_per_sr=None: (native.link(z, observers, rate, false_per_sr=false_per_sr), None))
phone.m3 = SimpleNamespace(find_candidates=lambda tracklets, workers=1, progress=None: native.find_candidates(tracklets, 1, progress))



def parallel(port):
    """What the app would do after the change listed in README: every connection in its own thread."""
    with socket.create_server(('127.0.0.1', port)) as server:
        print(f'port {server.getsockname()[1]}', flush=True)
        while True:
            line, _ = server.accept()
            threading.Thread(target=one, args=(line,), daemon=True).start()


def one(line):
    with line:
        try:
            phone.serve(line, SimpleNamespace(fault='none', delay=0.0))
        except Exception:       # the laptop has closed the line
            pass


if __name__ == '__main__':
    if '--parallel' in sys.argv:
        parallel(int(sys.argv[sys.argv.index('--port') + 1]))
    raise SystemExit(phone.main())
