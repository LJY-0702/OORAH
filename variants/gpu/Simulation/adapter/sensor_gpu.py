"""Many images of one kind of camera at once on a graphics card: adapter/sensor_scene.py light() without rendered bodies, then expose() and counts().

Geometry, magnitudes and shadows are computed here with the programs of the reference, for all images together; the card selects the stars, draws
the light and adds the noise (gpu_kernels/sensor.cu). The light is that of the reference up to rounding. The noise has the same distribution but
other random numbers. Simulator code: it knows true positions.
"""
import math
from pathlib import Path

import numpy as np

from adapter import sensor_model as model
from adapter.sensor_scene import EARTH_A, EARTH_B, MOON_M, SUN_M, blocked
from blocks.truth_columns import truth_columns
from od import gpu

KERNELS = Path(__file__).with_name('gpu_kernels') / 'sensor.cu'


def _between(start, end, moon):
    """sensor_scene.blocked() for one segment per row."""
    def sphere(a, d, radius):
        t = np.clip(-np.einsum('ij,ij->i', d, a) / np.maximum((d * d).sum(1), 1e-300), 0, 1)
        return ((a + t[:, None] * d)**2).sum(1) < radius * radius
    stretch = np.array([1.0, 1.0, EARTH_A / EARTH_B]); d = end - start
    return sphere(start * stretch, d * stretch, EARTH_A) | sphere(start - moon, d, MOON_M)


def poisson_tail(mean):
    """Chance of more than k events, k = 0, 1, ..., in units of 2^-64."""
    if not mean > 0:
        return np.zeros(1, np.uint64)
    n = int(mean + 40 * math.sqrt(mean) + 60); p = [math.exp(k * math.log(mean) - mean - math.lgamma(k + 1)) for k in range(n)]
    tail = np.cumsum(np.array(p[::-1]))[::-1][1:]; tail = tail[tail * 2.0**64 >= 1]     # smallest first, so that small ones keep their digits
    return np.array([min(int(x * 2.0**64), 2**64 - 1) for x in tail] or [0], np.uint64)


