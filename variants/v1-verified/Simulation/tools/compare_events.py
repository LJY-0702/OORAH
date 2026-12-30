"""Compare rendered vs ideal events and classify inconsistencies (compare_events.py)."""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import sys
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapter.context_events import rendered_pair_events
from adapter.measurements import read_measurements
from blocks.ideal_geometry import Cameras, R_EARTH_M
from blocks.trajectory_reader import TrajectoryReader


def _load_model_radii(scenario_path: Path, scenario: dict[str, Any]) -> dict[str, float]:
    model_packages = scenario.get("model_packages", [])
    model_radii: dict[str, float] = {}
    for pkg in model_packages:
        m_id = pkg.get("model_id")
        man_rel = pkg.get("manifest", "")
        man_path = (scenario_path.parent / man_rel).resolve()
        if not man_path.exists():
            man_path = (ROOT / man_rel.lstrip("/\\")).resolve()
        if man_path.exists():
            try:
                m_doc = json.loads(man_path.read_text(encoding="utf-8"))
                dims = m_doc.get("dimensions_m", [1.0, 1.0, 1.0])
                # (外接球半徑, 最小邊長)：外接球用於邊界判定；最小邊長決定像素中心取樣是否可能完全錯過目標
                model_radii[m_id] = (0.5 * float(np.linalg.norm(dims)), float(min(dims)))
            except Exception:
                pass
    return model_radii


