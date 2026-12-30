"""Three ways to keep stars out of the targets of M1 (V2-17, V2-14), around the same m1.detect_sensor().

by_catalogue()  A: predicted star light from the catalogue; the tolerance follows from the stated error of its magnitudes
by_images()     B: no catalogue; light that earlier images saw in the same inertial direction (Stargaze, section 2.1.2).
                Earlier images are read only at the spots, which is the same as aligning them with the sky first
by_both()       C: catalogue positions with their light corrected by the earlier images; a light that the catalogue does
                not know but that stands still among the stars is marked FIXED. Without earlier images this is A

They differ only in where the expected star light and its tolerance come from. Inputs are images, the observer's own
attitude, the camera calibration and a catalogue; there is no truth input. Constants are in seconds, magnitudes or sigma.
"""
from collections import deque, namedtuple
import math

import numpy as np

from od import m1

FIXED, UNKNOWN = 3, 4  # further values of 'kind': stands still but not in the catalogue; not enough earlier images to decide

Optics = namedtuple('Optics', 'fx fy cx cy spot_sigma_px electrons_per_count full_count')
Frame = namedtuple('Frame', 't image level noise r bodies')

SIGMA_MAG = 0.2          # stated error of catalogue magnitudes in the band of the camera (inference: colour and variability)
TOLERANCE_SIGMA = 4.0    # a star may exceed its predicted light by this many sigma
STEP_S, FRAMES = 1.0, 8  # one stored image per second, eight of them
POSITION_PX = 0.2        # stated error of star positions per axis: attitude and lens (Stargaze, section 2.1.3: 0.20 px)
BEYOND = 1e-4            # share of stars that may lie further off than the tolerance allows
LIGHT_ERROR = 0.05       # share of the light of one spot that the usual position error and the pixel grid move (0.2 px: 3.5 %)
SEEN_SIGMA = 3.0         # light in earlier images that counts as a source
MAG = 0.4*math.log(10)   # relative change of light per magnitude


def tolerance(sigma_mag, s2=None):
    """Largest accepted excess of light, as a share of the prediction; never below the default of M1.
    s2: variance of a spot in px^2; adds the light that is missing at the predicted place because the star is beside it."""
    beside = 1.0 if s2 is None else math.exp(-math.log(BEYOND)*POSITION_PX**2/(2*s2))
    return np.maximum(m1.SENSOR_DEFAULTS['star_excess'], 10**(0.4*TOLERANCE_SIGMA*np.asarray(sigma_mag))*beside - 1)


def remembered(frame, start, every, fps, step_s=STEP_S, frames=FRAMES):
    """Frame numbers of the images a SkyMemory holds when image `frame` is searched, oldest first, if it was offered every
    `every`-th frame from `start` on. They follow from the time alone, so work can be cut anywhere and give the same result."""
    stride = every*math.ceil(step_s*fps*(1 - 1e-6)/every); last = (frame - 1 - start)//stride
    return [start + stride*k for k in range(max(0, last - frames + 1), last + 1)]


