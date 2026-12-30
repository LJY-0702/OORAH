"""Camera model of sensor mode (V2-13): photometry -> electrons -> blurred, pixel-integrated light -> noise -> counts.

Design and sources: docs/research/point-source-imaging-2026.md, sections 2 and 3. Everything is linear light in
electrons until counts(). A source is a set of Gaussian spots integrated over the pixel area, so its total and its
centroid do not depend on where it falls inside a pixel. Parameters come from contracts/sensor-default.json, then the
`sensor` block of the camera profile, then the `sensor` block of the run configuration (the last one wins), and
(aperture, exposure, field, size) the scenario's camera.
Simulator code: it knows true positions, like any renderer. numpy only.
"""
import json
import math
from pathlib import Path
import threading
import numpy as np

DEFAULTS_FILE = Path(__file__).resolve().parents[1]/'contracts/sensor-default.json'
PROFILES = DEFAULTS_FILE.parent/'camera-profiles'
SUN_MAG = -26.77  # same value as blocks/truth_columns.py
_KEPT = threading.local()  # of add_points
REACH = 5.0       # spot radius in sigma; light outside is below 1e-6 of the total
LONG_STREAK = 8.0  # px; longer motion during the exposure is computed in the frequency domain

_X = np.linspace(-6.0, 6.0, 24577)
_CDF = np.array([0.5*(1 + math.erf(x/math.sqrt(2))) for x in _X])


def settings(overrides=None):
    """Defaults plus overrides, checked. `enabled` belongs to the run configuration and is dropped."""
    s = json.loads(DEFAULTS_FILE.read_text(encoding='utf-8')); over = {k: v for k, v in (overrides or {}).items() if k != 'enabled'}
    unknown = set(over) - set(s)
    if unknown:
        raise ValueError(f'Unknown sensor settings: {sorted(unknown)}')
    s.update(over)

    def number(key, low, high=math.inf, optional=False, strict=False):
        v = s[key]
        if v is None and optional:
            return
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < low or v > high or (strict and v == low):
            raise ValueError(f'sensor.{key} out of range: {v!r}')
    if s['schema'] != 'bastion.sensor/1':
        raise ValueError(f"Unknown sensor schema {s['schema']!r}")
    for key in ('aperture_m', 'exposure_s'):
        number(key, 0, optional=True, strict=True)
    for key in ('zero_flux_photons_s_m2', 'efficiency', 'electrons_per_count'):
        number(key, 0, strict=True)
    number('blur_sigma_px', 0.3, 5); number('read_noise_e', 0); number('min_target_electrons', 0); number('pedestal_counts', 0, 10000)
    number('sky_mag_arcsec2', -30, 40, optional=True); number('star_limit_mag', -30, 40, optional=True)
    number('bit_depth', 8, 16); number('noise_seed', 0)
    a, b = s['hand_over_px']
    if not (isinstance(s['noise'], bool) and s['bit_depth'] == int(s['bit_depth']) and s['noise_seed'] == int(s['noise_seed']) and 0.5 <= a < b):
        raise ValueError('Invalid sensor noise, bit depth, seed or hand-over settings')
    return s


def profile_settings(camera, single_frame=False):
    """The `sensor` block of the camera's profile; empty when the camera has no profile or the profile has no block.
    A camera whose measurement is the sum of several frames is refused, unless the caller says that it wants one of them (od/stack.py adds them)."""
    path = PROFILES/f"{camera.get('profile')}.json"
    if not camera.get('profile') or not path.is_file():
        return {}
    p = json.loads(path.read_text(encoding='utf-8')); block = p.get('sensor') or {}
    if 'frame_stack' in p and not single_frame:
        raise ValueError(f"Camera profile {p['profile']} adds several frames; sensor mode cannot simulate that yet")
    changed = [k for k in ('width', 'height', 'horizontal_fov_deg', 'exposure_s', 'aperture_m') if block and camera.get(k) != p[k]]
    if changed:
        raise ValueError(f"Camera differs from its profile {p['profile']}: {changed}")
    return block


