"""Orbit family sampling functions for the BASTION scenario generator.

Pure functions; only numpy and standard library.
Sources:
  - kepler(): Curtis, Orbital Mechanics for Engineering Students, Alg 3.3/3.4 (Stumpff).
  - leo_mixed / encounter: adapted from tools/build_population_campaign.py.
  - design_point(): orbit-conditioned encounter design (see 05_v1執行計畫.md T03 §6).
  - hyperbolic/comet/high_ellipse/debris_cloud: T03 §5 physical design.

Labels:
  source-supported  = traceable to above references or the scenario spec.
  inference         = physically motivated but not independently validated.
  project-validated = verified by verify_orbit_generator.py on this codebase.
"""

from __future__ import annotations

import math
import random as _random_module
from typing import Any

import numpy as np

# ── Physical constants ────────────────────────────────────────────────────────
R_EARTH = 6378137.0          # m, WGS84 equatorial radius
MU_SUN  = 1.32712440018e20   # m^3/s^2, DE440s (source-supported)
MIN_PERIGEE_ALT = 120e3      # m, minimum re-entry altitude (inference)


# ═══════════════════════════════════════════════════════════════════════════════
# 1. Universal-variable Kepler propagator
# ═══════════════════════════════════════════════════════════════════════════════

def _stumpff(z: float):
    """Stumpff C(z), S(z) — Curtis eq. 3.52-3.53.  source-supported."""
    if z > 1e-8:
        s = math.sqrt(z)
        return (1 - math.cos(s)) / z, (s - math.sin(s)) / s**3
    if z < -1e-8:
        s = math.sqrt(-z)
        return (math.cosh(s) - 1) / (-z), (math.sinh(s) - s) / s**3
    return 0.5 - z / 24 + z * z / 720, 1 / 6 - z / 120 + z * z / 5040


def kepler(r: list | np.ndarray,
           v: list | np.ndarray,
           mu: float,
           dt: float
           ) -> tuple[list, list]:
    """Universal-variable two-body propagation (Curtis Alg. 3.3/3.4).

    Valid for any conic section (bound, parabolic, hyperbolic).
    dt may be negative (back-propagation).
    Newton's method converges to relative tolerance 1e-14.

    Parameters
    ----------
    r  : initial position [m], length-3 sequence.
    v  : initial velocity [m/s], length-3 sequence.
    mu : gravitational parameter [m^3/s^2].
    dt : propagation time [s].  Negative = back-propagation.

    Returns
    -------
    r_new, v_new : Python lists of three floats (m, m/s).
    """
    r0 = np.asarray(r, dtype=float)
    v0 = np.asarray(v, dtype=float)
    r0n = float(np.linalg.norm(r0))
    vr0 = float(r0 @ v0) / r0n
    alpha = 2.0 / r0n - float(v0 @ v0) / mu  # = 1/a (negative for hyperbolic)
    sq = math.sqrt(mu)

    # Initial guess for universal variable chi
    if abs(alpha) > 1e-12:
        chi = sq * abs(alpha) * dt
    else:
        chi = sq * dt / r0n  # near-parabolic

    def kepler_f(x):
        z = alpha * x * x
        C, S = _stumpff(z)
        F = (r0n * vr0 / sq * x * x * C
             + (1 - alpha * r0n) * x**3 * S
             + r0n * x
             - sq * dt)
        dF = (r0n * vr0 / sq * x * (1 - z * S)
              + (1 - alpha * r0n) * x * x * C
              + r0n)
        return F, dF

    # F(chi) is strictly increasing (dF/dchi = r(chi)/sqrt(mu)*sqrt(mu) > 0), so a bracket plus
    # Newton-with-bisection-fallback always converges. Plain Newton from Curtis' initial guess diverged
    # for hyperbolic states propagated over hours (T09: a comet ended at 1e101 m).
    if dt == 0.0:
        chi = 0.0
    else:
        lo, hi = (0.0, chi) if dt > 0 else (chi, 0.0)
        if dt > 0 and chi <= 0.0:
            hi = abs(sq * dt / r0n) or 1.0
        if dt < 0 and chi >= 0.0:
            lo = -(abs(sq * dt / r0n) or 1.0)
        for _ in range(400):  # expand until F(lo) <= 0 <= F(hi)
            if kepler_f(hi)[0] >= 0.0:
                break
            hi = hi * 2.0 if hi > 0 else 1.0
        for _ in range(400):
            if kepler_f(lo)[0] <= 0.0:
                break
            lo = lo * 2.0 if lo < 0 else -1.0
        chi = min(max(chi, lo), hi)
        for _ in range(500):
            F, dF = kepler_f(chi)
            if F > 0.0:
                hi = chi
            else:
                lo = chi
            step = F / dF if dF != 0.0 else 0.0
            new_chi = chi - step
            if not (lo < new_chi < hi):  # Newton left the bracket: bisect instead
                new_chi = 0.5 * (lo + hi)
            if abs(new_chi - chi) <= 1e-14 * max(1.0, abs(new_chi)) or hi - lo <= 1e-14 * max(1.0, abs(new_chi)):
                chi = new_chi
                break
            chi = new_chi

    z = alpha * chi * chi
    C, S = _stumpff(z)
    f  = 1.0 - chi * chi / r0n * C
    g  = dt - chi**3 / sq * S
    r1 = f * r0 + g * v0
    rn = float(np.linalg.norm(r1))
    fd = sq / (rn * r0n) * (alpha * chi**3 * S - chi)
    gd = 1.0 - chi * chi / rn * C
    v1 = fd * r0 + gd * v0
    return r1.tolist(), v1.tolist()


