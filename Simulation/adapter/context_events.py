"""Context event extraction: one event per (observer, target) pair."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapter.measurements import read_measurements


def rendered_pair_events(
    run_dir: str | Path,
    min_visible_pixels: int = 1,
    merge_gap_frames: int = 10,
) -> list[dict[str, Any]]:
    run_dir = Path(run_dir)
    scen_path = run_dir / "scenario.json"
    if not scen_path.exists():
        return []
    scenario = json.loads(scen_path.read_text(encoding="utf-8"))
    scenario_observers = scenario.get("observers", [])
    obs_id_to_scen_idx = {obs["observer_id"]: idx for idx, obs in enumerate(scenario_observers)}
    objects = scenario.get("objects", [])

    meas_dir = run_dir / "capture" / "measurements"
    if not (meas_dir / "index.json").exists():
        return []
    table = read_measurements(meas_dir)

    pixels = np.asarray(table.get("pixels", []))
    valid_mask = pixels >= min_visible_pixels

    if not np.any(valid_mask):
        return []

    table_observers = table["observers"]
    table_obs_indices = np.asarray(table["observer"])[valid_mask]
    frames = np.asarray(table["frame"])[valid_mask]
    targets = np.asarray(table["target"])[valid_mask]

    if "instance_id" in table and len(table["instance_id"]) == len(pixels):
        inst_ids = np.asarray(table["instance_id"])[valid_mask].astype(np.int64)
    else:
        tgt_to_inst = {idx + 1: obj["instance_id"] for idx, obj in enumerate(objects)}
        inst_ids = np.array([tgt_to_inst[int(t)] for t in targets], dtype=np.int64)

    meas_to_scen = np.array([obs_id_to_scen_idx[name] for name in table_observers], dtype=np.int64)
    scen_obs_indices = meas_to_scen[table_obs_indices]

    # Order by (observer, instance_id, frame)
    order = np.lexsort((frames, inst_ids, scen_obs_indices))
    f_sorted = frames[order]
    inst_sorted = inst_ids[order]
    obs_sorted = scen_obs_indices[order]

    new_pair = np.r_[True, (obs_sorted[1:] != obs_sorted[:-1]) | (inst_sorted[1:] != inst_sorted[:-1])]
    gap = np.r_[True, (f_sorted[1:] - f_sorted[:-1]) > merge_gap_frames]
    split_points = np.flatnonzero(new_pair | gap)
    starts = split_points
    ends = np.r_[split_points[1:], len(f_sorted)]

    # Read capture manifest events for matching directories
    cap_man_path = run_dir / "capture" / "manifest.json"
    cap_events: list[dict[str, Any]] = []
    if cap_man_path.exists():
        try:
            cap_man = json.loads(cap_man_path.read_text(encoding="utf-8"))
            cap_events = cap_man.get("events", [])
        except Exception:
            pass

    out_events = []
    for s, e in zip(starts, ends):
        obs_idx = int(obs_sorted[s])
        inst_id = int(inst_sorted[s])
        first_f = int(f_sorted[s])
        last_f = int(f_sorted[e - 1])
        obs_id = scenario_observers[obs_idx]["observer_id"]

        dirs: list[str] = []
        for ce in cap_events:
            if ce.get("observer_id") == obs_id:
                c_first = ce.get("first_visible_world_frame", 0)
                c_last = ce.get("last_visible_world_frame", 0)
                if max(first_f, c_first) <= min(last_f, c_last):
                    d = ce.get("directory")
                    if d:
                        try:
                            rel_d = os.path.relpath(Path(d), run_dir).replace("\\", "/")
                        except Exception:
                            rel_d = str(d).replace("\\", "/")
                        dirs.append(rel_d)
        dirs = sorted(list(dict.fromkeys(dirs)))

        out_events.append({
            "observer": obs_idx,
            "observer_id": obs_id,
            "instance_id": inst_id,
            "first_visible_frame": first_f,
            "last_visible_frame": last_f,
            "visible_frames": int(e - s),
            "directories": dirs,
        })

    out_events.sort(key=lambda ev: (
        int(ev["observer"]),
        int(ev["instance_id"]),
        int(ev["first_visible_frame"]),
        int(ev["last_visible_frame"]),
    ))
    return out_events
