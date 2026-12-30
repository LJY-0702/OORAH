"""THROW-AWAY prototype (#159): the live page. Everything on it is computed by engine.py while you watch.

    python -B server.py --pictures <folder> [--port 8765] [--speed 10] [--state <file>]      then open http://127.0.0.1:8765
Stop it with /cmd?stop=1 (the catalogue is saved), Ctrl+C, or by closing the page for --idle seconds.
    ... --record <file.json> [--no-page]   also keep what was shown (one picture every --keep wall seconds) for build_page.py
The clock starts when the page is first opened (with --no-page: at once).
"""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import signal
import sys
import threading
import time
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from run import build, options, stop_on_interrupt  # noqa: E402

CARRIED = ('table', 'times')


def plain(x):
    """NumPy numbers in an event."""
    return x.item()


def merge(older, newer):
    """A tick that is not shown hands its catalogue, timings and log lines to the next one."""
    out = dict(newer, said=(older.get('said') or []) + (newer.get('said') or []))
    for k in CARRIED:
        if out.get(k) is None and older.get(k) is not None:
            out[k] = older[k]
    return out


def thin(events):
    """Only the last of neighbouring ticks."""
    out = []
    for e in events:
        if out and e['type'] == 'tick' and out[-1]['type'] == 'tick':
            out[-1] = merge(out[-1], e)
        else:
            out.append(e)
    return out


def main():
    q = argparse.ArgumentParser(); options(q); q.set_defaults(speed=10.)
    q.add_argument('--port', type=int, default=8765); q.add_argument('--record', type=Path); q.add_argument('--keep', type=float, default=2.0); q.add_argument('--max-wall', type=float, help='stop by itself after so many seconds'); q.add_argument('--no-page', action='store_true'); q.add_argument('--idle', type=float, default=600., help='with a page: stop after so many seconds without a viewer'); a = q.parse_args()
    events, lock, seen = [], threading.Lock(), threading.Event(); kept, held, last = [], [None], [0.]
    looked, quit = [time.time()], threading.Event()

    def publish(e):
        e = dict(e, wall=time.time())
        with lock:
            events.append(e)
            if len(events) > 4000:                                  # a page that was closed; keep the memory small
                events[1:2000] = thin(events[1:2000])
        if a.record:
            if e['type'] == 'tick':
                held[0] = merge(held[0], e) if held[0] else e
                if e['wall'] - last[0] < a.keep:
                    return
                e, held[0], last[0] = held[0], None, e['wall']
            elif held[0]:
                kept.append(held[0]); held[0] = None
            kept.append(e)

    engine = build(a, publish)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, body, kind):
            self.send_response(200); self.send_header('Content-Type', kind); self.send_header('Cache-Control', 'no-store'); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)

        def do_GET(self):
            looked[0] = time.time(); url = urlsplit(self.path); arg = {k: v[0] for k, v in parse_qs(url.query).items()}
            if url.path == '/':
                seen.set(); self.send((HERE/'page.html').read_bytes(), 'text/html; charset=utf-8')
            elif url.path == '/poll':
                n = int(arg.get('n', 0))
                with lock:
                    new, total = events[n:] if 0 < n <= len(events) else events[:1] + events[1:][-200:], len(events)
                self.send(json.dumps(dict(n=total, events=thin(new), paused=engine.paused, speed=engine.speed), default=plain).encode(), 'application/json')
            elif url.path == '/cmd':
                if 'pause' in arg:
                    engine.paused = arg['pause'] == '1'
                if arg.get('speed') in ('0', '1', '5', '10', '30'):
                    engine.speed = float(arg['speed'])
                if arg.get('stop') == '1':
                    engine.stop = True
                self.send(b'{}', 'application/json')
            else:
                self.send_error(404)

    httpd = ThreadingHTTPServer(('127.0.0.1', a.port), Handler); threading.Thread(target=httpd.serve_forever, daemon=True).start()
    print(f'open http://127.0.0.1:{a.port}', flush=True)
    def watch():
        while time.time() - looked[0] < a.idle:
            time.sleep(1)
        print('no viewer: stopping', flush=True); engine.stop = True; quit.set(); seen.set()
    if not a.no_page:
        threading.Thread(target=watch, daemon=True).start(); seen.wait()
    if a.max_wall:
        timer = threading.Timer(a.max_wall, setattr, (engine, 'stop', True)); timer.daemon = True; timer.start()
    stop_on_interrupt(engine); engine.run(); signal.signal(signal.SIGINT, signal.default_int_handler)
    score = engine.score(); score.update(wall_s=engine.wall, hours=a.hours, speed=a.speed)
    print(json.dumps({k: v for k, v in score.items() if k != 'objects'}, default=plain), flush=True)
    if a.record:
        a.record.parent.mkdir(parents=True, exist_ok=True)
        a.record.write_text(json.dumps(dict(recorded=time.strftime('%Y-%m-%d %H:%M'), machine=a.machine, events=kept, score=score), default=plain), encoding='utf-8')
    if not a.no_page:
        print(f'done; the page server closes {a.idle:.0f} s after the last viewer, or with Ctrl+C', flush=True)
        try:
            while not quit.wait(1):
                pass
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
