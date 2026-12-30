"""v1 ideal measurement layer: trajectory.bin -> per-frame ideal angles + truth + image windows.

No Unreal, no images. Output (new directory, or resume an interrupted one):
  ideal/l1-HHHH.npz       observable columns only (measurement_id, frame, observer, ra/dec, u/v)
  ideal/truth-HHHH.npz    every in-image row with instance_id, range, phase, sunlit, occlusion, measurement_id (-1 = not visible)
  events.jsonl            per (camera, object) visible runs with +-pad frame windows (closed-run order, not globally sorted)
  checkpoint.json         state at the last checkpoint; used by --resume (written at t=0 and every checkpoint_seconds)
  manifest.json           blocks, simplifications, counts, timing
  progress.json           live progress for the monitor
Usage:
  python -B tools/run_ideal_measurements.py --scenario <scenario.json> --trajectory <trajectory.bin> --output <dir> [--duration 3600]
  python -B tools/run_ideal_measurements.py ... --output <same dir> --resume      # continue after a crash or stop
"""
import argparse, json, math, os, sys, time
from datetime import datetime, timezone
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blocks.base import Pipeline, realism_chain
from blocks.ideal_geometry import IdealGeometry, EventTracker, camera_rates, SIMPLIFICATIONS, visible
from blocks.trajectory_reader import TrajectoryReader
from adapter.provenance import progress
from adapter.scenario_summary import physical_summary

# Observable columns (what a deployed edge algorithm may read) vs truth columns, joined by measurement_id.
L1_TYPES = dict(measurement_id='<i8', frame='<i4', observer='<i2', ra_rad='<f8', dec_rad='<f8', u_px='<f4', v_px='<f4')
TRUTH_TYPES = dict(measurement_id='<i8', instance_id='<i4', range_m='<f4', range_rate_m_s='<f4', phase_rad='<f4',
                   phase_angle_rad='<f8', in_eclipse='?', sun_angle_rad='<f8', earth_limb_angle_rad='<f8',
                   angular_rate_rad_s='<f8', apparent_mag='<f8', size_m='<f8')


def atomic_json(path, data):
    pending = Path(str(path) + '.pending'); pending.write_text(json.dumps(data, indent=1), encoding='utf-8')
    for attempt in range(100):
        try:
            os.replace(pending, path); return
        except PermissionError:
            if attempt == 99: raise
            time.sleep(.05)