# ═══════════════════════════════════════════════════════════════════════════════
# Orbital element helpers
# ═══════════════════════════════════════════════════════════════════════════════

def _elements_from_state(r_m: list, v_m: list, mu: float) -> dict:
    """Geocentric osculating elements from state.  Returns dict with
    a_m, e, inclination_rad, raan_rad, argp_rad, perigee_m,
    specific_energy_j_kg.  For hyperbolic: a_m < 0.
    """
    r = np.asarray(r_m, float)
    v = np.asarray(v_m, float)
    rn = float(np.linalg.norm(r))
    vn2 = float(v @ v)
    eps = 0.5 * vn2 - mu / rn           # specific energy

    h_vec = np.cross(r, v)
    hn = float(np.linalg.norm(h_vec))
    e_vec = ((vn2 - mu / rn) * r - float(r @ v) * v) / mu
    e = float(np.linalg.norm(e_vec))

    a = -mu / (2 * eps) if abs(eps) > 1e-6 else float('inf')
    p = hn * hn / mu
    q = p / (1.0 + e)   # perigee distance

    inc = math.acos(max(-1.0, min(1.0, h_vec[2] / hn)))

    N = np.cross(np.array([0.0, 0.0, 1.0]), h_vec)
    Nn = float(np.linalg.norm(N))
    if Nn > 1e-12:
        raan = math.acos(max(-1.0, min(1.0, N[0] / Nn)))
        if N[1] < 0:
            raan = math.tau - raan
    else:
        raan = 0.0

    if Nn > 1e-12 and e > 1e-12:
        argp = math.acos(max(-1.0, min(1.0, float(N @ e_vec) / (Nn * e))))
        if e_vec[2] < 0:
            argp = math.tau - argp
    else:
        argp = 0.0

    return dict(
        a_m=a,
        e=e,
        inclination_rad=inc,
        raan_rad=raan,
        argp_rad=argp,
        perigee_m=q,
        specific_energy_j_kg=eps,
    )


def _random_unit_quat(rng: _random_module.Random) -> list:
    """Random unit quaternion (body-to-world xyzw)."""
    q = [rng.gauss(0, 1) for _ in range(4)]
    n = math.hypot(*q)
    return [x / n for x in q]


