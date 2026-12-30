"""Bounded, package-free checks of the throwaway mutual-sighting prototype.

Not a production import: the prototype is loaded by path, only here. The numbers in
HAND were worked out without the prototype (steps beside each), because its two
calculations share the speed of light, the axes and the time-tag table, so a mistake
in one of those cannot show as a difference between them.

The offline page's calculator is compared too when Node already exists; no
installation and no additional required CI job.
"""
import argparse
import importlib.util
import math
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

PROTOTYPE = Path(__file__).resolve().parents[1] / 'prototypes' / 'mutual-sighting' / 'prototype.py'

# At t = 6 s B is (200000, 100000 - 14000*6, 10000 + 80*6) = (200000, 16000, 10480) m from A.
# tan(8.645 deg) = 0.1520392385; focal length = 640 / that = 4209.43966 pixels.
HAND = {                                          # value, allowed difference
    # sqrt(200000^2 + 16000^2 + 10480^2) = 200912.494 m; / 299792458 m/s = 0.670171944 ms;
    # the target was 0.34 m (seen from A) or 0.40 m (from B) further away when the light left
    'light_time_a_s': (0.000670173092, 1e-11),
    'light_time_b_s': (0.000670173279, 1e-11),
    # a 10 ms exposure stamped 6 s: its middle is 5 ms after a start tag, 5 ms before an end tag
    'middle_of_start_tag_s': (6.005, 1e-12),
    'middle_of_mid_tag_s': (6.0, 1e-12),
    'middle_of_end_tag_s': (5.995, 1e-12),
    # and the other way round: an exposure whose middle is 6 s
    'start_tag_of_middle_s': (5.995, 1e-12),
    'mid_tag_of_middle_s': (6.0, 1e-12),
    'end_tag_of_middle_s': (6.005, 1e-12),
    # camera turned 5 degrees towards +z, object straight along x: it moves 640*tan(5)/tan(8.645)
    # = 368.27825 pixels towards -z, which is up in this picture (row 480 is the middle)
    'pitched_row_vector': (111.72175, 1e-5),
    'pitched_row_scalar': (111.72175, 1e-5),
    # the middle of that camera's picture looks at (cos 5, 0, sin 5); sin 5 deg = 0.0871557427
    'pitched_axis_z_vector': (0.0871557427, 1e-9),
    'pitched_axis_z_scalar': (0.0871557427, 1e-9),
    # (100000 -+ 200000*tan(8.645))/14000, then the light time moves the target back by its own
    # speed times 0.676 ms: 6500 m/s seen from A, 7500 m/s seen from B
    'enter_no_light_time_s': (4.970868, 2e-6),
    'leave_no_light_time_s': (9.314846, 2e-6),
    'enter_a_s': (4.971182, 2e-6),
    'leave_a_s': (9.315160, 2e-6),
    'enter_b_s': (4.971230, 2e-6),
    'leave_b_s': (9.315208, 2e-6),
}


