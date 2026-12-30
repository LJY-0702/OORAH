"""Benchmark PacketConsumer throughput by replaying packet fixtures."""
from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import shutil
import sys
import time
from typing import Any

_SIM_ROOT = Path(__file__).resolve().parents[1]
if str(_SIM_ROOT) not in sys.path:
    sys.path.insert(0, str(_SIM_ROOT))

from adapter.autonomous_world import PacketConsumer
from adapter.fsutil import link_or_copy


def replay(
    fixture_dir: str | Path,
    out_dir: str | Path,
    workers: int | None,
    storage: dict[str, Any] | None = None,
    png_level: int = 1,
) -> dict[str, Any]:
    fixture_dir = Path(fixture_dir).resolve()
    out_dir = Path(out_dir).resolve()
    if out_dir.exists():
        raise FileExistsError(f"Output directory already exists: {out_dir}")

    out_dir.mkdir(parents=True, exist_ok=False)
    (out_dir / 'world').mkdir(parents=True, exist_ok=True)
    (out_dir / 'capture').mkdir(parents=True, exist_ok=True)
    (out_dir / 'native').mkdir(parents=True, exist_ok=True)
    spool_dir = out_dir / '_spool'
    spool_dir.mkdir(parents=True, exist_ok=True)

    scen_path = fixture_dir / 'scenario.json'
    if not scen_path.exists():
        raise FileNotFoundError(f"Missing scenario.json in {fixture_dir}")
    shutil.copyfile(scen_path, out_dir / 'scenario.json')
    shutil.copyfile(scen_path, out_dir / 'world' / 'scenario.json')

    traj_path = fixture_dir / 'native' / 'trajectory.bin'
    if not traj_path.exists():
        traj_path = fixture_dir / 'trajectory.bin'
    if not traj_path.exists():
        raise FileNotFoundError(f"Missing trajectory.bin in {fixture_dir}")
    link_or_copy(traj_path, out_dir / 'native' / 'trajectory.bin')

    fix_file = fixture_dir / 'fixture.json'
    duration = None
    if fix_file.exists():
        try:
            fix_data = json.loads(fix_file.read_text(encoding='utf-8'))
            if fix_data.get('packets') and fix_data.get('fps'):
                duration = fix_data['packets'] / fix_data['fps']
        except Exception:
            pass

    packets_dir = fixture_dir / 'packets'
    if not packets_dir.exists():
        raise FileNotFoundError(f"Missing packets directory in {fixture_dir}")
    pkt_files = sorted(packets_dir.glob('*.pkt'))
    if not pkt_files:
        raise FileNotFoundError(f"No packets found in {packets_dir}")

    spool_pkts = []
    for p in pkt_files:
        dst = spool_dir / p.name
        link_or_copy(p, dst)
        spool_pkts.append(dst)

    scenario = json.loads(scen_path.read_text(encoding='utf-8'))

    ffmpeg = _SIM_ROOT / '.setup-cache/ffmpeg/ffmpeg-N-127032-g6ae491a26c-win64-lgpl/bin/ffmpeg.exe'
    if not ffmpeg.exists():
        ffmpeg = Path('ffmpeg')

    # Inject png_compress_level into storage dict
    if storage is None:
        effective_storage: dict[str, Any] = {}
    else:
        effective_storage = dict(storage)
    effective_storage['png_compress_level'] = png_level

    consumer = PacketConsumer(
        scenario=scenario,
        root=out_dir,
        ffmpeg=ffmpeg,
        duration=duration,
        padding_frames=5,
        storage=effective_storage,
        workers=workers,
    )

    t0 = time.monotonic()
    for p in spool_pkts:
        consumer.submit(p)
        consumer.poll()
    consumer.drain()
    t1 = time.monotonic()

    manifest = consumer.finish()
    packets_count = len(spool_pkts)
    wall_s = manifest.get('consumer', {}).get('consumer_wall_s', t1 - t0)
    packets_per_s = manifest.get('consumer', {}).get('packets_per_s', (packets_count / wall_s if wall_s > 0 else 0.0))

    # Compute png_bytes: total size of all .png files under out_dir
    png_bytes = sum(p.stat().st_size for p in out_dir.rglob('*.png'))

    return {
        'packets': packets_count,
        'wall_s': wall_s,
        'packets_per_s': packets_per_s,
        'root': str(out_dir),
        'manifest': manifest,
        'png_level': png_level,
        'png_bytes': png_bytes,
    }


def main():
    parser = argparse.ArgumentParser(description="Benchmark consumer replay throughput.")
    parser.add_argument('--fixture', type=Path, required=True, help="Fixture directory")
    parser.add_argument('--out', type=Path, required=True, help="Output root directory")
    parser.add_argument('--workers', type=str, nargs='+', default=['0', '4'], help="Worker counts to test (e.g. 0 4 None)")
    parser.add_argument('--storage-mode', type=str, default='m1_subset', choices=['m1_subset', 'full'], help="Storage mode")
    parser.add_argument('--png-level', type=int, default=1, help="PNG compress_level (0-9) passed to consumer")
    args = parser.parse_args()

    out_root = args.out.resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    workers_list: list[int | None] = []
    for w in args.workers:
        if w.lower() in ('none', 'null', 'default'):
            workers_list.append(None)
        else:
            workers_list.append(int(w))

    storage = None if args.storage_mode == 'm1_subset' else {"mode": "full", "full_event_fraction": 1.0, "min_full_events": 3, "seed": 0}

    results = {}
    for w_val in workers_list:
        sub_name = f"workers_{w_val if w_val is not None else 'default'}"
        sub_out = out_root / sub_name
        res = replay(args.fixture, sub_out, workers=w_val, storage=storage, png_level=args.png_level)
        results[sub_name] = res

    print(json.dumps(results, indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()