def _spin_from_inertia(rng: _random_module.Random, axes: np.ndarray) -> list:
    """Random spin along a principal axis (from inertia eigen-decomposition)."""
    principal = rng.randrange(3)
    rate = rng.uniform(-0.3, 0.3)
    return (axes[:, principal] * rate).tolist()


def _random_perp_unit(rng: _random_module.Random, v: np.ndarray) -> np.ndarray:
    """Random unit vector perpendicular to v."""
    # pick a random vector, subtract projection, normalise
    while True:
        u = np.array([rng.gauss(0, 1) for _ in range(3)])
        u -= (float(u @ v) / float(v @ v)) * v
        n = float(np.linalg.norm(u))
        if n > 1e-10:
            return u / n


# ═══════════════════════════════════════════════════════════════════════════════
# 2. LEO mixed population  (source-supported: build_population_campaign.py)
# ═══════════════════════════════════════════════════════════════════════════════

def _leo_one(rng: _random_module.Random,
             observers: list,
             mu: float,
             near: bool,
             i_obj: int
             ) -> tuple[list, list]:
    """Draw one LEO state.  Returns (r, v) lists."""
    from dynamics.orbital_elements import basis, state_from_basis

    host_state = observers[i_obj % len(observers)]['initial_state']
    pos  = host_state['position_m']
    vel  = host_state['velocity_m_s']
    normal = np.cross(pos, vel)
    normal = normal / np.linalg.norm(normal)

    host_inc  = math.acos(float(normal[2]))
    host_node = math.atan2(float(normal[0]), float(-normal[1]))

    if near:
        inc  = host_inc  + rng.uniform(-0.025, 0.025)
        node = host_node + rng.uniform(-0.025, 0.025)
        e    = rng.uniform(0, 0.005)
        peri = R_EARTH + rng.uniform(551e3, 565e3)
    else:
        inc  = math.acos(rng.uniform(-1, 1))
        node = rng.uniform(0, math.tau)
        e    = rng.uniform(0, 0.04)
        peri = R_EARTH + rng.uniform(500e3, 1200e3)

    a    = peri / (1 - e)
    argp = rng.uniform(0, math.tau)
    mean = rng.uniform(0, math.tau)
    p, q = basis(inc, node, argp)
    r, v = state_from_basis(a, e, mean, p, q, mu)
    return r, v


def leo_mixed(rng: _random_module.Random,
              count: int,
              observers: list,
              mu: float,
              axes: np.ndarray
              ) -> list[dict]:
    """Sample count LEO-mixed targets; alternates near/far fleet planes.

    Returns list of partial object dicts (without instance_id / model_id).
    """
    results = []
    for i in range(count):
        near = (i % 2 == 0)
        r, v = _leo_one(rng, observers, mu, near, i)
        quat  = _random_unit_quat(rng)
        omega = _spin_from_inertia(rng, axes)
        # perigee check
        elems = _elements_from_state(r, v, mu)
        if elems['perigee_m'] < R_EARTH + MIN_PERIGEE_ALT:
            # re-draw until perigee is safe (rare)
            for _ in range(50):
                r, v = _leo_one(rng, observers, mu, near, i)
                elems = _elements_from_state(r, v, mu)
                if elems['perigee_m'] >= R_EARTH + MIN_PERIGEE_ALT:
                    break
        results.append(dict(
            r=r, v=v,
            quat=quat, omega=omega,
            orbit_class='bound',
            family='leo_mixed',
            orbit_conditioned_encounter=False,
            encounter_epoch_s=None,
            encounter_observer=None,
            encounter_range_m=None,
            elements=elems,
        ))
    return results


# ═══════════════════════════════════════════════════════════════════════════════
# 3. Encounter (orbit-conditioned positives)  (source-supported: build_population_campaign.py)
# ═══════════════════════════════════════════════════════════════════════════════

