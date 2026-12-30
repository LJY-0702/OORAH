"""T23: two-body conjunction geometry and conditional encounter-plane Pc, SI/GCRF.

source-supported: NASA/SP-20205011318 Rev 2 Vol 2 (2026), N.2, pp. 62-67,
equations N-1/N-2 (p. 65), four assumptions (p. 67); M.4, pp. 56-57.
https://www.nasa.gov/wp-content/uploads/2026/08/ca-handbook-volume2-nasa-sp-20205011318-rev2-vol2.pdf
inference: the 6-sigma encounter span and collision-support screen, 5% validity tolerance, and covariance
halving dilution diagnostic are conservative engineering screens, not NASA's
validated UsageViolationPc2D test. Passing them is not a Gaussianity proof.
project-validated: verify_conjunction.py, synthetic small cases only.

No truth identifiers or scoring inputs. Orbits without covariance provide only
geometry. Callers must confirm Gaussian position errors *at TCA* and independence;
covariance alone cannot establish either. Pc is conditional on these assertions.
Separated encounters are listed individually; no window Pc is
formed by adding dependent encounter probabilities. No operational risk threshold.
"""
import math

import numpy as np

from od import orbit
from od.data import unpack_cov


def _finite(value, shape, name):
    value = np.asarray(value, dtype=np.float64)
    if value.shape != shape or not np.isfinite(value).all():
        raise ValueError(f'{name} must be finite with shape {shape}')
    return value


def _covariance(value, size):
    c = _finite(value, (size, size), 'covariance')
    if np.any(np.diag(c) < 0):
        raise ValueError('covariance must be symmetric positive semidefinite')
    # Normalize units before the PSD test (position and velocity have different units).
    scale = np.sqrt(np.maximum(np.diag(c), np.finfo(float).tiny))
    with np.errstate(over='ignore', invalid='ignore'):
        correlation = c / scale[:, None] / scale[None, :]
    if not np.isfinite(correlation).all() or not np.allclose(correlation, correlation.T, rtol=1e-12, atol=1e-12):
        raise ValueError('covariance must be symmetric positive semidefinite')
    c = (c + c.T)/2
    correlation = (correlation + correlation.T)/2
    if np.linalg.eigvalsh(correlation)[0] < -1e-10:
        raise ValueError('covariance must be positive semidefinite')
    return c


def pc_circle(mean, covariance, radius_m):
    """N-1 integrated via N-2 in principal axes; independent of orbital geometry.

    Adaptive Gauss-Legendre integration after x=R*sin(theta). Breaks at normal
    density scales prevent missing a narrow peak when R is much larger than sigma.
    Singular/ill-conditioned plane covariance raises ValueError, never regularized.
    """
    mean = _finite(mean, (2,), 'mean')
    c = _covariance(covariance, 2)
    values, axes = np.linalg.eigh(c)
    if values[0] <= max(0.0, 1e-12 * values[-1]):
        raise ValueError('singular or ill-conditioned encounter-plane covariance')
    radius_m = float(radius_m)
    if not math.isfinite(radius_m) or radius_m < 0:
        raise ValueError('radius must be finite and nonnegative')
    if radius_m == 0:
        return 0.0
    sx, sy = np.sqrt(values)
    mx, my = axes.T @ mean
    root2 = math.sqrt(2)

    def cdf_interval(lo, hi):
        # Stable normal interval, including tails on either side of zero.
        if lo >= 0:
            return 0.5 * (math.erfc(lo / root2) - math.erfc(hi / root2))
        if hi <= 0:
            return 0.5 * (math.erfc(-hi / root2) - math.erfc(-lo / root2))
        return 0.5 * (math.erf(hi / root2) - math.erf(lo / root2))

    def density(theta):
        x, y = radius_m * math.sin(theta), radius_m * math.cos(theta)
        interval = cdf_interval((-y - my) / sy, (y - my) / sy)
        return math.exp(-0.5 * ((x - mx) / sx)**2) / (math.sqrt(2*math.pi) * sx) * interval * y

    rules = [np.polynomial.legendre.leggauss(n) for n in (16, 32)]

    def integrate(lo, hi, depth=0):
        mid, half = (lo + hi)/2, (hi - lo)/2
        estimates = [half * sum(w * density(mid + half*x) for x, w in zip(nodes, weights)) for nodes, weights in rules]
        if abs(estimates[1] - estimates[0]) <= max(1e-300, 1e-9 * abs(estimates[1])):
            return estimates[1]
        if depth >= 18:
            raise ValueError('Pc quadrature did not converge')
        return integrate(lo, mid, depth+1) + integrate(mid, hi, depth+1)

    points = [-radius_m, radius_m]
    points += [float(np.clip(mx + k*sx, -radius_m, radius_m)) for k in (-12, -8, -4, -2, -1, 0, 1, 2, 4, 8, 12)]
    angles = sorted({math.asin(p / radius_m) for p in points})
    return float(np.clip(sum(integrate(lo, hi) for lo, hi in zip(angles[:-1], angles[1:])), 0, 1))


