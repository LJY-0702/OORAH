"""Stores the images of the phone's cameras, so that the phone can run M1 itself (V2-07).

    python -B Simulation/tools/make_phone_images.py --chain <output of run_image_chain.py> --world <the same world> --stars <the same cache>
        --observers 7 [12] [--noise clean]

Makes the images again that the chain gave to M1, with the same settings, and writes them next to its detections.npz:
  <chain>/<noise>/phone-7-12/images.bin   the messages of stage/phone_data.py, sent to the phone as they are
  <chain>/<noise>/phone-7-12/known.npz    what M1 knows beside the images: optics, star catalogue; and which detections.npz belongs to it
run_stage.py --detections <chain>/<noise>/detections.npz --phone-observers 7 12 then sends images; without the folder it sends spots.
known.npz comes last: without it the images do not count, and the same command makes them again after an interruption.
The laptop still computes the same share from detections.npz, so the phone is checked against a separate M1.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # embedded Python ignores the script folder
import numpy as np

from adapter.provenance import progress, sha256_file
from od import detections, star_removal
from od.data import pass_gap_frames
from stage import phone_data
from stage.world import IMAGES_SCHEMA, images_folder
from tools import image_spots, run_image_chain as chain, score_m1_sensor

STAGE = '手機影像'


def plan_of(settings, scenario, world):
    p = settings['frame_plan']
    plan = chain.PlanSettings(p['every'], p['coverage'], tuple(p['window_s']), p.get('pad', 5), tuple(p.get('target_free', (0, 0))), p.get('plan_seed', 5), tuple(p.get('objects', ())))
    return chain.frame_plan(plan, len(scenario['observers']), settings['fps'], world / 'measurements/ideal', p['observers'])


def images_of(observer, frames, start, every, fps):
    """(frame, search, remember, forget_before) in the order M1 needs them: as image_spots.Memory, for a camera that never stopped."""
    last = -1
    for frame in frames:
        wanted = star_removal.remembered(frame, start, every, fps)
        oldest = (wanted[0] - 0.5) / fps if wanted else frame / fps
        for f in wanted:
            if f > last:
                yield f, False, True, oldest
                last = f
        keep = frame in star_removal.remembered(frame + 1, start, every, fps)
        yield frame, True, keep, oldest
        if keep:
            last = frame


def make(a):
    settings = json.loads((a.chain / 'chain.json').read_text(encoding='utf-8'))['settings']
    scenario = json.loads((a.world / 'scenario.json').read_text(encoding='utf-8'))
    score_m1_sensor.seed_of(a.world, a.release)
    changed = [name for name, value in settings['sources'].items() if sha256_file(ROOT / name) != value]
    recorded = {x['file']: x['sha256'] for x in settings['inputs']}
    changed += [name for name in ('scenario.json', 'native/trajectory.bin') if recorded[Path(name).name] != sha256_file(a.world / name)]
    with np.load(a.stars) as z:
        near = z['vmag'] <= settings['star_limit_mag']
        stars, vmag = z['direction'][near], z['vmag'][near]
    if hashlib.sha256(stars.tobytes() + vmag.tobytes()).hexdigest() != settings['stars_sha256']:
        changed.append(a.stars.name)
    if changed:
        raise ValueError(f'the chain was run with other {", ".join(changed)}; run it again')
    if settings['star_removal']['method'] != 'both':
        raise ValueError('the phone removes stars by catalogue and earlier images; this chain used the catalogue alone')
    source = a.chain / a.noise / 'detections.npz'
    chosen, every, fps = sorted(set(a.observers)), settings['frame_plan']['every'], settings['fps']
    plan = plan_of(settings, scenario, a.world)
    if not set(chosen) <= set(plan[:, 0].tolist()):
        raise ValueError(f'the chain has no images of observers {sorted(set(chosen) - set(plan[:, 0].tolist()))}')
    start = chain.grid_start(settings['frame_plan']['window_s'], every, fps)
    image_spots.setup(a.world, scenario, stars, vmag, {a.noise: settings['sensors'][a.noise]}, settings['star_removal'], start, every, chosen[0])
    scene = image_spots._WORK['scenes'][a.noise]
    q, (directions, counts) = scene.sensor, image_spots._WORK['told'][a.noise]
    folder = source.parent / images_folder(chosen)
    folder.mkdir(exist_ok=True)
    (folder / 'known.npz').unlink(missing_ok=True)      # of an earlier run; the old images no longer count
    part = folder / 'images.bin.tmp'
    todo = [(k, x) for k, o in enumerate(chosen) for x in images_of(o, plan[plan[:, 0] == o, 1].tolist(), start, every, fps)]
    summed, event, before = hashlib.sha256(), -1, None
    with part.open('wb') as f:
        for done, (k, (frame, search, remember, oldest)) in enumerate(todo):
            if before is None or before[0] != k or frame - before[1] > pass_gap_frames(fps):
                event += 1
            before = k, frame
            light, _ = image_spots.compose(scene, chosen[k], frame)
            attitude, bodies = score_m1_sensor.bodies_at(scene, chosen[k], frame)
            image = q.counts(q.expose(light, (chosen[k], frame)))
            message, payload = phone_data.image_message(phone_data.Image(k, frame / fps, oldest, search, remember, attitude, np.array(bodies), image), event)
            f.write(message)
            summed.update(payload)
            if done % 20 == 0:
                progress(STAGE, done, len(todo))
        size = f.tell()
    os.replace(part, folder / 'images.bin')
    scene.reader.close()
    optics = [q.width, q.height, *image_spots._WORK['optics'][a.noise]]
    meta = dict(schema=IMAGES_SCHEMA, observers=chosen, detections_sha256=sha256_file(source), bytes=size, images=dict(count=len(todo), events=event + 1, sha256=summed.hexdigest()))
    detections.save(folder / 'known.npz', optics=np.tile(np.array(optics, float), (len(chosen), 1)), star_direction=directions, star_counts=np.tile(counts, (len(chosen), 1)),
                    meta=np.array(json.dumps(meta)))        # its presence means complete
    progress(STAGE, len(todo), len(todo))
    print(f'{len(todo)} images in {event + 1} events, {size / 1e6:.0f} MB: {folder}', flush=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--chain', type=Path, required=True)
    ap.add_argument('--world', type=Path, required=True)
    ap.add_argument('--stars', type=Path, required=True)
    ap.add_argument('--observers', type=int, nargs='+', required=True, help='the cameras the phone will compute, all of one kind')
    ap.add_argument('--noise', choices=['clean', 'noisy'], default='clean')
    ap.add_argument('--release', type=Path, help='release record of the lab job; only for sealed seeds')
    try:
        make(ap.parse_args(argv))
    except (ValueError, OSError, KeyError) as error:
        print(f'ERROR: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