def encounter(rng: _random_module.Random,
              count: int,
              observers: list,
              mu: float,
              axes: np.ndarray,
              encounter_window_s: list | None = None,
              ) -> list[dict]:
    """Sample count encounter-conditioned targets.

    encounter_window_s: [t_min, t_max] in seconds.  Defaults to [60, 3600].
    """
    from dynamics.orbital_elements import basis, state_from_basis

    if encounter_window_s is None:
        encounter_window_s = [60, 3600]
    t_min, t_max = encounter_window_s

    results = []
    for i in range(count):
        host_state = observers[i % len(observers)]['initial_state']
        pos  = np.array(host_state['position_m'])
        vel  = np.array(host_state['velocity_m_s'])
        normal = np.cross(pos, vel)
        normal /= np.linalg.norm(normal)

        host_radius = float(np.linalg.norm(pos))
        host_n      = math.sqrt(mu / host_radius**3)

        t_e = rng.uniform(t_min, t_max)
        # approximate host position at t_e (circular orbit approximation, source-supported)
        radial  = pos / host_radius * math.cos(host_n * t_e) + vel / float(np.linalg.norm(vel)) * math.sin(host_n * t_e)
        tilt    = rng.uniform(-0.08, 0.08)
        target_normal = normal * math.cos(tilt) + np.cross(radial, normal) * math.sin(tilt)
        tangent = np.cross(target_normal, radial)

        peri = host_radius + rng.uniform(100, 800)
        e    = rng.uniform(0.0005, 0.01)
        a    = peri / (1 - e)
        mean = -math.sqrt(mu / a**3) * t_e

        p, q = radial.tolist(), tangent.tolist()
        r, v = state_from_basis(a, e, mean, p, q, mu)

        # classical elements for record-keeping
        inc  = math.acos(float(target_normal[2]))
        node = math.atan2(float(target_normal[0]), float(-target_normal[1]))
        line = np.array([math.cos(node), math.sin(node), 0.0])
        argp = math.atan2(float(np.dot(radial, np.cross(target_normal, line))),
                          float(np.dot(radial, line)))

        # perigee safety
        elems = _elements_from_state(r, v, mu)
        if elems['perigee_m'] < R_EARTH + MIN_PERIGEE_ALT:
            # fall back to re-draw
            r, v = _leo_one(rng, observers, mu, True, i)
            elems = _elements_from_state(r, v, mu)
            t_e = None

        quat  = _random_unit_quat(rng)
        omega = _spin_from_inertia(rng, axes)

        results.append(dict(
            r=r, v=v,
            quat=quat, omega=omega,
            orbit_class='bound',
            family='encounter',
            orbit_conditioned_encounter=(t_e is not None),
            encounter_epoch_s=t_e,
            encounter_observer=i % len(observers),
            encounter_range_m=None,
            elements=elems,
        ))
    return results


# ═══════════════════════════════════════════════════════════════════════════════
# 4. Design point (orbit-conditioned encounter for special families)
# ═══════════════════════════════════════════════════════════════════════════════

