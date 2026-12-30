"""THROW-AWAY prototype (#159): M1 to M3 of one observing satellite on the phone, with the app as it is (bastion.phone-link/3).

The phone runs 1 or 2 of the satellites, one OnPhone with its own link thread for each; the others run on the computer and never wait for the
phone. Today's app serves one connection at a time, so the threads that share a phone take turns (turns=True); with an app that serves
connections in parallel, turns=False lets them work at once. Every answer goes through stage.phone.check_tracks before it reaches anybody.

OnPhone has the four methods of live-two-satellites/onboard.OnComputer. The images of a stretch are kept and sent as one job: at the end of the
stretch and, with every_s, also while it runs (all images of the stretch so far, so M2 sees every spot, as on the computer). The app keeps no star
memory between jobs, so every job starts with the warm-up images (search off, remember on). Nothing blocks the clock: the passes of a stretch arrive with a later call of picture() or end_stretch(). After the
last picture of the prepared world, finish() waits for what the phone still owes.
If the phone is gone, finished stretches wait here (at most keep_images images) and are sent when it is back.
"""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import uuid
import zlib

import numpy as np

SIM = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SIM))
from od import data  # noqa: E402
from stage import phone, phone_data  # noqa: E402

FOREVER = -1e12          # forget_before: forget nothing by time (the memory drops its oldest image itself)
TURNS = {}               # address of a phone -> lock: one job at a time
POSITION_M = 1.0         # largest difference of a satellite position in an answer from the one sent


def who_is_there(host='127.0.0.1', port=8800):
    """The name in the phone's hello, or None. The phone says hello only to a job, so one without content is sent and the line closed: the app
    notes it as an error on its screen."""
    link = phone.SocketLink(host, port); end = time.monotonic() + phone.SILENCE_S
    try:
        link.open(end); link.send(dict(type='job', protocol=phone.PROTOCOL, run_id='hello'), b'0'); message, _ = link.receive(end)
        return phone.clean(message.get('device'), 40) or None if message.get('type') == 'hello' else None
    except phone.PhoneLost:
        return None
    finally:
        link.close()


class Stretch:
    def __init__(self, level=1):
        self.level, self.refused = level, 0
        self.messages, self.hashes, self.payloads, self.done = [], [], [], []
        self.searched, self.newest, self.sent_at, self.states, self.rate, self.tries = 0, None, None, None, None, 0

    def add(self, image, r, t, bodies, search):
        x = phone_data.Image(0, float(t), FOREVER, search, True, np.asarray(r, float),
                             np.zeros((0, 4)) if bodies is None else np.asarray(bodies, float).reshape(-1, 4), image)
        message, payload = phone_data.image_message(x, 0)
        if self.level != 1:          # same picture, packed otherwise (0: stored, for the measurement of unpacking)
            raw = zlib.decompress(payload); payload = zlib.compress(raw, self.level)
            message = json.dumps(dict(type='image', event=0, raw=len(raw), bytes=len(payload))).encode() + b'\n' + payload
        self.messages.append(message); self.payloads.append(payload); self.searched += search; self.newest = float(t)


