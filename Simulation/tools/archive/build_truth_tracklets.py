"""O3: truth tracklets from an ideal measurement run (labels for M2, input for M3).

A tracklet = consecutive visible frames of one object in one camera
(any missing frame splits it), kept only if it has >= --min-frames frames.
Output in <run>/tracklets/:
  tracklets.npz        observable: tracklet_id, observer, start_frame, end_frame, frames
  tracklet_truth.npz   tracklet_id -> instance_id
  membership.npz       measurement_id -> tracklet_id (-1 = shorter than min, not a tracklet)
Processed one observer at a time to bound memory.
Usage: python -B tools/build_truth_tracklets.py --run <ideal run dir> [--min-frames 10]
"""
import argparse, json, sys
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.run_ideal_measurements import atomic_json


def build(run, min_frames=10):
    run = Path(run); manifest = json.loads((run/'manifest.json').read_text(encoding='utf-8'))
    if manifest.get('status') != 'completed':
        raise ValueError('Ideal measurement run is not completed')
    out = run/'tracklets'
    if out.exists():
        raise FileExistsError(f'{out} exists')
    out.mkdir()
    cols = ('frame', 'observer', 'instance_id', 'measurement_id')
    data = {k: [] for k in cols}
    for l1_path in sorted((run/'ideal').glob('l1-*.npz')):
        with np.load(l1_path) as l1, np.load(l1_path.with_name(l1_path.name.replace('l1-', 'truth-'))) as truth:
            order = np.argsort(truth['measurement_id']); tm = truth['measurement_id'][order]
            pos = np.searchsorted(tm, l1['measurement_id'])
            if np.any(pos >= len(tm)) or np.any(tm[np.minimum(pos, len(tm) - 1)] != l1['measurement_id']):
                raise ValueError(f'{l1_path.name}: measurement without truth (realism false alarms need their own label)')
            data['frame'].append(l1['frame']); data['observer'].append(l1['observer'])
            data['measurement_id'].append(l1['measurement_id']); data['instance_id'].append(truth['instance_id'][order][pos])
    data = {k: np.concatenate(v) if v else np.empty(0, np.int64) for k, v in data.items()}
    rows = dict(tracklet_id=[], observer=[], start_frame=[], end_frame=[], frames=[], instance_id=[])
    member_mid, member_tid = [], []
    next_id = 0
    for obs in np.unique(data['observer']):
        sel = data['observer'] == obs
        f, i, mid = data['frame'][sel], data['instance_id'][sel], data['measurement_id'][sel]
        order = np.lexsort((f, i)); f, i, mid = f[order], i[order], mid[order]
        cut = np.r_[True, (i[1:] != i[:-1]) | (f[1:] - f[:-1] != 1)]
        starts = np.flatnonzero(cut); ends = np.r_[starts[1:], len(f)]
        for a, b in zip(starts, ends):
            n = b - a
            tid = -1
            if n >= min_frames:
                tid = next_id; next_id += 1
                rows['tracklet_id'].append(tid); rows['observer'].append(int(obs)); rows['start_frame'].append(int(f[a]))
                rows['end_frame'].append(int(f[b-1])); rows['frames'].append(int(n)); rows['instance_id'].append(int(i[a]))
            member_mid.append(mid[a:b]); member_tid.append(np.full(n, tid, dtype=np.int64))
    arr = {k: np.asarray(v, dtype=np.int64) for k, v in rows.items()}
    np.savez(out/'tracklets.npz', **{k: arr[k] for k in ('tracklet_id', 'observer', 'start_frame', 'end_frame', 'frames')})
    np.savez(out/'tracklet_truth.npz', tracklet_id=arr['tracklet_id'], instance_id=arr['instance_id'])
    np.savez(out/'membership.npz', measurement_id=np.concatenate(member_mid) if member_mid else np.empty(0, np.int64),
             tracklet_id=np.concatenate(member_tid) if member_tid else np.empty(0, np.int64))
    report = dict(status='completed', min_frames=min_frames, tracklets=int(next_id),
                  visible_measurements=int(len(data['frame'])), in_tracklets=int(sum(arr['frames'])) if next_id else 0,
                  rule='consecutive visible frames of one object in one camera; any missing frame splits')
    atomic_json(out/'manifest.json', report)
    return report


if __name__ == '__main__':
    a = argparse.ArgumentParser(); a.add_argument('--run', required=True, type=Path); a.add_argument('--min-frames', type=int, default=10)
    a = a.parse_args(); print(json.dumps(build(a.run, a.min_frames), indent=1))
