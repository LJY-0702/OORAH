"""The files the stage needs for the show world, with their sizes. Called by the lab job show-world.

    python -B Simulation/tools/prepare_show.py --world <world> --chain <run_image_chain.py output> --noise clean --stars <star cache> --output <new folder> [--release <record>]

1. Chooses the phone's camera with the rule of run_stage.py (ImageWorld.busiest: among the cameras with most spots the one with most sightings of 3 to
   60 s); it looks at the spots, never at the truth or a score.
2. Makes its images (make_phone_images.py), next to the spots of the chain.
3. Copies the star cache, because another computer needs the same one, and writes show.json: seed, camera, images per plan step (`every`), number of images of the phone, seconds to wait for it, number of eligible objects, and size and SHA-256 of every file.
"""
import argparse
import json
import math
from pathlib import Path
import shutil
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # embedded Python ignores the script folder
from adapter.provenance import git_state, sha256_file  # noqa: E402
from stage.world import ImageWorld, images_folder  # noqa: E402
from tools import make_phone_images  # noqa: E402

SCHEMA = 'bastion.show-files/1'
IMAGE_S = .0495     # M1 on the phone, one noisy image: Redmi, docs/validation/phone-redmi-practice.json (#116). The S24+ is not measured; its number replaces this one


def deadline(images):
    """Seconds until the laptop takes over: a minute, and twice what M1 needs for these images."""
    return 60 + math.ceil(2 * IMAGE_S * images)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--world', type=Path, required=True); ap.add_argument('--chain', type=Path, required=True); ap.add_argument('--noise', choices=['clean', 'noisy'], required=True)
    ap.add_argument('--stars', type=Path, required=True); ap.add_argument('--output', type=Path, required=True, help='must not exist'); ap.add_argument('--release', type=Path, help='release record of the lab job; only for sealed seeds')
    a = ap.parse_args(argv); spots = a.chain / a.noise / 'detections.npz'
    try:
        camera = ImageWorld(a.world, spots).busiest()
        if code := make_phone_images.main(['--chain', str(a.chain), '--world', str(a.world), '--stars', str(a.stars), '--observers', str(camera), '--noise', a.noise, *(['--release', str(a.release)] if a.release else [])]):
            return code
        with np.load(spots.parent / images_folder([camera]) / 'known.npz') as x:
            images = json.loads(str(x['meta']))['images']['count']
        a.output.mkdir(parents=True); stars = a.output / 'stars.npz'; shutil.copyfile(a.stars, stars)
        record = a.world / 'designed-world.json'; eligible = sum(x.get('role') == 'eligible' for x in json.loads(record.read_text(encoding='utf-8'))['objects']) if record.is_file() else None
        groups = dict(world=sorted(p for p in a.world.rglob('*') if p.is_file()), spots=[a.chain / 'chain.json', spots], phone=sorted((spots.parent / images_folder([camera])).iterdir()), stars=[stars])
        files = {name: [dict(file=p.as_posix() if not p.is_relative_to(a.output.parent) else p.relative_to(a.output.parent).as_posix(), bytes=p.stat().st_size, sha256=sha256_file(p)) for p in paths] for name, paths in groups.items()}
        (a.output / 'show.json').write_text(json.dumps(dict(schema=SCHEMA, provenance=git_state(ROOT.parent), noise=a.noise, seed=json.loads((a.world / 'scenario.json').read_text(encoding='utf-8')).get('seed'), every=json.loads((a.chain / 'chain.json').read_text(encoding='utf-8'))['settings']['frame_plan']['every'], phone_images=images, phone_deadline_s=deadline(images),
            phone_observers=[camera], eligible=eligible, files=files), ensure_ascii=False, indent=1) + '\n', encoding='utf-8', newline='\n')
    except (OSError, ValueError, KeyError) as error:
        print(f'ERROR: {error}', file=sys.stderr)
        return 1
    print(f'Phone: observer {camera} (from 0), {images} images, deadline {deadline(images)} s. ' + ', '.join(f'{name} {sum(x["bytes"] for x in v) / 1e6:.1f} MB' for name, v in files.items()), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