def _load(entry):
    state = _finite(entry['state'], (6,), 'state')
    epoch = float(entry['t_epoch_s'])
    if not math.isfinite(epoch) or np.linalg.norm(state[:3]) <= orbit.EARTH_RADIUS:
        raise ValueError('epoch must be finite and orbit must be above Earth')
    r, v = state[:3], state[3:]
    h = np.linalg.norm(np.cross(r, v))
    eccentricity = np.linalg.norm(np.cross(v, np.cross(r, v))/orbit.MU - r/np.linalg.norm(r))
    perigee = h*h / (orbit.MU * (1 + eccentricity))
    if perigee <= orbit.EARTH_RADIUS:
        raise ValueError('two-body conjunction orbits must stay above Earth')
    cov = entry.get('cov_upper')
    cov = None if cov is None else _covariance(unpack_cov(_finite(cov, (21,), 'cov_upper')), 6)
    # Fastest angular rate, including eccentric and unbound trajectories.
    return state, epoch, cov, h / perigee**2


def _states(obj, times, stm=False):
    state, epoch, _, _ = obj
    times = np.atleast_1d(times)
    r, v, phi = orbit.propagate(np.tile(state[:3], (len(times), 1)), np.tile(state[3:], (len(times), 1)), times - epoch, stm=stm)
    if not np.isfinite(r).all() or not np.isfinite(v).all():
        raise ValueError('nonfinite propagated state')
    return r, v, phi


def _relative(objects, times):
    a, b = [_states(obj, times) for obj in objects]
    return b[0] - a[0], b[1] - a[1]


def _position_covariance(objects, time):
    combined = np.zeros((6, 6))
    for obj in objects:
        _, _, phi = _states(obj, [time], stm=True)
        combined += phi[0] @ obj[2] @ phi[0].T
    if not np.isfinite(combined).all():
        raise ValueError('nonfinite propagated covariance')
    return (combined + combined.T)/2


def _minima(objects, start, end, step, tolerance):
    # inference: at least 128 angular samples per fastest revolution, not a
    # certified root count. Expose effective step; no all-pairs/long-window run.
    step = min(step, 2*math.pi / (128 * sum(obj[3] for obj in objects)))
    count = max(3, int(math.ceil((end - start) / step)) + 1)
    if count > 10_000:
        raise ValueError('window needs more than 10000 samples; larger assessments require a lab run')
    times = np.linspace(start, end, count)
    r, v = _relative(objects, times)
    rates = np.sum(r*v, axis=1)
    distances = np.linalg.norm(r, axis=1)
    if (np.ptp(distances) <= 1e-9 * max(1.0, float(distances.max()))
            and np.max(np.abs(rates)) <= 1e-10 * max(1.0, float(np.max(distances * np.linalg.norm(v, axis=1))))):
        return [float(times[np.argmin(distances)])], (end-start)/(count-1), True
    roots = []
    for index in range(count-1):
        if rates[index] <= 0 <= rates[index+1]:
            lo, hi = times[index:index+2]
            while hi - lo > tolerance:
                mid = (lo + hi)/2
                if mid == lo or mid == hi:
                    raise ValueError('time_tolerance_s is below floating-point resolution')
                dr, dv = _relative(objects, [mid])
                if float(np.sum(dr*dv)) < 0:
                    lo = mid
                else:
                    hi = mid
            t = float((lo + hi)/2)
            if not roots or t - roots[-1] > 2*tolerance:
                roots.append(t)
    if rates[0] > 0:
        roots.insert(0, start)
    if rates[-1] < 0:
        roots.append(end)
    if not roots:
        raise ValueError('no minimum resolved; reduce step_s')
    return roots, (end-start)/(count-1), False