def compare(
    rendered_run: str | Path,
    ideal_run: str | Path,
    min_visible_pixels: int = 1,
    merge_gap_frames: int = 10,
) -> dict[str, Any]:
    rendered_run = Path(rendered_run)
    ideal_run = Path(ideal_run)

    # 1. Load scenario and camera definitions
    scen_path = rendered_run / "scenario.json"
    scenario = json.loads(scen_path.read_text(encoding="utf-8"))
    scenario_observers = scenario.get("observers", [])
    obs_id_to_scen_idx = {o["observer_id"]: idx for idx, o in enumerate(scenario_observers)}
    objects = scenario.get("objects", [])
    tgt_to_inst = {idx + 1: obj["instance_id"] for idx, obj in enumerate(objects)}
    inst_to_obj_idx = {obj["instance_id"]: idx for idx, obj in enumerate(objects)}
    fps = float(scenario.get("fps", 30))
    cams = Cameras(scenario_observers)

    # Model radius lookup
    model_radii = _load_model_radii(scen_path, scenario)
    first_radius = list(model_radii.values())[0] if model_radii else (2.0, 2.0)
    run_scales: list[float] = []
    world_json = rendered_run / "native" / "world.json"
    if world_json.is_file():
        run_scales = [float(mo.get("scale", 1.0)) for mo in json.loads(world_json.read_text(encoding="utf-8")).get("motion", [])]
    obj_radius_m: list[float] = []
    obj_min_extent_m: list[float] = []
    for obj in objects:
        m_id = obj.get("model_id")
        rad, ext = model_radii.get(m_id, first_radius)
        # D3 (T08): use the scale the run was actually rendered with (native/world.json motion[i].scale);
        # runs prepared before T08 have no scale and were rendered at the model's native size.
        k = run_scales[len(obj_radius_m)] if len(obj_radius_m) < len(run_scales) else 1.0
        rad, ext = rad * k, ext * k
        obj_radius_m.append(rad)
        obj_min_extent_m.append(ext)

    # 2. Rendered run measurements & visible frames R
    meas_dir = rendered_run / "capture" / "measurements"
    table = read_measurements(meas_dir)
    pixels = np.asarray(table.get("pixels", []))
    valid_mask = pixels >= min_visible_pixels

    rendered_frames_by_pair: dict[tuple[int, int], set[int]] = {}
    if np.any(valid_mask):
        table_observers = table["observers"]
        meas_to_scen = np.array([obs_id_to_scen_idx[name] for name in table_observers], dtype=np.int64)
        scen_obs = meas_to_scen[np.asarray(table["observer"])[valid_mask]]
        frames = np.asarray(table["frame"])[valid_mask]

        if "instance_id" in table and len(table["instance_id"]) == len(pixels):
            inst_ids = np.asarray(table["instance_id"])[valid_mask].astype(np.int64)
        else:
            targets = np.asarray(table["target"])[valid_mask]
            inst_ids = np.array([tgt_to_inst[int(t)] for t in targets], dtype=np.int64)

        for m_val, inst_val, f_val in zip(scen_obs, inst_ids, frames):
            rendered_frames_by_pair.setdefault((int(m_val), int(inst_val)), set()).add(int(f_val))

    # Rendered pair events
    rendered_events = rendered_pair_events(
        rendered_run,
        min_visible_pixels=min_visible_pixels,
        merge_gap_frames=merge_gap_frames,
    )

    # Capture manifest metadata for orbit_filter_rejected
    cap_man_path = rendered_run / "capture" / "manifest.json"
    cap_man = json.loads(cap_man_path.read_text(encoding="utf-8")) if cap_man_path.exists() else {}
    per_camera_events = len(cap_man.get("events", []))
    orbit_usable_filter = cap_man.get("orbit_usable_filter", {})
    orbit_filter_rejected = orbit_usable_filter.get("rejected", 0) if isinstance(orbit_usable_filter, dict) else 0

    pad = cap_man.get("padding_frames", 5)
    if not pad and cap_man.get("events"):
        pad = cap_man["events"][0].get("padding_frames", 5)
    if not pad:
        pad = 5

    rejected_intervals_by_obs: dict[int, list[tuple[int, int]]] = {}
    if isinstance(orbit_usable_filter, dict):
        for re in orbit_usable_filter.get("rejected_events", []):
            obs_id = re.get("observer_id")
            if obs_id in obs_id_to_scen_idx:
                oi = obs_id_to_scen_idx[obs_id]
                if "first_frame" in re and "last_frame" in re:
                    s_f = int(re["first_frame"])
                    e_f = int(re["last_frame"])
                else:
                    fvwf = int(re.get("first_visible_world_frame", 0))
                    s_f = fvwf - pad
                    e_f = fvwf + pad
                rejected_intervals_by_obs.setdefault(oi, []).append((s_f, e_f))

    # 3. Ideal run visible frames I and events
    ideal_dir = ideal_run / "ideal" if (ideal_run / "ideal").exists() else ideal_run
    l1_files = sorted(ideal_dir.glob("l1-*.npz"))
    ideal_frames_by_pair: dict[tuple[int, int], set[int]] = {}

    for l1_path in l1_files:
        truth_path = l1_path.parent / l1_path.name.replace("l1-", "truth-")
        if not truth_path.exists():
            continue
        with np.load(l1_path) as l1_z, np.load(truth_path) as tr_z:
            l1_meas_id = l1_z["measurement_id"]
            tr_meas_id = tr_z["measurement_id"]
            if len(l1_meas_id) == len(tr_meas_id) and np.array_equal(l1_meas_id, tr_meas_id):
                inst_col = tr_z["instance_id"]
            else:
                m_to_inst = dict(zip(tr_meas_id, tr_z["instance_id"]))
                inst_col = np.array([m_to_inst.get(m, -1) for m in l1_meas_id], dtype=np.int64)

            obs_col = l1_z["observer"]
            f_col = l1_z["frame"]
            for m_val, inst_val, f_val in zip(obs_col, inst_col, f_col):
                ideal_frames_by_pair.setdefault((int(m_val), int(inst_val)), set()).add(int(f_val))

    # Ideal events from events.jsonl
    events_jsonl_path = ideal_run / "events.jsonl"
    ideal_events_list: list[dict[str, Any]] = []
    if events_jsonl_path.exists():
        with events_jsonl_path.open("r", encoding="utf-8") as f:
            for line in f:
                line_str = line.strip()
                if line_str:
                    try:
                        ideal_events_list.append(json.loads(line_str))
                    except Exception:
                        pass

    # 4. Identify mismatched frames (I - R) and (R - I)
    all_pairs = set(ideal_frames_by_pair.keys()) | set(rendered_frames_by_pair.keys())
    mismatched_frames_list: list[tuple[int, int, int, str]] = []
    for pair in all_pairs:
        I_set = ideal_frames_by_pair.get(pair, set())
        R_set = rendered_frames_by_pair.get(pair, set())
        m_val, inst_val = pair
        for f_val in (I_set - R_set):
            mismatched_frames_list.append((m_val, inst_val, f_val, "I-R"))
        for f_val in (R_set - I_set):
            mismatched_frames_list.append((m_val, inst_val, f_val, "R-I"))

    # 5. Evaluate geometry and classify reasons for mismatched frames
    frame_reasons: dict[tuple[int, int, int], str] = {}
    K = len(mismatched_frames_list)

    if K > 0:
        trajectory_bin = rendered_run / "native" / "trajectory.bin"
        reader = TrajectoryReader(trajectory_bin)
        N = len(objects)
        M = len(scenario_observers)
        sun_idx = N + M

        m_arr = np.array([x[0] for x in mismatched_frames_list], dtype=np.int64)
        inst_arr = np.array([x[1] for x in mismatched_frames_list], dtype=np.int64)
        f_arr = np.array([x[2] for x in mismatched_frames_list], dtype=np.int64)
        side_arr = [x[3] for x in mismatched_frames_list]

        chunk_size = 10000
        for start_idx in range(0, K, chunk_size):
            end_idx = min(K, start_idx + chunk_size)
            pct = int(round(end_idx / K * 100))
            print(f"[compare_events] evaluating geometry {end_idx}/{K} ({pct}%)", file=sys.stderr, flush=True)

            sub_m = m_arr[start_idx:end_idx]
            sub_inst = inst_arr[start_idx:end_idx]
            sub_f = f_arr[start_idx:end_idx]
            sub_side = side_arr[start_idx:end_idx]
            sub_n = np.array([inst_to_obj_idx.get(inst, 0) for inst in sub_inst], dtype=np.int64)

            t = sub_f / fps
            po, _ = reader.sample(t, sub_n)
            pc, _ = reader.sample(t, N + sub_m)
            ps, _ = reader.sample(t, np.full_like(sub_n, sun_idx))
            Rwc, off = cams.pose(t, sub_m)
            c = pc + off
            dp = po - c
            cv = np.einsum("rji,rj->ri", Rwc, dp)
            zc = cv[:, 2]

            with np.errstate(divide="ignore", invalid="ignore"):
                u = cams.fx * cv[:, 0] / zc + cams.width / 2.0
                v = cams.fy * cv[:, 1] / zc + cams.height / 2.0

            range_m = np.linalg.norm(dp, axis=1)

            shat = ps / np.linalg.norm(ps, axis=1)[:, None]
            along = np.einsum("ri,ri->r", po, shat)
            perp = np.linalg.norm(po - along[:, None] * shat, axis=1)
            sunlit = (along > 0) | (perp > R_EARTH_M)

            dp_sq = np.einsum("ri,ri->r", dp, dp)
            tau = np.clip(-np.einsum("ri,ri->r", c, dp) / np.maximum(dp_sq, 1e-12), 0.0, 1.0)
            p_closest = c + tau[:, None] * dp
            d_closest = np.linalg.norm(p_closest, axis=1)
            occluded = d_closest < R_EARTH_M

            radius_m = np.array([obj_radius_m[n] for n in sub_n], dtype=np.float64)
            radius_px = radius_m / np.maximum(range_m, 1e-6) * cams.fx
            min_extent_px = np.array([obj_min_extent_m[n] for n in sub_n], dtype=np.float64) / np.maximum(range_m, 1e-6) * cams.fx

            for j in range(len(sub_m)):
                m_val = int(sub_m[j])
                inst_val = int(sub_inst[j])
                f_val = int(sub_f[j])
                side_val = sub_side[j]

                r_px = float(radius_px[j])
                r_m = float(radius_m[j])
                u_val = float(u[j])
                v_val = float(v[j])
                zc_val = float(zc[j])
                sunlit_val = bool(sunlit[j])
                occluded_val = bool(occluded[j])
                d_close_val = float(d_closest[j])

                reason = "unexplained"
                if side_val == "I-R":
                    # 1. subpixel: 模型最小邊長投影 < 1 px，像素中心取樣可能完全錯過（外接球直徑會高估細長目標）
                    if float(min_extent_px[j]) < math.sqrt(2.0):  # a compact silhouette narrower than sqrt(2) px can fall between all pixel centres
                        reason = "subpixel"
                    # 2. orbit_filter_rejected
                    elif any(s_f <= f_val <= e_f for s_f, e_f in rejected_intervals_by_obs.get(m_val, [])):
                        reason = "orbit_filter_rejected"
                    # 3. edge_partial: 中心在影像內，但到最近影像邊界的距離 < radius_px + 1
                    else:
                        inside = (zc_val > 0) and (0.0 <= u_val < cams.width) and (0.0 <= v_val < cams.height)
                        if inside:
                            dist_boundary = min(u_val, cams.width - u_val, v_val, cams.height - v_val)
                            if dist_boundary < r_px + 1.0:
                                reason = "edge_partial"
                    # 4. 否則 unexplained

                elif side_val == "R-I":
                    # 1. earth_shadow: sunlit 為 False
                    if not sunlit_val:
                        reason = "earth_shadow"
                    else:
                        # 2. edge_partial: cv2 > 0 且中心在影像外，(u,v) 到影像矩形 [0,width]×[0,height] 的距離 ≤ radius_px + 1
                        outside = (zc_val > 0) and not (0.0 <= u_val < cams.width and 0.0 <= v_val < cams.height)
                        if outside:
                            dx = max(0.0, -u_val, u_val - cams.width)
                            dy = max(0.0, -v_val, v_val - cams.height)
                            dist_to_rect = math.hypot(dx, dy)
                            if dist_to_rect <= r_px + 1.0:
                                reason = "edge_partial"

                        if reason == "unexplained":
                            # 3. earth_limb: earth_occluded 為 True，且視線段到地心的最近距離 > R_EARTH_M − radius_m
                            if occluded_val and (d_close_val > R_EARTH_M - r_m):
                                reason = "earth_limb"
                            # 4. subpixel: 2·radius_px < 1 且中心在影像內，中心距邊界 < 1 px
                            else:
                                inside = (zc_val > 0) and (0.0 <= u_val < cams.width) and (0.0 <= v_val < cams.height)
                                if inside:
                                    dist_boundary = min(u_val, cams.width - u_val, v_val, cams.height - v_val)
                                    if (2.0 * r_px < 1.0) and (dist_boundary < 1.0):
                                        reason = "subpixel"
                    # 5. 否則 unexplained

                frame_reasons[(m_val, inst_val, f_val)] = reason

        reader.close()

    # Tally frame reasons
    reasons_counts: dict[str, int] = {}
    for r_name in ("subpixel", "orbit_filter_rejected", "earth_shadow", "edge_partial", "earth_limb", "unexplained"):
        cnt = sum(1 for r in frame_reasons.values() if r == r_name)
        if cnt > 0:
            reasons_counts[r_name] = cnt

    unclassified_frames = reasons_counts.get("unexplained", 0)

    # 6. Group and match events
    ideal_events_by_pair: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for ev in ideal_events_list:
        p = (int(ev["observer"]), int(ev["instance_id"]))
        ideal_events_by_pair.setdefault(p, []).append(ev)

    rend_events_by_pair: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for ev in rendered_events:
        p = (int(ev["observer"]), int(ev["instance_id"]))
        rend_events_by_pair.setdefault(p, []).append(ev)

    total_matched_pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    total_ideal_only: list[dict[str, Any]] = []
    total_rendered_only: list[dict[str, Any]] = []
    inconsistent_events: list[dict[str, Any]] = []

    for pair in all_pairs:
        m_val, inst_val = pair
        i_evs = ideal_events_by_pair.get(pair, [])
        r_evs = rend_events_by_pair.get(pair, [])

        matched_i_indices: set[int] = set()
        matched_r_indices: set[int] = set()

        for idx_i, ei in enumerate(i_evs):
            f1_i = int(ei["first_visible_frame"])
            f2_i = int(ei["last_visible_frame"])
            for idx_r, er in enumerate(r_evs):
                f1_r = int(er["first_visible_frame"])
                f2_r = int(er["last_visible_frame"])
                if max(f1_i, f1_r) <= min(f2_i, f2_r):
                    matched_i_indices.add(idx_i)
                    matched_r_indices.add(idx_r)
                    total_matched_pairs.append((ei, er))

                    # Check if frame sets differ
                    i_frames = {f for f in ideal_frames_by_pair.get(pair, set()) if f1_i <= f <= f2_i}
                    r_frames = {f for f in rendered_frames_by_pair.get(pair, set()) if f1_r <= f <= f2_r}
                    diff = (i_frames - r_frames) | (r_frames - i_frames)
                    if diff:
                        r_list = sorted(list({frame_reasons.get((m_val, inst_val, f), "unexplained") for f in diff}))
                        inconsistent_events.append({
                            "side": "matched_partial",
                            "observer": m_val,
                            "instance_id": inst_val,
                            "first_visible_frame": min(f1_i, f1_r),
                            "last_visible_frame": max(f2_i, f2_r),
                            "first_frame": min(f1_i, f1_r),
                            "last_frame": max(f2_i, f2_r),
                            "reasons": r_list,
                        })

        for idx_i, ei in enumerate(i_evs):
            if idx_i not in matched_i_indices:
                total_ideal_only.append(ei)
                f1 = int(ei["first_visible_frame"])
                f2 = int(ei["last_visible_frame"])
                ev_f = [f for f in ideal_frames_by_pair.get(pair, set()) if f1 <= f <= f2]
                r_list = sorted(list({frame_reasons.get((m_val, inst_val, f), "unexplained") for f in ev_f}))
                inconsistent_events.append({
                    "side": "ideal_only",
                    "observer": m_val,
                    "instance_id": inst_val,
                    "first_visible_frame": f1,
                    "last_visible_frame": f2,
                    "first_frame": f1,
                    "last_frame": f2,
                    "reasons": r_list,
                })

        for idx_r, er in enumerate(r_evs):
            if idx_r not in matched_r_indices:
                total_rendered_only.append(er)
                f1 = int(er["first_visible_frame"])
                f2 = int(er["last_visible_frame"])
                ev_f = [f for f in rendered_frames_by_pair.get(pair, set()) if f1 <= f <= f2]
                r_list = sorted(list({frame_reasons.get((m_val, inst_val, f), "unexplained") for f in ev_f}))
                inconsistent_events.append({
                    "side": "rendered_only",
                    "observer": m_val,
                    "instance_id": inst_val,
                    "first_visible_frame": f1,
                    "last_visible_frame": f2,
                    "first_frame": f1,
                    "last_frame": f2,
                    "reasons": r_list,
                })

    unclassified_events = sum(1 for ev in inconsistent_events if "unexplained" in ev["reasons"])

    return {
        "counts": {
            "per_camera_events": per_camera_events,
            "orbit_filter_rejected": orbit_filter_rejected,
            "rendered_pair_events": len(rendered_events),
            "ideal_events": len(ideal_events_list),
            "matched_events": len(total_matched_pairs),
            "ideal_only_events": len(total_ideal_only),
            "rendered_only_events": len(total_rendered_only),
        },
        "mismatched_frames": len(mismatched_frames_list),
        "unclassified_frames": unclassified_frames,
        "unclassified_events": unclassified_events,
        "reasons": reasons_counts,
        "events": inconsistent_events[:200],
    }


def main():
    parser = argparse.ArgumentParser(description="Compare rendered vs ideal events.")
    parser.add_argument("--run", type=Path, required=True, help="Path to rendered run directory")
    parser.add_argument("--ideal", type=Path, required=True, help="Path to ideal run directory")
    parser.add_argument("--report", type=Path, default=None, help="Output path for JSON report")
    parser.add_argument("--min-visible-pixels", type=int, default=1, help="Minimum visible pixels threshold")
    parser.add_argument("--merge-gap-frames", type=int, default=10, help="Maximum gap frames to merge events")
    args = parser.parse_args()

    res = compare(
        rendered_run=args.run,
        ideal_run=args.ideal,
        min_visible_pixels=args.min_visible_pixels,
        merge_gap_frames=args.merge_gap_frames,
    )
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(res, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
