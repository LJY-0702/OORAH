"""Streaks (V2-18): how long a target's light becomes during one exposure, what that looks like, and how curved a pass is.

Simulator side: it knows true positions. The formulas at the top need only a calculator:
    angular rate [rad/s]  = speed across the line of sight [m/s] / range [m]
    streak length [px]    = angular rate x exposure [s] x focal length [px]      (1 / focal length = angle of the central pixel [rad])
Everything about a camera is an argument. Report: docs/research/streak-conditions-2026.md.
"""
import math
import numpy as np

FWHM = 2*math.sqrt(2*math.log(2))    # width at half brightness of a Gaussian spot, in sigma
POINT, ELONGATED, LINE = 0, 1, 2
KINDS = ('point', 'elongated', 'line')
LIMITS = (1.0, 2.0)                  # streak length in spot widths where 'elongated' and 'line' begin


def rate(speed_m_s, range_m):
    """Angular rate (rad/s) of a target that moves at this speed across the line of sight."""
    return speed_m_s/range_m


def length_px(rate_rad_s, exposure_s, focal_px):
    return rate_rad_s*exposure_s*focal_px


def range_for(length, speed_m_s, exposure_s, focal_px):
    """Range (m) at which a target of this speed makes a streak of this length."""
    return speed_m_s*exposure_s*focal_px/length


def spot_sigma(blur_sigma_px):
    """Standard deviation of a still spot in the stored image: lens blur and pixel area."""
    return np.sqrt(np.square(blur_sigma_px) + 1/12)


def spot_width(blur_sigma_px):
    """Width of a still spot at half brightness, px."""
    return FWHM*spot_sigma(blur_sigma_px)


def kind(length, blur_sigma_px):
    """POINT: shorter than one spot width, so the two ends lie closer than two spots that can be told apart.
    LINE: at least two spot widths: at half brightness twice as long as wide, and the middle no longer gets brighter with a longer exposure.
    ELONGATED: between them."""
    x = np.asarray(length)/spot_width(blur_sigma_px); return np.where(x >= LIMITS[1], LINE, np.where(x >= LIMITS[0], ELONGATED, POINT))


def _erf(x):
    return np.vectorize(math.erf, otypes=[float])(x)


def peak_share(length, blur_sigma_px):
    """Brightness of the middle of the streak, as a share of that of a still spot with the same light."""
    x = np.maximum(np.asarray(length, float), 1e-6)/(2*math.sqrt(2)*spot_sigma(blur_sigma_px)); return math.sqrt(math.pi)/2*_erf(x)/x


def loss_mag(length, blur_sigma_px):
    """Magnitudes that a streak loses against a still spot, for a search with the shape of the still spot (M1)."""
    return -2.5*np.log10(peak_share(length, math.sqrt(2*spot_sigma(blur_sigma_px)**2 - 1/12)))  # filter and spot add their variances


def limit_mag(still_limit, length, blur_sigma_px):
    """Faintest magnitude that is still found when the target draws a streak of this length."""
    return still_limit - loss_mag(length, blur_sigma_px)


def sagitta(u, v):
    """Largest distance (px) of a path from the straight line between its ends: how curved the pass looks."""
    u, v = np.asarray(u, float), np.asarray(v, float); du, dv = u[-1] - u[0], v[-1] - v[0]; chord = math.hypot(du, dv)
    return float(np.hypot(u - u[0], v - v[0]).max()) if chord == 0 else float(np.abs((u - u[0])*dv - (v - v[0])*du).max()/chord)


class Paths:
    """Where targets are in the image of a camera at any time. geometry: blocks.ideal_geometry.IdealGeometry; focal_px and size may be
    those of another camera on the same mount."""

    def __init__(self, geometry, focal_px=None, size=None):
        self.g = geometry; self.f = focal_px or geometry.cams.fx; self.size = size or (geometry.cams.width, geometry.cams.height)

    def pixels(self, t, observer, target, camera_time=None):
        """u, v (arrays like t). camera_time: attitude of this time for all t, that is after removing the camera's motion; default: the turning camera."""
        g = self.g; t, m, n = np.broadcast_arrays(np.asarray(t, float), observer, target)
        p, _ = g.reader.sample(t, n); c, _ = g.reader.sample(t, g.N + m); r, off = g.cams.pose(t, m)
        if camera_time is not None:
            r, _ = g.cams.pose(np.broadcast_to(np.asarray(camera_time, float), t.shape), m)
        x = np.einsum('...ji,...j->...i', r, p - c - off); z = np.where(x[..., 2] > 0, x[..., 2], np.nan)
        return self.f*x[..., 0]/z + self.size[0]/2, self.f*x[..., 1]/z + self.size[1]/2

    def streak(self, t, observer, target, exposure_s, fixed_stars=False):
        """(du, dv) during one exposure centred at t. fixed_stars: against the stars, else in the turning camera."""
        t = np.asarray(t, float); h = exposure_s/2; at = t if fixed_stars else None
        a, b = self.pixels(t - h, observer, target, at), self.pixels(t + h, observer, target, at); return b[0] - a[0], b[1] - a[1]