class Sensor:
    """One camera with its detector. `camera` is a scenario camera (width, height, field, exposure_s, aperture_m)."""

    def __init__(self, camera, overrides=None, single_frame=False):
        s = settings({**profile_settings(camera, single_frame), **(overrides or {})}); self.settings = s
        self.width, self.height = int(camera['width']), int(camera['height'])
        self.f = self.width/(2*math.tan(math.radians(camera['horizontal_fov_deg'])/2))
        self.aperture_m = s['aperture_m'] if s['aperture_m'] is not None else camera.get('aperture_m')
        self.exposure_s = s['exposure_s'] if s['exposure_s'] is not None else camera.get('exposure_s')
        if not self.aperture_m or not self.exposure_s:
            raise ValueError('Sensor mode needs an aperture and an exposure, from the camera profile or the sensor settings')
        self.sigma = float(s['blur_sigma_px']); self.read_e = float(s['read_noise_e'])
        self.gain = float(s['electrons_per_count']); self.top = 2**int(s['bit_depth']) - 1
        self.v0_e = s['zero_flux_photons_s_m2']*math.pi*(self.aperture_m/2)**2*self.exposure_s*s['efficiency']
        arcsec = math.degrees(1/self.f)*3600
        self.sky_e = 0.0 if s['sky_mag_arcsec2'] is None else float(self.electrons(s['sky_mag_arcsec2']))*arcsec**2
        self.sun_e = float(self.electrons(SUN_MAG))

    def electrons(self, magnitude):
        """Electrons of a source of this V magnitude in one exposure; NaN magnitude (Earth shadow) gives 0."""
        e = self.v0_e*10**(-0.4*np.asarray(magnitude, dtype=float))
        return np.where(np.isfinite(e), e, 0.0)

    def limiting_magnitude(self, snr):
        """Magnitude of a still point source whose best possible (matched filter) signal to noise ratio is snr."""
        noise2 = (self.read_e**2 + self.sky_e + self.gain**2/12)*4*math.pi*(self.sigma**2 + 1/12)
        e = (snr*snr + math.sqrt(snr**4 + 4*snr*snr*noise2))/2
        return -2.5*math.log10(e/self.v0_e)

    def surface_electrons(self, radiance_ratio, x, y):
        """Electrons per pixel of a surface; radiance_ratio = its radiance / solar irradiance (1/sr); x, y = tan of field angle."""
        return radiance_ratio*self.sun_e/(self.f*self.f*(1 + x*x + y*y)**1.5)

    def expose(self, light, key):
        """Expected electrons -> measured electrons. key: integers that make the noise of this image unique."""
        if not self.settings['noise']:
            return np.minimum(light, 1e9)
        rng = np.random.default_rng([int(self.settings['noise_seed']), *map(int, key)]); out = np.empty(light.shape)
        for rows in _strips(light):     # a few rows at a time stay in the cache; the random numbers come in the same order
            out[rows] = rng.poisson(np.minimum(light[rows], 1e9) + self.sky_e)
        for rows in _strips(light):
            out[rows] += rng.normal(0.0, self.read_e, out[rows].shape)
        return out

    def counts(self, electrons):
        electrons = np.asarray(electrons); out = np.empty(electrons.shape, np.uint16)
        for rows in _strips(electrons):
            a = electrons[rows]/self.gain; a += self.settings['pedestal_counts']; np.rint(a, out=a); out[rows] = np.clip(a, 0, self.top, out=a)
        return out


def _strips(image, rows=16):
    return [slice(k, k + rows) for k in range(0, len(image), rows)]


def hand_over(diameter_px, limits):
    """Share of the rendered mesh in the final light: 0 for unresolved, 1 for resolved, smooth between."""
    a, b = limits; t = min(1.0, max(0.0, (diameter_px - a)/(b - a)))
    return t*t*(3 - 2*t)


def sunlit_disc(sun_camera, n=64):
    """Sample points on the unit disc and their share of the light of a diffuse sphere.
    sun_camera: unit vector body -> Sun in camera axes (x right, y down, z forward)."""
    c = (np.arange(n) + 0.5)*2/n - 1
    x, y = (a.ravel() for a in np.meshgrid(c, c)); keep = x*x + y*y < 1; x, y = x[keep], y[keep]
    w = np.maximum(0.0, x*sun_camera[0] + y*sun_camera[1] - np.sqrt(1 - x*x - y*y)*sun_camera[2]); keep = w > 0
    return (x[keep], y[keep], w[keep]/w.sum()) if keep.any() else (np.zeros(1), np.zeros(1), np.ones(1))


