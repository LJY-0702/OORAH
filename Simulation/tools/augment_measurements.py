"""Augment measurement table with truth columns (T12).

Upgrades measurement table from table_version 1 to table_version 2:
- Computes geometric and radiometric truth columns using blocks.truth_columns
- Samples Sun position from trajectory.bin
- Adds size_m, albedo, and instance_id from scenario objects
- Rewrites npz chunks atomically with .tmp.npz staging
- Updates index.json with table_version=2 and truth_columns metadata
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path
from typing import Any

import numpy as np

# Ensure Simulation root is on sys.path
_SIM_ROOT = Path(__file__).resolve().parents[1]
if str(_SIM_ROOT) not in sys.path:
    sys.path.insert(0, str(_SIM_ROOT))

from adapter.provenance import progress
from blocks.earthshine import earth_albedo
from blocks.trajectory_reader import TrajectoryReader
from blocks.truth_columns import truth_columns

NEW_COLUMNS = [
    "phase_angle_rad",
    "in_eclipse",
    "sun_angle_rad",
    "earth_limb_angle_rad",
    "angular_rate_rad_s",
    "apparent_mag",
    "size_m",
    "instance_id",
]


def augment(run_dir: str | Path, scenario_path: str | Path | None = None) -> dict[str, Any]:
    """Augment measurement table in run_dir with truth columns.

    Args:
        run_dir: Run directory containing scenario.json, native/trajectory.bin,
                 and capture/measurements/.
        scenario_path: Optional path to scenario.json; defaults to run_dir/scenario.json.

    Returns:
        Summary dict with chunks, rows, and missing_physical_objects.
    """
    run_dir = Path(run_dir).resolve()

    if scenario_path is not None:
        scen_path = Path(scenario_path).resolve()
    else:
        scen_path = run_dir / "scenario.json"

    if not scen_path.exists():
        raise FileNotFoundError(f"Scenario not found: {scen_path}")

    scenario = json.loads(scen_path.read_text(encoding="utf-8"))
    objects = scenario.get("objects", [])
    observers = scenario.get("observers", [])
    earth = earth_albedo(scenario)

    # Find trajectory.bin
    traj_path = run_dir / "native" / "trajectory.bin"
    if not traj_path.exists() and (run_dir.parent / "native" / "trajectory.bin").exists():
        traj_path = run_dir.parent / "native" / "trajectory.bin"
    if not traj_path.exists():
        raise FileNotFoundError(f"trajectory.bin not found at {traj_path}")

    # Find measurements folder
    meas_dir = run_dir / "capture" / "measurements"
    if not meas_dir.exists() and (run_dir / "index.json").exists():
        meas_dir = run_dir
    index_path = meas_dir / "index.json"
    if not index_path.exists():
        raise FileNotFoundError(f"index.json not found at {index_path}")

    index = json.loads(index_path.read_text(encoding="utf-8"))
    n_chunks = int(index.get("chunks", 0))

    # Precompute physical properties lookup arrays
    n_objects = len(objects)
    obj_size_m = np.full(n_objects, np.nan, dtype=np.float64)
    obj_albedo = np.full(n_objects, np.nan, dtype=np.float64)
    obj_instance_id = np.zeros(n_objects, dtype=np.int64)

    missing_physical_objects = 0
    for idx, obj in enumerate(objects):
        obj_instance_id[idx] = int(obj["instance_id"])
        sm = obj.get("size_m")
        alb = obj.get("albedo")
        has_size = sm is not None and not math.isnan(float(sm))
        has_alb = alb is not None and not math.isnan(float(alb))

        if has_size:
            obj_size_m[idx] = float(sm)
        if has_alb:
            obj_albedo[idx] = float(alb)

        if not (has_size and has_alb):
            missing_physical_objects += 1

    reader = TrajectoryReader(traj_path)
    sun_idx = len(objects) + len(observers)
    total_rows = 0

    try:
        for chunk_idx in range(1, n_chunks + 1):
            chunk_file = meas_dir / f"measurements-{chunk_idx:06d}.npz"
            progress('補算真值欄位', chunk_idx, n_chunks, chunk_file.name)

            with np.load(chunk_file) as z:
                chunk_data = {k: z[k] for k in z.files}

            n_rows = len(chunk_data["frame"])
            total_rows += n_rows

            if n_rows == 0:
                empty_truth = truth_columns(
                    np.empty((0, 3)),
                    np.empty((0, 3)),
                    np.empty((0, 3)),
                    np.empty((0, 3)),
                    np.empty((0, 3)),
                    np.empty(0),
                    np.empty(0),
                    earth,
                )
                chunk_data.update(empty_truth)
                chunk_data["instance_id"] = np.empty(0, dtype=np.int64)
            else:
                t = chunk_data["t"]
                sun_pos, _ = reader.sample(t, np.full(t.shape, sun_idx, dtype=np.int64))

                # target is 1-based mask value: target - 1 gives object index
                target = chunk_data["target"]
                obj_idx = target - 1
                size_m = obj_size_m[obj_idx]
                albedo = obj_albedo[obj_idx]
                inst_id = obj_instance_id[obj_idx]

                res = truth_columns(
                    chunk_data["obs_pos_m"],
                    chunk_data["obs_vel_m_s"],
                    chunk_data["tgt_pos_m"],
                    chunk_data["tgt_vel_m_s"],
                    sun_pos,
                    size_m,
                    albedo,
                    earth,
                )
                chunk_data.update(res)
                chunk_data["instance_id"] = inst_id

            tmp_file = chunk_file.with_name(f"{chunk_file.stem}.tmp.npz")
            np.savez_compressed(tmp_file, **chunk_data)
            os.replace(tmp_file, chunk_file)
    finally:
        reader.close()

    # Update index.json
    index["table_version"] = 2
    cols = list(index.get("columns", []))
    for c in NEW_COLUMNS + ([] if earth is None else ["direct_mag"]):
        if c not in cols:
            cols.append(c)
    index["columns"] = cols

    index["truth_columns"] = {
        "source": "blocks.truth_columns",
        "magnitude_formula": "arXiv 2603.21859 Eq.4-5 p=1",
        "m_sun": -26.77,
        "simplifications": [
            "cylindrical Earth shadow",
            "Sun-target distance fixed to 1 AU",
            "no Earthshine or specular reflection",
        ],
    }

    if earth is not None:
        index["truth_columns"]["earthshine"] = dict(earth_albedo=earth)
        index["truth_columns"]["simplifications"][-1] = "no specular reflection"

    tmp_idx = index_path.with_name(f"{index_path.stem}.tmp.json")
    tmp_idx.write_text(json.dumps(index, indent=2), encoding="utf-8")
    os.replace(tmp_idx, index_path)

    summary = {
        "chunks": n_chunks,
        "rows": total_rows,
        "missing_physical_objects": missing_physical_objects,
    }
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Augment measurement tables with truth columns (T12)")
    parser.add_argument("--run", required=True, type=Path, help="Run directory")
    parser.add_argument("--scenario", default=None, type=Path, help="Optional scenario JSON path")
    args = parser.parse_args()

    summary = augment(args.run, scenario_path=args.scenario)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