def load():
    spec = importlib.util.spec_from_file_location('mutual_prototype_under_test', PROTOTYPE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module               # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


def off_by_hand(module):
    """Names whose value is not the hand-computed one."""
    got = module.hand_values()
    assert set(got) == set(HAND), sorted(set(got) ^ set(HAND))
    return [name for name, (value, allowed) in HAND.items() if not abs(got[name] - value) <= allowed]


def check_fixed_values():
    wrong = off_by_hand(load())
    assert not wrong, f'differs from the hand-computed value: {wrong}'


def check_shared_mistakes_are_caught():
    """Each of these passed every check of the first version of the prototype."""
    def half_light(m):
        m.C /= 2

    def swapped_tags(m):
        middle, stamp, other = m.midpoint, m.stamp, {'start': 'end', 'mid': 'mid', 'end': 'start'}
        m.midpoint = lambda t, tag, exposure=m.EXPOSURE: middle(t, other[tag], exposure)
        m.stamp = lambda t, tag: stamp(t, other[tag])

    def flipped_pitch_vector(m):
        axes = m.Camera.axes
        m.Camera.axes = lambda q: axes(m.Camera(q.observer_id, q.satellite_id, q.navigation, q.yaw, -q.pitch))

    def flipped_pitch_scalar(m):
        for name in ('reference_pixel', 'reference_direction'):
            def flipped(q, *rest, original=getattr(m, name)):
                return original(m.Camera(q.observer_id, q.satellite_id, q.navigation, q.yaw, -q.pitch), *rest)
            setattr(m, name, flipped)

    for mistake in (half_light, swapped_tags, flipped_pitch_vector, flipped_pitch_scalar):
        module = load()
        mistake(module)
        assert off_by_hand(module), f'{mistake.__name__} was not caught'


def check_a_tie_is_not_an_answer():
    """Two entries in exactly the same direction: no order and no name may decide."""
    m = load()
    _, b, cameras = m.scene()
    pixel = m.predicted(cameras[0], b, 6, True)
    seen = m.Detection('A.cam0', 'A', 6, 'mid', m.EXPOSURE, m.unproject(cameras[0], pixel), pixel)
    for other in ('A-alternative', 'B-alternative'):
        for catalogue in ([('B', b), (other, b)], [(other, b), ('B', b)]):
            result = m.ground(seen, cameras[0], catalogue, True)
            assert result['nearest'] is None and sorted(result['nearest_tied']) == sorted(['B', other]), result
            assert result['nearest_in_gate'] is None and result['status'] == 'uncertain', result


# What A's camera says of B. Columns: scenario, gate in arcsec, catalogue error in m, distance of C in m;
# then the outcome of: nearest / nearest inside the gate / the only one inside the gate.
RULES = [
    ('missing', 10, 0, 1000, 'wrong', 'undecided', 'undecided'),    # the gate alone makes this difference
    ('ambiguous', 10, 0, None, 'undecided', 'undecided', 'undecided'),
    ('close', 40, 16, 25, 'wrong', 'wrong', 'undecided'),           # only uniqueness makes this one
    ('missing', 10, 0, 5, 'wrong', 'wrong', 'wrong'),               # C inside the gate, B not listed
    ('close', 10, 16, 25, 'wrong', 'wrong', 'wrong'),               # the catalogue itself is off
    ('missing', 1100, 0, 1000, 'wrong', 'wrong', 'wrong'),          # gate too wide
    ('simultaneous', 10, 16, None, 'right', 'undecided', 'undecided'),  # gate too narrow
    ('close', 30, 0, 25, 'right', 'right', 'undecided'),            # the price of asking for only one
]


def check_failures_are_shown():
    m = load()
    for case, gate, off, distance, *expected in RULES:
        row = m.evaluate(case, gate=gate, catalogue_off_m=off, neighbour_m=distance)['rows'][0]
        got = [row['score'][k] for k in ('nearest', 'nearest_in_gate', 'only_in_gate')]
        assert got == expected, (case, gate, off, distance, got, expected)
    shown = {(x['case'], x['gate_arcsec'], x['catalogue_off_m'], x['neighbour_m']) for x in m.examples()}
    assert shown == {tuple(r[:4]) for r in RULES}, 'the page must show exactly these examples'


def check_honest_counts():
    n = load().check_all()['metrics']
    want = dict(geometries=6, decisions=12, only_in_gate=dict(right=8, wrong=0, undecided=4),
                nearest=dict(right=8, wrong=2, undecided=2))
    assert {k: n[k] for k in want} == want, n


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    failed = 0
    for check in (check_fixed_values, check_shared_mistakes_are_caught, check_a_tie_is_not_an_answer,
                  check_failures_are_shown, check_honest_counts):
        try:
            check()
            print('PASS', check.__name__, flush=True)
        except Exception as error:                # every check reports, one failure does not hide the next
            failed += 1
            print('FAIL', check.__name__, f'{type(error).__name__}: {error}', flush=True)
    with tempfile.TemporaryDirectory(prefix='bastion-mutual-') as tmp:
        report = args.report or Path(tmp) / 'mutual-report.json'
        command = [sys.executable, '-B', str(PROTOTYPE), '--check', '--report', str(report)]
        if shutil.which('node'):
            command.append('--check-html')
        else:
            print('SKIP offline HTML calculator parity: Node is not installed; Python checks still run.', flush=True)
        return 1 if subprocess.run(command, timeout=30).returncode or failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