def _weights(at, first, last, sigma):
    """Share of a spot centred at each `at` that falls in pixels first..last-1."""
    return np.diff(np.interp((np.arange(first, last + 1) - np.asarray(at)[:, None])/sigma, _X, _CDF), axis=1)


def streak_samples(streak, sigma):
    n = max(1, math.ceil(math.hypot(*streak)/(0.35*sigma)))
    return (np.arange(n) + 0.5)/n - 0.5


def _smear(shape, tile, x, y, sigma, streak):
    """Light of point samples tile[i, j] at (x[j], y[i]) that all move by `streak` during the exposure, for long streaks.

    Works in the frequency domain, where the motion, the blur and the pixel area are exact factors, so time and memory
    depend on the image size and not on the speed. Motion far outside the image is cut off first.
    """
    grow = REACH*sigma + 1; ends = [-0.5, 0.5]
    for at, move, size in ((x, streak[0], shape[1]), (y, streak[1], shape[0])):
        low, high = -grow - at[-1], size + grow - at[0]  # shifts that leave some light in the image
        if move:
            a, b = sorted((low/move, high/move)); ends = [max(ends[0], a), min(ends[1], b)]
        elif low > 0 or high < 0:
            return None
    if ends[0] >= ends[1]:
        return None
    part = ends[1] - ends[0]; middle = (ends[0] + ends[1])/2; fine = max(2, math.ceil(1.35/sigma)); axes = []
    for at, move in ((x, streak[0]), (y, streak[1])):
        at = at + middle*move; half = abs(part*move)/2 + grow; first = math.floor(at[0] - half); n = math.ceil(at[-1] + half) - first
        while _odd_part(n) > 1:  # fast transform lengths
            n += 1
        axes.append((at, part*move, first, n))
    (x, mx, x0, nx), (y, my, y0, ny) = axes

    def factor(at, first, n, f):  # position of the samples, blur, pixel area
        return np.exp(-2j*math.pi*np.outer(f, at - first - 0.5)), np.exp(-2*(math.pi*sigma*f)**2)*np.sinc(f)
    fx, fy = np.fft.rfftfreq(nx*fine, 1/fine), np.fft.fftfreq(ny*fine, 1/fine); (ex, gx), (ey, gy) = factor(x, x0, nx, fx), factor(y, y0, ny, fy)
    light = (ey @ tile) @ ex.T; light *= gx; light *= gy[:, None]; light *= np.sinc(fx*mx + (fy*my)[:, None])
    light = np.fft.irfft2(light, (ny*fine, nx*fine))[::fine, ::fine]*(fine*fine*part)
    a, b, c, d = max(0, -y0), min(ny, shape[0] - y0), max(0, -x0), min(nx, shape[1] - x0)
    return (np.maximum(light[a:b, c:d], 0), y0 + a, x0 + c) if a < b and c < d else None


def _odd_part(n):
    for k in (2, 3, 5):
        while n % k == 0:
            n //= k
    return n


def source_patch(shape, u, v, electrons, sigma, streak=(0.0, 0.0), diameter_px=0.0, sun_camera=None):
    """Light of one source: (patch, y0, x0), or None when it is dark or outside.
    (u, v): centre at mid-exposure; streak: motion during the exposure, px."""
    if not electrons > 0:
        return None
    length = math.hypot(*streak)
    if length > LONG_STREAK:
        if diameter_px > 0.1:
            c = ((np.arange(64) + 0.5)*2/64 - 1)*diameter_px/2; a, b, light = sunlit_disc(sun_camera); tile = np.zeros((64, 64))
            if len(a) > 1:
                np.add.at(tile, (np.rint((b + 1)*32 - 0.5).astype(int), np.rint((a + 1)*32 - 0.5).astype(int)), light*electrons)
                return _smear(shape, tile, u + c, v + c, sigma, streak)
        elif diameter_px > 0:
            a, b, light = sunlit_disc(sun_camera); u += (a @ light)*diameter_px/2; v += (b @ light)*diameter_px/2
        return _smear(shape, np.array([[float(electrons)]]), np.array([u]), np.array([v]), sigma, streak)
    s = streak_samples(streak, sigma); x = u + s*streak[0]; y = v + s*streak[1]; w = np.full(len(s), electrons/len(s))
    if diameter_px > 0:
        a, b, light = sunlit_disc(sun_camera)
        if diameter_px <= 0.1:  # one sample at the centre of the sunlit part; the spot width changes by < 0.1 %
            a, b, light = np.array([a @ light]), np.array([b @ light]), np.ones(1)
        x = (x[:, None] + a*diameter_px/2).ravel(); y = (y[:, None] + b*diameter_px/2).ravel(); w = (w[:, None]*light).ravel()
    reach = REACH*sigma
    x0, x1 = max(0, math.floor(x.min() - reach)), min(shape[1], math.ceil(x.max() + reach))
    y0, y1 = max(0, math.floor(y.min() - reach)), min(shape[0], math.ceil(y.max() + reach))
    if x0 >= x1 or y0 >= y1:
        return None
    return (_weights(y, y0, y1, sigma)*w[:, None]).T @ _weights(x, x0, x1, sigma), y0, x0


