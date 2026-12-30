"""T23: small conjunction cases (pure, seconds, no world generation).

project-validated claims are printed per case. Monte Carlo samples the same
encounter-plane distribution, not a deterministic 'true Pc'. No benchmark.
"""
import copy
import math
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapter.provenance import progress
from od import conjunction, orbit
from od.data import pack_cov


def entry(state, covariance=None, epoch=0.0):
    return dict(state=np.asarray(state).tolist(), t_epoch_s=epoch,
                cov_upper=None if covariance is None else pack_cov(covariance).tolist())


def pair(miss=10.0, sigma=10.0):
    r = 7e6
    a = entry([r, 0, 0, 0, math.sqrt(orbit.MU / r), 0], np.diag([sigma**2 / 2] * 3 + [1e-8] * 3))
    b = entry([r + miss, 0, 0, 0, -math.sqrt(orbit.MU / (r + miss)), 0], np.diag([sigma**2 / 2] * 3 + [1e-8] * 3))
    return a, b


def assess(a, b, window=(-10.0, 10.0), **kwargs):
    return conjunction.assess_pair(a, b, window, (2.0, 3.0), gaussian=True, independent=True, **kwargs)


def closest(result):
    return result['approaches'][result['closest_index']]


def check_circle():
    for sigma, radius in ((10.0, 5.0), (0.01, 5.0), (100.0, 0.001)):
        pc = conjunction.pc_circle([0, 0], np.eye(2) * sigma**2, radius)
        exact = -math.expm1(-radius**2 / (2 * sigma**2))
        assert math.isclose(pc, exact, rel_tol=2e-8, abs_tol=1e-14), (pc, exact)
    assert conjunction.pc_circle([0, 0], np.eye(2), 0) == 0
    # A tiny tail must remain positive; subtracting CDFs near one loses it.
    assert 0 < conjunction.pc_circle([10, 0], np.eye(2), 0.1) < 1e-20
    return 'analytic centered circle, large radius, tiny radius and small tail agree'


def check_monte_carlo():
    rng = np.random.default_rng(64023)
    for mean, cov, radius in (([2, 1], [[16, 5], [5, 4]], 3.0),):
        samples = rng.multivariate_normal(mean, cov, size=120_000)
        hits = np.count_nonzero(np.sum(samples * samples, axis=1) <= radius**2)
        n, z = len(samples), 1.959963984540054
        p = hits / n
        center = (p + z*z / (2*n)) / (1 + z*z/n)
        width = z * math.sqrt(p*(1-p)/n + z*z/(4*n*n)) / (1 + z*z/n)
        pc = conjunction.pc_circle(mean, cov, radius)
        assert center - width <= pc <= center + width, (pc, center - width, center + width)
        angle = 0.73
        q = np.array([[math.cos(angle), -math.sin(angle)], [math.sin(angle), math.cos(angle)]])
        rotated = conjunction.pc_circle(q @ mean, q @ cov @ q.T, radius)
        assert math.isclose(pc, rotated, rel_tol=1e-8), (pc, rotated)
        print(f'Pc={pc:.9g}; MC 95% Wilson=[{center-width:.9g}, {center+width:.9g}], n={n}, seed=64023')
    return 'correlated anisotropic distribution; Pc inside fixed-seed MC 95% interval'


def check_independent_integral():
    # Independent 2D polar integration of N-1, without eigenvectors or erfc.
    # A second exploratory MC draw missed its 95% interval by 2.64 standard
    # errors; do not tune its seed or claim that every random CI covers truth.
    nodes, weights = np.polynomial.legendre.leggauss(96)
    for mean, cov, radius in (([2, 1], [[16, 5], [5, 4]], 3.0), ([5, -2], [[9, -2], [-2, 16]], 2.0)):
        rad, angle = (nodes + 1)*radius/2, (nodes + 1)*math.pi
        points = np.stack(np.broadcast_arrays(rad[:, None]*np.cos(angle), rad[:, None]*np.sin(angle)), axis=-1)
        delta = points - mean
        density = np.exp(-0.5*np.einsum('...i,ij,...j->...', delta, np.linalg.inv(cov), delta))/(2*math.pi*math.sqrt(np.linalg.det(cov)))
        reference = float(np.sum(density*rad[:, None]*weights[:, None]*weights[None, :])*radius/2*math.pi)
        assert math.isclose(conjunction.pc_circle(mean, cov, radius), reference, rel_tol=1e-10)
    return 'two anisotropic cases match independent 2D polar quadrature'


