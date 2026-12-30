"""The C++ core (od/cpp) against the Python reference: builds it, then compares. Synthetic input only; needs CMake and a C++ compiler.

    python Simulation/tools/verify_od_native.py
    python Simulation/tools/verify_od_native.py --runs <folder> <folder>    # only compares two results of run_od.py of the same input

What must agree: the tracklets, the groups, and the orbits of objects seen in two or more tracklets. The candidates of a single
tracklet are only listed: they change as much when the last bit of the input of the same program changes (02 section 5).
Where an Android NDK is installed (the CI has one), the same source is also compiled for the phone and its machine code searched
for fused multiply-add."""
import argparse
import io
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from od import data, fit, m1, m2, m3, m4, m5, native, orbit  # noqa: E402
from od.parallel import pool_map  # noqa: E402
from stage import compare, page, phone  # noqa: E402
from stage.control import Run  # noqa: E402
from stage.world import IdealWorld  # noqa: E402
from tools import rehearse_stage, run_od, verify_mixed_cameras as mixed, verify_od_chain as chain  # noqa: E402
from tools.score_od import DEFAULT_CONFIG  # noqa: E402
from tools.verify_stage import stage_world  # noqa: E402

DIRECTION = 1e-12       # rad, largest difference of a sample of M2; the best M1 error is 1e-5
TOLERANCE = compare.load_tolerance(ROOT / 'contracts' / 'stage-default.json')
# M3, about ten, two and thirty times what a change of the last bit of the input does (7e-4, 5 of 309, 0.002)
BEST_CHI2, NUMBER, FARTHEST_CHI2 = 0.01, 0.03, 0.05
EVIDENCE = 0.1          # M4, log odds; a merge must win by 3
ORBIT = 0.01            # largest difference of a position, as a share of its own standard deviation

FAILED = []


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}", flush=True)
    if not ok:
        FAILED.append(name)


def frame():
    lib = native.library()
    header = (native.SOURCE / 'bastion_od.h').read_text(encoding='utf-8')
    check('the interface number', f'#define BOD_INTERFACE {lib.bod_interface()}\n' in header)
    check('a C++ function called from Python', lib.bod_multiply_add(2.0, 3.0, 4.0) == 10.0)
    x = 1.0 + 2.0**-30
    check('no fused multiply-add', lib.bod_multiply_add(x, x, -(1.0 + 2.0**-29)) == 0.0)


def android(needed):
    """The machine code for the phone. Object files only: the C++ runtime of the NDK is not ours."""
    ndk = next((Path(p) for p in map(os.environ.get, ('ANDROID_NDK_LATEST_HOME', 'ANDROID_NDK_HOME', 'ANDROID_NDK')) if p and Path(p).is_dir()), None)
    if ndk is None:
        print('INFO no Android NDK here: the build for the phone is not checked')
        if needed:
            check('an Android NDK', False)
        return
    with tempfile.TemporaryDirectory(prefix='od_native_android_') as tmp:
        library = native.build(tmp, f'-DCMAKE_TOOLCHAIN_FILE={ndk}/build/cmake/android.toolchain.cmake', '-DANDROID_ABI=arm64-v8a', '-DANDROID_PLATFORM=android-31')
        check('builds for the phone (arm64)', library.stat().st_size > 0)
        objdump = next(ndk.glob('toolchains/llvm/prebuilt/*/bin/llvm-objdump*'))
        code = ''.join(subprocess.run([str(objdump), '-d', str(p)], capture_output=True, text=True, check=True).stdout for p in Path(tmp).rglob('*.o'))
        fused = re.findall(r'\bf(?:n?m(?:add|sub)|ml[as])\b.*', code)
        check('no fused multiply-add in the code for the phone', 'fmul' in code and not fused, f'{len(code.splitlines())} lines; {fused[:3]}')


def spread(values, unit):
    return f'median {np.median(values):.2g}, largest {np.max(values):.2g} {unit}' if len(values) else 'none'