def design_point(rng: _random_module.Random,
                 ctx: dict,
                 family_params: dict,
                 ) -> dict | None:
    """Find a valid encounter design point.

    ctx must contain:
      observers      : list of observer dicts with initial_state
      mu             : Earth GM [m^3/s^2]
      epoch_utc      : str
      fps            : int
      sun_state      : (pos_m [3], vel_m_s [3]) of the Sun relative to Earth at epoch
      encounter_window_s : [t_min, t_max]
      range_m        : [d_min, d_max]
      duration_s     : scenario duration

    family_params:
      family         : str

    Returns a dict with keys:
      t_e, m, d, X, sun_dir
    or None if no valid point found in 200 attempts.
    """
    observers   = ctx['observers']
    mu          = ctx['mu']
    fps         = ctx['fps']
    sun_pos_e   = np.asarray(ctx['sun_state'][0], float)  # geocentric sun position
    t_win       = ctx.get('encounter_window_s', [60, min(3600, ctx.get('duration_s', 10800) - 60)])
    r_win       = ctx.get('range_m', [50e3, 500e3])

    for _ in range(200):
        t_e = rng.uniform(t_win[0], t_win[1])
        m   = rng.randrange(len(observers))
        d   = rng.uniform(r_win[0], r_win[1])

        # propagate observer to t_e
        obs_state = observers[m]['initial_state']
        r_obs, v_obs = kepler(obs_state['position_m'], obs_state['velocity_m_s'], mu, t_e)
        r_obs = np.asarray(r_obs, float)

        # camera boresight at t_e
        from blocks.ideal_geometry import Cameras
        cams = Cameras(observers)
        Rwc, _ = cams.pose(np.array([t_e]), np.array([m]))
        sight = Rwc[0][:, 2]  # world-frame boresight (column 2 of rotation)

        X = r_obs + d * sight

        # --- sunlight check (cylindrical shadow model) ---
        sun_dir = sun_pos_e / float(np.linalg.norm(sun_pos_e))
        X_dot_s = float(X @ sun_dir)
        X_perp  = float(np.linalg.norm(X - X_dot_s * sun_dir))
        in_sunlight = (X_dot_s > 0) or (X_perp > R_EARTH)
        if not in_sunlight:
            continue

        # --- line-of-sight Earth-occlusion check ---
        seg = X - r_obs
        seg_len = float(np.linalg.norm(seg))
        t_proj = -float(r_obs @ seg) / (seg_len * seg_len)
        t_proj = max(0.0, min(1.0, t_proj))
        closest = r_obs + t_proj * seg
        if float(np.linalg.norm(closest)) < R_EARTH:
            continue

        return dict(t_e=t_e, m=m, d=d, X=X.tolist(), sun_dir=sun_dir.tolist(), r_obs=r_obs.tolist())

    return None


# ═══════════════════════════════════════════════════════════════════════════════
# 5. Special orbit families
# ═══════════════════════════════════════════════════════════════════════════════

def high_ellipse(rng: _random_module.Random,
                 count: int,
                 observers: list,
                 mu: float,
                 axes: np.ndarray,
                 ctx: dict,
                 ) -> list[dict]:
    """High-ellipse targets: perigee LEO, apogee GEO+.

    Design: pick an encounter point X, choose rp in [R+200km, |X|],
    ra in [42164e3, 80000e3]; velocity from vis-viva + random v_perp
    direction perpendicular to X.
    """
    results = []
    for _ in range(count):
        for _attempt in range(500):
            dp = design_point(rng, ctx, {'family': 'high_ellipse'})
            if dp is None:
                continue
            t_e = dp['t_e']
            m   = dp['m']
            d   = dp['d']
            X   = np.asarray(dp['X'], float)
            Xn  = float(np.linalg.norm(X))

            rp_min = R_EARTH + 200e3
            rp_max = Xn * 0.99
            if rp_max < rp_min:
                continue
            rp = rng.uniform(rp_min, rp_max)
            ra = rng.uniform(42164e3, 80000e3)
            if ra < rp:
                ra = rp + 1e3

            a_orb = (rp + ra) / 2.0
            p_orb = 2.0 * rp * ra / (rp + ra)
            v2    = mu * (2.0 / Xn - 1.0 / a_orb)
            if v2 < 0:
                continue
            v_tot  = math.sqrt(v2)
            v_perp = math.sqrt(mu * p_orb) / Xn
            v_perp = min(v_perp, v_tot)
            v_rad2 = v_tot**2 - v_perp**2
            v_rad  = math.sqrt(max(0.0, v_rad2)) * (1 if rng.random() < 0.5 else -1)

            tang = _random_perp_unit(rng, X)
            rad_dir = X / Xn
            v_at_X = v_perp * tang + v_rad * rad_dir

            # back-propagate to epoch
            r_epoch, v_epoch = kepler(X.tolist(), v_at_X.tolist(), mu, -t_e)
            elems = _elements_from_state(r_epoch, v_epoch, mu)
            if elems['perigee_m'] < R_EARTH + MIN_PERIGEE_ALT:
                continue

            quat  = _random_unit_quat(rng)
            omega = _spin_from_inertia(rng, axes)
            results.append(dict(
                r=r_epoch, v=v_epoch,
                quat=quat, omega=omega,
                orbit_class='high_ellipse',
                family='high_ellipse',
                orbit_conditioned_encounter=True,
                encounter_epoch_s=t_e,
                encounter_observer=m,
                encounter_range_m=d,
                elements=elems,
            ))
            break
        else:
            # Failed to find a valid high_ellipse after 500 tries;
            # fall back to a simple high-ellipse without encounter conditioning.
            rp = R_EARTH + rng.uniform(300e3, 800e3)
            ra = rng.uniform(42164e3, 80000e3)
            inc  = math.acos(rng.uniform(-1, 1))
            node = rng.uniform(0, math.tau)
            argp = rng.uniform(0, math.tau)
            mean = rng.uniform(0, math.tau)
            from dynamics.orbital_elements import basis, state_from_basis
            a_fb = (rp + ra) / 2
            e_fb = (ra - rp) / (ra + rp)
            p_b, q_b = basis(inc, node, argp)
            r_fb, v_fb = state_from_basis(a_fb, e_fb, mean, p_b, q_b, mu)
            elems = _elements_from_state(r_fb, v_fb, mu)
            quat  = _random_unit_quat(rng)
            omega = _spin_from_inertia(rng, axes)
            results.append(dict(
                r=r_fb, v=v_fb,
                quat=quat, omega=omega,
                orbit_class='high_ellipse',
                family='high_ellipse',
                orbit_conditioned_encounter=False,
                encounter_epoch_s=None,
                encounter_observer=None,
                encounter_range_m=None,
                elements=elems,
            ))
    return results