def check_tca_and_covariance():
    a, b = pair()
    # Independent circular-orbit geometry: aligned radii are the minimum.
    for obj, epoch in ((a, -80.0), (b, -50.0)):
        r, v, _ = orbit.propagate(obj['state'][:3], obj['state'][3:], epoch)
        obj.update(state=np.r_[r[0], v[0]].tolist(), t_epoch_s=epoch)
    result = assess(a, b)
    event = closest(result)
    assert abs(event['tca_s']) < 1e-5, event
    assert abs(event['distance_m'] - 10.0) < 1e-5, event
    assert event['pc'] is not None and set(event['flags']) <= {'probability_dilution'}, event
    combined = np.zeros((3, 3))
    for obj in (a, b):
        _, _, phi = orbit.propagate(obj['state'][:3], obj['state'][3:], event['tca_s'] - obj['t_epoch_s'], stm=True)
        c = np.diag([50.0]*3 + [1e-8]*3)
        combined += (phi[0] @ c @ phi[0].T)[:3, :3]
    assert np.allclose(event['cov_position_m2'], combined, atol=1e-9), event
    print(f"TCA error={abs(event['tca_s']):.3g} s; distance error={abs(event['distance_m']-10):.3g} m")
    return 'circular truth comparison and covariance propagation from different epochs'


def check_head_on_and_truth():
    a, b = pair(miss=0.0)
    event = closest(assess(a, b))
    assert abs(event['tca_s']) < 1e-6 and event['distance_m'] <= event['relative_speed_m_s']*1e-6, event
    assert math.isclose(event['pc'], -math.expm1(-25/200), rel_tol=1e-8), event
    a['cov_upper'] = b['cov_upper'] = None
    exact = closest(assess(a, b))
    assert exact['pc'] is None and 'missing_covariance' in exact['flags'], exact
    assert exact['distance_m'] == event['distance_m'], exact
    return 'head-on has a stable plane; exact orbits provide geometry only, no true Pc'


def check_invalid_assumptions():
    a, b = pair()
    unknown = conjunction.assess_pair(a, b, (-10, 10), (2, 3))
    assert closest(unknown)['pc'] is None and 'gaussian_not_confirmed' in closest(unknown)['flags']
    for option, flag in (('gaussian', 'gaussian_not_confirmed'), ('independent', 'independence_not_confirmed')):
        options = dict(gaussian=True, independent=True); options[option] = False
        e = closest(conjunction.assess_pair(a, b, (-10, 10), (2, 3), **options))
        assert e['pc'] is None and flag in e['flags'], e
    slow = copy.deepcopy(b); slow['state'][4] = a['state'][4] + 0.001
    e = closest(assess(a, slow, (-100, 100)))
    assert e['pc'] is None and any(f in e['flags'] for f in ('extended_encounter', 'non_rectilinear_encounter', 'slow_encounter')), e
    singular = copy.deepcopy(a); singular['cov_upper'] = pack_cov(np.zeros((6, 6))).tolist()
    other = copy.deepcopy(b); other['cov_upper'] = singular['cov_upper']
    e = closest(assess(singular, other))
    assert e['pc'] is None and 'singular_covariance' in e['flags'], e
    a, b = pair()
    large = np.diag([50.0]*3 + [1e8]*3)
    a['cov_upper'] = pack_cov(large).tolist()
    e = closest(assess(a, b))
    assert e['pc'] is None and 'velocity_uncertainty' in e['flags'], e
    return 'unknown/non-Gaussian, dependent, slow, singular and uncertain-velocity cases withhold Pc'


def check_repeated_and_boundary():
    a, b = pair(miss=0)
    period = 2 * math.pi * math.sqrt(7e6**3 / orbit.MU)
    result = assess(a, b, (-5, period + 5), step_s=60)
    times = [e['tca_s'] for e in result['approaches']]
    assert len(times) == 3 and np.allclose(times, [0, period/2, period], atol=1e-5), times
    assert all(e['pc'] is not None and 'multiple_approaches' not in e['flags'] for e in result['approaches']), result
    e = closest(assess(a, b, (1.0, 10.0)))
    assert e['tca_s'] == 1.0 and 'truncated_encounter' in e['flags'] and e['pc'] is None, e
    return 'all three approaches kept; no sum of correlated per-encounter probabilities; boundary flagged'