def _event(objects, t, window, radius, gaussian, independent, tolerance, extended):
    dr, dv = _relative(objects, [t]); dr, dv = dr[0], dv[0]
    speed, distance = float(np.linalg.norm(dv)), float(np.linalg.norm(dr))
    flags = []
    result = dict(tca_s=t, distance_m=distance, relative_speed_m_s=speed, pc=None,
                  cov_position_m2=None, cov_plane_m2=None, mean_plane_m=None,
                  sigma_plane_m=None, pc_reduced_covariance=None, encounter_half_span_s=None, flags=flags)
    if extended:
        flags.append('extended_encounter')
    if t == window[0] or t == window[1]:
        flags.append('truncated_encounter')
    if any(obj[2] is None for obj in objects):
        flags.append('missing_covariance')
        return result
    if gaussian is not True:
        flags.append('gaussian_not_confirmed')
    if independent is not True:
        flags.append('independence_not_confirmed')
    c = _position_covariance(objects, t)
    result['cov_position_m2'] = c[:3, :3].tolist()  # sum is conditional on independence
    sigma = math.sqrt(max(0.0, float(np.linalg.eigvalsh(c[:3, :3])[-1])))
    if speed <= 1e-12:
        flags.append('slow_encounter')
        return result
    normal = dv / speed
    e1, e2 = orbit.tangent_basis(normal[None])
    basis = np.stack([e1[0], e2[0]])
    mean, plane = basis @ dr, basis @ c[:3, :3] @ basis.T
    plane = (plane + plane.T)/2
    values = np.linalg.eigvalsh(plane)
    result.update(cov_plane_m2=plane.tolist(), mean_plane_m=mean.tolist(), sigma_plane_m=np.sqrt(np.maximum(0, values)).tolist())
    if values[0] <= max(0.0, 1e-12*values[-1]):
        flags.append('singular_covariance')
        return result
    half_span = (distance + radius + 6*sigma) / speed
    result['encounter_half_span_s'] = half_span
    if t-half_span < window[0] or t+half_span > window[1]:
        if 'truncated_encounter' not in flags:
            flags.append('truncated_encounter')
    velocity_sigma = math.sqrt(max(0.0, float(np.linalg.eigvalsh(c[3:, 3:])[-1])))
    if 6*velocity_sigma / speed > tolerance:
        flags.append('velocity_uncertainty')
    if half_span * max(obj[3] for obj in objects) > tolerance:
        flags.append('non_rectilinear_encounter')
    else:
        test_times = [t-half_span, t+half_span]
        positions, _ = _relative(objects, test_times)
        linear = dr + np.array([-half_span, half_span])[:, None]*dv
        if np.max(np.linalg.norm(positions-linear, axis=1)) > tolerance*max(radius, math.sqrt(values[0])):
            flags.append('non_rectilinear_encounter')
        if any(np.linalg.norm(_position_covariance(objects, u)[:3, :3] - c[:3, :3]) > tolerance*np.linalg.norm(c[:3, :3]) for u in test_times):
            flags.append('changing_covariance')
    if not flags:
        result['pc'] = pc_circle(mean, plane, radius)
        result['pc_reduced_covariance'] = pc_circle(mean, 0.5*plane, radius)
        if result['pc_reduced_covariance'] > result['pc']*(1 + 1e-6):
            flags.append('probability_dilution')
    return result


def _parameters(window_s, radii_m, step_s, time_tolerance_s, validity_tolerance):
    window = _finite(window_s, (2,), 'window_s')
    radii = _finite(radii_m, (2,), 'radii_m')
    if window[1] <= window[0] or np.any(radii < 0) or not math.isfinite(float(radii.sum())):
        raise ValueError('window must increase and radii must be nonnegative')
    if not all(math.isfinite(x) and x > 0 for x in (step_s, time_tolerance_s, validity_tolerance)):
        raise ValueError('steps and tolerances must be finite and positive')
    if time_tolerance_s >= window[1]-window[0]:
        raise ValueError('time tolerance must be smaller than window')
    return window, radii


