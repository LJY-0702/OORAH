"""Images to catalogue (V2-05): sensor images of a designed world -> M1 -> M2 ... M5 -> score and loss table.

    python -B Simulation/tools/run_image_chain.py --world <designed world> --output <folder> --stars <cache.npz>
        [--every N] [--coverage events|all] [--target-free 40 20] [--sensor-config <run config>] [--noise clean noisy] [--observers 0 1] [--images-only]
        [--star-removal both|m1] [--catalogue-error MAG SHARE] [--objects ID ...] [--gpu]

The same command again continues an interrupted run. With other image settings or programs it is refused. With other limits, brightness
subsets or changed M2-M5 or scoring programs the images stay valid: `--result <name>` makes a new result from them. Images are composed in memory by adapter/sensor_scene.py, given to M1 and
dropped; only the spots are kept. This equals the Unreal images as long as nothing in the field is wide enough to be drawn as a
body; the tool stops if a target is. Field, size, frame rate, exposure and aperture come from the scenario's camera, the rest of
the detector from contracts/sensor-default.json, then the camera's profile, then --sensor-config, then the options here; the last one wins. The surface of the Moon is not drawn; M1 ignores the Moon's disc.

Stars. M1 removes them with od/star_removal.py by_both(): catalogue and earlier images of the same camera. `--star-removal m1` is the
older way, the catalogue alone. The catalogue is exact unless --catalogue-error tells M1 wrong magnitudes and leaves stars out.
A light that stands still among the stars and is in no catalogue is FIXED: written to fixed-lights.npz with a count, never given to M2.

Frame plan. One image every `--every` frames of the world clock, the same grid for all cameras, and M1 always gets whole images.
Default: every frame of a camera of up to 10 Hz, one image per second of a faster one.
  all      every image of the grid. Uses no truth. This is the real case, and too long for a laptop.
  events   only the images of the grid around passes of targets, with `--pad` images of stars before and after, plus random
           target-free stretches (count, seconds each). TRUTH IS USED to choose which images are made, so the number of false
           tracklets is that of the images made, not of the whole time; score_image_chain.py reports the rates per camera hour.
           M1 and M2 are not told which images these are. --objects makes only the passes of these objects; the loss table is then about them.

Graphics card. --gpu needs an NVIDIA card and the packages named in od/gpu.py. Without them the run stops; it never changes to the CPU by itself.

Output: chain.json (settings, provenance), parts/ (one file per block of images, for resuming), truth-images.npz (only for scoring),
<noise>/detections.npz (M1, format: od/detections.py), <noise>/fixed-lights.npz, <noise>/<result, default od>/ (run_od.py, score_od.py, losses.json, made-with.json).
"""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import time
from typing import NamedTuple

os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')      # before numpy: several workers with a thread pool each take twice as long

import numpy as np  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # embedded Python ignores the script folder
from adapter import sensor_model, sensor_scene  # noqa: E402
from adapter.provenance import git_state, progress, sha256_file  # noqa: E402
from blocks.ideal_geometry import Cameras, camera_rates  # noqa: E402
from od import detections, m1, scoring, star_removal  # noqa: E402
from od.data import Measurements  # noqa: E402
from tools import image_spots, run_od, score_image_chain, score_m1_sensor, score_od  # noqa: E402

SCHEMA, FIXED_SCHEMA = 'bastion.image-chain/1', 'bastion.fixed-lights/1'
GRID, AROUND_TARGET, TARGET_FREE = 0, 1, 2       # why an image is in the plan
TOGETHER = 4            # consecutive blocks that one process makes: up to eight earlier images are made again at each cut, and at the end the workers wait for the last
SOURCES = ('tools/run_image_chain.py', 'od/m1.py', 'od/star_removal.py', 'od/detections.py', 'adapter/sensor_model.py', 'adapter/sensor_scene.py', 'tools/image_spots.py', 'tools/score_m1_sensor.py',
           'blocks/ideal_geometry.py', 'blocks/trajectory_reader.py', 'blocks/truth_columns.py', 'blocks/earthshine.py')      # decide the spots; this file chooses the images and gives each spot its time
