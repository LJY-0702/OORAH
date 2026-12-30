"""Build tracklets from ideal measurements or rendered runs with realism error injection (T13).

Replaces legacy tools/build_truth_tracklets.py.
Outputs in <run>/tracklets/ (or <run>/tracklets-noisy/ if errors configured):
  tracklets.npz      tracklet_id, observer, start, count, ra_rate, dec_rate, t[], ra[], dec[]
  truth.npz          tracklet_id, instance_id
  measurements.npz   observer, frame, t, ra, dec, obs_pos_m, instance_id, source_row, is_false_alarm
  manifest.json      source, grouping, min_frames, errors, seed, counts, commit

CLI Usage:
  python -B tools/build_tracklets.py --run <dir> --source ideal|rendered [--errors <errors.json>] [--min-frames 2]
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

from blocks.errors import chain_from_config, validate_errors_config
from blocks.ideal_geometry import Cameras, quat_matrix
from blocks.trajectory_reader import TrajectoryReader
from adapter.measurements import read_measurements


def _resolve_file(run_dir: Path, declared_str: str, candidate_names: list[str]) -> Path:
    p = Path(declared_str)
    if p.exists():
        return p
    if (run_dir / p.name).exists():
        return run_dir / p.name
    if (run_dir / declared_str).exists():
        return run_dir / declared_str
    if (run_dir.parent / p.name).exists():
        return run_dir.parent / p.name
    for name in candidate_names:
        c1 = run_dir / name
        if c1.exists():
            return c1
        c2 = run_dir.parent / name
        if c2.exists():
            return c2
    raise FileNotFoundError(f"Cannot resolve file '{declared_str}' from {run_dir}")


def _save_npz(path: str | Path, **arrays: Any) -> None:
    np.savez_compressed(path, **arrays)


def build(
    run_dir: str | Path,
    source: str = "ideal",
    errors: dict[str, Any] | str | Path | None = None,
    min_frames: int = 2,
) -> dict[str, Any]:
    """Build tracklets from an ideal run or rendered run."""
    run_dir = Path(run_dir).resolve()
    min_frames = int(min_frames)
    source = str(source).lower()
    if source not in ("ideal", "rendered"):
        raise ValueError(f"Unknown source '{source}'; must be 'ideal' or 'rendered'")

    # 1. 決定輸出目錄與檢查是否存在
    folder_name = "tracklets-noisy" if errors is not None else "tracklets"
    out_dir = run_dir / folder_name
    if out_dir.exists():
        raise FileExistsError(f"Target folder already exists: {out_dir}")

    partial_dir = run_dir / f"{folder_name}.partial"
    partial_dir.mkdir(parents=True, exist_ok=True)

    # 2. 驗證與解析 errors 設定
    if errors is not None:
        if isinstance(errors, (str, Path)):
            cfg = json.loads(Path(errors).read_text(encoding="utf-8"))
        elif isinstance(errors, dict):
            cfg = errors
        else:
            raise ValueError(f"errors must be None, dict, or path, got {type(errors).__name__}")
        cfg = validate_errors_config(cfg)
        seed = int(cfg["seed"])
        chain = chain_from_config(cfg)
    else:
        cfg = None
        seed = None
        chain = []

    print(f"[build_tracklets] Loading {source} data from {run_dir}...", flush=True)

    traj_reader: TrajectoryReader | None = None
    try:
        # 3. 讀取資料
        if source == "ideal":
            manifest_path = run_dir / "manifest.json"
            if not manifest_path.exists():
                raise FileNotFoundError(f"Missing manifest.json in {run_dir}")
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if manifest.get("status") != "completed":
                raise ValueError("Ideal measurement run is not completed")

            fps = float(manifest["fps"])
            total_frames = int(manifest["total_frames"])

            scenario_path = _resolve_file(run_dir, manifest["scenario"], ["scenario.json"])
            scenario = json.loads(scenario_path.read_text(encoding="utf-8"))
            cameras = Cameras(scenario["observers"])

            trajectory_path = _resolve_file(
                run_dir,
                manifest["trajectory"],
                ["native/trajectory.bin", "trajectory.bin"],
            )
            traj_reader = TrajectoryReader(trajectory_path)
            n_objects = len(scenario["objects"])

            # 讀取所有 l1 與 truth npz 分塊
            l1_paths = sorted((run_dir / "ideal").glob("l1-*.npz"))
            if not l1_paths:
                raise FileNotFoundError(f"No l1-*.npz files found in {run_dir / 'ideal'}")

            col_frame: list[np.ndarray] = []
            col_obs: list[np.ndarray] = []
            col_ra: list[np.ndarray] = []
            col_dec: list[np.ndarray] = []
            col_instance: list[np.ndarray] = []
            col_src: list[np.ndarray] = []

            for l1_p in l1_paths:
                truth_p = l1_p.with_name(l1_p.name.replace("l1-", "truth-"))
                with np.load(l1_p) as l1, np.load(truth_p) as truth:
                    t_mid = truth["measurement_id"]
                    order = np.argsort(t_mid)
                    tm_sorted = t_mid[order]
                    pos = np.searchsorted(tm_sorted, l1["measurement_id"])
                    if np.any(pos >= len(tm_sorted)) or np.any(tm_sorted[np.minimum(pos, len(tm_sorted) - 1)] != l1["measurement_id"]):
                        raise ValueError(f"{l1_p.name}: measurement without truth")

                    col_frame.append(l1["frame"])
                    col_obs.append(l1["observer"])
                    col_ra.append(l1["ra_rad"])
                    col_dec.append(l1["dec_rad"])
                    col_instance.append(truth["instance_id"][order][pos])
                    col_src.append(l1["measurement_id"])

            frame = np.concatenate(col_frame)
            observer = np.concatenate(col_obs).astype(np.int64)
            ra_rad = np.concatenate(col_ra).astype(np.float64)
            dec_rad = np.concatenate(col_dec).astype(np.float64)
            instance_id = np.concatenate(col_instance).astype(np.int64)
            src_rows = np.concatenate(col_src).astype(np.int64)

            t = frame / fps
            obs_entity_idx = n_objects + observer
            obs_pos_m, _ = traj_reader.sample(t, obs_entity_idx)

            los = np.stack(
                [
                    np.cos(dec_rad) * np.cos(ra_rad),
                    np.cos(dec_rad) * np.sin(ra_rad),
                    np.sin(dec_rad),
                ],
                axis=-1,
            )

            def observer_position_fn(t_q: np.ndarray, obs_q: np.ndarray) -> np.ndarray:
                assert traj_reader is not None
                return traj_reader.sample(t_q, n_objects + obs_q)[0]

        else:
            # rendered run
            scenario_path = run_dir / "scenario.json"
            if not scenario_path.exists():
                raise FileNotFoundError(f"Missing scenario.json in {run_dir}")
            scenario = json.loads(scenario_path.read_text(encoding="utf-8"))
            cameras = Cameras(scenario["observers"])
            fps = float(scenario["fps"])
            total_frames = int(scenario.get("duration_s", 600) * fps)

            meas_folder = run_dir / "capture" / "measurements"
            table = read_measurements(meas_folder)

            scen_obs_ids = [o["observer_id"] for o in scenario["observers"]]
            table_obs_ids = list(table["observers"])
            map_obs = np.array([scen_obs_ids.index(oid) for oid in table_obs_ids], dtype=np.int64)
            mapped_obs = map_obs[table["observer"]]

            # 只取 pixels > 0 且 u、v 有限的列
            valid = (table["pixels"] > 0) & np.isfinite(table["u"]) & np.isfinite(table["v"])
            src_rows = np.flatnonzero(valid).astype(np.int64)
            frame = table["frame"][valid].astype(np.int64)
            t = table["t"][valid].astype(np.float64)
            observer = mapped_obs[valid]
            u = table["u"][valid].astype(np.float64)
            v = table["v"][valid].astype(np.float64)
            obs_pos_m = table["obs_pos_m"][valid].astype(np.float64)
            obs_quat = table["obs_quat_xyzw"][valid].astype(np.float64)

            if "instance_id" in table:
                instance_id = table["instance_id"][valid].astype(np.int64)
            else:
                scen_iids = np.array([o["instance_id"] for o in scenario["objects"]], dtype=np.int64)
                instance_id = scen_iids[table["target"][valid] - 1]

            width = float(cameras.width)
            height = float(cameras.height)
            fx = float(cameras.fx)
            fy = float(cameras.fy)

            # 像素 -> 相機座標方向
            d_cam = np.stack(
                [
                    (u - width / 2.0) / fx,
                    (v - height / 2.0) / fy,
                    np.ones(len(u), dtype=np.float64),
                ],
                axis=-1,
            )
            d_cam /= np.linalg.norm(d_cam, axis=-1, keepdims=True)

            R_body = quat_matrix(obs_quat)
            R_cam = cameras.Rcam[observer]
            Rwc = R_body @ R_cam
            los = np.einsum("nij,nj->ni", Rwc, d_cam)
            los /= np.linalg.norm(los, axis=-1, keepdims=True)

            ra_rad = np.mod(np.arctan2(los[:, 1], los[:, 0]), 2.0 * math.pi)
            dec_rad = np.arcsin(np.clip(los[:, 2], -1.0, 1.0))

            traj_cand = run_dir / "native" / "trajectory.bin"
            if not traj_cand.exists():
                traj_cand = run_dir / "trajectory.bin"
            if traj_cand.exists():
                traj_reader = TrajectoryReader(traj_cand)
                n_objs = len(scenario["objects"])
                def observer_position_fn(t_q: np.ndarray, obs_q: np.ndarray) -> np.ndarray:
                    assert traj_reader is not None
                    return traj_reader.sample(t_q, n_objs + obs_q)[0]
            else:
                def observer_position_fn(t_q: np.ndarray, obs_q: np.ndarray) -> np.ndarray:
                    return np.zeros((len(t_q), 3), dtype=np.float64)

        n_initial = len(frame)
        source_row = src_rows
        is_false_alarm = np.zeros(n_initial, dtype=bool)

        data = {
            "t": t.astype(np.float64),
            "frame": frame.astype(np.int64),
            "observer": observer.astype(np.int64),
            "los": los.astype(np.float64),
            "obs_pos_m": obs_pos_m.astype(np.float64),
            "instance_id": instance_id.astype(np.int64),
            "source_row": source_row.astype(np.int64),
            "is_false_alarm": is_false_alarm.astype(bool),
        }

        # 4. 依序執行 RealismBlock chain
        if len(chain) > 0:
            print(f"[build_tracklets] Applying {len(chain)} error blocks (seed={seed})...", flush=True)
            ctx = {
                "rng": np.random.default_rng(seed),
                "cameras": cameras,
                "fps": fps,
                "total_frames": total_frames,
                "n_observers": len(scenario["observers"]),
                "width": float(cameras.width),
                "height": float(cameras.height),
                "fx": float(cameras.fx),
                "fy": float(cameras.fy),
                "observer_position_fn": observer_position_fn,
            }
            for block in chain:
                data = block.run(data, ctx)

            # 由 los 算 ra、dec
            ra_out = np.mod(np.arctan2(data["los"][:, 1], data["los"][:, 0]), 2.0 * math.pi)
            dec_out = np.arcsin(np.clip(data["los"][:, 2], -1.0, 1.0))
        else:
            # 無 errors 與 errors 全部關閉時走同一段邏輯，保持逐位元相同
            ra_out = ra_rad
            dec_out = dec_rad

    finally:
        if traj_reader is not None:
            try:
                traj_reader.close()
            except Exception:
                pass
            traj_reader = None

    # 5. 寫出 measurements.npz
    _save_npz(
        partial_dir / "measurements.npz",
        observer=data["observer"].astype(np.int64),
        frame=data["frame"].astype(np.int64),
        t=data["t"].astype(np.float64),
        ra=ra_out.astype(np.float64),
        dec=dec_out.astype(np.float64),
        obs_pos_m=data["obs_pos_m"].astype(np.float64),
        instance_id=data["instance_id"].astype(np.int64),
        source_row=data["source_row"].astype(np.int64),
        is_false_alarm=data["is_false_alarm"].astype(bool),
    )

    # 6. Oracle 分組（同觀測者、同 instance_id、frame 連續；假警報不分組）
    print(f"[build_tracklets] Grouping oracle tracklets (min_frames={min_frames})...", flush=True)
    mask_true = (~data["is_false_alarm"]) & (data["instance_id"] >= 0)
    o_tr = data["observer"][mask_true]
    i_tr = data["instance_id"][mask_true]
    f_tr = data["frame"][mask_true]
    t_tr = data["t"][mask_true]
    ra_tr = ra_out[mask_true]
    dec_tr = dec_out[mask_true]

    if len(o_tr) > 0:
        order = np.lexsort((f_tr, i_tr, o_tr))
        o_s = o_tr[order]
        i_s = i_tr[order]
        f_s = f_tr[order]
        t_s = t_tr[order]
        ra_s = ra_tr[order]
        dec_s = dec_tr[order]

        cut = np.r_[True, (o_s[1:] != o_s[:-1]) | (i_s[1:] != i_s[:-1]) | (f_s[1:] - f_s[:-1] != 1)]
        starts_idx = np.flatnonzero(cut)
        ends_idx = np.r_[starts_idx[1:], len(o_s)]
    else:
        starts_idx = np.empty(0, dtype=np.int64)
        ends_idx = np.empty(0, dtype=np.int64)

    rows_tid: list[int] = []
    rows_obs: list[int] = []
    rows_start: list[int] = []
    rows_count: list[int] = []
    rows_ra_rate: list[float] = []
    rows_dec_rate: list[float] = []
    rows_truth_iid: list[int] = []

    t_segments: list[np.ndarray] = []
    ra_segments: list[np.ndarray] = []
    dec_segments: list[np.ndarray] = []

    curr_start = 0
    next_tid = 0

    for a, b in zip(starts_idx, ends_idx):
        n_pts = int(b - a)
        if n_pts >= min_frames:
            t_seg = t_s[a:b]
            ra_seg = ra_s[a:b]
            dec_seg = dec_s[a:b]

            poly_ra = np.polyfit(t_seg, np.unwrap(ra_seg), deg=1)
            poly_dec = np.polyfit(t_seg, dec_seg, deg=1)

            rows_tid.append(next_tid)
            rows_obs.append(int(o_s[a]))
            rows_truth_iid.append(int(i_s[a]))
            rows_start.append(curr_start)
            rows_count.append(n_pts)
            rows_ra_rate.append(float(poly_ra[0]))
            rows_dec_rate.append(float(poly_dec[0]))

            t_segments.append(t_seg)
            ra_segments.append(ra_seg)
            dec_segments.append(dec_seg)

            curr_start += n_pts
            next_tid += 1

    t_concat = np.concatenate(t_segments) if t_segments else np.empty(0, dtype=np.float64)
    ra_concat = np.concatenate(ra_segments) if ra_segments else np.empty(0, dtype=np.float64)
    dec_concat = np.concatenate(dec_segments) if dec_segments else np.empty(0, dtype=np.float64)

    # 7. 寫出 tracklets.npz 與 truth.npz
    _save_npz(
        partial_dir / "tracklets.npz",
        tracklet_id=np.asarray(rows_tid, dtype=np.int64),
        observer=np.asarray(rows_obs, dtype=np.int64),
        start=np.asarray(rows_start, dtype=np.int64),
        count=np.asarray(rows_count, dtype=np.int64),
        ra_rate=np.asarray(rows_ra_rate, dtype=np.float64),
        dec_rate=np.asarray(rows_dec_rate, dtype=np.float64),
        t=t_concat.astype(np.float64),
        ra=ra_concat.astype(np.float64),
        dec=dec_concat.astype(np.float64),
    )

    _save_npz(
        partial_dir / "truth.npz",
        tracklet_id=np.asarray(rows_tid, dtype=np.int64),
        instance_id=np.asarray(rows_truth_iid, dtype=np.int64),
    )

    # 8. 寫出 manifest.json
    try:
        from adapter.provenance import git_state
        commit = git_state(_SIM_ROOT)["commit"]
    except Exception:
        commit = "unknown"

    manifest_data: dict[str, Any] = {
        "status": "completed",
        "source": source,
        "grouping": "oracle",
        "min_frames": min_frames,
        "errors": cfg,
        "seed": seed,
        "tracklets": int(next_tid),
        "measurements": int(len(data["frame"])),
        "in_tracklets": int(curr_start),
        "commit": commit,
    }

    (partial_dir / "manifest.json").write_text(
        json.dumps(manifest_data, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    # 9. 原子更名
    os.replace(str(partial_dir), str(out_dir))
    print(f"[build_tracklets] Completed: {next_tid} tracklets written to {out_dir}", flush=True)

    return manifest_data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build tracklets with error injection interfaces (T13).")
    parser.add_argument("--run", required=True, type=Path, help="Run directory")
    parser.add_argument("--source", choices=["ideal", "rendered"], default="ideal", help="Measurement source")
    parser.add_argument("--errors", type=Path, default=None, help="Path to errors JSON config")
    parser.add_argument("--min-frames", type=int, default=2, help="Minimum frames per tracklet")
    args = parser.parse_args()

    report = build(args.run, source=args.source, errors=args.errors, min_frames=args.min_frames)
    print(json.dumps(report, indent=2, ensure_ascii=False))