def check_catalogue_and_followup():
    a, b = pair(miss=10, sigma=100)
    cat = dict(orbits=[a, b, dict(state=None, cov_upper=None, t_epoch_s=0)])
    before = copy.deepcopy(cat)
    out = conjunction.assess_catalogue(cat, [(0, 1), (0, 2)], [2, 3, 1], (-10, 10), gaussian=True, independent=True)
    first = closest(out[0])
    print(f"pair={out[0]['pair']}; TCA={first['tca_s']:.9g} s; miss={first['distance_m']:.9g} m; Pc={first['pc']:.9g}; sigma_plane={first['sigma_plane_m']}")
    assert 'probability_dilution' in first['flags'] and first['pc_reduced_covariance'] > first['pc'], first
    assert out[1]['flags'] == ['unfitted_orbit'] and not out[1]['approaches'], out
    assert cat == before
    # A follow-up covariance supplied by the estimator; no M5 or scoring change.
    better_a, better_b = copy.deepcopy(a), copy.deepcopy(b)
    h = np.eye(6)[:3]
    for obj in (better_a, better_b):
        prior = np.diag([5000.0]*3 + [1e-8]*3)
        # inference: additional independent position observation with 7.1 m sigma.
        # Posterior precision = prior precision + observation precision.
        posterior = np.linalg.inv(np.linalg.inv(prior) + h.T @ (np.eye(3)/50.0) @ h)
        obj['cov_upper'] = pack_cov(posterior).tolist()
    after = closest(assess(better_a, better_b))
    assert after['pc'] > first['pc'] and max(after['sigma_plane_m']) < max(first['sigma_plane_m']), after
    print(f"follow-up: combined sigma 100 -> {max(after['sigma_plane_m']):.3g} m, Pc {first['pc']:.6g} -> {after['pc']:.6g}; smaller uncertainty increases Pc")
    return 'catalogue list, unfitted entry, no mutation; follow-up illustrates probability dilution'


def check_bad_inputs():
    for cov in (np.zeros((2, 2)), [[1, 2], [2, 1]], [[1, 0], [0, float('nan')]]):
        try:
            conjunction.pc_circle([0, 0], cov, 1)
        except ValueError:
            pass
        else:
            raise AssertionError(cov)
    a, b = pair()
    for window, radius in (((1, 0), (2, 3)), ((0, 1), (-1, 3)), ((0, float('inf')), (2, 3))):
        try:
            conjunction.assess_pair(a, b, window, radius)
        except ValueError:
            pass
        else:
            raise AssertionError((window, radius))
    return 'invalid covariance, radius and time window rejected'


def check_roundoff_symmetry():
    noisy = [[100, 1e-15], [-1e-15, 100]]
    assert math.isclose(conjunction.pc_circle([5, 0], noisy, 5),
                        conjunction.pc_circle([5, 0], np.eye(2)*100, 5), rel_tol=1e-12)
    a, b = pair()
    axis = np.array([1., 2., 3.]); axis /= np.linalg.norm(axis)
    q = 2*np.outer(axis, axis) - np.eye(3)
    for obj in (a, b):
        x = np.asarray(obj['state']).reshape(2, 3) @ q.T
        obj['state'] = x.ravel().tolist()
    assert closest(assess(a, b))['pc'] is not None
    try:
        conjunction.pc_circle([0, 0], [[100, 1], [0, 100]], 5)
    except ValueError:
        pass
    else:
        raise AssertionError('material asymmetry accepted')
    return 'scale-aware symmetry accepts roundoff but rejects material asymmetry'


def check_pair_failure_isolation():
    a, b = pair()
    bad = copy.deepcopy(a); bad['state'][4] = 1.0
    bad_cov = copy.deepcopy(a); bad_cov['cov_upper'][0] = -1.0
    out = conjunction.assess_catalogue([a, bad, b, bad_cov], [(0, 1), (0, 2), (0, 3)],
                                      [2, 3, 3, 1], (-10, 10), gaussian=True, independent=True)
    assert closest(out[1])['pc'] is not None
    for i in (0, 2):
        assert out[i]['status'] == 'invalid_orbit' and out[i]['reason'] and not out[i]['approaches'], out
    assert out[1]['status'] == 'assessed'
    try:
        conjunction.assess_catalogue([a, bad], [(0, 1)], [2, 3], (10, -10))
    except ValueError:
        pass
    else:
        raise AssertionError('invalid call parameters swallowed')
    return 'invalid perigee/covariance confined to their pairs; invalid window still raises'