def hyperbolic(rng: _random_module.Random,
               count: int,
               observers: list,
               mu: float,
               axes: np.ndarray,
               ctx: dict,
               min_perigee_alt_m: float = 1000e3,
               ) -> list[dict]:
    """Hyperbolic targets: e > 1, perigee >= R + min_perigee_alt_m.

    v_inf in [2e3, 8e3] m/s.  v_perp = h/|X|; v_rad sign random.
    """
    results = []
    for _ in range(count):
        for _attempt in range(500):
            dp = design_point(rng, ctx, {'family': 'hyperbolic'})
            if dp is None:
                continue
            t_e = dp['t_e']
            m   = dp['m']
            d   = dp['d']
            X   = np.asarray(dp['X'], float)
            Xn  = float(np.linalg.norm(X))

            v_inf = rng.uniform(2e3, 8e3)
            v_tot = math.sqrt(v_inf**2 + 2 * mu / Xn)

            # choose rp to satisfy perigee constraint
            rp_min = R_EARTH + min_perigee_alt_m
            if Xn <= rp_min:
                continue
            rp = rng.uniform(rp_min, Xn * 0.99)

            h = math.sqrt(rp * (rp * v_inf**2 + 2 * mu))
            v_perp = h / Xn
            if v_perp > v_tot:
                # physically inconsistent; skip
                continue
            v_rad2 = v_tot**2 - v_perp**2
            v_rad  = math.sqrt(v_rad2) * (1 if rng.random() < 0.5 else -1)

            tang = _random_perp_unit(rng, X)
            rad_dir = X / Xn
            v_at_X = v_perp * tang + v_rad * rad_dir

            r_epoch, v_epoch = kepler(X.tolist(), v_at_X.tolist(), mu, -t_e)
            elems = _elements_from_state(r_epoch, v_epoch, mu)
            if elems['e'] <= 1.0:
                continue
            if elems['perigee_m'] < R_EARTH + MIN_PERIGEE_ALT:
                continue

            quat  = _random_unit_quat(rng)
            omega = _spin_from_inertia(rng, axes)
            results.append(dict(
                r=r_epoch, v=v_epoch,
                quat=quat, omega=omega,
                orbit_class='hyperbolic',
                family='hyperbolic',
                orbit_conditioned_encounter=True,
                encounter_epoch_s=t_e,
                encounter_observer=m,
                encounter_range_m=d,
                elements=elems,
            ))
            break
        else:
            raise RuntimeError(
                'hyperbolic: failed to design a valid orbit after 500 attempts '
                '(try different seed or widen encounter_window_s / range_m)'
            )
    return results