GPU_SOURCES = ('od/gpu.py', 'od/m1_gpu.py', 'od/gpu_kernels/m1.cu', 'adapter/sensor_gpu.py', 'adapter/gpu_kernels/sensor.cu', 'tools/image_spots_gpu.py')     # the same with --gpu, in addition
GPU_TOGETHER = 40       # blocks per process and turn: each turn makes the earlier images of its cameras again
RESULT_SOURCES = ('od/m1.py', 'od/m2.py', 'od/m3.py', 'od/m4.py', 'od/m5.py', 'od/native.py', 'od/orbit.py', 'od/fit.py', 'od/data.py', 'od/ideal.py', 'od/detections.py', 'od/scoring.py',
                  'blocks/trajectory_reader.py', 'tools/run_od.py', 'tools/score_od.py', 'tools/score_image_chain.py')      # decide what is made of them
GPU_RESULT_SOURCES = ('od/gpu.py', 'od/fit_gpu.py', 'od/gpu_kernels/fit.cu', 'od/m4_gpu.py', 'od/gpu_kernels/m4.cu')     # the same with --gpu, in addition
file_hash = sha256_file


class PlanSettings(NamedTuple):
    every: int                      # frames of the world clock between images
    coverage: str                   # 'all' or 'events'
    seconds: tuple                  # first, end
    pad: int = 5                    # images before and after a pass
    target_free: tuple = (0, 0)     # stretches, seconds each
    seed: int = 5                   # of the choice of target-free stretches
    objects: tuple = ()             # only passes of these; empty: of all


