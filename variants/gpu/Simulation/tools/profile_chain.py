"""Where the time of the image chain goes: one process, unchanged programs, development worlds only (V2-12).

    python -B Simulation/tools/profile_chain.py images --world <world> --stars <cache.npz> [--reference <finished chain folder>] [--blocks 3] [--repeat 3]
    python -B Simulation/tools/profile_chain.py orbits --run <finished .../od folder> --world <world> --part M3|M4 [--every 32]

images: runs image_spots.block() on whole blocks of the real plan, drawn at random, and times every line of the functions that do the
work with sys.monitoring, so nothing is replaced or wrapped. --reference compares the spots with those of a finished run: a profile of
programs that give other results would be worthless. orbits: M3 or M4 by stage in one process, of the tracklets of M3 and the pair
search of M4 only every n-th, scaled by their number; M2 and M5 use one process in run_od.py anyway, so their time is in its timing.json.
The parts can run at the same time. Times are wall clock of a single process; on a busy machine they are longer than alone.
"""
import argparse
import collections
import json
import os
from pathlib import Path
import sys
import tempfile
import time

os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import numpy as np  # noqa: E402

from adapter import sensor_model, sensor_scene  # noqa: E402
from od import detections, m1, star_removal  # noqa: E402
from tools import image_spots, score_m1_sensor  # noqa: E402

# part of the work: [(function, first text of the source line, or '' for the whole function)]; the first match counts, a line belongs to the last text before it
PARTS = (
    ('stars: project, select', sensor_scene.SensorScene.light, '# stars and the Sun'),
    ('stars: draw', sensor_model.add_points, ''),
    ('targets: brightness', sensor_scene.SensorScene.light, '# targets'),
    ('targets: draw', sensor_model.source_patch, ''),
    ('orbits and attitude', sensor_scene.SensorScene.light, ''),
    ('noise: Poisson and normal', sensor_model.Sensor.expose, ''),
    ('quantise to counts', sensor_model.Sensor.counts, ''),
    ('M1 input: attitude, bodies', score_m1_sensor.bodies_at, ''),
    ('M1 known stars: project', star_removal._nearby, ''),
    ('M1 known stars: earlier images', star_removal.SkyMemory.light_at, ''),
    ('M1 known stars: earlier images', star_removal.SkyMemory._windows, ''),
    ('M1 known stars: earlier images', star_removal.SkyMemory.add, ''),
    ('M1 known stars: earlier images', star_removal._star_light, ''),
    ('M1 known stars: earlier images', star_removal._stands_still, ''),
    ('M1 known stars: earlier images', star_removal.by_both, ''),
    ('M1 point sources: matched filter, peaks', m1.detect_sensor, '# 2 point sources'),
    ('M1 centroids', m1.detect_sensor, '# 3 centroid'),
    ('M1 star decision', m1.detect_sensor, '# 4 stars'),
    ('M1 sigma, output', m1.detect_sensor, 'sigma2 = (var'),
    ('M1 lit pixels, shapes', m1.detect_sensor, '# 1 objects'),
    ('M1 background', m1.detect_sensor, ''),
    ('score against truth', score_m1_sensor.compare, ''),
    ('file output', detections.save, ''),
    ('block: rest', image_spots.block, ''),
    ('block: rest', image_spots.compose, ''),
    ('block: rest', image_spots.Memory.before, ''),
    ('block: rest', image_spots.Memory.add, ''),
)


def low_priority():
    """Below everything else that runs on this computer."""
    if os.name == 'nt':
        import ctypes
        k = ctypes.windll.kernel32; k.GetCurrentProcess.restype = ctypes.c_void_p; k.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]; k.SetPriorityClass(k.GetCurrentProcess(), 0x4000)
    else:
        os.nice(10)


class LineClock:
    """Wall time per source line of some functions; what they call and is not in the list counts for the calling line."""

    def __init__(self, functions):
        self.codes = {f.__code__ for f in functions}; self.time = collections.Counter(); self.calls = collections.Counter(); self.stack = []; self.last = 0.0

    def _charge(self):
        now = time.perf_counter()
        if self.stack:
            self.time[self.stack[-1]] += now - self.last
        self.last = now

    def __enter__(self):
        m = sys.monitoring; e = m.events; m.use_tool_id(m.PROFILER_ID, 'lines')

        def start(code, _):
            self._charge(); self.stack.append((code, code.co_firstlineno)); self.calls[code] += 1

        def line(code, n):
            self._charge(); self.stack[-1] = (code, n)

        def leave(code, *_):
            self._charge(); self.stack.pop()
        m.register_callback(m.PROFILER_ID, e.PY_START, start); m.register_callback(m.PROFILER_ID, e.LINE, line)
        m.register_callback(m.PROFILER_ID, e.PY_RETURN, leave)
        for c in self.codes:
            m.set_local_events(m.PROFILER_ID, c, e.PY_START | e.LINE | e.PY_RETURN)
        return self

    def __exit__(self, *_):
        for c in self.codes:
            sys.monitoring.set_local_events(sys.monitoring.PROFILER_ID, c, 0)
        sys.monitoring.free_tool_id(sys.monitoring.PROFILER_ID)