def comet(rng: _random_module.Random,
          count: int,
          observers: list,
          mu: float,
          axes: np.ndarray,
          ctx: dict,
          earth_helio_state: tuple | None = None,
          ) -> list[dict]:
    """Comet targets: geocentric hyperbolic, heliocentric elliptic (e < 1).

    v_inf in [15e3, 40e3] m/s.  After designing the geocentric flyby,
    convert to heliocentric and reject if heliocentric e >= 1.

    earth_helio_state: (pos_m, vel_m_s) of Earth relative to Sun at epoch.
    Required for heliocentric element calculation.
    """
    if earth_helio_state is None:
        raise ValueError('comet() requires earth_helio_state (position, velocity) of Earth relative to Sun at epoch')

    earth_r = np.asarray(earth_helio_state[0], float)
    earth_v = np.asarray(earth_helio_state[1], float)

    results = []
    for _ in range(count):
        for _attempt in range(500):
            dp = design_point(rng, ctx, {'family': 'comet'})
            if dp is None:
                continue
            t_e = dp['t_e']
            m   = dp['m']
            d   = dp['d']
            X   = np.asarray(dp['X'], float)
            Xn  = float(np.linalg.norm(X))

            v_inf = rng.uniform(15e3, 40e3)
            v_tot = math.sqrt(v_inf**2 + 2 * mu / Xn)

            rp_min = R_EARTH + 1000e3
            if Xn <= rp_min:
                continue
            rp = rng.uniform(rp_min, Xn * 0.99)
            h = math.sqrt(rp * (rp * v_inf**2 + 2 * mu))
            v_perp = h / Xn
            if v_perp > v_tot:
                continue
            v_rad2 = v_tot**2 - v_perp**2
            v_rad  = math.sqrt(v_rad2) * (1 if rng.random() < 0.5 else -1)

            tang = _random_perp_unit(rng, X)
            rad_dir = X / Xn
            v_at_X_geo = v_perp * tang + v_rad * rad_dir

            # propagate Earth to t_e for heliocentric conversion at encounter
            r_earth_te, v_earth_te = kepler(earth_r.tolist(), earth_v.tolist(), MU_SUN, t_e)
            r_earth_te = np.asarray(r_earth_te, float)
            v_earth_te = np.asarray(v_earth_te, float)

            # heliocentric state at t_e: geocentric + Earth heliocentric
            r_helio_te = X + r_earth_te
            v_helio_te = v_at_X_geo + v_earth_te

            # heliocentric elements
            elems_helio = _elements_from_state(r_helio_te.tolist(), v_helio_te.tolist(), MU_SUN)
            if elems_helio['e'] >= 1.0:
                continue  # reject — not heliocentric elliptic

            # back-propagate geocentric state to epoch
            r_epoch, v_epoch = kepler(X.tolist(), v_at_X_geo.tolist(), mu, -t_e)
            elems = _elements_from_state(r_epoch, v_epoch, mu)
            if elems['perigee_m'] < R_EARTH + MIN_PERIGEE_ALT:
                continue

            quat  = _random_unit_quat(rng)
            omega = _spin_from_inertia(rng, axes)
            results.append(dict(
                r=r_epoch, v=v_epoch,
                quat=quat, omega=omega,
                orbit_class='comet',
                family='comet',
                orbit_conditioned_encounter=True,
                encounter_epoch_s=t_e,
                encounter_observer=m,
                encounter_range_m=d,
                elements=elems,
                heliocentric_a_m=elems_helio['a_m'],
                heliocentric_e=elems_helio['e'],
            ))
            break
        else:
            raise RuntimeError(
                'comet: failed to design a valid heliocentric-elliptic orbit '
                'after 500 attempts (try different seed or widen encounter_window_s)'
            )
    return results


