"""The parts of M3 and M4 that run on a graphics card (od/fit_gpu.py, od/m4_gpu.py) against the CPU programs, which stay the reference (#49).

chi2            the same states against the same sightings
candidates      M3 with the limits of verify_od_native.py
search          pair search of M4: the same pairs from the same cells, in the same order, the same orbits
chain           run_od.py with and without --gpu on the small world of verify_od_chain.py: same objects, orbits within the limits of verify_od_native.py
Synthetic only. Needs an NVIDIA card and the packages named in od/gpu.py; without them it fails and says so.
"""
import json
from pathlib import Path
import sys
import tempfile

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from od import data, fit_gpu, gpu, m3, m4, m4_gpu  # noqa: E402
from tools import run_od, verify_od_chain as chain, verify_od_native as same  # noqa: E402

CHI2, THETA = 1e-9, 1e-9        # relative difference of chi2; difference of the orbit parameters of a pair (log range, rad, rad/s)
check = same.check


def chi2_and_candidates():
    tracklets = same.passing_targets(); worst, count = 0.0, 0

    def compared(requests):
        nonlocal worst, count
        answers = fit_gpu.answer(requests)
        for q, x in zip(requests, answers):
            if not q.rule[0]:
                y = m3._answer(q); worst, count = max(worst, float(np.max(np.abs(x - y) / np.maximum(y, 1)))), count + len(y)
        return answers
    a, b = m3.find_candidates(tracklets, workers=2), m3.find_candidates(tracklets, answer_all=compared)
    check('chi2: the same for the same states', count > 1000 and worst < CHI2, f'{count} states, largest relative difference {worst:.2g}')
    pairs = [(x, y) for t, x, y in zip(tracklets, a, b) if len(x.chi2) and x.chi2[0] < 100 * max(1, 2 * len(t.t) - 6)]
    both = all(len(y.chi2) for _, y in pairs) and len(pairs) > 25
    check('candidates: for the same tracklets', both, f'{len(pairs)} of {len(tracklets)} tracklets that an orbit fits')
    if both:
        best = max(abs(x.chi2[0] - y.chi2[0]) for x, y in pairs); n, m = (sum(len(c.chi2) for c in side) for side in zip(*pairs)); far, away = (max(c.chi2[-1] - c.chi2[0] for c in side) for side in zip(*pairs))
        check('  the same best chi2', best < same.BEST_CHI2, f'largest difference {best:.2g}')
        check('  as many candidates', abs(n - m) <= same.NUMBER * n, f'{n} and {m}')
        check('  as far from the best one', abs(far - away) < same.FARTHEST_CHI2, f'chi2 up to {far:.3f} and {away:.3f} above it')


def search(tracks):
    """Every pair search of the small world, from the same cells."""
    tracklets, candidates, _ = data.read_tracks(tracks); n = len(tracklets)
    m4._init([m4.Track(x, c.t_ref) for x, c in zip(tracklets, candidates)]); *info, cells = zip(*map(m4._describe, range(n))); _, blur, rate, rcov = map(np.array, info)
    order = np.argsort(blur, kind='stable'); hits, worst, wrong = 0, 0.0, []
    for k, i in enumerate(order[:-1]):
        args = i, np.sort(order[k + 1:]), rate, rcov, cells[i]; (_, j, x), (_, jj, y) = m4._search(args), m4_gpu.search(args)
        if not np.array_equal(j, jj):
            wrong.append(int(i))
        elif len(j):
            hits += len(j); worst = max(worst, float(np.abs(x - y).max()))
    check('search: the same pairs in the same order', not wrong and hits > 0, f'{n - 1} searches, {hits} orbits; other pairs from tracklets {wrong}')
    check('  the same orbits', worst < THETA, f'largest difference {worst:.2g}')


def whole_chain():
    with tempfile.TemporaryDirectory(prefix='gpu_orbits_') as tmp:
        tmp = Path(tmp); chain.make_world(tmp)
        for name, more in (('cpu', ()), ('gpu', ('--gpu',))):
            code, text = chain.call(run_od.main, '--measurements', tmp / 'ideal', '--scenario', tmp / 'scenario.json', '--trajectory', tmp / 'trajectory.bin', '--noise-arcsec', chain.NOISE_ARCSEC,
                                    '--seed', 3, '--workers', 2, '--output', tmp / name, *more)
            if code:
                check(f'chain: run_od.py {" ".join(more)}', False, text)
                return
        search(tmp / 'cpu' / 'tracks.bin')
        same.compare_runs(tmp / 'cpu', tmp / 'gpu')
        made = [data.read_catalogue(tmp / x / 'catalogue.json')['provenance'].get('graphics_card') for x in ('cpu', 'gpu')]
        check('the catalogue tells that a card was used', made[0] is None and made[1] == gpu.describe())


def main():
    try:
        print('INFO ' + json.dumps(gpu.describe()))
    except RuntimeError as error:
        print(f'FAIL {error}'); return 1
    chi2_and_candidates(); whole_chain()
    print('FAIL ' + ', '.join(same.FAILED) if same.FAILED else 'PASS orbits on the graphics card')
    return 1 if same.FAILED else 0


if __name__ == '__main__':
    raise SystemExit(main())
