"""Blocks of images of the image chain on a graphics card: what tools/image_spots.py does, with the same part files.

The light and the spots are those of the reference; the noise has other random numbers of the same distribution, so a run of the card and
one of the CPU are two samples of the same camera. Simulator's side: M1 (od/m1_gpu.py) gets what image_spots.search() gives it, nothing else.
"""
import math
import time

import numpy as np

from adapter import sensor_scene
from adapter.sensor_gpu import SensorBatch
from od import detections, m1, m1_gpu, star_removal
from tools import image_spots, score_m1_sensor

BATCH = 96              # images at once; about 1.6 GB on the card


def states(scene, observer, frames):
    """score_m1_sensor.bodies_at() for many images: (attitudes [n, 3, 3], bodies [n, 3, 4])."""
    g, t = scene.geo, frames / scene.fps; r, off = g.cams.pose(t, np.full(len(t), observer)); p, _ = scene.reader.sample(t[:, None], np.array([[g.N + observer, g.sun + 1, g.sun]]))
    c = p[:, 0] + off; out = np.empty((len(t), 3, 4))
    for k, (at, radius, margin) in enumerate(((0.0, score_m1_sensor.R_EARTH_M + sensor_scene.ATMOSPHERE_M, 0.0), (p[:, 1], sensor_scene.MOON_M, score_m1_sensor.BODY_MARGIN_RAD), (p[:, 2], sensor_scene.SUN_M, score_m1_sensor.BODY_MARGIN_RAD))):
        d = at - c; far = np.sqrt(np.einsum('ij,ij->i', d, d)); out[:, k, :3] = d / far[:, None]; out[:, k, 3] = np.arcsin(np.minimum(1.0, radius / far)) + margin
    return r, out


def matches(image, u, v, spots):
    """score_m1_sensor.compare() for many images. image, u, v: the targets. Returns the row of the spot of each target, or -1."""
    k = np.flatnonzero(spots['kind'] == m1.TARGET); lo, hi = (np.searchsorted(spots['image'][k], image, side) for side in ('left', 'right')); n = hi - lo
    j = np.repeat(np.arange(len(image)), n); k = k[np.arange(len(j)) - np.repeat(np.cumsum(n) - n, n) + np.repeat(lo, n)] if len(j) else np.zeros(0, np.int64); d = np.hypot(spots['u'][k] - u[j], spots['v'][k] - v[j]); near = d < score_m1_sensor.MATCH_PX
    out, taken = np.full(len(image), -1), set()
    for _, a, b in sorted(zip(d[near].tolist(), j[near].tolist(), k[near].tolist())):
        if out[a] < 0 and b not in taken:
            out[a] = b; taken.add(b)
    return out