def compare_tracklets(name, a, b):
    """a: Python, b: C++."""
    same = len(a) == len(b) and all((x.observer, x.satellite, x.n_detections, len(x.t)) == (y.observer, y.satellite, y.n_detections, len(y.t)) for x, y in zip(a, b))
    check(f'{name}: the same tracklets', same and len(a) > 0, f'{len(a)} and {len(b)}')
    if same and a:
        gap = {k: np.concatenate([np.abs(getattr(x, k) - getattr(y, k)).ravel() for x, y in zip(a, b)]) for k in ('t', 'u', 'sigma', 'pos', 'vel')}
        check('  the same samples', gap['u'].max() < DIRECTION and gap['t'].max() < 1e-9 and gap['pos'].max() < 1e-4 and gap['vel'].max() < 1e-7 and gap['sigma'].max() < DIRECTION,
              f'direction {spread(gap["u"], "rad")}; time {spread(gap["t"], "s")}; observer {spread(gap["pos"], "m")}')
    return same


def list_candidates(a, b):
    """For each candidate the closest one of the other program."""
    metres, sigmas = [], []
    for x, y in zip(a, b):
        for p, q in ((x, y), (y, x)) if len(x.chi2) and len(y.chi2) else ():
            for state, cov in zip(p.states, p.covs):
                d = np.linalg.norm(q.states[:, :3] - state[:3], axis=1).min(); metres.append(d); sigmas.append(d / math.sqrt(np.trace(cov[:3, :3])))
    print(f'INFO   candidates: another number for {sum(len(x.chi2) != len(y.chi2) for x, y in zip(a, b))} of {len(a)} tracklets; closest candidate: position '
          f'{spread(metres, "m")}; {spread(sigmas, "of its standard deviation")}')
    check('  a candidate for the same tracklets', [bool(len(x.chi2)) for x in a] == [bool(len(y.chi2)) for y in b])


def compare_runs(first, second):
    """Two results of run_od.py."""
    (a, ca, _), (b, cb, _) = (data.read_tracks(Path(p) / 'tracks.bin') for p in (first, second))
    if not compare_tracklets('whole chain', a, b):
        return
    list_candidates(ca, cb)
    one, two = ({tuple(o['tracklets']): o for o in data.read_catalogue(Path(p) / 'catalogue.json')['orbits']} for p in (first, second))
    several = [k for k in one if len(k) >= 2]
    check('  the same objects found', one.keys() == two.keys() and several, f'{len(one)} and {len(two)}, {len(several)} of them from two or more tracklets')
    pairs = [(one[k], two[k]) for k in several if k in two and one[k]['state'] and two[k]['state']]
    if pairs:
        d = np.array([np.subtract(x['state'], y['state']) for x, y in pairs]); r, v = np.linalg.norm(d[:, :3], axis=1), np.linalg.norm(d[:, 3:], axis=1)
        share = r / np.sqrt([np.trace(data.unpack_cov(x['cov_upper'])[:3, :3]) for x, _ in pairs])
        check('  the same orbits', len(pairs) == len(several) and share.max() < ORBIT, f'position {spread(r, "m")} ({spread(share, "of its standard deviation")}); velocity {spread(v, "m/s")}')
    times = [json.loads((Path(p) / 'timing.json').read_text(encoding='utf-8'))['wall_s'] for p in (first, second)]
    print('INFO   seconds: ' + '; '.join(f'{k} {times[0][k]} and {times[1][k]}' for k in ('M2', 'M3', 'M4') if k in times[0] and k in times[1]))


def linking():
    """M2 with cameras of three kinds, with and without false alarms."""
    for clutter in (False, True):
        z = [mixed.one_camera(k, clutter)[0] for k in range(len(mixed.CAMERAS))]; z = data.Measurements(*(np.concatenate([getattr(x, k) for x in z]) for k in ('t', 'observer', 'u', 'sigma')))
        density = [m1.false_alarms_per_sr(c[2] / 2 / math.tan(math.radians(c[1] / 2))) for c in mixed.CAMERAS] if clutter else None
        rates, clock = [c[0] for c in mixed.CAMERAS], [time.perf_counter()]
        a = m2.link(z, mixed.STILL, rates, false_per_sr=density)[0]; clock.append(time.perf_counter())
        b = native.link(z, mixed.STILL, rates, false_per_sr=density); clock.append(time.perf_counter())
        compare_tracklets(f'M2, {len(z.t)} detections{" with false alarms" if clutter else ""}', a, b)
        print(f'INFO   seconds: Python {clock[1] - clock[0]:.2f}, C++ {clock[2] - clock[1]:.3f}')