def frame_plan(p, cameras, fps, ideal_folder=None, observers=None):
    """(images, 3): observer, frame, reason; sorted. Reads the ideal measurements only for coverage 'events'."""
    first, end = (round(s * fps) for s in p.seconds)
    grid = np.arange(-(-first // p.every) * p.every, end, p.every)
    chosen = np.arange(cameras) if observers is None else np.unique(observers)
    if p.coverage == 'all':
        return np.stack([np.repeat(chosen, len(grid)), np.tile(grid, len(chosen)), np.full(len(grid) * len(chosen), GRID)], 1)
    parts = []
    for path in run_od.ideal.measurement_files(ideal_folder):
        with np.load(path) as z:
            who = np.load(path.with_name(path.name.replace('l1-', 'truth-')))['instance_id'] if p.objects else np.zeros(len(z['frame'])); parts.append((z['observer'].astype(np.int64), z['frame'].astype(np.int64), np.isin(who, p.objects) if p.objects else who == 0))
    o, f, wanted = map(np.concatenate, zip(*parts))
    reason = np.full((cameras, len(grid)), -1); busy = np.zeros((cameras, len(grid)), bool); pad = p.pad * p.every
    for k in chosen:
        for seen, plan in ((np.unique(f[(o == k) & wanted]), True), (np.unique(f[o == k]), False)):
            if len(seen):
                i = np.searchsorted(seen, grid); near = np.minimum(np.abs(grid - seen[np.minimum(i, len(seen) - 1)]), np.abs(grid - seen[np.maximum(i - 1, 0)]))
                if plan:
                    reason[k, near <= pad] = AROUND_TARGET
                else:
                    busy[k] = near <= pad + p.every
    count, rng = p.target_free[0], np.random.default_rng(p.seed); length = max(1, round(p.target_free[1] * fps / p.every))
    for _ in range(1000 * count):
        if not count:
            break
        k, a = int(rng.choice(chosen)), int(rng.integers(0, len(grid) - length + 1))
        if not busy[k, a:a + length].any():
            reason[k, a:a + length] = TARGET_FREE; busy[k, max(0, a - 1):a + length + 1] = True; count -= 1
    if count:
        raise ValueError(f'no room for {count} more target-free stretches')
    k, a = np.nonzero(reason >= 0)
    return np.stack([k, grid[a], reason[k, a]], 1)


def without_pass(objects, window_s, fps, ideal_folder, observers=None):
    """Those of the objects that no chosen camera sees in the time window."""
    first, end = (round(s * fps) for s in window_s); seen = set()
    for path in run_od.ideal.measurement_files(ideal_folder):
        with np.load(path) as z, np.load(path.with_name(path.name.replace('l1-', 'truth-'))) as b:
            keep = (z['frame'] >= first) & (z['frame'] < end) & (np.isin(z['observer'], observers) if observers else True); seen |= set(np.unique(b['instance_id'][keep]).tolist())
    return sorted(set(objects) - seen)


def grid_start(window_s, every, fps):
    return -(-round(window_s[0] * fps) // every) * every


def with_memory(plan, start, every, fps):
    """The plan and the earlier images that by_both() needs for it."""
    extra = {(o, g) for o, f, _ in plan.tolist() for g in star_removal.remembered(f, start, every, fps)} - {(o, f) for o, f, _ in plan.tolist()}
    return np.concatenate([plan, np.array([(o, f, GRID) for o, f in sorted(extra)], np.int64).reshape(-1, 3)])


def moon_share(scenario, trajectory, plan, fps):
    """Share of the planned images with the Moon in or near the field (its surface is not drawn), and whether Earth ever is."""
    reader = run_od.ideal.TrajectoryReader(trajectory); cams = Cameras(scenario['observers']); n = len(scenario['objects']) + len(scenario['observers'])
    t, o = plan[:, 1] / fps, plan[:, 0]; me, _ = reader.sample(t, o + len(scenario['objects'])); moon, _ = reader.sample(t, np.full(len(t), n + 1)); reader.close()
    axis = cams.pose(t, o)[0][..., :, 2]; half = cams.half_diags[o]

    def off_axis(d):
        return np.arccos(np.clip((d * axis).sum(1) / np.linalg.norm(d, axis=1), -1, 1))
    earth = off_axis(-me) - np.arcsin((sensor_scene.EARTH_A + sensor_scene.ATMOSPHERE_M) / np.linalg.norm(me, axis=1)) < half
    return float((off_axis(moon - me) < half + 0.005).mean()), bool(earth.any())


def default_every(fps):
    """Star trackers run at up to 10 Hz: use every frame. A video camera at 30 Hz would cost 30 times as much as the 1 Hz it gets."""
    return 1 if fps <= 10 else round(fps)


def one_kind(scenario, observers):
    """The camera that all chosen observers have, and its images per second."""
    kinds = {}
    for k, x in enumerate(scenario['observers']):
        if observers is None or k in observers:
            kinds.setdefault(json.dumps(sensor_scene.kind_of(x['camera']), sort_keys=True), []).append(k)
    if len(kinds) != 1:
        raise ValueError('one run makes the images of one kind of camera; choose one group with --observers: ' + ' | '.join(' '.join(map(str, x)) for x in kinds.values()))
    first = next(iter(kinds.values()))[0]
    return scenario['observers'][first]['camera'], camera_rates(scenario)[first].item(), first


def settle(a):
    """Everything that defines the run, as JSON; the same for a run and its continuation."""
    world = a.world.resolve(); scenario = json.loads((world / 'scenario.json').read_text(encoding='utf-8')); score_m1_sensor.seed_of(world, a.release)
    camera, fps, _ = one_kind(scenario, a.observers); over = dict(sensor_model.profile_settings(camera), mesh_calibration=None)      # settings() below is complete, so the profile must be in it
    if a.sensor_config:
        over.update({k: v for k, v in json.loads(a.sensor_config.read_text(encoding='utf-8'))['sensor'].items() if k != 'enabled'}, mesh_calibration=None)
    if a.noise_seed is not None:
        over['noise_seed'] = a.noise_seed
    every = a.every or default_every(fps)
    if a.aperture:
        over['aperture_m'] = a.aperture
    sensors = {name: sensor_model.settings(dict(over, noise=name == 'noisy')) for name in a.noise}
    sensor = sensor_model.Sensor(camera, sensors[a.noise[0]]); limit = sensor.limiting_magnitude(1.0); stars, vmag = score_m1_sensor.stars_of(a, scenario, limit)
    plan = dict(every=every, coverage=a.coverage, window_s=[a.from_hour * 3600, a.to_hour * 3600], observers=a.observers)
    if a.coverage == 'events':
        plan.update(pad=a.pad, target_free=a.target_free, plan_seed=a.plan_seed)
        if a.objects:
            plan['objects'] = sorted(set(a.objects)); lost = without_pass(a.objects, plan['window_s'], fps, world / 'measurements/ideal', a.observers)
            if lost:
                raise ValueError(f'--objects: no pass in this time window for {lost}')
    told = len(image_spots.told_catalogue(stars, np.ones(len(vmag)), a.catalogue_error)[0])
    if not told:
        raise ValueError(f'M1 would be told no star at all ({len(vmag)} in the catalogue, share missing {a.catalogue_error[1]})')
    inputs = run_od.describe([world / 'scenario.json', world / 'native/trajectory.bin', *run_od.ideal.measurement_files(world / 'measurements/ideal'), *sorted((world / 'measurements/ideal').glob('truth-*.npz'))])
    settings = dict(world=world.name, fps=fps, camera={k: camera.get(k) for k in ('width', 'height', 'horizontal_fov_deg')}, aperture_m=sensor.aperture_m, exposure_s=sensor.exposure_s, frame_plan=plan, sensors=sensors, star_limit_mag=round(limit, 6), stars=len(vmag),
                    stars_sha256=hashlib.sha256(stars.tobytes() + vmag.tobytes()).hexdigest(), m1=m1.SENSOR_DEFAULTS, star_removal=dict(method=a.star_removal, catalogue_error=a.catalogue_error, stars_told=told), inputs=inputs,
                    sources={name: file_hash(ROOT / name) for name in SOURCES + (GPU_SOURCES if a.gpu else ())}, block=a.block, **(dict(images_made_on='gpu') if a.gpu else {}))      # other noise than a CPU run, so never mixed with one
    return world, scenario, stars, vmag, json.loads(json.dumps(settings))


def make_detections(a, world, scenario, stars, vmag, settings):
    p = settings['frame_plan']; n = len(scenario['observers'])
    if a.observers and not set(a.observers) <= set(range(n)):
        raise ValueError(f'the scenario has observers 0 to {n - 1}')
    _, fps, first = one_kind(scenario, a.observers)
    plan = frame_plan(PlanSettings(p['every'], p['coverage'], tuple(p['window_s']), a.pad, tuple(a.target_free), a.plan_seed, tuple(p.get('objects', ()))), n, fps, world / 'measurements/ideal', a.observers)
    if not len(plan):
        raise ValueError('no image to make in this time window')
    start, removal = grid_start(p['window_s'], p['every'], fps), settings['star_removal']; needed = with_memory(plan, start, p['every'], fps) if removal['method'] == 'both' and p['coverage'] == 'events' else plan
    moon, earth = moon_share(scenario, world / 'native/trajectory.bin', plan, fps); earth |= len(needed) > len(plan) and moon_share(scenario, world / 'native/trajectory.bin', needed[len(plan):], fps)[1]
    if earth:
        raise ValueError('Earth enters the field of a planned image; its surface needs a rendered run')
    blocks = [(a.output / 'parts' / f'{k // a.block:05d}.npz', plan[k:k + a.block]) for k in range(0, len(plan), a.block)]
    todo = [b for b in blocks if not b[0].is_file()]; done = len(blocks) - len(todo); t0 = time.perf_counter()
    print(f'{len(plan)} images' + (f' and {len(needed) - len(plan)} earlier ones for the star memory' if len(needed) > len(plan) else '') + (f', {done} of {len(blocks)} blocks from before' if done else '') + f'; M1 is told {removal["stars_told"]} of {settings["stars"]} stars', flush=True); stage = '影像與 M1'
    progress(stage, done, len(blocks))
    if todo:
        (a.output / 'parts').mkdir(exist_ok=True)
        work, together, workers = (image_spots.gpu_blocks, GPU_TOGETHER, min(a.workers, 2)) if a.gpu else (image_spots.blocks, TOGETHER, a.workers)     # a second process prepares while the card works for the first
        with ProcessPoolExecutor(workers, initializer=image_spots.setup, initargs=(world, scenario, stars, vmag, settings['sensors'], removal, start, p['every'], first)) as pool:
            jobs = [pool.submit(work, todo[k:k + together]) for k in range(0, len(todo), together)]
            for job in as_completed(jobs):
                try:
                    done += job.result()
                except BaseException:
                    pool.shutdown(cancel_futures=True)
                    raise
                progress(stage, done, len(blocks))
    parts = []
    for path, _ in blocks:
        with np.load(path) as z:
            parts.append({k: z[k] for k in z.files})
    images = np.concatenate([x['images'] for x in parts]); rate = fps / p['every']
    if not np.array_equal(images[:, :3], plan):
        raise ValueError('the parts do not belong to this plan')
    detections.save(a.output / 'truth-images.npz', truth=np.concatenate([x['truth'] for x in parts]), images=images, noises=np.array(a.noise))
    seconds = time.perf_counter() - t0
    for name in a.noise:
        s = np.concatenate([x[f'spots_{name}'] for x in parts]); (a.output / name).mkdir(exist_ok=True)
        meta = dict(rate_hz=rate, window_s=p['window_s'], images=len(plan), frame_plan=p, noise=name, aperture_m=settings['aperture_m'], noise_seed=settings['sensors'][name]['noise_seed'],
                    m1=settings['m1'], star_removal=removal, inputs=[x for x in settings['inputs'] if not x['file'].startswith(('l1-', 'truth-'))], provenance=git_state(ROOT.parent))
        path = a.output / name / 'detections.npz'
        if not path.is_file():
            detections.write(path, Measurements(s[:, 1] / fps, s[:, 0].astype(np.int64), s[:, 2:5], s[:, 5]), meta)
        path = a.output / name / 'fixed-lights.npz'
        if removal['method'] == 'both' and not path.is_file():
            x = np.concatenate([y[f'fixed_{name}'] for y in parts]); about = dict(schema=FIXED_SCHEMA, count=len(x), images=len(plan), rate_hz=rate, noise=name, used_for_orbits=False)
            detections.save(path, t=x[:, 1] / fps, observer=x[:, 0].astype(np.int64), u=x[:, 2:5], sigma=x[:, 5], pixel=x[:, 6:8], counts=x[:, 8], meta=np.array(json.dumps(about)))
    return dict(images=len(plan), moon_in_field=round(moon, 4), wall_s=round(seconds, 1), blocks_made=len(todo))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); assets = ROOT / '.setup-cache/environment-assets'
    ap.add_argument('--world', type=Path, required=True); ap.add_argument('--output', type=Path, required=True)
    ap.add_argument('--stars', type=Path, required=True, help='cache of apparent star directions; made from --hipparcos and --kernel when absent (needs jplephem)')
    ap.add_argument('--hipparcos', type=Path, default=assets / 'hipparcos.fits'); ap.add_argument('--kernel', type=Path, default=ROOT / 'environment-packages/hipparcos-starfield/de440s.bsp')
    ap.add_argument('--every', type=int, help='frames of the world clock between images; default: 1 up to 10 Hz, else one second'); ap.add_argument('--coverage', choices=['events', 'all'], default='events')
    ap.add_argument('--pad', type=int, default=5, help='images of stars around each pass'); ap.add_argument('--target-free', type=int, nargs=2, default=[40, 20], metavar=('COUNT', 'SECONDS'))
    ap.add_argument('--plan-seed', type=int, default=5); ap.add_argument('--observers', type=int, nargs='+'); ap.add_argument('--from-hour', type=float, default=0.0); ap.add_argument('--to-hour', type=float, default=2.0)
    ap.add_argument('--sensor-config', type=Path, help='run configuration with a `sensor` block'); ap.add_argument('--aperture', type=float, help='m; default: sensor block, then camera profile')
    ap.add_argument('--mag-limits', type=float, nargs='+', help='brightness subsets of the loss table; default: from the detector noise'); ap.add_argument('--noise', choices=['clean', 'noisy'], nargs='+', default=['clean', 'noisy'])
    ap.add_argument('--noise-seed', type=int, help='default: sensor block'); ap.add_argument('--workers', type=int, default=5); ap.add_argument('--block', type=int, default=100, help='images per resumable part')
    ap.add_argument('--gpu', action='store_true', help='make the images, search them and do the heavy parts of M3 and M4 on the graphics card: same light, same M1, other random numbers for the noise; at most two workers for the images')
    ap.add_argument('--config', type=Path, default=score_od.DEFAULT_CONFIG); ap.add_argument('--result', default='od', help='folder name of the orbits and scores'); ap.add_argument('--images-only', action='store_true', help='stop after M1')
    ap.add_argument('--star-removal', choices=['both', 'm1'], default='both', help='catalogue and earlier images, or the catalogue alone'); ap.add_argument('--objects', type=int, nargs='+', help='events: only passes of these objects')
    ap.add_argument('--catalogue-error', type=float, nargs=2, default=[0.0, 0.0], metavar=('MAG', 'SHARE'), help='what M1 is told: RMS magnitude error, share of stars missing (0.02 = 2 %%)')
    ap.add_argument('--release', type=Path, help='release record of the lab job; only for sealed seeds')
    a = ap.parse_args(argv); a.noise = sorted(set(a.noise))
    if (a.every or 1) < 1 or a.pad < 0 or a.block < 1 or a.workers < 1:
        ap.error('--every, --block and --workers must be at least 1')
    if not (all(map(math.isfinite, a.catalogue_error)) and a.catalogue_error[0] >= 0 and 0 <= a.catalogue_error[1] < 1):
        ap.error('--catalogue-error needs MAG of at least 0 and SHARE from 0 to below 1 (0.02 = 2 %)')
    if a.objects and a.coverage != 'events':
        ap.error('--objects needs --coverage events')
    try:
        if not a.images_only and 'fps' not in json.loads((a.world / 'scenario.json').read_text(encoding='utf-8')):
            raise ValueError('a world of different cameras: make the images of each kind with --observers and --images-only, then join them with tools/run_od.py --detections')
        if a.gpu:
            from od import gpu
            if a.star_removal != 'both':
                raise ValueError('--gpu knows only --star-removal both')
            print('graphics card: ' + json.dumps(gpu.describe()), flush=True)
        world, scenario, stars, vmag, settings = settle(a); path = a.output / 'chain.json'; a.output.mkdir(parents=True, exist_ok=True)
        if path.is_file():
            old = json.loads(path.read_text(encoding='utf-8'))['settings']; changed = sorted(k for k in set(old) | set(settings) if old.get(k) != settings.get(k))
            if changed:
                raise ValueError(f'{a.output} was started with other settings or programs: {", ".join(changed)}; choose a new folder')
        elif any(a.output.iterdir()):
            raise ValueError(f'{a.output} holds other files; choose a new folder')
        else:
            path.write_text(json.dumps(dict(schema=SCHEMA, provenance=git_state(ROOT.parent), settings=settings), ensure_ascii=False, indent=1), encoding='utf-8')
        if not a.images_only:       # before hours of images, not after them
            folder = world / 'measurements/ideal'
            scoring.check_world_record(scoring.Truth(folder, world / 'scenario.json', world / 'native/trajectory.bin'), folder, settings['frame_plan']['window_s'], json.loads(a.config.read_text(encoding='utf-8'))['min_sightings'])
        cost = make_detections(a, world, scenario, stars, vmag, settings)
        if cost['blocks_made'] or not (a.output / 'images-timing.json').is_file():
            (a.output / 'images-timing.json').write_text(json.dumps(dict(cost, workers=a.workers)), encoding='utf-8')
        if not a.images_only:
            files = ['--scenario', world / 'scenario.json', '--trajectory', world / 'native/trajectory.bin']
            for name in a.noise:
                out = a.output / name / a.result
                made = made_with(a, name); record = out / 'made-with.json'
                if out.is_dir():
                    refuse_stale(out, record, made)
                if not (out / 'losses.json').is_file():
                    if not (out / 'catalogue.json').is_file():
                        print(f'{name}: M2 to M5', flush=True)
                        spots = a.output / name / 'detections.npz'
                        if out.is_dir():
                            raise ValueError(f'{out} is incomplete; move it away (tools/trash.py) and start again')
                        _call(run_od, '--detections', spots, *files, '--workers', a.workers, '--output', out, *(['--gpu'] if a.gpu else []))
                        record.write_text(json.dumps(made, indent=1), encoding='utf-8')
                    _call(score_od, '--run', out, '--truth', world / 'measurements/ideal', *files, '--config', a.config)
                    score_image_chain.write(a.output, name, world, a.config, a.mag_limits, a.result)
                print('\n'.join('    ' + line for line in score_image_chain.report(json.loads((out / 'losses.json').read_text(encoding='utf-8')))), flush=True)
    except (ValueError, OSError, RuntimeError) as error:
        print(f'ERROR: {error}', file=sys.stderr)
        return 1
    print(f'Done: {a.output}', flush=True)
    return 0


def made_with(a, noise):
    """What decides a result, given the spots."""
    return dict(detections=file_hash(a.output / noise / 'detections.npz'), config=file_hash(a.config), mag_limits=a.mag_limits, **{name: file_hash(ROOT / name) for name in RESULT_SOURCES + (GPU_RESULT_SOURCES if a.gpu else ())})


def refuse_stale(out, record, made):
    old = json.loads(record.read_text(encoding='utf-8')) if record.is_file() else {}
    changed = [k for k in made if old.get(k) != made[k]]
    if changed:
        raise ValueError(f'{out} was made with other {", ".join(changed)}; the images are still valid: add --result <new name>')


def _call(tool, *args):
    """Run another tool in this process without its report; its progress and errors go to stderr as usual."""
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):
        code = tool.main([str(x) for x in args])
    if code:
        raise RuntimeError(f'{tool.__name__} failed, see above')


if __name__ == '__main__':
    raise SystemExit(main())