class SkyMemory:
    """The last images with their attitudes. Reads the light at given inertial directions in each of them."""

    def __init__(self, optics, step_s=STEP_S, frames=FRAMES):
        self.o, self.step_s = optics, step_s; self.frames = deque(maxlen=frames); self.catalogue = None; self.read = {}
        self.s2 = optics.spot_sigma_px**2 + 1/12; self.half = math.ceil(3*math.sqrt(self.s2)) + 1

    @property
    def bytes(self):
        return sum(f.image.nbytes for f in self.frames)

    @property
    def enough(self):
        return self.frames.maxlen//2

    def add(self, image, r, t, bodies=None):
        """Offer every image; one per step is kept. Call after the image was searched."""
        if self.frames and t < self.frames[-1].t:
            self.frames.clear()
        if self.frames and t - self.frames[-1].t < self.step_s*(1 - 1e-6):
            return
        o = self.o; sample = image.ravel()[::7]; near = m1.bodies_in_view(bodies, image.shape, r, o.fx, o.fy, o.cx, o.cy)
        if near is not None:
            sample = sample[m1._outside_bodies(np.arange(0, image.size, 7), image.shape[1], near, r, o.fx, o.fy, o.cx, o.cy)]
        if len(sample) < 1000:
            return
        level, noise = m1.background_and_noise(sample); self.frames.append(Frame(t, image.copy(), level, noise, np.array(r), bodies))

    def usable(self, t):
        """Images old enough for something that moves to have left its place."""
        return [f for f in self.frames if t - f.t > 0.5*self.step_s]

    def _windows(self, f, direction, k):
        """Pixels around these directions in one image: (inside, windows, position of the direction in its window)."""
        o = self.o; h = self.half; height, width = f.image.shape; u, v, z = m1.project(direction, f.r, o.fx, o.fy, o.cx, o.cy)
        ok = (z > 1e-9) & (u > h + 3) & (u < width - h - 3) & (v > h + 3) & (v < height - h - 3)
        for b in f.bodies if f.bodies is not None else ():
            ok &= np.asarray(direction) @ b[:3] < math.cos(b[3] + 2*h/o.fx)
        x = np.floor(np.where(ok, u, h + 3)).astype(np.int64); y = np.floor(np.where(ok, v, h + 3)).astype(np.int64)
        return ok, f.image[(y[:, None] + k)[:, :, None], (x[:, None] + k)[:, None, :]].astype(np.float64) - f.level, np.where(ok, u - x - 0.5, 0), np.where(ok, v - y - 0.5, 0)

    def light_at(self, direction, t, settle=False):
        """Light in counts that the earlier images hold at these inertial directions, weighted like a spot of M1.

        Returns (median over the images, its standard deviation, number of images, shift in px). settle=True first moves
        every place to the centre of the light around it, the same shift in all images."""
        n = len(direction); used = self.usable(t); h = self.half + (2 if settle else 0); k = np.arange(-h, h + 1); shift = np.zeros((n, 2))
        if not used or not n:
            return np.zeros(n), np.full(n, np.inf), np.zeros(n, np.int64), shift
        parts = [self._windows(f, direction, k) for f in used]; count = np.sum([p[0] for p in parts], 0)
        for _ in range(12 if settle else 0):
            total = np.zeros(n); mu = np.zeros(n); mv = np.zeros(n)
            for ok, w, du, dv in parts:
                ax, ay = k - (du + shift[:, 0])[:, None], k - (dv + shift[:, 1])[:, None]; gx, gy = (np.exp(-a*a/(2*self.s2))*ok[:, None] for a in (ax, ay))
                total += np.einsum('kyx,ky,kx->k', w, gy, gx); mu += np.einsum('kyx,ky,kx->k', w, gy, gx*ax); mv += np.einsum('kyx,ky,kx->k', w, gy*ay, gx)
            total = np.where(total > 0, total, np.inf); shift = np.clip(shift + 2*np.stack([mu, mv], 1)/total[:, None], -2.0, 2.0)
        light = np.full((len(used), n), np.nan); var = np.zeros(n)
        for i, (f, (ok, w, du, dv)) in enumerate(zip(used, parts)):
            ax, ay = k - (du + shift[:, 0])[:, None], k - (dv + shift[:, 1])[:, None]; gx, gy = np.exp(-ax*ax/(2*self.s2)), np.exp(-ay*ay/(2*self.s2)); scale = gx.sum(1)*gy.sum(1)/((gx**2).sum(1)*(gy**2).sum(1))
            light[i, ok] = (np.einsum('kyx,ky,kx->k', w, gy, gx)*scale)[ok]
            var += np.where(ok, np.einsum('kyx,ky,kx->k', f.noise**2 + np.maximum(w, 0)/self.o.electrons_per_count, gy**2, gx**2)*scale**2, 0)
        seen = count > 0; middle = np.zeros(n); middle[seen] = np.nanmedian(light[:, seen], axis=0)
        return middle, np.where(seen, 1.2533*np.sqrt(var)/np.maximum(count, 1), np.inf), count, shift

    def star_light_at(self, stars, k, t):
        """light_at() for rows k of a catalogue, without the shift. The stored images do not change, so what they hold at a star is
        read once and kept until the set of images changes: a star tracker asks for the same stars about ten times."""
        if self.catalogue is not stars:
            self.catalogue = stars; self.read = {}
        used = self.usable(t); key = tuple(map(id, used))
        if key not in self.read:        # the images are kept with the numbers, so an id cannot come back for another image
            held = set(map(id, self.frames)); self.read = {x: y for x, y in self.read.items() if held.issuperset(x)}
            n = len(stars); self.read[key] = used, np.zeros(n, bool), np.zeros(n), np.full(n, np.inf), np.zeros(n, np.int64)
        _, done, light, sd, count = self.read[key]; new = k[~done[k]]
        if len(new):
            light[new], sd[new], count[new], _ = self.light_at(stars[new], t); done[new] = True
        return light[k], sd[k], count[k]


