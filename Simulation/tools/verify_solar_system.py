"""P1 same-kernel independent query/center/time/velocity checks, not absolute astronomy accuracy."""
import argparse
import copy
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import astropy.units as u
from astropy.coordinates import get_body_barycentric_posvel, solar_system_ephemeris
from astropy.time import Time
from adapter.solar_system import SolarSystem, validate_snapshot, barycentric_state
from contracts.validate import ContractError


def main():
    ap = argparse.ArgumentParser(description=__doc__); ap.add_argument('--report', type=Path, default=ROOT / 'docs/validation/solar-system.json'); path = ap.parse_args().report
    kernel = ROOT / 'environment-packages/hipparcos-starfield/de440s.bsp'      # the tracked copy: a lab computer has no other
    results, failures = [], []
    for epoch in ('2000-01-01T12:00:00Z', '2026-10-13T00:00:00Z', '2040-06-21T18:30:00Z'):
        system = SolarSystem(kernel, epoch, require_centers=('sun', 'earth', 'moon'))
        try:
            snapshot = system.snapshot(301, 30)
            time = Time(snapshot['jd_tdb'][0], snapshot['jd_tdb'][1], format='jd', scale='tdb')
            with solar_system_ephemeris.set(str(kernel)):
                for body in snapshot['bodies']:
                    p, v = get_body_barycentric_posvel(body['body_id'], time)
                    pe = math.dist(body['position_m'], p.xyz.to_value(u.m))
                    ve = math.dist(body['velocity_m_s'], v.xyz.to_value(u.m/u.s))
                    assert pe <= 1 and ve <= 1e-6, (body['body_id'], pe, ve)
                    results.append(dict(epoch_utc=epoch, body_id=body['body_id'], center_kind=body['center_kind'],
                                        position_error_m=pe, velocity_error_m_s=ve))
            # Replay/speed/pause consumers query the same frame; wall time is not an input.
            assert snapshot == system.snapshot(301, 30)
            zero = {'position_m': [0, 0, 0], 'velocity_m_s': [0, 0, 0]}
            earth = next(b for b in snapshot['bodies'] if b['body_id'] == 'earth')
            combined = barycentric_state(snapshot, zero)
            assert combined['position_m'] == earth['position_m'] and combined['velocity_m_s'] == earth['velocity_m_s']
            for name, mutate in (
                ('duplicate_body', lambda d: d['bodies'].__setitem__(1, copy.deepcopy(d['bodies'][0]))),
                ('proxy_mislabeled_as_center', lambda d: d['bodies'][5].__setitem__('center_kind', 'body_center')),
                ('nonfinite_position', lambda d: d['bodies'][0]['position_m'].__setitem__(0, float('nan'))),
                ('wrong_elapsed', lambda d: d.__setitem__('elapsed_s', 2)),
                ('wrong_tdb_date', lambda d: d['jd_tdb'].__setitem__(1, d['jd_tdb'][1] + 1)),
                ('false_orientation', lambda d: d['bodies'][0]['orientation'].__setitem__('status', 'accurate'))):
                invalid = copy.deepcopy(snapshot)
                mutate(invalid)
                try:
                    validate_snapshot(invalid)
                except (ValueError, ContractError) as error:
                    failures.append(dict(case=name, error_type=type(error).__name__))
                else:
                    raise AssertionError(f'Invalid {name} accepted')
            for index, fps in ((-1, 30), (True, 30), (0, 0), (0, float('nan'))):
                try:
                    system.snapshot(index, fps)
                except ValueError:
                    failures.append(dict(case='invalid_clock_input'))
                else:
                    raise AssertionError('Invalid clock accepted')
        finally:
            system.close()
    for epoch, required in (('1600-01-01T00:00:00Z', ()), ('2026-10-13T00:00:00Z', ('jupiter',))):
        system = None
        try:
            system = SolarSystem(kernel, epoch, require_centers=required)
            system.snapshot(0, 30)
        except ValueError:
            failures.append(dict(case='coverage_or_unavailable_exact_center'))
        else:
            raise AssertionError('Unsupported time/center accepted')
        finally:
            if system:
                system.close()
    report = dict(evidence_label='project-validated', passed=True,
                  reference='Astropy 8.0.1 get_body_barycentric_posvel versus explicit DE440s segment-chain reader; same source kernel',
                  limitation='Checks implementation conversion/center/time, not absolute ephemeris accuracy; orientation unavailable',
                  comparisons=results, rejected_cases=failures,
                  max_position_error_m=max(r['position_error_m'] for r in results),
                  max_velocity_error_m_s=max(r['velocity_error_m_s'] for r in results))
    path.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({k: v for k, v in report.items() if k not in ('comparisons', 'rejected_cases')}))


if __name__ == '__main__':
    main()
