"""Project long-duration storage footprint from a rendered run and ideal layer."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import math
import os
from pathlib import Path
import shutil
import sys
from typing import Any

_SIM_ROOT = Path(__file__).resolve().parents[1]
if str(_SIM_ROOT) not in sys.path:
    sys.path.insert(0, str(_SIM_ROOT))

from adapter.trajectory import build
from tools.run_ideal_measurements import run as run_ideal
from adapter.measurements import read_measurements


def project(
    run_dir: str | Path,
    scenario_path: str | Path,
    hours: float = 3.0,
    work_dir: str | Path | None = None,
) -> dict[str, Any]:
    run_path = Path(run_dir).resolve()
    scenario_path = Path(scenario_path).resolve()
    if not run_path.exists():
        raise FileNotFoundError(f"Run directory does not exist: {run_path}")
    if not scenario_path.exists():
        raise FileNotFoundError(f"Scenario path does not exist: {scenario_path}")

    cap_manifest_path = run_path / 'capture' / 'manifest.json'
    if not cap_manifest_path.exists():
        raise FileNotFoundError(f"Missing capture/manifest.json in run: {run_path}")
    cap_manifest = json.loads(cap_manifest_path.read_text(encoding='utf-8'))
    events = cap_manifest.get('events', [])

    m1_bytes = 0
    m1_frames = 0
    full_bytes = 0
    full_frames = 0

    for ev in events:
        ev_dir = Path(ev['directory'])
        if not ev_dir.is_absolute():
            ev_dir = run_path / ev_dir
        if not ev_dir.exists():
            continue
        files = [f for f in ev_dir.rglob('*') if f.is_file()]
        ev_size = sum(f.stat().st_size for f in files)
        frames_count = len(ev.get('frames', []))
        # M1 子集保留的檔案（rgb/、instance/、labels.jsonl、manifest.json）在每種事件裡都有，
        # 所以每個事件都拿來量 M1 每幀位元組；小批次的事件可能全是完整事件（前 min_full_events 個）
        m1_bytes += sum(f.stat().st_size for f in files
                        if f.relative_to(ev_dir).parts[0] in ('rgb', 'instance', 'labels.jsonl', 'manifest.json'))
        m1_frames += frames_count
        if ev.get('storage', 'full') != 'm1_subset':
            full_bytes += ev_size
            full_frames += frames_count

    bytes_per_m1_frame = (m1_bytes / m1_frames) if m1_frames > 0 else 0.0

    assumptions = [
        "bytes_per_m1_frame measured from the M1-kept files (rgb/, instance/, labels.jsonl, manifest.json) of every event in run_dir",
        "ideal_event_frames sums (window_end_frame - window_start_frame + 1) for each (observer, target) pair independently, which is conservative compared to one folder per camera",
        "f = max(full_event_fraction, min_full_events / ideal_events) ensures at least min_full_events are counted as full",
        "measurement rows estimated from ideal visible_rows (or ideal_event_frames if absent)",
    ]

    if full_frames > 0:
        bytes_per_full_frame = full_bytes / full_frames
        effective_full_bytes = bytes_per_full_frame
    else:
        bytes_per_full_frame = None
        effective_full_bytes = bytes_per_m1_frame
        assumptions.append("No full events found in run_dir; substituted bytes_per_m1_frame for bytes_per_full_frame in projection calculation")

    meas_dir = run_path / 'capture' / 'measurements'
    meas_bytes = sum(f.stat().st_size for f in meas_dir.glob('*') if f.is_file())
    meas_table = read_measurements(meas_dir)
    meas_rows = len(meas_table['frame'])
    measurement_bytes_per_row = (meas_bytes / meas_rows) if meas_rows > 0 else 0.0

    if work_dir is None:
        ts = datetime.now().strftime("%Y%m%dT%H%M%S")
        work_path = _SIM_ROOT / 'outputs' / f'project-storage-{ts}'
    else:
        work_path = Path(work_dir).resolve()
    work_path.mkdir(parents=True, exist_ok=True)

    native_dir = work_path / 'native'
    duration_s = int(round(hours * 3600.0))
    build(scenario_path, native_dir, duration_s)
    traj_bin = native_dir / 'trajectory.bin'

    ideal_dir = work_path / 'ideal'
    if ideal_dir.exists():
        shutil.rmtree(ideal_dir)
    run_ideal(str(scenario_path), str(traj_bin), str(ideal_dir), duration=duration_s)

    events_file = ideal_dir / 'events.jsonl'
    ideal_events = 0
    ideal_event_frames = 0
    if events_file.exists():
        for line in events_file.read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if not line:
                continue
            ev_data = json.loads(line)
            ideal_events += 1
            w_start = int(ev_data['window_start_frame'])
            w_end = int(ev_data['window_end_frame'])
            ideal_event_frames += (w_end - w_start + 1)

    ideal_manifest = json.loads((ideal_dir / 'manifest.json').read_text(encoding='utf-8'))
    visible_rows = ideal_manifest.get('visible_rows')
    if visible_rows is not None:
        estimated_rows = int(visible_rows)
    else:
        estimated_rows = ideal_event_frames

    run_manifest_path = run_path / 'manifest.json'
    cfg_storage = None
    if run_manifest_path.exists():
        try:
            run_man = json.loads(run_manifest_path.read_text(encoding='utf-8'))
            cfg_storage = run_man.get('run_config', {}).get('storage') or run_man.get('storage')
        except Exception:
            pass
    if cfg_storage is None:
        cfg_storage = cap_manifest.get('storage', {})

    full_event_fraction = float(cfg_storage.get('full_event_fraction', 0.02))
    min_full_events = int(cfg_storage.get('min_full_events', 3))

    if ideal_events > 0:
        f = max(full_event_fraction, min_full_events / ideal_events)
    else:
        f = full_event_fraction
    f = min(1.0, f)

    projected_bytes = ideal_event_frames * ((1.0 - f) * bytes_per_m1_frame + f * effective_full_bytes) + estimated_rows * measurement_bytes_per_row
    projected_gb = projected_bytes / (1024.0 ** 3)

    return {
        "bytes_per_m1_frame": float(bytes_per_m1_frame),
        "bytes_per_full_frame": float(bytes_per_full_frame) if bytes_per_full_frame is not None else None,
        "measurement_bytes_per_row": float(measurement_bytes_per_row),
        "ideal_events": int(ideal_events),
        "ideal_event_frames": int(ideal_event_frames),
        "full_event_fraction": float(f),
        "projected_bytes": float(projected_bytes),
        "projected_gb": float(projected_gb),
        "assumptions": assumptions,
    }


def main():
    parser = argparse.ArgumentParser(description="Project storage footprint based on small-batch run and ideal layer.")
    parser.add_argument('--run', type=Path, required=True, help="Rendered small-batch run directory")
    parser.add_argument('--scenario', type=Path, required=True, help="Scenario JSON path")
    parser.add_argument('--hours', type=float, default=3.0, help="Simulation duration in hours")
    parser.add_argument('--work-dir', type=Path, default=None, help="Working directory for trajectory and ideal layer")
    args = parser.parse_args()

    result = project(args.run, args.scenario, hours=args.hours, work_dir=args.work_dir)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()
