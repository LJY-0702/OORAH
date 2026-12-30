"""Filter out events that are excessively unclear (too dim or too small)."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import sys
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapter.measurements import read_measurements


def apply(run_dir: str | Path, unclear_cfg: dict[str, Any]) -> dict[str, Any]:
    run_dir = Path(run_dir)
    cap_man_path = run_dir / "capture" / "manifest.json"
    if not cap_man_path.exists():
        return {"enabled": False, "kept": 0, "rejected": 0, "moved": []}

    cap_man = json.loads(cap_man_path.read_text(encoding="utf-8"))
    events = cap_man.get("events", [])

    enabled = bool(unclear_cfg.get("enabled", False))
    if not enabled:
        return {
            "enabled": False,
            "kept": len(events),
            "rejected": 0,
            "moved": [],
        }

    min_brightness = unclear_cfg.get("min_brightness")
    min_pixels = unclear_cfg.get("min_pixels")

    meas_dir = run_dir / "capture" / "measurements"
    table = read_measurements(meas_dir)

    names = list(table.get("observers", []))
    obs_col = np.asarray(table.get("observer", []))
    frame_col = np.asarray(table.get("frame", []))
    pixels_col = np.asarray(table.get("pixels", []))
    bright_col = np.asarray(table.get("brightness", []))

    kept_events: list[dict[str, Any]] = []
    rej_events: list[dict[str, Any]] = []
    moved_paths: list[str] = []

    for ev in events:
        obs_id = ev.get("observer_id")
        first_f = ev.get("first_visible_world_frame", 0)
        last_f = ev.get("last_visible_world_frame", 0)

        if obs_id in names and len(obs_col) > 0:
            oi = names.index(obs_id)
            mask = (obs_col == oi) & (frame_col >= first_f) & (frame_col <= last_f)
            ev_pixels = pixels_col[mask]
            ev_bright = bright_col[mask]
        else:
            ev_pixels = np.array([])
            ev_bright = np.array([])

        is_unclear = False
        if len(ev_pixels) == 0:
            is_unclear = True
        else:
            if min_pixels is not None and np.max(ev_pixels) < min_pixels:
                is_unclear = True
            if min_brightness is not None and np.max(ev_bright) < min_brightness:
                is_unclear = True

        if is_unclear:
            src_dir_str = ev.get("directory", "")
            src_dir = Path(src_dir_str)
            if not src_dir.is_absolute():
                src_dir = (run_dir / src_dir).resolve()
            else:
                src_dir = src_dir.resolve()

            cap_dir = (run_dir / "capture").resolve()
            try:
                rel_to_capture = src_dir.relative_to(cap_dir)
            except ValueError:
                rel_to_capture = Path("events") / src_dir.name

            dst_dir = (run_dir / "_rejected" / rel_to_capture).resolve()
            dst_dir.parent.mkdir(parents=True, exist_ok=True)
            if src_dir.exists():
                shutil.move(src_dir, dst_dir)

            rel_moved = str(dst_dir.relative_to(run_dir.resolve())).replace("\\", "/")
            moved_paths.append(rel_moved)

            rej_ev = dict(ev)
            rej_ev["directory"] = str(dst_dir)
            rej_events.append(rej_ev)
        else:
            kept_events.append(ev)

    cap_man["events"] = kept_events
    cap_man.setdefault("unclear_rejected", []).extend(rej_events)
    cap_man_path.write_text(json.dumps(cap_man, indent=2), encoding="utf-8")

    return {
        "enabled": True,
        "kept": len(kept_events),
        "rejected": len(rej_events),
        "moved": moved_paths,
    }


def main():
    parser = argparse.ArgumentParser(description="Filter excessively unclear events from a run.")
    parser.add_argument("--run", type=Path, required=True, help="Run directory path")
    parser.add_argument("--config", type=Path, default=None, help="Path to run-config JSON file")
    args = parser.parse_args()

    unclear_cfg: dict[str, Any] = {"enabled": False, "min_brightness": None, "min_pixels": None}
    if args.config:
        from tools.run_config import load_run_config
        cfg, _ = load_run_config(args.config)
        unclear_cfg = cfg.get("unclear", unclear_cfg)

    res = apply(args.run, unclear_cfg)
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