def _find(image, r, o, bodies, stars=None, flux=None, excess=None, error=None, params=None):
    p = dict(params or {})
    if stars is not None and len(stars):
        p = {'star_excess': excess, 'star_flux_error': error, 'blend_snr': m1.SENSOR_DEFAULTS['detect_snr'], **p}
    else:
        stars = flux = None
    return m1.detect_sensor(image, r, *o[:6], stars=stars, star_flux=flux, bodies=bodies, full_count=o.full_count, params=p)


def _nearby(stars, r, o, shape):
    """Catalogue rows in or next to the image, and their pixel positions."""
    edge = 12*o.spot_sigma_px; reach = math.hypot((max(abs(o.cx), abs(shape[1] - o.cx)) + edge)/o.fx, (max(abs(o.cy), abs(shape[0] - o.cy)) + edge)/o.fy)
    z = stars @ np.asarray(r, dtype=np.float64)[:, 2]; cone = np.flatnonzero((z > 0) & (z*z*(1 + reach*reach)*(1 + 1e-9) >= np.einsum('ij,ij->i', stars, stars)))  # first the circle around the image
    u, v, z = m1.project(stars[cone], r, o.fx, o.fy, o.cx, o.cy)
    k = np.flatnonzero((z > 1e-9) & (u > -edge) & (u < shape[1] + edge) & (v > -edge) & (v < shape[0] + edge)); return cone[k], u[k], v[k]


def _star_light(at_u, at_v, u, v, flux, s2):
    """Weighted light of all stars at each place."""
    order = np.argsort(v); u, v, flux = u[order], v[order], flux[order]; reach = 6*math.sqrt(s2)
    lo = np.searchsorted(v, at_v - reach); n = np.searchsorted(v, at_v + reach) - lo; k = np.repeat(np.arange(len(at_u)), n)
    i = np.arange(len(k)) - np.repeat(np.cumsum(n) - n, n) + np.repeat(lo, n); d2 = (u[i] - at_u[k])**2 + (v[i] - at_v[k])**2
    return np.bincount(k, flux[i]*np.exp(-d2/(4*s2)), len(at_u))


def _stands_still(s, t, memory, u, v, flux):
    """(spots of kind TARGET that are light seen before in the same inertial direction, spots with enough earlier images).
    u, v, flux: the lights that were already accounted for."""
    k = np.flatnonzero(s['kind'] == m1.TARGET); still = np.zeros(len(s['kind']), bool); decided = np.ones(len(still), bool)
    if len(k):
        light, sd, count, _ = memory.light_at(s['direction'][k], t); known = _star_light(s['u'][k], s['v'][k], u, v, flux, memory.s2); rest = light - known
        old = (count >= memory.enough) & (rest > SEEN_SIGMA*np.hypot(sd, 2*LIGHT_ERROR*known)); one_image = sd*np.sqrt(np.maximum(count, 1))/1.2533
        more = s['flux'][k] - rest > np.maximum(m1.SENSOR_DEFAULTS['detect_snr']*one_image, tolerance(LIGHT_ERROR/MAG, memory.s2)*rest)
        still[k] = old & ~more; decided[k] = count >= memory.enough
    return still, decided