class SensorBatch:
    """The images of one adapter.sensor_scene.SensorScene."""

    def __init__(self, scene):
        self.cp = cp = gpu.cupy(); self.scene = scene; q = scene.sensor; self.shape = (q.height, q.width)
        if 2 * (6 * q.sigma + 2) + 1 > 78:
            raise RuntimeError('the blur is too wide for the program on the graphics card')
        self.kernels = gpu.module(KERNELS, (('W', q.width), ('H', q.height), ('SIGMA', q.sigma), ('REACH', model.REACH), ('TABLE_MAX', len(model._X) - 1)))
        self.table = cp.asarray(model._CDF); self.stars = cp.asarray(np.ascontiguousarray(scene.stars)); self.star_e = cp.asarray(np.ascontiguousarray(scene.star_e, dtype=np.float64))

    def light(self, observers, frames):
        """(electrons without noise [image, row, column] on the card, targets inside the image: columns, one row per target)."""
        cp, s, q, g = self.cp, self.scene, self.scene.sensor, self.scene.geo; observers, frames = np.asarray(observers), np.asarray(frames); n = len(frames)
        if not set(observers.tolist()) <= s.mine:
            raise ValueError('a camera of another kind than this scene')
        t = frames / s.fps; rows = np.arange(n); me = g.N + observers; dt = np.array([-s.half, 0.0, s.half])
        p, vel = s.reader.sample(t[:, None], np.arange(s.count)[None]); r, off = g.cams.pose(t[:, None] + dt, observers[:, None])
        centre = p[rows, me][:, None] + vel[rows, me][:, None] * dt[:, None] + off; mid = centre[:, 1]; moon, sun = p[:, g.sun + 1], p[:, g.sun]
        image = cp.zeros((n, *self.shape)); self._stars(image, r, mid, moon); self._sun(image, r[:, 1], mid, moon, sun)
        # targets
        target, speed = p[:, :g.N], vel[:, :g.N]; at = [self._project(target + speed * d - centre[:, i, None], r[:, i]) for i, d in enumerate(dt)]; u, v, z = at[1]
        distance = np.linalg.norm(target - mid[:, None], axis=2); width = g.size_m / distance * q.f; reach = model.REACH * q.sigma + 2 + width
        i, k = np.nonzero((z > 0) & (u > -reach) & (u < q.width + reach) & (v > -reach) & (v < q.height + reach))
        moved = np.stack([np.nan_to_num(at[2][a][i, k] - at[0][a][i, k]) for a in (0, 1)], 1); u, v, width, where, sun = u[i, k], v[i, k], width[i, k], target[i, k], sun[i]
        inside = (u >= 0) & (u < q.width) & (v >= 0) & (v < q.height); wide = inside & (width >= q.settings['hand_over_px'][0])
        if wide.any():
            j = np.flatnonzero(wide)[0]; raise ValueError(f'camera {observers[i[j]]}, frame {frames[i[j]]}: a target is wide enough to be drawn by Unreal; use a rendered run')
        mag = truth_columns(mid[i], vel[i, me[i]], where, speed[i, k], sun, g.size_m[k], g.albedo[k], g.earth_albedo)['apparent_mag'] if len(i) else np.zeros(0)
        e = np.where(_between(mid[i], where, moon[i]), 0.0, q.electrons(mag)); toward = sun - where; toward = np.einsum('kji,kj->ki', r[i, 1], toward / np.linalg.norm(toward, axis=1)[:, None])
        lit = np.zeros(len(i)); streak = np.hypot(*moved.T); long = streak > model.LONG_STREAK
        for j in np.flatnonzero(long & (e > 0)):
            lit[j] = self._add(image, i[j], model.source_patch(self.shape, u[j], v[j], float(e[j]), q.sigma, tuple(moved[j].tolist()), width[j], toward[j]))
        j = np.flatnonzero(~long & (e > 0))
        if len(j):
            out = cp.zeros(len(j)); gpu.run(self.kernels, 'draw_targets', len(j), image, self.table, cp.asarray(np.column_stack([i, u, v, e, moved, width, toward])[j]), len(j), out, block=1); lit[j] = out.get()
        return image, dict(image=i[inside], instance_id=g.ids[k][inside], u=u[inside], v=v[inside], mag=mag[inside], electrons=lit[inside], streak_px=streak[inside], diameter_px=width[inside])

    def _project(self, d, r):
        q = self.scene.sensor; c = d @ r; z = c[..., 2]; safe = np.where(z > 1e-9, z, np.nan); return q.f * c[..., 0] / safe + q.width / 2, q.f * c[..., 1] / safe + q.height / 2, z

    def _add(self, image, i, part):
        if part is None:
            return 0.0
        a, y, x = part; image[i, y:y + a.shape[0], x:x + a.shape[1]] += self.cp.asarray(a); return float(a.sum())

    def _sun(self, image, r, centre, moon, sun):
        q = self.scene.sensor; d = sun - centre; u, v, z = (a[:, 0] for a in self._project(d[:, None], r)); size = 2 * SUN_M / np.linalg.norm(d, axis=1) * q.f; reach = size / 2 + model.REACH * q.sigma + 1
        for i in np.flatnonzero((z > 0) & (u > -reach) & (u < q.width + reach) & (v > -reach) & (v < q.height + reach)):
            if not blocked(centre[i], d[i][None], moon[i], infinite=True)[0]:
                self._add(image, i, model.source_patch(self.shape, u[i], v[i], q.sun_e, q.sigma, (0, 0), size[i], (0, 0, -1.0)))

    def _stars(self, image, r, centre, moon):
        cp, q, n, images = self.cp, self.scene.sensor, len(self.stars), len(r)
        if not n:
            return
        pose = cp.asarray(np.ascontiguousarray(r)); flag = cp.empty(n * images, cp.uint8)
        gpu.run(self.kernels, 'star_flags', n * images, self.stars, self.star_e, n, pose, cp.asarray(np.ascontiguousarray(centre)), cp.asarray(np.ascontiguousarray(moon)), q.f, model.REACH * q.sigma + 2, EARTH_A / EARTH_B, EARTH_A, MOON_M, flag, images)
        at = cp.flatnonzero(flag); count = len(at); place = cp.empty((count, 4)); largest = cp.empty((images, 2)); start = cp.searchsorted(at, cp.arange(images + 1) * n).astype(cp.int32)
        gpu.run(self.kernels, 'star_places', count, self.stars, at, count, n, pose, q.f, place); gpu.run(self.kernels, 'star_motion', images, place, start, images, largest)
        gpu.run(self.kernels, 'draw_stars', count, image, self.table, at, place, self.star_e, largest, count, n)

    def counts(self, light, observers, frames, sensor=None, out=None):
        """What the detector reads. sensor: another setting of the same camera, such as one without noise."""
        cp = self.cp; q = sensor or self.scene.sensor; seed = int(q.settings['noise_seed']); out = cp.empty(light.shape, cp.uint16) if out is None else out; tail = poisson_tail(q.sky_e)
        if seed >= 2**32:
            raise RuntimeError('the noise seed must fit in 32 bits on the graphics card')
        key = np.stack([np.full(len(frames), seed), observers, frames], 1).astype(np.uint32)
        gpu.run(self.kernels, 'expose', light.size, light, out, cp.asarray(key), cp.asarray(tail), len(tail), q.sky_e, q.read_e, q.gain, float(q.settings['pedestal_counts']), float(q.top), int(q.settings['noise']), np.int64(light.size), block=256)
        return out
