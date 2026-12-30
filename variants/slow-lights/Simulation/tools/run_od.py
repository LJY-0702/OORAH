"""Measurements to catalogue: M2, M3, M4, M5 (Simulation/od).

    python Simulation/tools/run_od.py --measurements <run>/ideal --scenario <scenario.json> --trajectory <trajectory.bin>
        --noise-arcsec 10 --seed 42 --from-hour 0 --to-hour 2 --output <new folder>
        [--observers 0 1 2] [--tracks-only]       # only these observers; stop after M3
        [--engine cpp|auto]                       # M2 and M3 of the C++ core (od/cpp), built on first use; auto: Python when that fails
    python Simulation/tools/run_od.py --detections <detections.npz> ... --scenario <...> --trajectory <...> --output <new folder>   # spots of M1
        [--fixed-lights <fixed-lights.npz> ...]   # lights M1 marked FIXED, one file for each detections file: those that move are used too (od/slow_lights.py)
    python Simulation/tools/run_od.py --tracks <a.bin> <b.bin> ... --output <new folder>      # M4 and M5 only

Several detections files: one for each kind of camera in the world. The last form joins M2+M3 results made elsewhere, for example on the phone. Output (formats: 02 section 5):
tracks.bin, catalogue.json (not with --tracks-only) and timing.json.
"""
import argparse
import json
import math
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # embedded Python ignores the script folder
import numpy as np

from od import data, detections, ideal, m1, m2, m3, m4, m5, native, slow_lights
from od.parallel import DEFAULT_WORKERS

from adapter.provenance import ProgressBar, git_state, sha256_file


FIXED_SCHEMA = 'bastion.fixed-lights/1'


class Progress:
    """Maps the progress of each stage to one rising percentage. A bar of its own: run_image_chain.py calls main() inside its own stage."""

    def __init__(self):
        self.bar, self.wall = ProgressBar(), {}

    def stage(self, name, start, end, fn, *args, **kw):
        def report(fraction):
            self.show(start + (end - start) * fraction, name)
        report(0)
        t = time.perf_counter()
        result = fn(*args, progress=report, **kw)
        self.wall[name] = round(time.perf_counter() - t, 3)
        report(1)
        return result

    def show(self, percent, name=''):
        self.bar.update('定軌', percent, 100, name)


def describe(paths):
    return [dict(file=p.name, bytes=p.stat().st_size, sha256=sha256_file(p)) for p in map(Path, paths)]


def load_measurements(a):
    """Measurements, observer states, frame rate and provenance of the input (also used by the stage demo)."""
    if getattr(a, 'detections', None):
        return load_detections(a)
    fps, n_objects, n_observers = ideal.read_scenario(a.scenario)
    if not set(a.observers or ()) <= set(range(n_observers)):
        raise ValueError(f'the scenario has observers 0 to {n_observers - 1}')
    noise = a.noise_arcsec if np.ndim(a.noise_arcsec) == 0 else a.noise_arcsec[0] if len(a.noise_arcsec) == 1 else list(a.noise_arcsec)
    if np.ndim(noise) and len(noise) != n_observers:
        raise ValueError(f'--noise-arcsec: one number, or one for each of the {n_observers} cameras')
    window = [a.from_hour * 3600.0, a.to_hour * 3600.0]
    z = ideal.read_measurements(a.measurements, window[0] * fps, window[1] * fps, fps, noise, a.seed, a.observers)
    observers = ideal.read_observers(a.trajectory, n_objects, n_observers, window[1], ideal.read_satellites(a.scenario))
    inputs = describe([*ideal.measurement_files(a.measurements), a.scenario, a.trajectory])
    provenance = dict(**git_state(ROOT.parent), seed=a.seed, inputs=inputs, observers=a.observers,
                      settings=dict(noise_arcsec=noise, window_s=window))
    return z, observers, fps, provenance


def focal_lengths(scenario):
    """In pixels, of every camera of this scenario."""
    cameras = [x['camera'] for x in json.loads(Path(scenario).read_text(encoding='utf-8'))['observers']]
    return np.array([c['width'] / 2 / math.tan(math.radians(c['horizontal_fov_deg'] / 2)) for c in cameras])