class Maker:
    """After image_spots.setup() in the same process."""

    def __init__(self):
        self.w = image_spots._WORK; self.scenes = self.w['scenes']; self.first = next(iter(self.scenes.values())); q = self.first.sensor; self.light = SensorBatch(self.first)
        self.finders = {name: m1_gpu.Finder(self.w['optics'][name], (q.height, q.width), *self.w['told'][name], BATCH) for name in self.scenes}; self.seconds = {}

    def _remembered(self, frame):
        return star_removal.remembered(frame, self.w['start'], self.w['every'], self.first.fps) if self.w['both'] else []

    def _spend(self, name, t0):
        t1 = time.perf_counter(); self.seconds[name] = self.seconds.get(name, 0.0) + t1 - t0; return t1

    def camera(self, observer, frames):
        """Yields (rows of frames, truth columns, {noise: spots}) for the images of one camera, in rising order."""
        needed = np.array(sorted(set(frames.tolist()).union(*map(self._remembered, frames.tolist())))); wanted = np.isin(needed, frames)
        for f in self.finders.values():
            f.forget()
        for a in range(0, len(needed), BATCH):
            b = needed[a:a + BATCH]; who = np.full(len(b), observer); t0 = time.perf_counter()
            light, seen = self.light.light(who, b); t0 = self._spend('light', t0); r, bodies = states(self.first, observer, b); keep = self._remembered(int(needed[a + BATCH])) if a + BATCH < len(needed) else ()
            earlier = [self._remembered(f) if w else None for f, w in zip(b.tolist(), wanted[a:a + BATCH])]; found = {}
            for name, scene in self.scenes.items():
                finder = self.finders[name]; self.light.counts(light, who, b, scene.sensor, finder.room(len(b))); t0 = self._spend('noise', t0)
                found[name] = finder.search(b.tolist(), (b / scene.fps).tolist(), r, bodies, earlier, keep); t0 = self._spend('M1', t0)
            del light; use = wanted[a:a + BATCH][seen['image']] & (seen['electrons'] > 0)
            yield b[wanted[a:a + BATCH]], np.cumsum(wanted[a:a + BATCH]) - 1, {k: x[use] for k, x in seen.items()}, found

    def blocks(self, jobs):
        """Make these blocks [(path, images)]; yields each time one is written."""
        images = np.concatenate([x for _, x in jobs]); ends = np.cumsum([len(x) for _, x in jobs]); start = done = 0; names = list(self.scenes); held = []
        cuts = np.flatnonzero(np.diff(images[:, 0])) + 1
        for part in np.split(images, cuts):
            o = int(part[0, 0])
            for frames, place, seen, found in self.camera(o, part[:, 1]):
                n = len(frames); t0 = time.perf_counter(); at = start + place[seen['image']]; f = frames[place[seen['image']]]; false = np.zeros((n, len(names)), np.int64)
                columns = [np.full(len(at), o), f, *(seen[k] for k in ('instance_id', 'u', 'v', 'mag', 'electrons', 'streak_px'))]; spots = {}
                for k, name in enumerate(names):
                    s = found[name]; hit = matches(seen['image'], seen['u'], seen['v'], s); ok = hit >= 0; nan = np.where(ok, 0.0, math.nan); j = np.maximum(hit, 0); empty = not len(s['u'])
                    columns += [ok, *((nan if empty else nan + s[c][j] - x) for c, x in (('u', seen['u']), ('v', seen['v']), ('sigma_px', 0.0)))]; row = place[s['image']]
                    target, still = s['kind'] == m1.TARGET, s['kind'] == star_removal.FIXED; false[:, k] = np.bincount(row[target], minlength=n) - np.bincount(place[seen['image'][ok]], minlength=n)
                    spots[name] = [(start + row[w], np.column_stack([np.full(w.sum(), o), frames[row[w]], s['direction'][w], *(s[c][w] for c in more)])) for w, more in ((target, ('sigma_rad',)), (still, ('sigma_rad', 'u', 'v', 'flux')))]
                held.append(((start, n), (at, np.column_stack(columns)), false, spots)); start += n
                while done < len(jobs) and ends[done] <= start:
                    self._write(jobs[done], ends[done] - len(jobs[done][1]), ends[done], held, names); done += 1
                    held = [x for x in held if x[0][0] + x[0][1] > ends[done - 1]]; yield 1
                self._spend('files', t0)

    @staticmethod
    def _write(job, a, b, held, names):
        path, images = job

        def rows(parts, width):
            return np.concatenate([np.zeros((0, width)), *(x[(at >= a) & (at < b)] for at, x in parts)])
        false = np.concatenate([x[2][max(0, a - x[0][0]):b - x[0][0]] for x in held if x[0][0] < b])
        detections.save(path, truth=rows([x[1] for x in held], len(image_spots.TRUTH_COLUMNS) + 4 * len(names)), images=np.column_stack([images, false]).astype(np.int64),
                        **{f'spots_{k}': rows([x[3][k][0] for x in held], 6) for k in names}, **{f'fixed_{k}': rows([x[3][k][1] for x in held], len(image_spots.FIXED_COLUMNS)) for k in names})
