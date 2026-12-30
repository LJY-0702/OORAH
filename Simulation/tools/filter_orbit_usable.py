"""Keep only events usable for orbit prediction (>= N lit frames with mask pixels); delete the rest. Idempotent.
Usage: python -I tools/filter_orbit_usable.py <run dir> [--min-frames 2] [--dry-run]"""
import argparse
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapter.measurements import read_measurements, drop_event_rows


def compute_event_usability(table, events, min_frames=2, min_visible_pixels=1):
    out = []
    names = list(table.get('observers', []))
    obs = table.get('observer')
    pixels = table.get('pixels')
    brightness = table.get('brightness')
    frame = table.get('frame')
    for e in events:
        if e['observer_id'] not in names or obs is None:
            out.append(dict(lit_frames=0, usable=False))
            continue
        oi = names.index(e['observer_id'])
        sel = (
            (obs == oi) &
            (frame >= e['first_frame']) &
            (frame <= e['last_frame']) &
            (pixels >= min_visible_pixels) &
            (brightness > 0)
        )
        n = len(set(frame[sel].tolist()))
        out.append(dict(lit_frames=n, usable=(n >= min_frames)))
    return out


def apply(run, min_frames=2, dry=False, min_visible_pixels=1):
    run = Path(run)
    cap = json.loads((run / 'capture/manifest.json').read_text(encoding='utf-8'))
    table = read_measurements(run / 'capture/measurements')
    evs = []
    for e in cap.get('events', []):
        f_first = e['frames'][0]['world_frame_index'] if e.get('frames') else e.get('first_visible_world_frame', 0)
        f_last = e['frames'][-1]['world_frame_index'] if e.get('frames') else e.get('last_visible_world_frame', 0)
        evs.append(dict(e, first_frame=f_first, last_frame=f_last))
    use = compute_event_usability(table, evs, min_frames, min_visible_pixels)
    keep, rej = [], []
    for e, u in zip(evs, use):
        (keep if u['usable'] else rej).append(dict(e, lit_frames=u['lit_frames']))
    summary = dict(
        min_lit_frames=min_frames,
        min_visible_pixels=min_visible_pixels,
        kept=len(keep),
        rejected=len(rej),
        rule='keep event if >= min_lit_frames frames have target mask pixels and brightness>0 (1 px targets allowed)',
    )
    if dry:
        return summary
    freed = 0
    for e in rej:
        d = Path(e['directory'])
        if d.exists():
            freed += sum(f.stat().st_size for f in d.rglob('*') if f.is_file())
            shutil.rmtree(d)
    rows = drop_event_rows(
        run / 'capture/measurements',
        [dict(e, first_frame=e['first_frame'], last_frame=e['last_frame']) for e in rej],
    ) if rej else 0
    cap['events'] = [{k: v for k, v in e.items() if k not in ('lit_frames', 'first_frame', 'last_frame')} for e in keep]
    rej_entries = []
    for e in rej:
        entry = dict(
            observer_id=e['observer_id'],
            first_frame=e['first_frame'],
            last_frame=e['last_frame'],
            lit_frames=e['lit_frames'],
        )
        if 'first_visible_world_frame' in e:
            entry['first_visible_world_frame'] = e['first_visible_world_frame']
        rej_entries.append(entry)
    cap['orbit_usable_filter'] = dict(
        summary,
        rejected_events=rej_entries,
        bytes_freed=freed,
        rows_dropped=rows,
    )
    (run / 'capture/manifest.json').write_text(json.dumps(cap, indent=1), encoding='utf-8')
    return cap['orbit_usable_filter']


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('run')
    p.add_argument('--min-frames', type=int, default=2)
    p.add_argument('--min-pixels', '--min-visible-pixels', dest='min_visible_pixels', type=int, default=1)
    p.add_argument('--dry-run', action='store_true')
    a = p.parse_args()
    r = apply(a.run, a.min_frames, a.dry_run, a.min_visible_pixels)
    r.pop('rejected_events', None)
    print(json.dumps(r))