def tile_patch(shape, tile, x0, y0, step, sigma, streak=(0.0, 0.0)):
    """Light of a supersampled tile: electrons per sample, sample (i, j) centred at pixel x0 + (j + 0.5)*step, y0 + (i + 0.5)*step."""
    ys, xs = np.nonzero(tile)
    if not len(ys):
        return None
    a, b, c, d = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1; tile = tile[a:b, c:d]
    y = y0 + (np.arange(a, b) + 0.5)*step; x = x0 + (np.arange(c, d) + 0.5)*step
    if math.hypot(*streak) > LONG_STREAK:
        return _smear(shape, tile, x, y, sigma, streak)
    reach = REACH*sigma + max(map(abs, streak))/2
    x0, x1 = max(0, math.floor(x[0] - reach)), min(shape[1], math.ceil(x[-1] + reach))
    y0, y1 = max(0, math.floor(y[0] - reach)), min(shape[0], math.ceil(y[-1] + reach))
    if x0 >= x1 or y0 >= y1:
        return None
    s = streak_samples(streak, sigma)
    return sum(_weights(y + k*streak[1], y0, y1, sigma).T @ tile @ _weights(x + k*streak[0], x0, x1, sigma) for k in s)/len(s), y0, x0


def add_points(image, u, v, electrons, sigma, streak_u, streak_v):
    """Many still or slowly moving point sources at once (stars). Same light as source_patch."""
    keep = np.asarray(electrons) > 0
    u, v, electrons, streak_u, streak_v = (np.asarray(a, dtype=float)[keep] for a in (u, v, electrons, streak_u, streak_v))
    if not len(u):
        return
    s = streak_samples((float(np.abs(streak_u).max()), float(np.abs(streak_v).max())), sigma)
    x = u[:, None] + s*streak_u[:, None]; y = v[:, None] + s*streak_v[:, None]
    half = math.ceil(REACH*sigma + max(np.abs(streak_u).max(), np.abs(streak_v).max())/2); side = 2*half + 1
    x0 = np.floor(u).astype(int) - half; y0 = np.floor(v).astype(int) - half; edge = np.arange(side + 1)

    def share(at, first):
        return np.diff(np.interp((first[:, None, None] + edge - at[..., None])/sigma, _X, _CDF), axis=2)
    light = np.einsum('ksy,ksx->kyx', share(y, y0), share(x, x0))*(electrons/len(s))[:, None, None]
    yy = np.broadcast_to((y0[:, None] + edge[:-1])[:, :, None], light.shape); xx = np.broadcast_to((x0[:, None] + edge[:-1])[:, None, :], light.shape)
    ok = (yy >= 0) & (yy < image.shape[0]) & (xx >= 0) & (xx < image.shape[1]); at = yy[ok]*image.shape[1] + xx[ok]
    total = getattr(_KEPT, 'total', None)
    if total is None or total.size != image.size:
        total = _KEPT.total = np.empty(image.size)
    total[at] = 0; np.add.at(total, at, light[ok]); image.reshape(-1)[at] += total[at]  # a pixel of several stars gets the same sum each time, not twice


def blur(image, sigma):
    """Blur an image of per-pixel light (large bodies, one sample per pixel)."""
    r = math.ceil(REACH*sigma) + 1; k = _weights([0.5], -r, r + 1, sigma)[0]
    for axis in (0, 1):
        pad = [(0, 0), (0, 0)]; pad[axis] = (r, r); a = np.pad(image, pad, mode='edge'); n = image.shape[axis]
        image = sum(w*(a[i:i + n] if axis == 0 else a[:, i:i + n]) for i, w in enumerate(k))
    return image
