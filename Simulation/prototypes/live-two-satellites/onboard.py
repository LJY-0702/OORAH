"""THROW-AWAY prototype (#159): the one place where the work of ONE observing satellite runs: M1, M2, M3. Today: this computer. Later: the phone.

In: the picture, the camera's own attitude and position, the time, the discs of Earth, Sun and Moon, the star table.
Out: the spots, the running tracks, and for each finished pass the tracklet with its M3 candidates. Only that reaches the shared catalogue.
Nothing here reads truth. To move a satellite to the phone, give another class with the same four methods; the engine uses nothing else.
"""
import time

import numpy as np

from od import data, m1, native


KEEP_S = 60


def keep_from(t, spans):
    cut = t - KEEP_S
    for a, b in sorted(spans, key=lambda s: -s[1]):
        if b >= cut:
            cut = min(cut, a)
    return cut


class OnComputer:
    place = '電腦'

    def __init__(self, optics, stars, flux, false_per_sr):
        self.optics, self.stars, self.flux, self.false = optics, stars, flux, false_per_sr; self.memory = native.SkyMemory(optics); self.start_stretch()

    def start_stretch(self):
        """The clock jumped (or starts): earlier spots and tracks are over, the star memory is rebuilt by remember()."""
        self.memory = native.SkyMemory(self.optics); self.spots, self.tracks, self.done, self.n, self.since = [], [], [], 0, None

    def remember(self, image, r, t, bodies):
        self.memory.add(image, r, t, bodies)

    def picture(self, image, r, t, bodies, states, rate):
        """One picture. states: data.ObserverStates of this camera alone. Returns spots, tracks, finished passes, milliseconds."""
        a = time.perf_counter(); s = native.by_both(image, r, t, self.optics, self.stars, self.flux, self.memory, bodies); self.memory.add(image, r, t, bodies); k = s['kind'] == m1.TARGET
        if k.any():
            self.spots.append(np.c_[np.full(k.sum(), t), s['direction'][k], s['sigma_rad'][k]])
        b = time.perf_counter()
        if k.any() or self.n % 10 == 0:
            self.tracks = self.link(states, rate)
        self.n += 1; c = time.perf_counter()
        done = self.finish([y for y in self.tracks if t - y.t_end > data.PASS_GAP_S])          # over: nothing for longer than a pass may pause
        if self.n % 10 == 0:
            self.trim(t)
        return s, self.tracks, done, dict(m1=1e3*(b - a), m2=1e3*(c - b))

    def trim(self, t):
        """Pictures without a break: spots older than the last minute and than every track that reaches into what is kept are dropped,
        so the work does not grow with the hours. No track is ever cut in two."""
        cut = keep_from(t, [(y.t_start, y.t_end) for y in self.tracks]); self.spots = [z for z in self.spots if z[0, 0] >= cut]
        self.tracks = [y for y in self.tracks if y.t_end >= cut]; self.done = [y for y in self.done if y.t_end >= cut]; self.since = cut

    def end_stretch(self, states, rate):
        return self.finish(self.link(states, rate))

    def link(self, states, rate):
        if not self.spots:
            return []
        z = np.concatenate(self.spots); return native.link(data.Measurements(z[:, 0].copy(), np.zeros(len(z), np.int64), z[:, 1:4].copy(), z[:, 4].copy()), states, rate, false_per_sr=self.false)

    def finish(self, tracks):
        out = []
        for y in tracks:
            if not any(y.t_start <= d.t_end and d.t_start <= y.t_end and float(np.linalg.norm(y.u[0] - d.u[0])) < .02 for d in self.done):
                self.done.append(y); a = time.perf_counter(); candidates = native.find_candidates([y], 1)[0]; out.append((y, candidates, 1e3*(time.perf_counter() - a)))
        return out
