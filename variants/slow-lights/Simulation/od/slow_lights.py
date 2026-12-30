"""Between M1 and M2: the lights that M1 marked FIXED are linked with the targets, and only those that move become tracklets.

M1 (star_removal.by_both) marks a light that no catalogue knows and that earlier images, up to 8 s old, saw in the same direction. That is a
star missing in the catalogue, but also an object that crosses less than its own spot in these seconds. One image cannot tell them apart; the
whole path can. So a tracklet with marks in it stays only when its two ends are further apart than
  the errors of two directions: centroid, and attitude with lens (star_removal.POSITION_PX), at m2.SIGMAS, and
  what a planet moves in that time. A bound object of Earth can be slower than a planet for a moment, not for a whole pass.
A defect of the sensor moves among the stars when the camera turns, but not on the sensor. So a path is left out when its marks did the first
and not the second, where only the centroid has an error. Marks that are too close in time to have done either say nothing.
Tracklets without a mark are those of M2. There is no truth input.

Limits: an object that moves less than this during the whole pass is still left out. An object that a turning camera follows so exactly that it
stays on its pixel while it is marked is taken for a defect. A star with marks no longer gives a false tracklet while M1 has too few earlier images of it.
"""
import math
from typing import NamedTuple

import numpy as np

from od import m2, star_removal
from od.data import Measurements

PLANET = math.radians(2.5) / 86400      # rad/s: Mercury at its fastest moves 2.2 degrees a day; the other planets are slower
END = 0.25                              # share of a path whose median stands for its end: one wrong detection cannot move it


class Lights(NamedTuple):
    """What M1 marked FIXED: directions, and where on the sensor (px)."""
    z: Measurements
    pixel: np.ndarray       # (N, 2)


def _ends(x):
    """Medians of the first and the last part of rows in order of time."""
    n = max(1, round(END * len(x)))
    return np.median(x[:n], axis=0), np.median(x[-n:], axis=0)


def moves(t, u, sigma, marked, pixel, pixel_rad):
    """Is this path one of an object? t, u, sigma: all its detections in order of time; marked: which of them are marks; pixel: places of the marks on the sensor."""
    spot = float(np.median(sigma)); error = m2.SIGMAS * math.sqrt(2.0 * ((star_removal.POSITION_PX * pixel_rad)**2 + spot**2))
    (t0, *a), (t1, *b) = _ends(np.column_stack([t, u]))
    if math.dist(a, b) <= error + PLANET * (t1 - t0):
        return False
    return math.dist(*_ends(u[marked])) <= error or math.dist(*_ends(pixel)) * pixel_rad > m2.SIGMAS * math.sqrt(2.0) * spot      # attitude and lens do not move a defect


def link(measurements, lights, observers, fps, pixel_rad, progress=None, false_per_sr=None):
    """m2.link with the marked lights. pixel_rad: angle of one pixel, one number for all cameras or one for each.

    Rows count the measurements first, then the lights."""
    z, y = measurements, lights.z
    if not len(y.t):
        return m2.link(z, observers, fps, progress, false_per_sr)
    n = len(z.t); size = m2._per_camera(pixel_rad, observers.states.shape[1], 'angle of a pixel')
    both = Measurements(*(np.concatenate([getattr(z, k), getattr(y, k)]) for k in ('t', 'observer', 'u', 'sigma')))
    tracklets, rows = m2.link(both, observers, fps, progress, false_per_sr)
    keep = [k for k, (x, r) in enumerate(zip(tracklets, rows)) if (r < n).all() or
            moves(both.t[r], both.u[r], both.sigma[r], r >= n, lights.pixel[r[r >= n] - n], float(size[x.observer]))]
    return [tracklets[k] for k in keep], [rows[k] for k in keep]
