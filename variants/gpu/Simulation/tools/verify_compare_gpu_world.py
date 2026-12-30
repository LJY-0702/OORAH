"""compare_gpu_world.py must see every difference between two results: made-up runs that differ in one thing each. Synthetic, seconds, no graphics card.

    python Simulation/tools/verify_compare_gpu_world.py
"""
import copy
import dataclasses
from pathlib import Path
import sys
import tempfile

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from od import data, detections  # noqa: E402
from tools import compare_gpu_world as tool  # noqa: E402

FAILED = []


def check(name, ok, detail=''):
    print(f'{"PASS" if ok else "FAIL"} {name} {detail}', flush=True)
    if not ok:
        FAILED.append(name)


def tracklet(k):
    t = 10.0 * k + np.arange(5) / 10; u = np.array([[1.0, 1e-3 * i, 0.1 * k] for i in range(5)]); u /= np.linalg.norm(u, axis=1)[:, None]
    return data.Tracklet(observer=k, n_detections=5, t_start=t[0], t_end=t[-1], t=t, u=u, sigma=np.full(5, 2e-5), pos=np.full((5, 3), 7e6), vel=np.full((5, 3), 1e3), satellite=k, pos_sigma=0.0)


def orbit(members, k):
    return dict(tracklets=members, state=[7e6 + k, 1e5, 2e5, 10.0, 7e3, 1e3 + k], cov_upper=data.pack_cov(np.diag([100.0] * 3 + [0.01] * 3)).tolist(), chi2=20.0 + k, dof=14, hyperbolic=False)


ORBITS = [orbit([0, 1], 0), orbit([2, 3], 1), orbit([4], 2), orbit([5], 3), dict(orbit([6], 4), state=None, cov_upper=None, chi2=None, hyperbolic=None)]


def judged(folder, change=lambda orbits, tracks: None):
    """orbits() of the reference and a changed copy, with the files as run_od.py leaves them but without their provenance."""
    kept = tool.data.read_tracks, tool.data.read_catalogue; results = {}
    for name, edit in (('cpu', lambda o, t: None), ('card', change)):
        o, t = copy.deepcopy(ORBITS), [tracklet(k) for k in range(7)]; edit(o, t); results[folder / name] = o, t
    tool.data.read_tracks, tool.data.read_catalogue = lambda p: (results[p.parent][1], [], {}), lambda p: dict(orbits=results[p.parent][0])
    try:
        return tool.orbits(folder / 'cpu', folder / 'card')
    finally:
        tool.data.read_tracks, tool.data.read_catalogue = kept


def move(k, axis, by):
    def change(orbits, tracks):
        orbits[k]['state'][axis] += by
    return change


def put(k, **fields):
    return lambda orbits, tracks: orbits[k].update(fields)


def of_track(k, name, by):
    def change(orbits, tracks):
        tracks[k] = dataclasses.replace(tracks[k], **{name: getattr(tracks[k], name) + by})
    return change


def compare_orbits(folder):
    check('equal results are the same', judged(folder)['same'])
    check('another order of joining is the same', judged(folder, lambda o, t: (o[0]['tracklets'].reverse(), o.reverse()))['same'])
    check('rounding is the same', judged(folder, move(0, 0, 1e-6))['same'])
    nan, inf = float('nan'), float('inf'); cases = {
        'a single tracklet 3000 km off': move(2, 0, 3e6), 'a single tracklet without its orbit': put(2, state=None, cov_upper=None), 'an orbit only the card has': put(4, state=[7e6] * 3 + [1e3] * 3, cov_upper=orbit([6], 4)['cov_upper']),
        'NaN in the first joined orbit': put(0, state=[nan] * 6), 'NaN in a later joined orbit': put(1, state=[nan] * 6), 'NaN in one velocity': put(1, state=[*ORBITS[1]['state'][:5], nan]), 'an infinite position': put(1, state=[inf, *ORBITS[1]['state'][1:]]), 'NaN in a single tracklet': put(3, state=[nan] * 6),
        'a velocity 500 m/s off': move(1, 4, 500.0), 'a velocity 500 m/s off, first': move(0, 3, 500.0), 'a joined orbit off by a tenth of its sigma': move(1, 2, 1.7), 'another covariance': put(1, cov_upper=data.pack_cov(np.diag([400.0] * 3 + [0.01] * 3)).tolist()), 'another chi2': put(1, chi2=25.0),
        'an object missing': lambda o, t: o.pop(2), 'an object joined otherwise': lambda o, t: (o[0].update(tracklets=[0, 2]), o[1].update(tracklets=[1, 3])),
        'a tracklet missing': lambda o, t: t.pop(), 'a tracklet with another sigma': of_track(3, 'sigma', 1e-6), 'a tracklet with NaN': of_track(3, 'u', nan), 'a tracklet seen from elsewhere': of_track(3, 'pos', 5.0)}
    for name, change in cases.items():
        told = judged(folder, change); check(f'refused: {name}', told['same'] is False, '' if told['same'] is False else str(told))


def compare_spots(folder):
    rng = np.random.default_rng(1); n = 200; u = rng.normal(size=(n, 3)); u /= np.linalg.norm(u, axis=1)[:, None]; one = data.Measurements(np.repeat(np.arange(50) / 10, 4), np.zeros(n, int), u, np.full(n, 2e-5)); kept = tool.detections.read

    def same(edit):
        z = data.Measurements(*(getattr(one, k).copy() for k in ('t', 'observer', 'u', 'sigma'))); z = edit(z) or z; tool.detections.read = lambda p: ((one if p == 1 else z), {})
        try:
            return tool.spots(1, 2)['same']
        finally:
            tool.detections.read = kept

    def add(name, k, by):
        return lambda z: getattr(z, name).__setitem__(k, getattr(z, name)[k] + by)
    part = lambda z, i: data.Measurements(z.t[i], z.observer[i], z.u[i], z.sigma[i])  # noqa: E731
    swap = np.arange(n); swap[[0, 1]] = 1, 0
    check('equal spots are the same', same(lambda z: None)); check('another order inside an image is the same', same(lambda z: part(z, swap)))
    for name, edit in {'a direction off by 1e-8': add('u', (7, 0), 1e-8), 'NaN in a direction': add('u', (7, 0), np.nan), 'another sigma': add('sigma', 7, 1e-9), 'NaN in sigma': add('sigma', 7, np.nan), 'a spot missing': lambda z: part(z, np.arange(1, n)), 'another moment': add('t', 199, 0.1),
                       'a spot twice instead of another': lambda z: part(z, np.r_[1, np.arange(1, n)])}.items():
        check(f'refused: {name}', same(edit) is False)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        compare_orbits(Path(tmp)); compare_spots(Path(tmp))
    print('FAIL ' + ', '.join(FAILED) if FAILED else 'PASS compare_gpu_world'); return 1 if FAILED else 0


if __name__ == '__main__':
    raise SystemExit(main())