def false_alarm_density(scenario):
    """What M2 must expect from M1 with the cameras of this scenario: one number, or one for each camera when they differ."""
    density = np.array([m1.false_alarms_per_sr(f) for f in focal_lengths(scenario).tolist()])
    return density if len(set(density.tolist())) > 1 else float(density[0])


def load_fixed_lights(paths, about, observers):
    """The lights M1 marked FIXED. about: for each file, what the detections of the same images say (images, rate_hz, noise)."""
    if len(paths) != len(about):
        raise ValueError(f'{len(paths)} files of fixed lights for {len(about)} files of detections')
    parts = []
    for path, wanted in zip(paths, about):
        with np.load(path) as a:
            meta = json.loads(str(a['meta'])) if 'meta' in a.files else {}
            if meta.get('schema') != FIXED_SCHEMA or any(meta[k] != wanted[k] for k in ('images', 'rate_hz', 'noise')):
                raise ValueError(f'{path}: not the fixed lights of the images the detections come from')
            keep = np.ones(len(a['t']), bool) if observers is None else np.isin(a['observer'], observers)
            parts.append([a[k][keep] for k in ('t', 'observer', 'u', 'sigma', 'pixel')])
    t, observer, u, sigma, pixel = (np.concatenate(x) for x in zip(*parts))
    return slow_lights.Lights(data.Measurements(t, observer.astype(np.int64), u, sigma), pixel)


def load_detections(a):
    """The same for spots that M1 found in images: rate, time window and noise seed come from the file, the uncertainty from M1.

    Several files: each from other cameras of the same world, which may take images at another rate."""
    if np.ndim(a.detections) == 0 or len(a.detections) == 1:
        return _load_one(a, a.detections if np.ndim(a.detections) == 0 else a.detections[0])
    parts = [_load_one(a, path) for path in a.detections]
    count = parts[0][1].states.shape[1]
    rates, owner = np.full(count, np.nan), {}
    for k, (z, _, rate, provenance) in enumerate(parts):
        planned = provenance['settings']['frame_plan'].get('observers')
        mine = set(range(count)) if planned is None else set(planned)
        if not set(z.observer.tolist()) <= mine or mine & owner.keys():
            raise ValueError(f'{a.detections[k]}: cameras {sorted(mine & owner.keys())} are already in another file; make one file for each kind of camera (--observers)')
        owner.update(dict.fromkeys(mine, k))
        rates[list(mine)] = rate
    first = parts[0][3]
    for path, (*_, p) in zip(a.detections[1:], parts[1:]):
        for name, x, y in (('seed', p['seed'], first['seed']), *((key, p['settings'][key], first['settings'][key]) for key in ('window_s', 'noise'))):
            if x != y:
                raise ValueError(f'{path}: {name} differs from the first file: {x} and {y}')
    inputs = [dict(x['inputs'][0], file=f'{k}-{x["inputs"][0]["file"]}') for k, x in enumerate(p for *_, p in parts)] + first['inputs'][1:]
    settings = dict(source='images', window_s=first['settings']['window_s'], noise=first['settings']['noise'], parts=[p['settings'] for *_, p in parts])
    z = data.Measurements(*(np.concatenate([getattr(p[0], key) for p in parts]) for key in ('t', 'observer', 'u', 'sigma')))
    return z, parts[0][1], np.where(np.isnan(rates), 1.0, rates), dict(first, inputs=inputs, settings=settings)      # 1.0: a camera without images


