"""THROW-AWAY prototype (draft 09, section 6): Earth's flattening (J2) for M3 to M5, patched in at run time. No production file is changed.

install()       orbit.propagate -> numerical two-body + J2 (Stoermer extrapolation, vectorised). The matrix of partial derivatives stays that of two bodies:
                it only steers the least squares fits, the residuals are exact.
                m4: the short-arc series gets the J2 acceleration, the quick search gets the secular J2 drift.
gmat_class()    GmatOrbits with the J2 term of JGM-2 instead of a point mass: the truth, independent of the propagator above.
Axis of the Earth: the pole of the date, not the z axis of the frame (0.15 deg apart in 2026).
"""
import inspect
import math

import numpy as np

from od import m4, orbit

MU = orbit.MU
R_J2 = 6378136.3                                   # m, JGM2.cof
J2 = 4.84165390e-4*math.sqrt(5)                    # JGM2.cof, C20
two_body = orbit.propagate


def pole(jd=2461325.5):
    """Celestial pole of the date in GCRF: precession and the largest nutation term (IAU series, first terms), good to about an arcsecond. Default: 2026-10-12."""
    t = (jd - 2451545.0)/36525; node = math.radians(125.04452 - 1934.136261*t); sun = math.radians(2*(280.4665 + 36000.7698*t))
    x = (2004.191898*t - 0.4297829*t*t - 6.844318*math.sin(node) - 0.523908*math.sin(sun))*orbit.ARCSEC
    y = (-22.4072747*t*t + 9.205236*math.cos(node) + 0.573033*math.cos(sun))*orbit.ARCSEC
    return np.array([x, y, math.sqrt(1 - x*x - y*y)])


K = pole()


def extra(r):
    """J2 acceleration at r (N, 3)."""
    r2 = np.einsum('ij,ij->i', r, r); z = r @ K; c = -1.5*J2*MU*R_J2**2/(r2*r2*np.sqrt(r2))
    return (c*(1 - 5*z*z/r2))[:, None]*r + (2*c*z)[:, None]*K


def acceleration(r):
    r2 = np.einsum('ij,ij->i', r, r)
    return extra(r) - (MU/(r2*np.sqrt(r2)))[:, None]*r


def _step(r, v, h, counts):
    """One step h (N,) of r'' = a(r): Stoermer's rule with these numbers of substeps, extrapolated to substep zero."""
    a0 = acceleration(r); rows = []
    for j, n in enumerate(counts):
        s = (h/n)[:, None]; d = s*(v + 0.5*s*a0); x = r + d
        for _ in range(n - 1):
            d = d + s*s*acceleration(x); x = x + d
        new = [np.concatenate([x, d/s + 0.5*s*acceleration(x)], 1)]
        for k in range(1, j + 1):
            new.append(new[k - 1] + (new[k - 1] - rows[k - 1])/((n/counts[j - k])**2 - 1))
        rows = new
    return rows[-1][:, :3], rows[-1][:, 3:]


def propagate(r0, v0, dt, stm=False):
    """Replacement of orbit.propagate with J2."""
    r0, v0 = (np.atleast_2d(np.asarray(x, float)) for x in (r0, v0)); n = len(r0)
    if not n:
        return two_body(r0, v0, dt, stm)
    dt = np.broadcast_to(np.asarray(dt, float), (n,)); r1, v1 = r0.copy(), v0.copy(); phi = two_body(r0, v0, dt, True)[2] if stm else None
    steps = np.where(np.abs(dt) <= 200, 0, np.ceil(np.abs(dt)/500)).astype(int)
    with np.errstate(all='ignore'):
        for k in np.unique(steps):
            i = np.flatnonzero((steps == k) & (dt != 0))
            if not len(i):
                continue
            r, v, h = r0[i], v0[i], dt[i]/max(k, 1)
            for _ in range(max(k, 1)):
                r, v = _step(r, v, h, (2, 4, 6) if k == 0 else (2, 4, 6, 8, 10, 12))
            r1[i], v1[i] = r, v
    return r1, v1, phi


class Drift(m4.Kepler):
    """m4.Kepler with the secular drift of node, perigee and mean anomaly; the short-period part (some km) is left out, cells are 400 km."""

    def __init__(self, r, v):
        super().__init__(r, v); rn = np.linalg.norm(r, axis=1); h = np.cross(r, v); c = (h @ K)/np.linalg.norm(h, axis=1); s2 = 1 - c*c
        eta2 = np.maximum(1 - self.e**2, 1e-6); part = MU*J2*R_J2**2/2
        total = 0.5*np.sum(v*v, 1) - MU/rn + part*(3*(r @ K)**2/rn**2 - 1)/rn**3
        mean = np.where(self.ell, -MU/2/np.minimum(total - part*(1.5*s2 - 1)/(np.abs(self.a)**3*eta2**1.5), -1.0), self.a); n = np.sqrt(MU/np.abs(mean)**3)
        k = np.where(self.ell, 0.75*n*J2*(R_J2/(np.abs(self.a)*eta2))**2, 0.0)
        self.n = np.where(self.ell, n + k*np.sqrt(eta2)*(3*c*c - 1), self.n); self.turn, self.node = k*(5*c*c - 1), -2*k*c
        self.W = h/np.linalg.norm(h, axis=1)[:, None]

    def at(self, dt, rows):
        x = super().at(dt, rows); a, b, w = self.turn[rows, None]*dt, self.node[rows, None]*dt, self.W[rows][:, None]
        x = x*np.cos(a)[..., None] + np.cross(w, x)*np.sin(a)[..., None]                 # in the plane
        return x*np.cos(b)[..., None] + np.cross(K, x)*np.sin(b)[..., None] + (x @ K)[..., None]*K*(1 - np.cos(b))[..., None]


def arc_shift(r, v, dt):
    """What J2 adds to a position after a short time dt (K, m) or (1, m): (K, m, 3)."""
    a = extra(r); b = extra(r + v) - a
    return 0.5*dt[..., None]**2*a[:, None] + dt[..., None]**3/6*b[:, None]


def _patched(function, old, new, space):
    text = inspect.getsource(function)
    if text.count(old) != 1:
        raise RuntimeError(f'{function.__name__} has changed; this prototype no longer fits')
    exec(compile(text.replace(old, new), f'<j2 {function.__name__}>', 'exec'), space)


def install():
    if orbit.propagate is propagate:
        return
    space = vars(m4); space['_arc_shift'] = arc_shift
    _patched(m4.arc_residuals, '- T.pos[None]', '+ _arc_shift(r, v, dt) - T.pos[None]', space)
    _patched(m4.batch_arc, '- P.pos[i]', '+ _arc_shift(r, v, dt) - P.pos[i]', space)
    _patched(m4._search, '+ 3e4', '+ 9e4', space)          # the quick search is up to 29 km off (check), so its allowance grows from 30 to 90 km
    m4.Kepler = Drift; orbit.propagate = propagate


def gmat_class():
    from dynamics import gmat_orbits
    space = dict(vars(gmat_orbits))
    _patched(gmat_orbits.GmatOrbits, "pm=g.Construct('PointMassForce','BastionEarthGravity');pm.SetField('BodyName','Earth');force.AddForce(pm)",
             "pm=g.Construct('GravityField','BastionEarthGravity');pm.SetField('BodyName','Earth');pm.SetField('PotentialFile','JGM2.cof');pm.SetField('Degree',2);pm.SetField('Order',0);force.AddForce(pm)", space)
    return space['GmatOrbits']