def assess_pair(primary, secondary, window_s, radii_m, *, gaussian=None, independent=None,
                step_s=30.0, time_tolerance_s=1e-6, validity_tolerance=0.05):
    """Two M5 entries -> resolved minima, each with local conditional Pc diagnostics.

    Epochs share the catalogue epoch; radii are physical radii, not diameters.
    Overlapping encounter intervals withhold Pc, separated encounters do not.
    No window Pc is formed by adding them. TCA roots use the reported grid;
    reduce step_s to check resolution for unusual trajectories.
    """
    window, radii = _parameters(window_s, radii_m, step_s, time_tolerance_s, validity_tolerance)
    objects = [_load(obj) for obj in (primary, secondary)]
    times, step, extended = _minima(objects, *window, step_s, time_tolerance_s)
    events = [_event(objects, t, window, float(radii.sum()), gaussian, independent,
                     validity_tolerance, extended) for t in times]
    # Boundary minima are incomplete events, not evidence of another nearby
    # passage. A distant slow minimum has a large distance/speed span but is
    # not a competing collision opportunity within the engineering 6-sigma
    # screen. Only compare interior intervals supported near the collision tube.
    interior = []
    for e in events:
        if window[0] < e['tca_s'] < window[1] and e['encounter_half_span_s'] is not None:
            sigma = math.sqrt(max(0.0, float(np.linalg.eigvalsh(e['cov_position_m2'])[-1])))
            if e['distance_m'] <= float(radii.sum()) + 6*sigma:
                interior.append(e)
    overlapping = set()
    for i, a in enumerate(interior):
        for j in range(i+1, len(interior)):
            b = interior[j]
            if b['tca_s'] - a['tca_s'] <= a['encounter_half_span_s'] + b['encounter_half_span_s']:
                overlapping.update((i, j))
    for i in overlapping:
        e = interior[i]
        e['flags'] = [f for f in e['flags'] if f != 'probability_dilution'] + ['multiple_approaches']
        e['pc'] = e['pc_reduced_covariance'] = None
    return dict(approaches=events, closest_index=int(np.argmin([e['distance_m'] for e in events])),
                scan_step_s=step, time_tolerance_s=time_tolerance_s, flags=[])


def assess_catalogue(catalogue, pairs, radii_m, window_s, *, progress=None, gaussian=None, independent=None,
                     step_s=30.0, time_tolerance_s=1e-6, validity_tolerance=0.05):
    """Assess explicit index pairs from a catalogue dict or an M5 orbit list.

    No implicit quadratic all-pairs screening. Radii are separate from the M5
    catalogue, which does not estimate physical size. Unfitted entries are listed.
    """
    entries = catalogue['orbits'] if isinstance(catalogue, dict) else catalogue
    _parameters(window_s, (0, 0), step_s, time_tolerance_s, validity_tolerance)
    radii = _finite(radii_m, (len(entries),), 'radii_m')
    if np.any(radii < 0):
        raise ValueError('radii must be nonnegative')
    pairs = list(pairs)
    results = []
    for k, (i, j) in enumerate(pairs):
        if not (0 <= i < len(entries) and 0 <= j < len(entries)) or i == j:
            raise ValueError('pair indices must be different valid catalogue positions')
        if entries[i].get('state') is None or entries[j].get('state') is None:
            result = dict(approaches=[], closest_index=None, flags=['unfitted_orbit'],
                          status='unfitted_orbit', reason='one or both entries have no fitted state')
        else:
            failure_status = 'invalid_orbit'
            try:
                # Orbit load failures belong to this pair. Assessment limits
                # and numerical failures do not mean that its orbits are bad.
                for entry in (entries[i], entries[j]):
                    _load(entry)
                failure_status = 'not_assessed'
                result = assess_pair(entries[i], entries[j], window_s, (radii[i], radii[j]),
                                     gaussian=gaussian, independent=independent, step_s=step_s,
                                     time_tolerance_s=time_tolerance_s, validity_tolerance=validity_tolerance)
                result.update(status='assessed', reason=None)
            except ValueError as error:
                result = dict(approaches=[], closest_index=None, flags=[failure_status],
                              status=failure_status, reason=str(error))
        results.append(dict(pair=[i, j], **result))
        if progress:
            progress((k+1)/len(pairs))
    return results