def crowded_scene(k):
    """Measurements and density of false alarms (scenes of bastion-32's review of #102)."""
    rng = np.random.default_rng(50 + k); alarms = 1200 + 200 * k; frame, xy = [rng.integers(0, 400, alarms)], [rng.uniform(-0.13, 0.13, (alarms, 2))]
    for _ in range(10):
        f = np.arange(rng.integers(5, 81)); f = f[rng.random(len(f)) < rng.uniform(0.3, 1.0)]; t = f / 10; rate = rng.choice([0.002, 0.01, 0.04]); a, b = rng.uniform(0, 2 * math.pi, 2)
        path = rng.uniform(-0.1, 0.1, 2) + rate * t[:, None] * [math.cos(a), math.sin(a)] + 0.5 * rate * rng.uniform(0, 0.1) * t[:, None]**2 * [math.cos(b), math.sin(b)]
        frame.append(f + rng.integers(0, 320)); xy.append(path)
    frame, xy = np.concatenate(frame), np.concatenate(xy); sigma = 10**rng.uniform(-4.5, -3.5, len(frame)); xy[alarms:] += rng.normal(size=(len(frame) - alarms, 2)) * sigma[alarms:, None]
    u = np.column_stack([xy, np.ones(len(xy))]); u /= np.linalg.norm(u, axis=1)[:, None]
    return data.Measurements(frame / 10, np.zeros(len(frame), int), u, sigma), alarms / 400 / 0.0676


def crowded_reference(k):
    z, density = crowded_scene(k)
    return m2.link(z, mixed.STILL, 10, false_per_sr=density)[0]


def crowded_scenes():
    """M2 where its rules matter: many false alarms, missed detections, errors of very different size."""
    with pool_map(2) as run:
        reference = run(crowded_reference, range(12))
    different, off = [], 0.0
    for k, a in enumerate(reference):
        z, density = crowded_scene(k); b = native.link(z, mixed.STILL, 10, false_per_sr=density)
        same = len(a) == len(b) and all((x.n_detections, x.t_start, x.t_end, len(x.t)) == (y.n_detections, y.t_start, y.t_end, len(y.t)) for x, y in zip(a, b))
        gap = max((np.abs(x.u - y.u).max() for x, y in zip(a, b)), default=0.0) if same else math.inf
        off = max(off, gap)
        if not gap < DIRECTION:
            different.append(k)
    found = sum(map(len, reference))
    check('M2 in crowded scenes: the same tracklets', not different and found > 60, f'{found} tracklets in 12 scenes; different scenes: {different}; direction: largest {off:.2g} rad')


def passing_targets(count=40):
    """Tracklets of two-body orbits seen from another orbit, 3 to 40 samples in 3 to 60 s, errors of 10 arcsec."""
    rng, made = np.random.default_rng(8), []
    while len(made) < count:
        r = rng.uniform(6.8e6, 8.2e6, 2) * [1.0, 0.0] + [0.0, 6.928e6]
        own, target = (chain.circular(x, *rng.uniform(0.2, 2.0, 1), *rng.uniform(0, 2 * math.pi, 2), s) for x, s in zip((r[1], r[0]), (1.0, rng.uniform(1.0, 1.05))))
        t = np.sort(rng.choice(np.arange(1, 600), rng.choice([3, 5, 9, 12, 20, 40]), replace=False)) / 599 * rng.choice([3.0, 10.0, 25.0, 60.0]); n = len(t)
        (p, v, _), (q, _, _) = (orbit.propagate(np.tile(x[:3], (n, 1)), np.tile(x[3:], (n, 1)), t) for x in (own, target)); ray = q - p; far = np.linalg.norm(ray, axis=1)
        if far.max() > 2.5e6 or far.min() < 1e5:
            continue
        sigma = 10 * orbit.ARCSEC; u = ray / far[:, None]; e1, e2 = orbit.tangent_basis(u); u = u + sigma * (rng.normal(size=(n, 1)) * e1 + rng.normal(size=(n, 1)) * e2); u /= np.linalg.norm(u, axis=1)[:, None]
        made.append(data.Tracklet(0, n, t[0], t[-1], t, u, np.full(n, sigma), p, v, 0, np.zeros(n)))
    return made