def part_of_line():
    """(code, line) -> part."""
    import inspect
    sections = collections.defaultdict(list)
    for name, function, text in PARTS:
        lines, first = inspect.getsourcelines(function)
        at = first if not text else next(first + k for k, x in enumerate(lines) if x.strip().startswith(text))
        sections[function.__code__].append((at, name))
    for x in sections.values():
        x.sort()
    return lambda code, n: [name for at, name in sections[code] if at <= max(n, sections[code][0][0])][-1]


def images(a):
    from tools import run_image_chain as chain
    args = argparse.Namespace(world=a.world, stars=a.stars, output=None, release=None, sensor_config=None, noise_seed=None, every=None, aperture=None, noise=['noisy'], coverage='events', from_hour=0.0, to_hour=2.0,
                              observers=None, pad=5, target_free=[40, 20], plan_seed=5, objects=None, catalogue_error=[0.0, 0.0], star_removal='both', block=100, hipparcos=None, kernel=None, gpu=False)
    t0 = time.perf_counter(); world, scenario, stars, vmag, settings = chain.settle(args); p = settings['frame_plan']; _, fps, first = chain.one_kind(scenario, None)
    plan = chain.frame_plan(chain.PlanSettings(p['every'], p['coverage'], tuple(p['window_s']), 5, (40, 20), 5), len(scenario['observers']), fps, world/'measurements/ideal', None)
    image_spots.setup(world, scenario, stars, vmag, settings['sensors'], settings['star_removal'], 0, p['every'], first); start_up = time.perf_counter() - t0
    blocks = sorted(np.random.default_rng(a.seed).choice(len(plan)//100, a.blocks, replace=False).tolist()); name_of = part_of_line(); runs, made = [], []
    with tempfile.TemporaryDirectory() as folder:
        for turn in range(a.repeat + 1):     # the first turn only warms up: file cache, imports
            clock = LineClock([f for _, f, _ in PARTS]); t0, c0 = time.perf_counter(), time.process_time()
            with clock:
                for k in blocks[:1] if not turn else blocks:
                    image_spots.block(Path(folder)/f'{turn}-{k}.npz', plan[k*100:k*100 + 100])
            wall, cpu = time.perf_counter() - t0, time.process_time() - c0
            if turn:
                share = collections.Counter()
                for (code, n), s in clock.time.items():
                    share[name_of(code, n)] += s
                share['not attributed'] = wall - sum(share.values()); runs.append(share); made.append(clock.calls[sensor_model.Sensor.expose.__code__]); print(f'turn {turn}: {wall:.1f} s wall, {cpu:.1f} s CPU, {made[-1]} images made', flush=True)
                if turn == a.repeat and a.lines:
                    for (code, n), s in clock.time.most_common(a.lines):
                        import linecache
                        print(f'   {1000*s/made[-1]:7.2f} ms  {code.co_name}:{n}  {linecache.getline(code.co_filename, n).strip()[:110]}')
        same = None
        if a.reference:
            same = True
            for k in blocks:
                with np.load(Path(folder)/f'{a.repeat}-{k}.npz') as x, np.load(a.reference/'parts'/f'{k:05d}.npz') as y:
                    same &= set(x.files) == set(y.files) and all(np.array_equal(x[f], y[f], equal_nan=True) for f in x.files)
    planned = 100*len(blocks); total = [sum(r.values()) for r in runs]; mean = sum(total)/len(total); out = dict(blocks=blocks, planned=planned, made=made[0], start_up_s=start_up, same_as_reference=same, turns_s=total, parts={})
    print(f'\n{planned} planned images in {len(blocks)} blocks, {made[0]} made (the others fill the star memory). Start of a worker: {start_up:.1f} s. Same spots as the finished run: {same}\n')
    print('| part | ms per planned image | share | spread of the turns | whole chain at most x faster if this took 0 s |\n|---|---|---|---|---|')
    for name in dict.fromkeys([n for n, _, _ in PARTS] + ['not attributed']):
        x = np.array([r[name] for r in runs])/planned*1000; share = x.mean()*planned/1000/mean; out['parts'][name] = dict(ms=x.mean(), low=x.min(), high=x.max(), share=share)
        print(f'| {name} | {x.mean():.2f} | {100*share:.1f} % | {x.min():.2f} to {x.max():.2f} | {1/(1 - share):.2f} |')
    print(f'| all | {1000*mean/planned:.1f} | 100 % | {1000*min(total)/planned:.1f} to {1000*max(total)/planned:.1f} | |'); return out


def orbits(a):
    from od import data, m3, m4
    out = {}; score_m1_sensor.seed_of(a.world)

    def clock(name, fn, *args, **kw):
        t0 = time.perf_counter(); x = fn(*args, **kw); out[name] = time.perf_counter() - t0; print(f'{name}: {out[name]:.1f} s', flush=True); return x
    tracklets, candidates, _ = data.read_tracks(a.run/'tracks.bin')
    if a.part == 'M3':
        some = tracklets[::a.every]; clock('M3', m3.find_candidates, some, workers=1); out['M3'] *= len(tracklets)/len(some); print(f'M3, all {len(tracklets)} tracklets: {out["M3"]:.0f} s in one process'); return out
    order = data.canonical_order(tracklets); tracklets, candidates = [tracklets[i] for i in order], [candidates[i] for i in order]; n = len(tracklets)
    tracks = clock('M4 tracks', lambda: [m4.Track(x, c.t_ref) for x, c in zip(tracklets, candidates)]); clock('M4 pack', m4._init, tracks)
    info = clock('M4 clouds', lambda: [m4._describe(i) for i in range(n)]); *info, cells = zip(*info); _, blur, rate, rcov = map(np.array, info); rank = np.empty(n, int); rank[np.argsort(blur, kind='stable')] = np.arange(n)
    jobs = [(i, np.flatnonzero(rank > rank[i]), rate, rcov, cells[i]) for i in np.argsort(-rank)]; jobs = [x for x in jobs if len(x[1])]; some = jobs[::a.every]
    pieces = dict(cloud=(m4.Cloud, '__init__'), refine=(m4.Cloud, 'refine'), propagate=(m4.Kepler, 'at'), solve=(m4, '_solve')); spent = collections.Counter()
    for key, (owner, name) in pieces.items():       # timed from outside, the functions themselves run as they are
        def timed(*args, _fn=getattr(owner, name), _key=key, **kw):
            t0 = time.perf_counter(); x = _fn(*args, **kw); spent[_key] += time.perf_counter() - t0; return x
        setattr(owner, name, timed)
    found = clock('M4 search sample', lambda: [m4._search(x) for x in some]); scale = len(jobs)/len(some); total = out.pop('M4 search sample')
    for key in pieces:
        out[f'M4 search: {key}'] = spent[key]*scale
    out['M4 search: line-of-sight test, rest'] = (total - sum(spent.values()))*scale
    mem = np.concatenate([np.column_stack([np.full(len(j), i), j]) for i, j, _ in found]); th = np.concatenate([t for _, _, t in found])
    clock('M4 fits sample', lambda: [m4.score_groups(m4.PACK['P'], mem[k:k + 200], th[k:k + 200]) for k in range(0, len(mem), 200)]); out['M4 pair fits'] = out.pop('M4 fits sample')*scale
    print(f'{n} tracklets, {n*(n - 1)//2} pairs, about {len(mem)*scale:.0f} joint fits'); print('\n| part | s, one process | share |\n|---|---|---|'); whole = sum(out.values())
    for name, s in out.items():
        print(f'| {name} | {s:.1f} | {100*s/whole:.1f} % |')
    print(f'| all | {whole:.1f} | 100 % |'); return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); sub = ap.add_subparsers(dest='what', required=True)
    p = sub.add_parser('images'); p.add_argument('--world', type=Path, required=True); p.add_argument('--stars', type=Path, required=True); p.add_argument('--reference', type=Path)
    p.add_argument('--blocks', type=int, default=3); p.add_argument('--repeat', type=int, default=3); p.add_argument('--seed', type=int, default=0); p.add_argument('--lines', type=int, default=0, help='also list the slowest source lines')
    p = sub.add_parser('orbits'); p.add_argument('--run', type=Path, required=True); p.add_argument('--world', type=Path, required=True); p.add_argument('--part', choices=['M3', 'M4'], required=True); p.add_argument('--every', type=int, default=32)
    for x in sub.choices.values():
        x.add_argument('--output', type=Path)
    a = ap.parse_args(); low_priority(); result = images(a) if a.what == 'images' else orbits(a)
    if a.output:
        a.output.parent.mkdir(parents=True, exist_ok=True); a.output.write_text(json.dumps(result, indent=1, default=float), encoding='utf-8')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