class OnPhone:
    place = '手機'

    def __init__(self, optics, stars, flux, false_per_sr, host='127.0.0.1', port=8800, every_s=None, retry_s=3.0, keep_images=1500, verbose=True, turns=True, hold=False, level=1):
        self.optics, self.stars, self.flux, self.false = optics, np.asarray(stars, float), np.asarray(flux, float), false_per_sr
        self.address, self.every_s, self.retry_s, self.keep, self.verbose = (host, port), every_s, retry_s, keep_images, verbose
        self.state, self.device, self.news, self.jobs, self.dropped = 'unknown', None, [], [], 0
        self.lock = threading.Condition(); self.pending, self.out, self.closed = [], [], False
        self.tracks, self.want = [], False
        self.turns, self.hold, self.level, self.current = turns, hold, level, Stretch(level)
        self.thread = threading.Thread(target=self._work, name='phone', daemon=True); self.thread.start()

    # ---- the four methods of OnComputer
    def start_stretch(self):
        with self.lock:
            self.current, self.tracks, self.want = Stretch(self.level), [], False

    def remember(self, image, r, t, bodies):
        self.current.add(image, r, t, bodies, False)

    def picture(self, image, r, t, bodies, states, rate):
        with self.lock:
            x = self.current; x.add(image, r, t, bodies, True); x.states, x.rate = states, rate
            if x.sent_at is None:
                x.sent_at = float(t)
            if self.every_s is not None and t - x.sent_at >= self.every_s:
                self.want = True; x.sent_at = float(t); self.lock.notify_all()
            done = [] if self.hold else self._drain(); tracks = list(self.tracks)
        nothing = dict(kind=np.zeros(0, np.int32), u=np.zeros(0), v=np.zeros(0), sigma_rad=np.zeros(0), direction=np.zeros((0, 3)))   # the app returns no spots
        return nothing, tracks, done, dict(m1=0.0, m2=0.0)

    def end_stretch(self, states, rate, wait=False):
        with self.lock:
            x, self.current, self.want = self.current, Stretch(self.level), False
            if x.searched:
                x.states, x.rate = states, rate; self.pending.append(x)
                while len(self.pending) > 1 and sum(len(p.messages) for p in self.pending) > self.keep:
                    self.pending.pop(0); self.dropped += 1; self._say('手機不在太久，丟掉最舊的一段影像')
                self.lock.notify_all()
        if wait:
            return self.finish()
        with self.lock:
            self.tracks = []
            return [] if self.hold else self._drain()

    def take(self):
        """The passes that have arrived and were not handed out yet. With hold=True this is the only way to get them."""
        with self.lock:
            return self._drain()

    def _drain(self):
        out, self.out = self.out, []
        return out

    def finish(self, timeout=200.0):
        """Waits for the stretches the phone still owes (not while it is gone) and returns the passes."""
        with self.lock:
            end = time.monotonic() + timeout
            while self.pending and self.state != 'gone' and time.monotonic() < end:
                self.lock.wait(0.2)
            self.tracks = []
            return [] if self.hold else self._drain()

    # ---- what the page or a test can ask
    def take_news(self):
        with self.lock:
            out, self.news = self.news, []
        return out

    def waiting(self):
        return len(self.pending)

    def close(self):
        with self.lock:
            self.closed = True; self.lock.notify_all()

    # ---- the link, in its own thread
    def _say(self, text):
        self.news.append(text)
        if self.verbose:
            print('[phone]', text, flush=True)

    def _work(self):
        while True:
            with self.lock:
                while not (self.closed or self.pending or self.want):
                    self.lock.wait(0.5)
                if self.closed:
                    return
                final = bool(self.pending); x = self.pending[0] if final else self.current
                self.want = False
                part = x.messages[:], x.payloads[:], x.newest, x.states, x.rate
            try:
                tracklets, candidates, seconds = self._job(*part, x.tries)
                with self.lock:
                    if self.state == 'gone':
                        self._say(f'手機回來了，補算 {len(self.pending)} 段')
                    self.state = 'ok'
                    self._take(x, tracklets, candidates, part[2], final, seconds)
                    if final and x in self.pending:
                        self.pending.remove(x)
                    self.lock.notify_all()
            except Exception as error:          # whatever goes wrong, this thread lives on and says so
                with self.lock:
                    text = str(error) or type(error).__name__
                    if self.state != 'gone':
                        self.state = 'gone'; self._say(f'手機不在：{text}。手機上的衛星暫停，其他衛星照常更新星表')
                    if final:
                        x.tries += 1
                        link = isinstance(error, OSError) or isinstance(error, phone.PhoneLost) and not text.startswith(('手機回報錯誤', '手機傳回'))
                        x.refused += not link               # a lost line is not a refusal of this input
                        if x.refused >= 2 and x in self.pending:
                            self.pending.remove(x); self.dropped += 1; self._say(f'同一段影像兩次得不到可用的結果（{text}），丟掉')
                    self.lock.notify_all()
                    if not self.closed:
                        self.lock.wait(self.retry_s)

    def _job(self, messages, payloads, newest, states, rate, tries):
        start = time.perf_counter()
        times = [float(np.frombuffer(zlib.decompressobj().decompress(p, 8*17), '<f8', 17)[1]) for p in (payloads[0], payloads[-1])]
        buffer = io.BytesIO(); empty = np.zeros(0)
        np.savez(buffer, t=empty, observer=np.zeros(0, np.int64), u=np.zeros((0, 3)), sigma=empty, step=np.float64(states.step),
                 states=np.ascontiguousarray(states.states, float), satellite=np.zeros(1, np.int64),
                 optics=np.array([[*messages_size(payloads[0]), *self.optics]], float), star_direction=self.stars, star_counts=self.flux[None])
        payload = buffer.getvalue()
        summed = hashlib.sha256()
        for p in payloads:
            summed.update(p)
        job = dict(run_id=uuid.uuid4().hex[:12], observers=[0], rates_hz=[float(rate)], false_per_sr=None if self.false is None else [float(self.false)],
                   provenance=dict(source='phone-live', settings=dict(window_s=[times[0], times[-1]])), images=dict(count=len(messages), events=1, sha256=summed.hexdigest()))
        fd, path = tempfile.mkstemp(prefix='bastion-phone-live-')
        link = phone.SocketLink(*self.address)
        try:
            with os.fdopen(fd, 'wb') as f:
                f.writelines(messages)
            with TURNS.setdefault(self.address, threading.Lock()) if self.turns else contextlib.nullcontext():
                start = time.perf_counter()
                raw = phone.fetch(link, job, payload, 60 + 0.3*len(messages)*(1 + tries), self._report, path)
        finally:
            link.close()
            for _ in range(50):     # Windows: the sending thread may hold the file for a moment
                try:
                    os.remove(path); break
                except OSError:
                    time.sleep(0.1)
        tracklets, candidates, _ = self._checked(raw, job, payload, states)
        seconds = time.perf_counter() - start
        self.jobs.append(dict(run_id=job['run_id'], images=len(messages), up_bytes=sum(map(len, messages)) + len(payload), down_bytes=len(raw), seconds=seconds, tracklets=len(tracklets)))
        return tracklets, candidates, seconds

    def _checked(self, raw, job, payload, states):
        """The answer, after phone.check_tracks: this job, this world, this observer, times inside the pictures sent, positions as sent."""
        with tempfile.TemporaryDirectory(prefix='bastion-phone-live-') as folder:
            path = Path(folder)/'tracks.bin'; path.write_bytes(raw)
            phone.check_tracks(path, job, payload, states, POSITION_M)
            return data.read_tracks(path)

    def _report(self, **what):
        if what.get('device'):
            self.device = what['device']

    def _take(self, x, tracklets, candidates, newest, final, seconds):
        """The rule of OnComputer.finish, for the tracks of one answer."""
        open_tracks = []
        for y, c in zip(tracklets, candidates):
            if not (final or newest - y.t_end > data.PASS_GAP_S):
                open_tracks.append(y); continue
            if not any(y.t_start <= d.t_end and d.t_start <= y.t_end and float(np.linalg.norm(y.u[0] - d.u[0])) < .02 for d in x.done):
                x.done.append(y); self.out.append((y, c, 1e3*seconds/len(tracklets)))
        if x is self.current:
            self.tracks = open_tracks


def messages_size(payload):
    """width, height of the image in a payload."""
    head = np.frombuffer(zlib.decompressobj().decompress(payload, 8*17), '<f8', 17)
    return head[6], head[7]
