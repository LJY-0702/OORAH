"""The link to the phone, seen from the laptop, and the checks a returned tracks file must pass.

Protocol `bastion.phone-link/3`, for images, and `/2`, for spots; a phone serves both. The phone listens, the laptop connects. A message is one line of UTF-8 JSON; when it has
`bytes`, that many raw bytes follow the line.
  laptop -> phone   job {protocol, run_id, observers, rates_hz, false_per_sr, provenance, bytes}   the input: an npz, see world.py;
                    an observer is one camera; rates_hz, false_per_sr: a number for each of them (false_per_sr null: no false alarms);
                    /2: the npz has the spots, the phone runs M2 and M3. /3: the job also has images {count, events, sha256}, the phone
                    runs M1 too, and there follow `count` times image {event, raw, bytes}: see phone_data.py
  phone -> laptop   hello {device}; progress {done, total, images} (tracklets; images done; repeated at least once a second as a sign of life);
                    tracks {bytes}: a tracks.bin; error {message}
The phone's progress comes while images are still being sent.

`adb forward tcp:N tcp:M` makes a phone reachable as 127.0.0.1:N, so SocketLink also serves a real one. To use another
channel, give `fetch` an object with the same four methods: open, send, receive, close.
"""
import hashlib
import json
import socket
import threading
import time

import numpy as np

from od import data

PROTOCOL, SPOTS_PROTOCOL = 'bastion.phone-link/3', 'bastion.phone-link/2'     # with images; with spots, as the first version of the app
SILENCE_S = 5.0             # no byte for this long: disconnected
MAX_LINE, MAX_PAYLOAD = 1 << 20, 1 << 28
MAX_COUNT = 10**6           # tracklets in a progress message


class PhoneLost(Exception):
    """The phone's share will not come; the text says why, for the page."""


def clean(text, most):
    """Text from the phone for the page: printable characters only, and not many."""
    return ''.join(c if c.isprintable() else ' ' for c in str(text)[:most]).strip()


class SocketLink:
    def __init__(self, host, port):
        self.address, self.socket, self.buffer = (host, port), None, b''

    def open(self, end):
        while True:
            try:
                self.socket = socket.create_connection(self.address, timeout=1.0)
                return
            except OSError:
                if time.monotonic() > end:
                    raise PhoneLost('連不上手機') from None
                time.sleep(0.2)

    def send(self, message, payload=b'', timeout=SILENCE_S):
        if payload:
            message = dict(message, bytes=len(payload))
        try:
            self.socket.settimeout(timeout)
            self.socket.sendall(json.dumps(message, ensure_ascii=False).encode() + b'\n' + payload)
        except OSError:
            raise PhoneLost('手機連線中斷') from None

    def stream(self, file, end):
        """Sends a file of messages while another thread receives. The phone takes images as fast as it computes, so only `end` limits it."""
        try:
            with self.socket.dup() as line, open(file, 'rb') as f:      # its own timeout
                while block := f.read(1 << 18):
                    line.settimeout(max(0.001, end - time.monotonic()))
                    line.sendall(block)
        except OSError:
            pass            # the receiving side sees the same end, or the reason the phone gives

    def _more(self, end):
        left = end - time.monotonic()
        if left <= 0:
            raise PhoneLost('手機超過時限')
        try:
            self.socket.settimeout(min(SILENCE_S, left))
            block = self.socket.recv(1 << 16)
        except TimeoutError:
            raise PhoneLost('手機超過時限' if left <= SILENCE_S else '手機沒有回應') from None
        except OSError:
            raise PhoneLost('手機連線中斷') from None
        if not block:
            raise PhoneLost('手機連線中斷')
        self.buffer += block

    def receive(self, end):
        """Next (message, payload); PhoneLost at the time `end`, after SILENCE_S without data, or when the line is closed."""
        while b'\n' not in self.buffer:
            if len(self.buffer) > MAX_LINE:
                raise PhoneLost('手機傳回看不懂的內容')
            self._more(end)
        line, _, self.buffer = self.buffer.partition(b'\n')
        try:
            message = json.loads(line)
            size = message.get('bytes', 0)
        except (ValueError, AttributeError, RecursionError):
            raise PhoneLost('手機傳回看不懂的內容') from None
        if type(size) is not int or not 0 <= size <= MAX_PAYLOAD:
            raise PhoneLost('手機傳回看不懂的內容')
        while len(self.buffer) < size:
            self._more(end)
        payload, self.buffer = self.buffer[:size], self.buffer[size:]
        return message, payload

    def close(self):
        if self.socket:
            try:
                self.socket.shutdown(socket.SHUT_RDWR)      # wakes a receive() that waits in another thread
            except OSError:
                pass
            self.socket.close()


