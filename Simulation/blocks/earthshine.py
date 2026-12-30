"""Sunlight that the Earth reflects onto a target, as an addition to the target's phase function (V2-19, off by default).

Source-supported: Fankhauser, Tyson & Askari 2023, AJ 166 59 (arXiv 2305.11123), section 4.3, Eq. 9-12 with Eq. 3: the light
an observer gets by way of the Earth is the integral, over the ground that the Sun lights and the satellite sees, of
(Sun -> patch -> satellite) x (patch -> satellite -> observer). With a diffuse Earth of reflectance A each patch adds
A/pi cos(sun angle) dOmega times the sunlight, dOmega being its solid angle at the target (the same patch law as Knocke et al.
1988, quoted in NASA TM-104564). A = 0.294: Bond albedo in the NASA Earth Fact Sheet, 15 November 2024.

Inference: for our diffuse sphere the second factor is the phase function F already used for sunlight, taken at the angle
between patch and observer. So the magnitude keeps its formula and F(phase) becomes F(phase) + earth_term().

Conditions: spherical, uniformly grey, diffuse Earth of the same radius as the cylindrical shadow; no clouds, ocean glint,
atmosphere or colour; Sun at infinity; the target is small, diffuse and seen from far away. Nothing here depends on a camera.
A target in the cylindrical shadow sees only night ground, so its term is exactly 0.
"""
import numpy as np

EARTH_ALBEDO = 0.294
R_EARTH_M = 6378137.0
RINGS, SPOKES, CHUNK = 12, 12, 20000  # quadrature nodes, and targets per batch (memory only)


def earth_albedo(scenario):
    """The Earth albedo a scenario asks for, or None when it does not switch the reflected light on."""
    p = scenario.get('photometry') or {}
    return float(p.get('earth_albedo', EARTH_ALBEDO)) if p.get('earthshine') else None


def phase_function(cosine):
    """F(phase) of a diffuse sphere (02 section 5), from the cosine of the phase angle."""
    c = np.clip(cosine, -1, 1); a = np.arccos(c)
    return 2/(3*np.pi**2)*((np.pi - a)*c + np.sin(a))


def earth_term(target, observer, sun, albedo):
    """Integral of albedo/pi cos(sun angle) F(patch - target - observer) over the lit ground each target sees; positions (N, 3) in m."""
    target, observer, sun = (np.asarray(x, dtype=np.float64) for x in (target, observer, sun)); out = np.zeros(len(target))
    for i in range(0, len(out), CHUNK):
        k = slice(i, i + CHUNK); out[k] = _term(target[k], observer[k] - target[k], sun[k])
    return albedo/np.pi*out


def _term(target, view, sun):
    d = np.linalg.norm(target, axis=1); above = d > R_EARTH_M; d = np.where(above, d, 2*R_EARTH_M); up = target/d[:, None]; ratio = R_EARTH_M/d
    s = sun/np.linalg.norm(sun, axis=1)[:, None]; view = view/np.maximum(np.linalg.norm(view, axis=1), 1e-300)[:, None]
    # axes at the target: up, towards the Sun's side, and across
    cz = np.einsum('ij,ij->i', s, up); side = s - cz[:, None]*up; sz = np.linalg.norm(side, axis=1)
    spare = np.cross(up, np.where(np.abs(up[:, 2:]) < .9, [[0, 0, 1.0]], [[1.0, 0, 0]])); flat = sz < 1e-9
    side = np.where(flat[:, None], spare/np.linalg.norm(spare, axis=1)[:, None], side/np.maximum(sz, 1e-300)[:, None]); across = np.cross(up, side)
    vu, vs, va = (np.einsum('ij,ij->i', view, x)[:, None, None] for x in (up, side, across))

    # Rings: psi is the angle at the Earth's centre, eta the angle from straight down, e = psi + eta the tilt of the line of
    # sight at the ground. In e the solid angle (R/d)^2 sin e cos e / cos eta de dphi is smooth up to the horizon, e = 90 deg.
    first = np.maximum(np.arctan2(-cz, sz), 0)  # nearest lit ground
    seen = above & (first < np.arccos(ratio)); first = np.where(seen, first, 0)
    e0 = first + np.arctan2(ratio*np.sin(first), 1 - ratio*np.cos(first)); x, wx = np.polynomial.legendre.leggauss(RINGS)
    half = (np.pi/2 - e0)[:, None]/2; e = e0[:, None] + half*(1 + x); sin_eta = ratio[:, None]*np.sin(e); cos_eta = np.sqrt(1 - sin_eta**2); psi = e - np.arcsin(sin_eta)
    ring = half*wx*ratio[:, None]**2*np.sin(e)*np.cos(e)/cos_eta
    # Spokes: only the lit part of each ring, |phi| < edge, where cos(sun angle) = a + b cos phi > 0
    a = np.cos(psi)*cz[:, None]; b = np.sin(psi)*sz[:, None]; y, wy = np.polynomial.legendre.leggauss(SPOKES)
    edge = np.arccos(np.clip(-a/np.maximum(b, 1e-300), -1, 1)); phi = edge[..., None]*y; c = np.cos(phi)
    incidence = np.maximum(a[..., None] + b[..., None]*c, 0)
    towards = -cos_eta[..., None]*vu + sin_eta[..., None]*(c*vs + np.sin(phi)*va)  # cosine between patch and observer, at the target
    return np.where(seen, np.einsum('ij,ijk,k->i', ring*edge, incidence*phase_function(towards), wy), 0.0)
