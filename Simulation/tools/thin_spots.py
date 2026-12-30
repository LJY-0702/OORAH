"""The spots of every n-th image, out of the spots of every image: accuracy against image rate from one set of images (03, 影像要多密).

    python -B Simulation/tools/thin_spots.py --detections <run_image_chain.py output of --every 1>/clean/detections.npz --every 2 --output <new file.npz>

Then run_od.py --detections and score_od.py. Exact for an image that both runs make: the earlier images M1 compares with are one second apart, whatever the
rate (star_removal.remembered), so n must divide the images of one second; others are refused. A real sparse run also makes more images of stars before
and after each pass (--pad counts images), which hold no target.
"""
import argparse
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # embedded Python ignores the script folder
from adapter.provenance import git_state, sha256_file  # noqa: E402
from od import detections  # noqa: E402
from od.data import Measurements  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--detections', type=Path, required=True); ap.add_argument('--every', type=int, required=True); ap.add_argument('--output', type=Path, required=True, help='must not exist')
    a = ap.parse_args(argv)
    try:
        if a.output.exists():
            raise ValueError(f'{a.output} exists; choose a new file')
        z, meta = detections.read(a.detections); fps = meta['rate_hz']; plan = meta['frame_plan']
        if plan['every'] != 1 or fps != round(fps) or a.every < 1 or round(fps) % a.every:
            raise ValueError(f'needs spots of every image, and --every must divide the {fps:g} images of one second')
        frame = np.rint(z.t * fps).astype(np.int64); keep = frame % a.every == 0
        meta = dict({k: v for k, v in meta.items() if k != 'images'}, rate_hz=fps / a.every, frame_plan=dict(plan, every=a.every), thinned=dict(sha256=sha256_file(a.detections), provenance=meta['provenance']), provenance=git_state(ROOT.parent))
        a.output.parent.mkdir(parents=True, exist_ok=True); detections.write(a.output, Measurements(z.t[keep], z.observer[keep], z.u[keep], z.sigma[keep]), meta)
    except (OSError, ValueError, KeyError) as error:
        print(f'ERROR: {error}', file=sys.stderr)
        return 1
    print(f'{keep.sum()} of {len(keep)} spots: {a.output}', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