def check_local_encounter_validity():
    a, b = pair()
    narrow = closest(assess(a, b, (-1452, 1452)))
    wide = assess(a, b, (-1517, 1517))
    central = closest(wide)
    assert narrow['pc'] is not None and central['pc'] is not None, wide
    assert math.isclose(narrow['pc'], central['pc'], rel_tol=1e-8)
    assert len(wide['approaches']) > 1
    assert all(e['pc'] is None and 'truncated_encounter' in e['flags']
               for e in wide['approaches'] if e is not central)
    return 'distant boundary minima do not disable the same interior short encounter'


def check_distant_interior_minimum():
    radius = 7e6
    state = np.array([radius, 0, 0, 0, math.sqrt(orbit.MU/radius), 0])
    covariance = np.diag([18.0]*3 + [1e-10]*3)
    a = entry(state, covariance)
    b = entry(state + [-13, -6, -5, -38, 29, -38], covariance)
    narrow = closest(assess(a, b, (-300, 300)))
    wide = assess(a, b, (-3000, 3000))
    central = closest(wide)
    assert narrow['pc'] is not None and central['pc'] is not None, central
    assert math.isclose(narrow['pc'], central['pc'], rel_tol=1e-6), (narrow, central)
    assert any(e['distance_m'] > 60_000 and -3000 < e['tca_s'] < 3000 for e in wide['approaches']), wide
    return '65 km interior minimum does not mask the same 12.7 m close approach'


def check_overlapping_approaches():
    """Two orbits of one radius with a tiny angle between them come within 10 m every half turn (2,914 s). A wide validity
    tolerance keeps every other flag away from the middle approach, so only the overlap rule decides whether it has a Pc."""
    r = 7e6; speed = math.sqrt(orbit.MU/r); along = 10.0/r
    covariance = np.diag([200.0]*3 + [2e2*(speed/r)**2*1e-4]*3)

    def middle(relative_speed):
        tilt = relative_speed/speed
        a = entry([r, 0, 0, 0, speed, 0], covariance)
        b = entry([r*math.cos(along), r*math.sin(along), 0, -speed*math.sin(along),
                   speed*math.cos(along)*math.cos(tilt), speed*math.sin(tilt)], covariance)
        out = conjunction.assess_pair(a, b, (-4500, 4500), (2, 3), gaussian=True, independent=True, validity_tolerance=1e6)
        near = [e for e in out['approaches'] if e['distance_m'] < 11]
        assert len(near) == 3 and abs(near[1]['tca_s']) < 1, near
        gap = near[2]['tca_s'] - near[1]['tca_s'] - near[1]['encounter_half_span_s'] - near[2]['encounter_half_span_s']
        return near, gap

    near, gap = middle(0.2)
    assert gap < 0 and near[1]['flags'] == ['multiple_approaches'], near
    assert all('multiple_approaches' in e['flags'] and e['pc'] is None and e['pc_reduced_covariance'] is None for e in near), near
    near, gap = middle(0.5)
    assert gap > 0 and near[1]['pc'] is not None and not any('multiple_approaches' in e['flags'] for e in near), near
    return f'overlapping approaches within 6 sigma have no Pc; the same pair {gap:.0f} s clear of overlap keeps it'


def check_assessment_limit_status():
    a, b = pair()
    for window, options in (((-10, 10), dict(step_s=0.001)), ((0, 7*86400), {}),
                            ((1e9-10, 1e9+10), dict(time_tolerance_s=1e-13))):
        first, second = copy.deepcopy(a), copy.deepcopy(b)
        if window[0] > 1e8:
            first['t_epoch_s'] = second['t_epoch_s'] = 1e9
        out = conjunction.assess_catalogue([first, second], [(0, 1)], [2, 3], window,
                                          gaussian=True, independent=True, **options)[0]
        assert out['status'] == 'not_assessed' and out['reason'] and not out['approaches'], out
        assert 'invalid_orbit' not in out['flags'], out
    return 'sampling budget and floating time resolution are not invalid orbit states'


def main():
    checks = [f for name, f in globals().items() if name.startswith('check_')]
    failed = []
    for index, check in enumerate(checks, 1):
        try:
            print(f'PASS {check.__name__}: project-validated: {check()}')
        except Exception as error:
            failed.append(check.__name__)
            print(f'FAIL {check.__name__}: {type(error).__name__}: {error}')
        progress('conjunction verification', index, len(checks))
    print('FAIL verify_conjunction' if failed else 'PASS verify_conjunction')
    return int(bool(failed))


if __name__ == '__main__':
    sys.exit(main())
