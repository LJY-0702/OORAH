"""Prototype camera model for unresolved targets and stars (V2-13): photometry -> electrons -> pixels -> counts.

Everything is linear light in electrons until quantise(). A source is a set of light samples; each sample is a
Gaussian spot integrated over the pixel area, so the total and the first moment do not depend on where the spot falls
inside a pixel. A body with a size uses samples over its sunlit disc, so a point and a small body share one formula.
This is simulator code: it reads true positions, like any renderer. The detector only gets the finished image.

Labels: [S] source-supported, [I] inference.
"""
import math
import numpy as np

# zero_flux    photons/s/m^2 of a V = 0 star in the V band. [S] Bessell & Murphy 2012 (arXiv 1112.2698) Eq. 1/A4
#              (-21.10 - ZP), Table 3 and 5 (ZP -0.019 + 0.003, mean photon wavelength 5499 A, FWHM 830 A);
#              [I] band taken as a box of the FWHM. An unfiltered sensor collects more, so this is on the low side.
# aperture_m, exposure_s, horizontal_fov_deg, width, height: contracts/camera-profiles/wide.json
# efficiency   optics x quantum efficiency [I]
# sigma_px     lens blur; diffraction at 50 mm is only 0.03 px, so this means a deliberate defocus [I]
# read_e       read noise, electrons RMS [I];  sky_mag: zodiacal light, V mag per square arcsec [I]
CAMERA = dict(zero_flux=8.46e9, aperture_m=0.05, exposure_s=0.0333, efficiency=0.5, horizontal_fov_deg=30.0, width=1024,
              height=1024, sigma_px=0.7, read_e=5.0, sky_mag=22.5)

HAND_OVER_PX = (2.0, 4.0)  # below: analytic body; above: rendered mesh; between: smooth mix of both, in linear light

_X = np.linspace(-6.0, 6.0, 24577)
_CDF = np.array([0.5*(1 + math.erf(x/math.sqrt(2))) for x in _X])


def focal_px(camera=CAMERA):
    return camera['width']/(2*math.tan(math.radians(camera['horizontal_fov_deg'])/2))


def electrons(magnitude, camera=CAMERA):
    """Electrons of a source of this V magnitude in one exposure; NaN magnitude (Earth shadow) gives 0."""
    area = math.pi*(camera['aperture_m']/2)**2
    e = camera['zero_flux']*area*camera['exposure_s']*camera['efficiency']*10**(-0.4*np.asarray(magnitude, dtype=float))
    return np.where(np.isfinite(e), e, 0.0)


def sky_electrons(camera=CAMERA):
    arcsec = math.degrees(1/focal_px(camera))*3600
    return float(electrons(camera['sky_mag'], camera))*arcsec**2


def sunlit_disc(sun_camera, n=64):
    """Sample points on the unit disc and their share of the reflected light of a diffuse (Lambert) sphere.

    sun_camera: unit vector body -> Sun in camera axes (x right, y down, z forward)."""
    c = (np.arange(n) + 0.5)*2/n - 1
    x, y = (a.ravel() for a in np.meshgrid(c, c)); keep = x*x + y*y < 1; x, y = x[keep], y[keep]
    if sun_camera is None:
        w = np.ones(len(x))
    else:
        w = np.maximum(0.0, x*sun_camera[0] + y*sun_camera[1] - np.sqrt(1 - x*x - y*y)*sun_camera[2])
        keep = w > 0; x, y, w = x[keep], y[keep], w[keep]
    return (x, y, w/w.sum()) if len(w) else (np.zeros(1), np.zeros(1), np.ones(1))


def add_source(image, u, v, electrons, sigma_px=CAMERA['sigma_px'], streak=(0.0, 0.0), diameter_px=0.0, sun_camera=None):
    """Add one source to a float image. (u, v): centre at mid-exposure; streak: motion during the exposure, px."""
    if not electrons > 0:
        return
    n = max(1, math.ceil(math.hypot(*streak)/(0.35*sigma_px))); s = (np.arange(n) + 0.5)/n - 0.5
    x = u + s*streak[0]; y = v + s*streak[1]; w = np.full(n, electrons/n)
    if diameter_px > 0:
        a, b, light = sunlit_disc(sun_camera)
        if diameter_px <= 0.1:  # one sample at the centre of the sunlit part; the spot width changes by < 0.1 %
            a, b, light = np.array([a @ light]), np.array([b @ light]), np.ones(1)
        x = (x[:, None] + a*diameter_px/2).ravel(); y = (y[:, None] + b*diameter_px/2).ravel(); w = (w[:, None]*light).ravel()
    reach = 5*sigma_px
    x0, x1 = max(0, math.floor(x.min() - reach)), min(image.shape[1], math.ceil(x.max() + reach))
    y0, y1 = max(0, math.floor(y.min() - reach)), min(image.shape[0], math.ceil(y.max() + reach))
    if x0 >= x1 or y0 >= y1:
        return
    gx = np.diff(np.interp((np.arange(x0, x1 + 1) - x[:, None])/sigma_px, _X, _CDF), axis=1)
    gy = np.diff(np.interp((np.arange(y0, y1 + 1) - y[:, None])/sigma_px, _X, _CDF), axis=1)
    image[y0:y1, x0:x1] += (gy*w[:, None]).T @ gx


def hand_over(diameter_px):
    """Share of the rendered mesh in the final light: 0 for unresolved, 1 for resolved, smooth between."""
    a, b = HAND_OVER_PX; t = min(1.0, max(0.0, (diameter_px - a)/(b - a)))
    return t*t*(3 - 2*t)


def expose(light, camera=CAMERA, rng=None):
    """Expected electrons -> measured electrons. rng=None is the noiseless image (no sky light either)."""
    if rng is None:
        return light
    return rng.poisson(light + sky_electrons(camera)) + rng.normal(0.0, camera['read_e'], light.shape)


def quantise(e, electrons_per_count, bits=8, srgb=False, pedestal=0):
    """Electrons -> three equal channels (a grey sensor), saturated at the top."""
    top = 2**bits - 1; x = np.asarray(e)/electrons_per_count
    if srgb:
        x = np.clip(x/top, 0, 1); x = top*np.where(x <= 0.0031308, 12.92*x, 1.055*x**(1/2.4) - 0.055)
    x = np.clip(np.rint(x + pedestal), 0, top).astype(np.uint8 if bits == 8 else np.uint16)
    return np.repeat(x[..., None], 3, axis=2)