def run(scenario_path, trajectory_path, output, duration=None, batch_seconds=30, pad=5, realism=(), max_range_km=None,
        resume=False, checkpoint_seconds=3600):
    output = Path(output)
    ckpt_path, manifest_path, events_path = output/'checkpoint.json', output/'manifest.json', output/'events.jsonl'
    if manifest_path.exists() and json.loads(manifest_path.read_text(encoding='utf-8')).get('status') == 'completed':
        if resume:
            return json.loads(manifest_path.read_text(encoding='utf-8'))
        raise FileExistsError(f'{output} is a completed run; use a new directory')
    if output.exists() and not resume:
        raise FileExistsError(f'{output} exists; use a new directory or --resume')
    if resume and output.exists() and not ckpt_path.exists():
        raise FileNotFoundError(f'{output} has no checkpoint.json; cannot resume')
    resuming = resume and output.exists()
    s = json.loads(Path(scenario_path).read_text(encoding='utf-8'))
    reader = TrajectoryReader(trajectory_path)
    duration = reader.duration if duration is None else float(duration)
    if not (0 < duration <= reader.duration) or duration != int(duration) or batch_seconds <= 0 or checkpoint_seconds % batch_seconds:
        raise ValueError('duration must be whole seconds within the trajectory; checkpoint_seconds must be a multiple of batch_seconds')
    duration = int(duration)
    rates = camera_rates(s); total_frames = np.rint(duration*rates).astype(np.int64); equal = len(set(rates.tolist())) == 1
    if realism and not equal:
        raise ValueError('the realism blocks handle one image rate only')
    seed = s.get('seed', 0)
    config = dict(scenario=str(scenario_path), trajectory=str(trajectory_path), duration_s=duration, batch_seconds=batch_seconds,
                  checkpoint_seconds=checkpoint_seconds, pad=pad, realism=list(realism), max_range_km=max_range_km, seed=seed)
    geo = IdealGeometry(s, reader); chain = Pipeline(realism_chain(list(realism)))
    tracker = EventTracker(total_frames, pad)
    rng = np.random.default_rng(seed)
    started = time.monotonic()
    if resuming:
        ck = json.loads(ckpt_path.read_text(encoding='utf-8'))
        if ck['config'] != config:
            raise ValueError('resume settings differ from the original run; use a new directory')
        t0, next_id, counts = ck['t0'], ck['next_id'], ck['counts']
        events_total, resumes, start_utc, elapsed_before = ck['events'], ck['resumes'] + 1, ck['start_utc'], ck['wall_s']
        rng.bit_generator.state = ck['rng_state']; tracker.restore(ck['open_runs'])
        with events_path.open('r+b') as f:
            f.truncate(ck['events_bytes'])  # drop events written after the checkpoint; they are regenerated
    else:
        output.mkdir(parents=True); (output/'ideal').mkdir()
        events_path.write_text('', encoding='utf-8')
        t0, next_id, events_total, resumes, elapsed_before = 0, 0, 0, 0, 0.0
        counts = dict(in_image_rows=0, hidden_rows_not_stored=0, visible_rows=0, l1_rows=0, bytes=0, files=0)
        start_utc = datetime.now(timezone.utc).isoformat()
    buffers = []

    def flush(chunk):
        nonlocal buffers
        if buffers:
            rows = {k: np.concatenate([b[k] for b in buffers]) for k in buffers[0]}
            truth = {k: rows[k].astype(TRUTH_TYPES[k], copy=False) for k in TRUTH_TYPES}
            l1 = {k: rows[k].astype(L1_TYPES[k], copy=False) for k in L1_TYPES}
            l1 = chain.run(l1, dict(rng=rng, fps=rates[0].item()))
            for name, data in (('truth', truth), ('l1', l1)):
                path = output/'ideal'/f'{name}-{chunk:04d}.npz'; np.savez_compressed(path, **data); counts['bytes'] += path.stat().st_size
            counts['files'] += 2; counts['l1_rows'] += int(len(l1['frame']))
        buffers = []

    def checkpoint(t_now):
        nonlocal events_total
        (output/'world').mkdir(exist_ok=True)  # also covers runs started before these files existed
        if not (output/'launch.json').exists():
            atomic_json(output/'launch.json', dict(status='launched_not_completed', layer='v1 ideal measurement (no images)',
                                                   duration_s=duration, scenario=str(scenario_path), trajectory=str(trajectory_path)))
        flush((t_now - 1)//checkpoint_seconds)
        drained = tracker.drain()
        with events_path.open('a', encoding='utf-8') as f:
            for e in drained: f.write(json.dumps(e) + '\n')
        events_total += len(drained)
        wall = elapsed_before + time.monotonic() - started
        atomic_json(ckpt_path, dict(config=config, t0=t_now, next_id=next_id, counts=counts, rng_state=rng.bit_generator.state,
                                    open_runs=tracker.state(), events=events_total, events_bytes=events_path.stat().st_size,
                                    start_utc=start_utc, wall_s=wall, resumes=resumes))
        atomic_json(output/'progress.json', dict(status='running', simulated_s=t_now, total_s=duration, percent=100*t_now/duration,
                                                 wall_s=wall, sim_s_per_wall_s=t_now/wall if wall else None, resumes=resumes, **counts))
        atomic_json(output/'world'/'progress.json', dict(status='running', phase='v1 ideal measurement (no images)', elapsed_s=t_now,
                                                         total_s=duration, percent=100*t_now/duration, wall_s=wall, resumes=resumes))
        progress('理想層', t_now, duration)

    if not resuming:
        checkpoint(0)
    while t0 < duration:
        seconds = int(min(batch_seconds, duration - t0))
        rows = geo.evaluate(t0, seconds, total_frames)
        batch_end = np.rint((t0 + seconds)*rates).astype(np.int64)
        if rows is not None:
            vis = visible(rows, geo.cams)
            counts['in_image_rows'] += len(vis); counts['hidden_rows_not_stored'] += int((~vis).sum())
            if max_range_km is not None:
                vis &= rows['range_m'] <= max_range_km*1e3
            rows = {k: a[vis] for k, a in rows.items()}
            n = len(rows['frame']); rows['measurement_id'] = np.arange(next_id, next_id + n, dtype=np.int64); next_id += n
            counts['visible_rows'] += n
            buffers.append(rows)
            tracker.update(rows['frame'], rows['observer'], rows['instance_id'], batch_end)
        else:
            tracker.update(np.empty(0, np.int64), np.empty(0, np.int16), np.empty(0, np.int32), batch_end)
        t0 += seconds
        if t0 % checkpoint_seconds == 0 or t0 >= duration:
            checkpoint(t0)
    remaining = tracker.finish()
    with events_path.open('a', encoding='utf-8') as f:
        for e in remaining: f.write(json.dumps(e) + '\n')
    events_total += len(remaining)
    wall = elapsed_before + time.monotonic() - started
    phys = physical_summary(s)
    manifest = dict(status='completed', layer='v1 ideal measurement (no images)', start_utc=start_utc, end_utc=datetime.now(timezone.utc).isoformat(),
                    scenario=str(scenario_path), trajectory=str(trajectory_path), duration_s=duration,
                    **(dict(fps=rates[0].item(), total_frames=total_frames[0].item()) if equal else dict(camera_fps=rates.tolist(), camera_total_frames=total_frames.tolist())),
                    observers=geo.M, objects=geo.N, wall_s=wall, sim_s_per_wall_s=duration/wall,
                    camera_profile=phys['camera_profile'], target_physical=phys['target_physical'],
                    blocks=[dict(name=geo.name, version=geo.version, produces=geo.produces)] + chain.describe(),
                    realism_chain=list(realism), event_pad_frames=pad, event_merge_gap_frames=2*pad, events=events_total,
                    events_order='closed-run order, written in checkpoint batches (not globally sorted)',
                    visibility_rule='in image (centre) and sunlit and not behind Earth' + (' and within limiting_mag and sun_exclusion_deg of the camera' if geo.cams.limited else ''), simplifications=SIMPLIFICATIONS,
                    observer_navigation=dict(believed_state='truth (v1); read from the trajectory', realism_hook='nav_error block will write believed-state offsets; truth stays in trajectory.bin'),
                    max_range_km=max_range_km, stored='visible rows only (see visibility_rule, within max_range_km if set); hidden rows counted, not stored',
                    data_boundary='l1-*.npz has no instance_id; truth-*.npz links measurement_id to instance_id',
                    checkpoint_seconds=checkpoint_seconds, resumes=resumes, **counts)
    if geo.earth_albedo is not None:
        manifest['photometry'] = dict(earthshine=True, earth_albedo=geo.earth_albedo)
    atomic_json(manifest_path, manifest)
    atomic_json(output/'progress.json', dict(status='completed', simulated_s=duration, total_s=duration, percent=100, wall_s=wall, resumes=resumes))
    atomic_json(output/'world'/'progress.json', dict(status='completed', phase='v1 ideal measurement (no images)', elapsed_s=duration,
                                                     total_s=duration, percent=100, wall_s=wall, resumes=resumes))
    reader.close()
    return manifest


def main():
    a = argparse.ArgumentParser()
    a.add_argument('--scenario', required=True, type=Path); a.add_argument('--trajectory', required=True, type=Path)
    a.add_argument('--output', required=True, type=Path); a.add_argument('--duration', type=float)
    a.add_argument('--batch-seconds', type=int, default=30); a.add_argument('--pad', type=int, default=5)
    a.add_argument('--max-range-km', type=float)
    a.add_argument('--checkpoint-seconds', type=int, default=3600); a.add_argument('--resume', action='store_true')
    a = a.parse_args()
    print(json.dumps(run(a.scenario, a.trajectory, a.output, a.duration, a.batch_seconds, a.pad, max_range_km=a.max_range_km,
                         resume=a.resume, checkpoint_seconds=a.checkpoint_seconds), indent=1))


if __name__ == '__main__':
    main()