def by_catalogue(image, r, optics, stars, star_flux, bodies=None, sigma_mag=SIGMA_MAG, params=None):
    """A. star_flux: counts of every star predicted from its catalogue magnitude; sigma_mag: its stated error."""
    return _find(image, r, optics, bodies, stars, star_flux, float(tolerance(sigma_mag)), MAG*sigma_mag, params)


def by_images(image, r, t, optics, memory, bodies=None, params=None):
    """B. Spots at places that too few earlier images show are UNKNOWN, not targets."""
    o = optics; s = _find(image, r, o, bodies, params=params)
    light, sd, count, shift = memory.light_at(s['direction'], t, settle=True); known = (count >= memory.enough) & (light > SEEN_SIGMA*sd)
    u, v = s['u'][known] + shift[known, 0], s['v'][known] + shift[known, 1]; f, e = light[known], sd[known]; keep = np.ones(len(u), bool)
    for i in np.argsort(-f, kind='stable'):  # two spots can settle on one light
        if keep[i]:
            keep &= (np.hypot(u - u[i], v - v[i]) >= 1.0) | (np.arange(len(u)) == i)
    u, v, f, e = u[keep], v[keep], f[keep], e[keep]
    if len(u):  # the fixed lights take the place of the catalogue
        relative = np.hypot(e/f, LIGHT_ERROR); s = _find(image, r, o, bodies, m1.directions(u, v, r, o.fx, o.fy, o.cx, o.cy), f, tolerance(relative/MAG, memory.s2), relative, params)
    still, decided = _stands_still(s, t, memory, u, v, f)
    s['kind'] = np.where(still, m1.STAR, np.where(decided, s['kind'], UNKNOWN))
    return s


def by_both(image, r, t, optics, stars, star_flux, memory, bodies=None, sigma_mag=SIGMA_MAG, params=None):
    """C. The catalogue says where stars are and about how bright; earlier images say how bright this camera sees them."""
    o = optics; stars = np.asarray(stars, dtype=np.float64)
    if not memory.usable(t):
        return by_catalogue(image, r, o, stars, star_flux, bodies, sigma_mag, params)
    k, u, v = _nearby(stars, r, o, image.shape); f = np.asarray(star_flux, dtype=np.float64)[k]; prior = MAG*sigma_mag
    expected = np.maximum(_star_light(u, v, u, v, f, memory.s2), 1e-9); light, sd, count = np.zeros(len(k)), np.full(len(k), np.inf), np.zeros(len(k), np.int64)
    use = np.flatnonzero(expected > memory.frames[-1].noise*math.sqrt(4*math.pi*memory.s2))  # fainter stars cannot make a spot
    light[use], sd[use], count[use] = memory.star_light_at(stars, k[use], t); ok = count >= memory.enough
    weight = np.where(ok, 1/((np.where(ok, sd, 1)/expected)**2 + LIGHT_ERROR**2), 0); ratio = np.maximum((1/prior**2 + weight*light/expected)/(1/prior**2 + weight), 0)
    f = f*ratio; left = np.sqrt(1/(1/prior**2 + weight))  # weighted mean of catalogue and images, and what remains of the error
    s = _find(image, r, o, bodies, stars[k], f, tolerance(left/MAG, memory.s2), left, params)
    s['kind'] = np.where(_stands_still(s, t, memory, u, v, f)[0], FIXED, s['kind'])  # a light that the catalogue does not know
    return s