def fetch(link, job, payload, deadline_s, report, images=None):
    """Sends the job and returns the bytes of the phone's tracks file. images: file of image messages, when job['images'] is not None.
    report(device=...), report(done=..., total=...) or report(images=...)."""
    start = time.monotonic()
    end = start + deadline_s
    link.open(min(end, start + SILENCE_S))
    message = dict(job, type='job', protocol=PROTOCOL if job.get('images') else SPOTS_PROTOCOL)
    if not job.get('images'):
        message.pop('images', None)     # protocol 2 has no such field
    link.send(message, payload)
    if images:
        threading.Thread(target=link.stream, args=(images, end), name='phone images', daemon=True).start()
    while True:
        message, content = link.receive(end)
        kind = message.get('type')
        if kind == 'tracks':
            return content
        if kind == 'error':
            raise PhoneLost(f'手機回報錯誤：{clean(message.get("message"), 60)}')
        if kind == 'hello':
            report(device=clean(message.get('device'), 40) or None)
        done, total = message.get('done'), message.get('total')
        if kind == 'progress' and type(done) is type(total) is int and 0 <= done <= total <= MAX_COUNT:
            report(done=done, total=total)
        finished = message.get('images')
        if kind == 'progress' and type(finished) is int and 0 <= finished <= MAX_COUNT:
            report(images=finished)


def job_mark(job, payload):
    """What the phone writes into the metadata of its file as `job`: proof that it was made from this input. It computes both sums from
    what it received; images_sha256, only with images, is over the payloads of all images, one after the other."""
    mark = dict(run_id=job['run_id'], input_sha256=hashlib.sha256(payload).hexdigest())
    return dict(mark, images_sha256=job['images']['sha256']) if job.get('images') else mark


def check_tracks(path, job, payload, observers, position_m):
    """Raises PhoneLost unless the file is an undamaged answer to exactly this job. Returns the number of tracklets.

    position_m: largest accepted error of an observer position. compare.py then compares every field with our own copy."""
    try:
        tracklets, _, meta = data.read_tracks(path)
    except data.WrongVersion as error:
        raise PhoneLost(f'手機傳回的檔案格式版本和筆電不同，{"筆電" if error.newer else "手機"}程式要更新') from None
    except (ValueError, OverflowError, MemoryError, RecursionError):
        raise PhoneLost('手機傳回的檔案損壞') from None
    if not isinstance(meta, dict) or meta.get('provenance') != job['provenance']:
        raise PhoneLost('手機傳回的檔案屬於別的世界或設定')
    if meta.get('job') != job_mark(job, payload):
        raise PhoneLost('手機傳回的檔案不是這一次算的')
    first, last = job['provenance']['settings']['window_s']
    for x in tracklets:
        if x.observer not in job['observers'] or x.t_start < first or x.t_end > last:
            raise PhoneLost('手機傳回的檔案含有別的觀測者或時段')
        pos, _ = observers.at(x.t, np.full(len(x.t), x.observer))
        if np.linalg.norm(pos - x.pos, axis=1).max() > position_m:
            raise PhoneLost('手機傳回的觀測者位置和這個世界不符')
    return len(tracklets)