def candidates():
    """M3 directly: M4 and M5 fit the orbits again and would hide its errors. Only tracklets that an orbit fits: the rest changes with the last bit."""
    tracklets = passing_targets(); a, b = m3.find_candidates(tracklets, workers=2), native.find_candidates(tracklets, workers=2)
    pairs = [(x, y) for t, x, y in zip(tracklets, a, b) if len(x.chi2) and x.chi2[0] < 100 * max(1, 2 * len(t.t) - 6)]
    both = all(len(y.chi2) for _, y in pairs) and len(pairs) > 25
    check('M3: candidates for the same tracklets', both, f'{len(pairs)} of {len(tracklets)} tracklets that an orbit fits')
    if both:
        best = max(abs(x.chi2[0] - y.chi2[0]) for x, y in pairs); n, m = (sum(len(c.chi2) for c in side) for side in zip(*pairs)); far, away = (max(c.chi2[-1] - c.chi2[0] for c in side) for side in zip(*pairs))
        check('  the same best chi2', best < BEST_CHI2, f'largest difference {best:.2g}')
        check('  as many candidates', abs(n - m) <= NUMBER * n, f'{n} and {m}')
        check('  as far from the best one', abs(far - away) < FARTHEST_CHI2, f'chi2 up to {far:.3f} and {away:.3f} above it')