def debris_cloud(rng: _random_module.Random,
                 count: int,
                 observers: list,
                 mu: float,
                 axes: np.ndarray,
                 ctx: dict,
                 breakup_time_s: float = -600.0,
                 dv_sigma_m_s: float = 30.0,
                 cloud_index: int = 0,
                 ) -> list[dict]:
    """Debris cloud: parent near-circular orbit, breakup at breakup_time_s <= 0.

    Each fragment = parent@breakup + isotropic dv (N(0, dv_sigma)) per axis.
    Then propagated to epoch.

    breakup_time_s > 0 raises ValueError (D2: v1 only supports past breakups).
    """
    if breakup_time_s > 0:
        raise ValueError(
            f'debris_cloud: breakup_time_s={breakup_time_s} > 0 is not supported in v1. '
            'Only breakups at or before epoch (breakup_time_s <= 0) are supported. '
            'Mid-simulation breakups require a future file-format change (see 01_目標與要求.md D2).'
        )

    cloud_id = f'cloud-{cloud_index + 1:02d}'

    # Design a parent encounter point
    for _attempt in range(500):
        dp = design_point(rng, ctx, {'family': 'debris_cloud'})
        if dp is not None:
            break
    else:
        raise RuntimeError('debris_cloud: failed to find a valid design point after 500 attempts')

    t_e = dp['t_e']
    m   = dp['m']
    d   = dp['d']
    X   = np.asarray(dp['X'], float)
    Xn  = float(np.linalg.norm(X))

    # Parent: near-circular orbit passing through X at t_e
    v_circ = math.sqrt(mu / Xn)
    tang_p = _random_perp_unit(rng, X)
    v_parent_at_X = (v_circ * tang_p).tolist()

    # Back-propagate parent to epoch
    r_parent_epoch, v_parent_epoch = kepler(X.tolist(), v_parent_at_X, mu, -t_e)

    # Parent at breakup time (tb = breakup_time_s, back from epoch)
    tb = breakup_time_s   # <= 0
    r_parent_tb, v_parent_tb = kepler(r_parent_epoch, v_parent_epoch, mu, tb)
    r_parent_tb = np.asarray(r_parent_tb, float)
    v_parent_tb = np.asarray(v_parent_tb, float)

    results = []
    for _frag in range(count):
        # isotropic velocity kick
        dv = np.array([rng.gauss(0, dv_sigma_m_s) for _ in range(3)])
        r_frag_tb = r_parent_tb.copy()
        v_frag_tb = v_parent_tb + dv

        # propagate from breakup to epoch: epoch = tb + |tb|, dt = -tb
        dt_to_epoch = -tb  # >= 0
        r_epoch, v_epoch = kepler(r_frag_tb.tolist(), v_frag_tb.tolist(), mu, dt_to_epoch)

        elems = _elements_from_state(r_epoch, v_epoch, mu)
        quat  = _random_unit_quat(rng)
        omega = _spin_from_inertia(rng, axes)

        results.append(dict(
            r=r_epoch, v=v_epoch,
            quat=quat, omega=omega,
            orbit_class='debris',
            family='debris_cloud',
            orbit_conditioned_encounter=True,
            encounter_epoch_s=t_e,
            encounter_observer=m,
            encounter_range_m=d,
            elements=elems,
            debris_cloud_id=cloud_id,
            breakup_time_s=breakup_time_s,
        ))
    return results


# ═══════════════════════════════════════════════════════════════════════════════
# orbit_class mapping
# ═══════════════════════════════════════════════════════════════════════════════

ORBIT_CLASS_MAP: dict[str, str] = {
    'leo_mixed':    'bound',
    'encounter':    'bound',
    'high_ellipse': 'high_ellipse',
    'hyperbolic':   'hyperbolic',
    'comet':        'comet',
    'debris_cloud': 'debris',
}