def _load_one(a, path):
    _, n_objects, n_observers = ideal.read_scenario(a.scenario)
    if not set(a.observers or ()) <= set(range(n_observers)):
        raise ValueError(f'the scenario has observers 0 to {n_observers - 1}')
    z, meta = detections.read(path, a.observers)
    inputs = describe([path, a.scenario, a.trajectory])
    recorded = {x['file']: x['sha256'] for x in meta['inputs']}
    for x in inputs[1:]:
        if recorded.get(x['file']) != x['sha256']:
            raise ValueError(f'{x["file"]} is not the file these detections were made from')
    observers = ideal.read_observers(a.trajectory, n_objects, n_observers, meta['window_s'][1], ideal.read_satellites(a.scenario))
    settings = dict(source='images', window_s=meta['window_s'], rate_hz=meta['rate_hz'], frame_plan=meta['frame_plan'], aperture_m=meta['aperture_m'], noise=meta['noise'])
    return z, observers, meta['rate_hz'], dict(**git_state(ROOT.parent), seed=meta['noise_seed'], inputs=inputs, observers=a.observers, settings=settings)


def choose_engine(wanted):
    """(engine, why it is not the C++ core although it was asked for). The library is built here, so that the time of M2 does not include it."""
    if wanted == 'python':
        return 'python', None
    try:
        native.library()
        return 'cpp', None
    except Exception as error:      # noqa: BLE001  no compiler, a failed build, a library that Windows does not load
        why = str(error).strip() or type(error).__name__      # all of it: after a failed build the compiler's messages come after the first line
        if wanted == 'cpp':
            raise ValueError(f'the C++ core cannot be used: {why}') from error
        print(f'the C++ core cannot be used, M2 and M3 run in Python: {why}', flush=True)
        return 'python', why


def from_measurements(a, progress):
    a.engine, a.engine_note = choose_engine(a.engine)
    z, observers, fps, provenance = load_measurements(a)
    if a.engine == 'cpp':
        provenance['engine'] = 'cpp'
    density = false_alarm_density(a.scenario) if a.detections else None
    if a.fixed_lights:
        lights = load_fixed_lights(a.fixed_lights, [detections.read(p)[1] for p in a.detections], a.observers)
        linked = progress.stage('M2', 0, 5, slow_lights.link, z, lights, observers, fps, 1 / focal_lengths(a.scenario), false_per_sr=density)
        marks = [int((r >= len(z.t)).sum()) for r in linked[1]]
        provenance['settings']['fixed_lights'] = dict(count=len(lights.z.t), used_for_orbits=sum(marks), tracklets=sum(n > 0 for n in marks)); provenance['inputs'] += describe(a.fixed_lights)
    else:
        linked = progress.stage('M2', 0, 5, native.link if a.engine == 'cpp' else m2.link, z, observers, fps, false_per_sr=density)
    tracklets = linked if a.engine == 'cpp' else linked[0]
    find = native.find_candidates if a.engine == 'cpp' else m3.find_candidates
    candidates = progress.stage('M3', 5, 99 if a.tracks_only else 40, find, tracklets, workers=a.workers)
    return tracklets, candidates, provenance