def association(tracklets, candidates=None):
    """M4: the same clouds and the same joint fits as in Python. candidates: of M3, for the search that starts at them."""
    tracks = [m4.Track(x, float(x.t[len(x.t) // 2])) for x in tracklets] if candidates is None else [m4.Track(x, c.t_ref, c.states) for x, c in zip(tracklets, candidates)]; n = len(tracks); best = []
    with m4.Steps(tracks, 1) as python, native._Associate(tracks, 3) as cpp:
        single, blur = python.describe(None); rank = np.empty(n, int); rank[np.argsort(blur, kind='stable')] = np.arange(n)
        other = cpp.describe(None)[0]; both = np.isfinite(single) & np.isfinite(other)
        check('M4: evidence of the tracklets alone', np.array_equal(np.isfinite(single), np.isfinite(other)) and both.sum() > n // 2 and np.abs(single - other)[both].max() < EVIDENCE, f'{both.sum()} of {n}, largest difference {np.abs(single - other)[both].max():.2g}')
        for steps in (python, cpp):
            mem, th = steps.search(rank, None); found = {}
            for key, ev in zip(map(tuple, mem.tolist()), steps.score(mem, th)[3] if len(mem) else ()):
                found[key] = max(ev, found.get(key, -np.inf))
            best.append({k: x for k, x in found.items() if np.isfinite(x)})
        a, b = best; far = max((abs(a[k] - b[k]) for k in a.keys() & b.keys()), default=np.inf)
        check('  the same pairs with a joint orbit', a.keys() == b.keys() and far < EVIDENCE, f'{len(a)} and {len(b)}, largest difference of their evidence {far:.2g}')


def final_orbits(tracklets, candidates):
    """M5: the same orbits as in Python, and none farther from the minimum of chi2 than the fit that goes on until rounding stops it."""
    groups = native.associate(tracklets, candidates, workers=2); rng = np.random.default_rng(11)
    away = [data.Group(g.tracklets, g.fit and data.Fit(g.fit.t_epoch, rng.multivariate_normal(g.fit.state, 100 * g.fit.cov), g.fit.cov, g.fit.chi2)) for g in groups]
    for name, start in (('from the orbits of M4', groups), ('from 10 standard deviations away', away)):
        a, b = m5.refine(tracklets, start), native.refine(tracklets, start, workers=3); far, left, worse = [0.0], [0.0], [0.0]
        for x, y in zip(a, b):
            if x['state'] is None or len(x['tracklets']) < 2:
                far.append(0.0 if x == y else np.inf); continue
            size = np.sqrt(np.diag(data.unpack_cov(x['cov_upper']))); far.append(np.abs((np.array(x['state']) - y['state']) / size).max())
            s = fit.Sightings.of([tracklets[i] for i in x['tracklets']]); start_at = np.array(x['state']) + size * rng.normal(0, 0.1, 6)
            full = fit.fit_states(start_at[None], x['t_epoch_s'], s, 40, 1e-2, 1e-12)[1][0]
            for z in (x, y):
                _, res, jac = fit.residuals(np.array(z['state'])[None], z['t_epoch_s'], s); q = np.linalg.qr(jac[0] * fit.SCALE)[0]
                left.append(np.sum((q.T @ res[0])**2)); worse.append(z['chi2'] - full)
        joined = sum(len(x['tracklets']) > 1 for x in a)
        check(f'M5 {name}: the same orbits as in Python', joined >= 3 and max(far) < 1e-3, f'{joined} joined; largest difference {max(far):.2g} standard deviations')
        check('  at the minimum of chi2', max(left) < 1e-8 and max(worse) < 1e-4, f'at most {math.sqrt(max(left)):.2g} standard deviations from it; chi2 at most {max(worse):.2g} above the fit without the early end')


def long_pass():
    """M4: a pass of 1,300 s, more than its series can follow, joins the object's short ones in both programs."""
    for name, _, tracklets in chain.long_passes():
        candidates = m3.find_candidates(tracklets, workers=1)
        a, b = m4.associate(tracklets, candidates, workers=1), native.associate(tracklets, candidates, workers=2)
        joined = [[sorted(g.tracklets) for g in x] == [[0, 1, 2]] for x in (a, b)]
        far = np.abs((a[0].fit.state - b[0].fit.state) / np.sqrt(np.diag(a[0].fit.cov))).max() if all(joined) else np.inf
        check(f'M4 long pass, {name}: linked in C++ as in Python', all(joined) and b[0].fit.chi2 < 320 and far < ORBIT,
              f'{[(g.tracklets, round(g.fit.chi2, 1)) for g in b]}; largest difference {far:.2g} standard deviations')
        association(tracklets, candidates)


def reach():
    """M4: no orbit of a cell outside the bound that lets the search drop cells."""
    tracks = [m4.Track(x, float(x.t[len(x.t) // 2])) for x in passing_targets(12)]
    with native._Associate(tracks, 1) as cpp:
        rng, worst, count = np.random.default_rng(7), 0.0, {True: 0, False: 0}
        for i, T in enumerate(tracks):
            for size in (1.0, 0.1, 0.01) * 30:
                rho = math.exp(rng.uniform(math.log(2e4), math.log(4e6)))      # any orbit through the line of sight, also open ones
                theta = np.array([math.log(rho), -(T.vo @ T.l) / rho + rng.normal(0, 4e3) / rho, 0, 0, *(T.rate + rng.normal(0, 3e3, 2) / rho)])
                axes = size * np.array([[1e-2, 0], [0, 300 / rho], [1e-5, 0], [0, 1e-5], [0, 30 / rho], [30 / rho, 0]]) * rng.uniform(-1, 1, (6, 2))
                r, v = m4.to_state(T, np.r_[theta[None], theta + np.r_[rng.uniform(-1, 1, (12, 2)), [[1, 1], [1, -1], [-1, 1], [-1, -1]]] @ axes.T])
                dt, where = rng.uniform(-7200, 7200), np.empty(8)
                native.library().bod_m4_reach(cpp.handle, i, theta.ctypes.data, axes.ctypes.data, dt, where.ctypes.data)
                if np.isfinite(where[6]) and np.linalg.norm(r, axis=1).min() > 1e6:
                    at, w = where[:3], where[3:6]; away = orbit.propagate(r, v, np.full(len(r), dt))[0] - at
                    beside = away - np.clip(away @ w / max(w @ w, 1e-300), -1, 1)[:, None] * w
                    worst = max(worst, np.linalg.norm(away, axis=1).max() / where[6], np.linalg.norm(beside, axis=1).max() / where[7]); count[bool(orbit.energy(r, v)[0] < 0)] += 1
        check('M4: no orbit of a cell outside the bound', worst <= 1.0 and min(count.values()) > 50, f'{count[True]} cells of ellipses and {count[False]} of open orbits; the farthest at {worst:.3f} of the bound')


ONE_THREAD = """import sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from od import data, native
lib = native.load(sys.argv[2]); native.library = lambda: lib
raw = Path(sys.argv[3]).read_bytes(); tracklets, candidates, meta = data.unpack_tracks(raw)
print(data.pack_tracks(tracklets, native.find_candidates(tracklets, workers=6), meta) == raw)"""


def threads_refused():
    """The system gives one more thread instead of five: the same result, not the end of the program. In a process of its own, because it may die."""
    tracklets = passing_targets(12)
    with tempfile.TemporaryDirectory(prefix='od_native_threads_', ignore_cleanup_errors=True) as tmp:
        tmp = Path(tmp); path = native.build(tmp / 'build', f'-DCMAKE_CXX_FLAGS={"/D" if os.name == "nt" else "-D"}BOD_TEST_THREADS=1')
        data.write_tracks(tmp / 'tracks.bin', tracklets, native.find_candidates(tracklets, workers=1), {})
        done = subprocess.run([sys.executable, '-B', '-c', ONE_THREAD, str(ROOT), str(path), str(tmp / 'tracks.bin')], capture_output=True, text=True, timeout=120)
    check('threads that cannot be started: the others finish the work', done.returncode == 0 and done.stdout.strip() == 'True', f'exit {done.returncode} {done.stdout.strip()} {done.stderr[-200:]}')


NO_REPORT = native.REPORT()


def files_and_errors():
    """The C++ side writes the bytes that Python would, and refuses what it cannot use."""
    z = mixed.one_camera(0, False)[0]; still = data.ObserverStates(mixed.STILL.step, mixed.STILL.states, np.array([0, 0, 2])); tracklets = native.link(z, still, 10)
    check('the satellite of a camera is kept', all(x.satellite == 0 for x in tracklets) and native.link(data.Measurements(z.t, z.observer + 1, z.u, z.sigma), still, 10)[0].satellite == 0)
    candidates = native.find_candidates(tracklets[:2], workers=1); raw, result = data.pack_tracks(tracklets[:2], candidates, {}), native.Bytes()
    native.check(native.library().bod_m3_find_candidates(raw, len(raw), 2, '{"note": "é"}'.encode(), NO_REPORT, None, result)); again = data.unpack_tracks(native.take(result))
    check('tracks.bin: the same bytes as from Python, whatever the number of threads', data.pack_tracks(*again) == data.pack_tracks(tracklets[:2], candidates, {'note': 'é'}) and any(len(c.chi2) for c in candidates))
    native.check(native.library().bod_m3_find_candidates(raw, len(raw), 1, None, NO_REPORT, None, result)); check('  also the file as a whole', native.take(result) == raw)
    broken = bytearray(raw); broken[60] ^= 1
    check('a damaged file is refused', chain.raises(ValueError, lambda: native.check(native.library().bod_m3_find_candidates(bytes(broken), len(raw), 1, None, NO_REPORT, None, result))))
    inexact = data.ObserverStates(still.step, still.states, None, np.ones(3))
    check('wrong input is refused', chain.raises(ValueError, native.link, data.Measurements(z.t, z.observer + 3, z.u, z.sigma), still, 10)
          and chain.raises(ValueError, native.link, data.Measurements(z.t, z.observer, z.u, 0 * z.sigma), still, 10)
          and chain.raises(ValueError, native.link, data.Measurements(z.t + 1e6, z.observer, z.u, z.sigma), still, 10)
          and chain.raises(ValueError, native.link, z, still, [10, 0, 10])
          and chain.raises(ValueError, native.find_candidates, native.link(z, inexact, 10)))
    check('no detections, no tracklets', native.link(data.Measurements(z.t[:0], z.observer[:0], z.u[:0], z.sigma[:0]), still, 10) == [] and native.find_candidates([]) == [])


def whole_chain():
    """The small world of verify_od_chain.py from measurements to the catalogue."""
    with tempfile.TemporaryDirectory(prefix='od_native_') as tmp:
        tmp = Path(tmp); chain.make_world(tmp)
        for engine in ('python', 'cpp'):
            code, text = chain.call(run_od.main, '--measurements', tmp / 'ideal', '--scenario', tmp / 'scenario.json', '--trajectory', tmp / 'trajectory.bin', '--noise-arcsec', chain.NOISE_ARCSEC,
                                    '--seed', 3, '--workers', 2, '--engine', engine, '--output', tmp / engine)
            if code:
                check(f'run_od.py --engine {engine}', False, text)
                return
        compare_runs(tmp / 'python', tmp / 'cpp')
        tracklets, found, _ = data.read_tracks(tmp / 'python' / 'tracks.bin'); association(tracklets); final_orbits(tracklets, found)
        found = compare.compare_tracks(tmp / 'cpp' / 'tracks.bin', tmp / 'python' / 'tracks.bin', TOLERANCE)
        check('  within what the stage demo allows between phone and laptop', found['problem'] is None, str(found))
        as_the_phone(tmp)


def as_the_phone(tmp):
    """One job of the phone link (stage/phone.py), answered by the C++ core: a few cameras with their own numbers, progress, metadata."""
    (tmp / 'measurements').mkdir(); (tmp / 'ideal').rename(tmp / 'measurements' / 'ideal'); (tmp / 'native').mkdir(); (tmp / 'trajectory.bin').rename(tmp / 'native' / 'trajectory.bin')
    scenario = json.loads((tmp / 'scenario.json').read_text(encoding='utf-8'))
    scenario.update(epoch_utc='2027-01-01T00:00:00Z', observers=[dict(x, camera=dict(width=1280, height=960)) for x in scenario['observers']])
    (tmp / 'scenario.json').write_text(json.dumps(scenario), encoding='utf-8')
    chosen = sorted({x.observer for x in data.read_tracks(tmp / 'cpp' / 'tracks.bin')[0]})[-2:]
    job, payload, observers = IdealWorld(tmp, chain.NOISE_ARCSEC, 3, 0, 1).phone_input(chosen); job = dict(job, run_id='test')
    with np.load(io.BytesIO(payload)) as z:
        spots = data.Measurements(z['t'], np.searchsorted(chosen, z['observer']), z['u'], z['sigma']); states = data.ObserverStates(float(z['step']), z['states'], z['satellite'])
    tracklets = native.link(spots, states, job['rates_hz'], false_per_sr=job['false_per_sr'], numbers=chosen); told = []
    data.write_tracks(tmp / 'phone.bin', tracklets, native.find_candidates(tracklets, workers=2, progress=told.append), dict(provenance=job['provenance'], job=phone.job_mark(job, payload)))
    full = m2.link(data.Measurements(spots.t, np.array(chosen)[spots.observer], spots.u, spots.sigma), observers, chain.FPS)[0]
    data.write_tracks(tmp / 'laptop.bin', full, m3.find_candidates(full, workers=2), {})
    count = phone.check_tracks(tmp / 'phone.bin', job, payload, observers, 0.01); found = compare.compare_tracks(tmp / 'phone.bin', tmp / 'laptop.bin', TOLERANCE)
    check('a job of the phone link, answered in C++', count == len(full) > 0 and found['problem'] is None, f'cameras {chosen}; {found}')
    check('  progress up to the end', told[0] == 0 and told[-1] == 1 and told == sorted(told), str(told))


def fallback_and_stage():
    """--engine auto: C++ when it can be loaded, else Python, and both the files and the page of the stage demo say which one ran."""
    with tempfile.TemporaryDirectory(prefix='od_native_stage_', ignore_cleanup_errors=True) as tmp:
        tmp = Path(tmp); world = stage_world(tmp / 'world'); shown = world.busiest()
        few = [*map(str, world.od_arguments()), '--observers', shown, '--tracks-only', '--workers', 1]; real = native.library

        def broken():
            raise RuntimeError('building the C++ core failed:\nm2.cpp\nm2.cpp(12): error C2065: no compiler')
        native.library = broken
        try:
            code, text = chain.call(run_od.main, *few, '--engine', 'auto', '--output', tmp / 'auto')
            strict, why = chain.call(run_od.main, *few, '--engine', 'cpp', '--output', tmp / 'strict')
        finally:
            native.library = real
        made = json.loads((tmp / 'auto' / 'timing.json').read_text(encoding='utf-8')) if code == 0 else {}
        check('auto without the C++ core: Python, and says so', made.get('engine') == 'python' and made['engine_note'].endswith('C2065: no compiler') and 'C2065: no compiler' in text, f'{made} {text[-200:]}')
        check('  but cpp refuses', strict == 1 and 'C2065: no compiler' in why and not (tmp / 'strict').exists(), why[-200:])

        run = Run(world, tmp / 'runs' / 'cpp', [shown], workers=2, config=DEFAULT_CONFIG, tell=lambda _: None, progress=lambda *_: None, engine='auto'); seen = set(); run.start()
        while not run.finished.wait(0.05):
            seen.add(run.state()['step'])
        s = page.page_state(run); record = json.loads((run.folder / 'stage.json').read_text(encoding='utf-8')) if s['result'] else {}
        check('the stage demo with the C++ core', record.get('engines') == {k: dict(engine='cpp', note=None) for k in ('standby', 'laptop')} and 'C++ 版' in s['texts']['source'], f'{record.get("engines")} {s["texts"].get("source")} {s["error"]}')
        check('  the page says so while it runs', any('M3' in x and 'C++ 版' in x for x in seen), str(seen))
        if record:
            made_note = 'building the C++ core failed:\nm2.cpp\nm2.cpp(12): error C2065: no compiler\nmore'
            record['engines']['laptop'] = dict(engine='python', note=made_note); (run.folder / 'stage.json').write_text(json.dumps(record), encoding='utf-8'); text = page.page_state(run)['texts']['source']
            check('  and names the reason when it was not used', 'Python 版' in text and 'C2065: no compiler' in text and 'more' not in text, text)
            said = rehearse_stage.engines_text(record['engines']); check('  the rehearsal says which one ran and that Python stood in', 'C++ 版' in said and 'Python 版' in said and 'C2065: no compiler' in said and 'more' not in said, said)
            del record['engines']; (run.folder / 'stage.json').write_text(json.dumps(record), encoding='utf-8')
            check('  a run made before this is still shown', page.page_state(run)['result'] is not None)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--runs', type=Path, nargs=2, metavar='FOLDER', help='compare two results of run_od.py instead')
    ap.add_argument('--need-android', action='store_true', help='fail when there is no Android NDK (used in the CI)')
    a = ap.parse_args()
    if a.runs:
        compare_runs(*a.runs)
        return
    frame()
    linking()
    crowded_scenes()
    candidates()
    long_pass()
    reach()
    files_and_errors()
    threads_refused()
    whole_chain()
    fallback_and_stage()
    android(a.need_android)


if __name__ == '__main__':
    main()
    print(f'{"FAILED: " + ", ".join(FAILED) if FAILED else "ALL PASSED"}')
    raise SystemExit(bool(FAILED))