def from_tracks(paths):
    """Joined tracks. Every part must describe the same world and time, and no observer may come from two parts."""
    parts = [data.read_tracks(p) for p in paths]
    seen = set()
    for path, (tracklets, _, _) in zip(paths, parts):
        observers = {t.observer for t in tracklets}
        if seen & observers:
            raise ValueError(f'{path}: observers {sorted(seen & observers)} are already in another file')
        seen |= observers
    sources = [s for _, _, meta in parts for s in meta['provenance'].get('sources', [meta['provenance']])]
    for key in ('seed', 'settings'):
        if any(s[key] != sources[0][key] for s in sources):
            raise ValueError(f'the tracks files differ in {key}')
    worlds = [{x['file']: x['sha256'] for x in s['inputs']} for s in sources]
    differ = sorted({name for w in worlds for name in w.keys() | worlds[0].keys() if w.get(name) != worlds[0].get(name)})
    if differ:
        raise ValueError(f'the tracks files were made from different inputs: {", ".join(differ)}')
    tracklets, candidates = ([x for part in parts for x in part[k]] for k in (0, 1))
    order = data.canonical_order(tracklets)
    provenance = dict(**git_state(ROOT.parent), seed=sources[0]['seed'], inputs=describe(paths), settings=sources[0]['settings'], sources=sources)
    return [tracklets[i] for i in order], [candidates[i] for i in order], provenance


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = ap.add_mutually_exclusive_group(required=True)
    source.add_argument('--measurements', type=Path, help='folder with l1-*.npz of the ideal layer')
    source.add_argument('--detections', type=Path, nargs='+', help='spots found by M1 (tools/run_image_chain.py)')
    source.add_argument('--tracks', type=Path, nargs='+', help='tracks files to join')
    ap.add_argument('--fixed-lights', type=Path, nargs='+', help='lights M1 marked as fixed (<noise>/fixed-lights.npz), one file for each of --detections; those that move become tracklets')
    ap.add_argument('--scenario', type=Path)
    ap.add_argument('--trajectory', type=Path)
    ap.add_argument('--noise-arcsec', type=float, nargs='+', default=[10.0], help='normal noise per axis added to the ideal angles; one number, or one for each camera')
    ap.add_argument('--seed', type=int, default=42)
    ap.add_argument('--from-hour', type=float, default=0.0)
    ap.add_argument('--to-hour', type=float, default=1.0)
    ap.add_argument('--workers', type=int, default=DEFAULT_WORKERS)
    ap.add_argument('--engine', choices=('python', 'cpp', 'auto'), default='python', help='M2 and M3 in Python (the reference) or in C++ (od/cpp); auto: C++, or Python when that cannot be loaded')
    ap.add_argument('--observers', type=int, nargs='+', help='default: all')
    ap.add_argument('--tracks-only', action='store_true', help='stop after M3; join later with --tracks')
    ap.add_argument('--output', type=Path, required=True, help='must not exist')
    ap.add_argument('--release', type=Path, help='release record of the lab job; only for sealed seeds')
    a = ap.parse_args(argv)
    if a.scenario:
        from tools.release import check_world        # decides only whether to start, so it is not among the recorded programs
        check_world(a.scenario, a.release)
    if not a.tracks and not (a.scenario and a.trajectory):
        ap.error('--measurements and --detections need --scenario and --trajectory')
    if a.tracks and (a.observers or a.tracks_only):
        ap.error('--observers and --tracks-only go with --measurements or --detections')
    if a.fixed_lights and (not a.detections or a.engine == 'cpp'):
        ap.error('--fixed-lights goes with --detections and the Python engine; M2 in C++ does not know the marks yet')
    if a.fixed_lights:
        a.engine = 'python'
    if a.output.exists():
        ap.error(f'{a.output} exists; choose a new folder')

    progress = Progress()
    try:
        tracklets, candidates, provenance = from_tracks(a.tracks) if a.tracks else from_measurements(a, progress)
    except (ValueError, OSError) as error:
        print(f'ERROR: {error}', file=sys.stderr)
        return 1
    if not a.tracks_only:
        groups = progress.stage('M4', 40, 98, m4.associate, tracklets, candidates, workers=a.workers)
        orbits = progress.stage('M5', 98, 99, m5.refine, tracklets, groups)

    a.output.mkdir(parents=True)
    (a.output / 'timing.json').write_text(json.dumps(dict(wall_s=progress.wall, workers=a.workers, **({} if a.tracks else dict(engine=a.engine, engine_note=a.engine_note)))), encoding='utf-8')
    data.write_tracks(a.output / 'tracks.bin', tracklets, candidates, dict(provenance=provenance))
    if a.tracks_only:
        progress.show(100)
        print(f'{len(tracklets)} tracklets: {a.output / "tracks.bin"}', flush=True)
        return 0
    tracks = dict(file='tracks.bin', sha256=sha256_file(a.output / 'tracks.bin'))
    data.write_catalogue(a.output / 'catalogue.json', orbits, provenance, tracks)     # last: its presence means complete
    joined = sum(len(o['tracklets']) >= 2 for o in orbits)
    progress.show(100)
    print(f'{len(tracklets)} tracklets, {len(orbits)} orbits, {joined} from two or more tracklets: {a.output / "catalogue.json"}', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
