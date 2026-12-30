"""Simulation run acceptance report generator (T09).

Usage:
    python Simulation/tools/summarize_run.py --run <run_dir> [--ideal <ideal_dir>] [--benchmark <benchmark.json>]

API:
    from tools.summarize_run import summarize
    report_dict = summarize(run_dir, ideal_dir=None, benchmark=None)
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import sys
from typing import Any

_TOOLS_DIR = Path(__file__).resolve().parent
_SIM_ROOT = _TOOLS_DIR.parent
_REPO_ROOT = _SIM_ROOT.parent

if str(_SIM_ROOT) not in sys.path:
    sys.path.insert(0, str(_SIM_ROOT))

import numpy as np
from blocks.ideal_geometry import camera_rates, one_rate
from replay.event_recorder import m1_event_bytes
from tools.verify_image_geometry import section as geometry_section


def _load_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _is_subpath(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def _format_bytes(b: int | float) -> str:
    if b < 1024:
        return f"{b:.0f} B"
    elif b < 1024 * 1024:
        return f"{b / 1024:.2f} KB"
    elif b < 1024 * 1024 * 1024:
        return f"{b / (1024 * 1024):.2f} MB"
    else:
        return f"{b / (1024 * 1024 * 1024):.2f} GB"


def summarize(
    run_dir: str | Path,
    ideal_dir: str | Path | None = None,
    benchmark: str | Path | dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate acceptance-report.md and acceptance-report.json for a rendered run."""
    run_path = Path(run_dir).resolve()
    if not run_path.is_dir():
        raise FileNotFoundError(f"Run directory not found: {run_path}")

    ideal_path = Path(ideal_dir).resolve() if ideal_dir is not None else None
    if ideal_path is not None and not ideal_path.is_dir():
        raise FileNotFoundError(f"Ideal run directory not found: {ideal_path}")

    manifest = _load_json(run_path / "manifest.json")
    scenario = _load_json(run_path / "scenario.json")
    timing = _load_json(run_path / "timing.json")
    cap_manifest = _load_json(run_path / "capture" / "manifest.json")

    # ─────────────────────────────────────────────────────────────────────────────
    # 1. 概要 (Summary)
    # ─────────────────────────────────────────────────────────────────────────────
    status = manifest.get("status") or timing.get("status") or "unknown"
    pv = manifest.get("program_version")
    if isinstance(pv, dict):
        commit = pv.get("commit") or "unknown"
        tag = pv.get("tag")
        dirty = bool(pv.get("dirty", False))
    elif isinstance(pv, str):
        commit = pv
        tag = None
        dirty = False
    else:
        commit = "unknown"
        tag = None
        dirty = False

    scenario_id = (
        manifest.get("scenario_id")
        or scenario.get("scenario_id")
        or "unknown"
    )
    observers_cnt = (
        manifest.get("observers")
        or len(scenario.get("observers", []))
    )
    targets_cnt = (
        manifest.get("population")
        or len(scenario.get("objects", []))
    )
    duration_s = float(
        manifest.get("requested_duration_s")
        or manifest.get("elapsed_world_s")
        or scenario.get("duration_s")
        or 0.0
    )
    wall_s = float(
        manifest.get("total_wall_s")
        or timing.get("total_wall_s")
        or 0.0
    )
    speed_x = float(
        manifest.get("simulation_seconds_per_wall_second")
        or (duration_s / wall_s if wall_s > 0 else 0.0)
    )

    summary_data = {
        "status": status,
        "commit": commit,
        "tag": tag,
        "dirty": dirty,
        "scenario_id": scenario_id,
        "observers": int(observers_cnt),
        "targets": int(targets_cnt),
        "duration_s": duration_s,
        "wall_s": wall_s,
        "speed_ratio": speed_x,
    }

    # ─────────────────────────────────────────────────────────────────────────────
    # 2. 資料大小 (Data Sizes)
    # ─────────────────────────────────────────────────────────────────────────────
    events_list = cap_manifest.get("events", [])
    m1_event_dirs: set[Path] = set()
    full_event_dirs: set[Path] = set()
    for ev in events_list:
        d_str = ev.get("directory")
        if not d_str:
            continue
        d_path = Path(d_str)
        if not d_path.is_absolute():
            d_path = (run_path / d_path).resolve()
        else:
            d_path = d_path.resolve()
        if ev.get("storage") == "m1_subset":
            m1_event_dirs.add(d_path)
        else:
            full_event_dirs.add(d_path)

    meas_dir = (run_path / "capture" / "measurements").resolve()
    alt_meas_dir = (run_path / "measurements").resolve()
    world_dir = (run_path / "world").resolve()
    native_dir = (run_path / "native").resolve()

    bytes_by_cat = {
        "events_m1": 0,
        "events_full": 0,
        "measurements": 0,
        "world": 0,
        "native": 0,
        "other": 0,
    }

    for f in run_path.rglob("*"):
        if not f.is_file():
            continue
        f_res = f.resolve()
        f_sz = f.stat().st_size

        if any(_is_subpath(f_res, d) for d in m1_event_dirs):
            bytes_by_cat["events_m1"] += f_sz
        elif any(_is_subpath(f_res, d) for d in full_event_dirs):
            bytes_by_cat["events_full"] += f_sz
        elif _is_subpath(f_res, meas_dir) or (alt_meas_dir.is_dir() and _is_subpath(f_res, alt_meas_dir)):
            bytes_by_cat["measurements"] += f_sz
        elif _is_subpath(f_res, world_dir):
            bytes_by_cat["world"] += f_sz
        elif _is_subpath(f_res, native_dir):
            bytes_by_cat["native"] += f_sz
        else:
            bytes_by_cat["other"] += f_sz

    total_bytes = sum(bytes_by_cat.values())

    m1_subset_bytes = 0
    m1_subset_frames = 0
    total_event_frames = 0

    for ev in events_list:
        d_str = ev.get("directory")
        f_list = ev.get("frames", [])
        f_cnt = len(f_list)
        if f_cnt == 0:
            if "first_visible_world_frame" in ev and "last_visible_world_frame" in ev:
                f_cnt = max(0, ev["last_visible_world_frame"] - ev["first_visible_world_frame"] + 1)
        total_event_frames += f_cnt

        if not d_str:
            continue
        d_path = Path(d_str)
        if not d_path.is_absolute():
            d_path = (run_path / d_path).resolve()
        else:
            d_path = d_path.resolve()
        if not d_path.is_dir():
            continue

        if ev.get("storage") == "m1_subset":
            m1_subset_bytes += sum(f.stat().st_size for f in d_path.rglob("*") if f.is_file())
        else:
            m1_subset_bytes += m1_event_bytes(d_path)
        m1_subset_frames += f_cnt

    bytes_per_m1_frame = (m1_subset_bytes / m1_subset_frames) if m1_subset_frames > 0 else 0.0
    sim_hours = duration_s / 3600.0 if duration_s > 0 else 0.0
    if sim_hours > 0:
        event_frames_per_sim_hour = total_event_frames / sim_hours
        projected_m1_bytes_per_sim_hour = event_frames_per_sim_hour * bytes_per_m1_frame
    else:
        event_frames_per_sim_hour = 0.0
        projected_m1_bytes_per_sim_hour = 0.0

    cat_details = {}
    for cat_name, b in bytes_by_cat.items():
        cat_details[cat_name] = {
            "bytes": b,
            "mb": round(b / (1024 * 1024), 2),
            "ratio_pct": round(100.0 * b / total_bytes, 2) if total_bytes > 0 else 0.0,
        }

    data_size_data = {
        "categories": cat_details,
        "total": {
            "bytes": total_bytes,
            "mb": round(total_bytes / (1024 * 1024), 2),
            "ratio_pct": 100.0 if total_bytes > 0 else 0.0,
        },
        "projection": {
            "bytes_per_m1_frame": round(bytes_per_m1_frame, 2),
            "total_event_frames": total_event_frames,
            "event_frames_per_sim_hour": round(event_frames_per_sim_hour, 2),
            "projected_m1_bytes_per_sim_hour": round(projected_m1_bytes_per_sim_hour, 2),
            "projected_m1_mb_per_sim_hour": round(projected_m1_bytes_per_sim_hour / (1024 * 1024), 2),
        },
    }

    # ─────────────────────────────────────────────────────────────────────────────
    # 3. 各階段用時 (Phase Timing)
    # ─────────────────────────────────────────────────────────────────────────────
    t_traj = float(manifest.get("trajectory_precompute_wall_s") or 0.0)
    t_native = float(manifest.get("native_finished_at_wall_s") or 0.0)
    t_drained = float(manifest.get("consumer_drained_at_wall_s") or 0.0)
    t_total = float(manifest.get("total_wall_s") or timing.get("total_wall_s") or wall_s)

    t_native_exec = t_native
    t_consumer_drain = max(0.0, t_drained - t_native) if (t_drained and t_native) else 0.0
    t_finalization = max(0.0, t_total - t_drained) if (t_total and t_drained) else 0.0

    phase_timing_data = {
        "trajectory_precompute_s": round(t_traj, 2),
        "native_execution_s": round(t_native_exec, 2),
        "consumer_drain_s": round(t_consumer_drain, 2),
        "finalization_s": round(t_finalization, 2),
        "total_wall_s": round(t_total, 2),
    }

    # ─────────────────────────────────────────────────────────────────────────────
    # 4. 瓶頸分析 (Bottleneck Analysis)
    # ─────────────────────────────────────────────────────────────────────────────
    native_session = manifest.get("native_session", {})
    backpressure_ticks = (
        int(native_session.get("backpressure_ticks", 0))
        if isinstance(native_session, dict)
        else 0
    )

    max_backlog = 0
    obs_path = run_path / "pipeline-observations.jsonl"
    if obs_path.is_file():
        try:
            with obs_path.open("r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    row = json.loads(line)
                    nat = row.get("native_captures", 0)
                    con = row.get("consumed_captures", 0)
                    diff = nat - con
                    if diff > max_backlog:
                        max_backlog = diff
        except Exception:
            pass

    rc = manifest.get("run_config", {})
    consumer_cfg = rc.get("consumer", {}) if isinstance(rc, dict) else {}
    max_in_flight = int(
        consumer_cfg.get("max_in_flight")
        or manifest.get("consumer", {}).get("max_in_flight")
        or 32
    )
    half_capacity = max_in_flight / 2.0

    bench_bottleneck = None
    bench_source = None
    if benchmark is not None:
        if isinstance(benchmark, dict):
            bench_bottleneck = benchmark.get("recommendations", {}).get("bottleneck")
            bench_source = "benchmark dict"
        else:
            bp = Path(benchmark)
            if bp.is_file():
                try:
                    b_doc = json.loads(bp.read_text(encoding="utf-8"))
                    bench_bottleneck = b_doc.get("recommendations", {}).get("bottleneck")
                    bench_source = str(bp)
                except Exception:
                    pass
    elif (run_path / "benchmark.json").is_file():
        try:
            b_doc = json.loads((run_path / "benchmark.json").read_text(encoding="utf-8"))
            bench_bottleneck = b_doc.get("recommendations", {}).get("bottleneck")
            bench_source = str(run_path / "benchmark.json")
        except Exception:
            pass

    if backpressure_ticks > 0 or max_backlog >= half_capacity:
        bottleneck_judgment = "consumer (CPU／磁碟)"
        bottleneck_key = "consumer"
        reasons = []
        if backpressure_ticks > 0:
            reasons.append(f"backpressure_ticks={backpressure_ticks} > 0")
        if max_backlog >= half_capacity:
            reasons.append(f"最大 backlog {max_backlog} ≥ consumer.max_in_flight 的一半 ({half_capacity:.1f})")
        basis = "；".join(reasons)
    elif bench_bottleneck:
        bottleneck_judgment = f"{bench_bottleneck} (跑分建議)"
        bottleneck_key = bench_bottleneck
        basis = f"無背壓且 backlog 未達門檻，依硬體跑分 ({bench_source}) recommendations.bottleneck 判定為 {bench_bottleneck}"
    else:
        bottleneck_judgment = "renderer (GPU)"
        bottleneck_key = "renderer"
        basis = "無背壓 (backpressure_ticks=0) 且 backlog 未達門檻，無跑分資料，預設為 renderer (GPU)"

    bottleneck_data = {
        "bottleneck": bottleneck_key,
        "judgment_zh": bottleneck_judgment,
        "basis": basis,
        "max_backlog": int(max_backlog),
        "backpressure_ticks": int(backpressure_ticks),
        "max_in_flight": max_in_flight,
        "threshold_backlog": half_capacity,
        "benchmark_bottleneck": bench_bottleneck,
    }

    # ─────────────────────────────────────────────────────────────────────────────
    # 5. 事件統計 (Event Counts)
    # ─────────────────────────────────────────────────────────────────────────────
    objects = scenario.get("objects", [])
    target_orbit_class: dict[int, str] = {}
    for obj in objects:
        iid = obj.get("instance_id")
        if iid is not None:
            target_orbit_class[iid] = obj.get("orbit_class") or "unknown"

    context_events = cap_manifest.get("context_events", [])
    if not context_events:
        try:
            from adapter.context_events import rendered_pair_events
            context_events = rendered_pair_events(run_path)
        except Exception:
            context_events = []

    kept_events = cap_manifest.get("events", [])
    orbit_filter = cap_manifest.get("orbit_usable_filter", {})
    rejected_events = orbit_filter.get("rejected_events", []) if isinstance(orbit_filter, dict) else []

    retained_dirs = set()
    for ke in kept_events:
        d = ke.get("directory")
        if d:
            retained_dirs.add(os.path.normpath(str(d)).replace("\\", "/"))
            try:
                rel = os.path.relpath(Path(d), run_path).replace("\\", "/")
                retained_dirs.add(rel)
            except Exception:
                pass

    all_classes = set(target_orbit_class.values())
    for cev in context_events:
        iid = cev.get("instance_id")
        cls_name = target_orbit_class.get(iid, "unknown")
        all_classes.add(cls_name)

    standard_order = ["bound", "high_ellipse", "hyperbolic", "comet", "debris", "unknown"]
    sorted_classes = sorted(all_classes, key=lambda c: (standard_order.index(c) if c in standard_order else 99, c))

    events_by_class: dict[str, dict[str, int]] = {
        c: {"context_events": 0, "visible_ge_2": 0, "retained_by_filter": 0}
        for c in sorted_classes
    }

    for cev in context_events:
        iid = cev.get("instance_id")
        cls_name = target_orbit_class.get(iid, "unknown")
        if cls_name not in events_by_class:
            events_by_class[cls_name] = {"context_events": 0, "visible_ge_2": 0, "retained_by_filter": 0}
        events_by_class[cls_name]["context_events"] += 1
        vis_f = int(cev.get("visible_frames", 0))
        if vis_f >= 2:
            events_by_class[cls_name]["visible_ge_2"] += 1

        dirs = cev.get("directories", [])
        is_retained = False
        for d in dirs:
            norm_d = os.path.normpath(str(d)).replace("\\", "/")
            if norm_d in retained_dirs or (run_path / d).is_dir():
                is_retained = True
                break
        if is_retained:
            events_by_class[cls_name]["retained_by_filter"] += 1

    scenario_observers = scenario.get("observers", [])
    obs_ids = [o["observer_id"] for o in scenario_observers if "observer_id" in o]
    if not obs_ids:
        obs_ids = sorted(list({e.get("observer_id") for e in kept_events if e.get("observer_id")} |
                              {e.get("observer_id") for e in rejected_events if e.get("observer_id")}))

    per_camera_events: dict[str, dict[str, int]] = {}
    for oid in obs_ids:
        k_cnt = sum(1 for e in kept_events if e.get("observer_id") == oid)
        r_cnt = sum(1 for e in rejected_events if e.get("observer_id") == oid)
        per_camera_events[oid] = {
            "kept_events": k_cnt,
            "rejected_events": r_cnt,
            "total_events": k_cnt + r_cnt,
        }

    events_totals = {
        "context_events": sum(v["context_events"] for v in events_by_class.values()),
        "visible_ge_2": sum(v["visible_ge_2"] for v in events_by_class.values()),
        "retained_by_filter": sum(v["retained_by_filter"] for v in events_by_class.values()),
        "camera_kept": sum(v["kept_events"] for v in per_camera_events.values()),
        "camera_rejected": sum(v["rejected_events"] for v in per_camera_events.values()),
        "camera_total": sum(v["total_events"] for v in per_camera_events.values()),
    }

    events_data = {
        "by_orbit_class": events_by_class,
        "per_camera": per_camera_events,
        "totals": events_totals,
    }

    # ─────────────────────────────────────────────────────────────────────────────
    # 6. 和理想層預期的比較 (Comparison with Ideal Layer)
    # ─────────────────────────────────────────────────────────────────────────────
    ideal_comparison_data = None
    if ideal_path is not None:
        ideal_events_file = ideal_path / "events.jsonl"
        fps = float(one_rate(camera_rates(scenario)))
        max_run_frames = round(duration_s * fps)

        ideal_events_raw = []
        if ideal_events_file.is_file():
            try:
                with ideal_events_file.open("r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line:
                            ideal_events_raw.append(json.loads(line))
            except Exception:
                pass

        ideal_usable_by_class: dict[str, int] = {c: 0 for c in sorted_classes}
        for iev in ideal_events_raw:
            fvf = int(iev.get("first_visible_frame", 0))
            if fvf >= max_run_frames:
                continue
            iid = int(iev.get("instance_id", 0))
            cls_name = target_orbit_class.get(iid, "unknown")
            if cls_name not in ideal_usable_by_class:
                ideal_usable_by_class[cls_name] = 0

            vis = iev.get("visible_frames")
            if vis is None:
                vis = int(iev.get("last_visible_frame", 0)) - fvf + 1
            if vis >= 2:
                ideal_usable_by_class[cls_name] += 1

        rendered_usable_by_class: dict[str, int] = {c: 0 for c in sorted_classes}
        for cev in context_events:
            fvf = int(cev.get("first_visible_frame", 0))
            if fvf >= max_run_frames:
                continue
            iid = int(cev.get("instance_id", 0))
            cls_name = target_orbit_class.get(iid, "unknown")
            if cls_name not in rendered_usable_by_class:
                rendered_usable_by_class[cls_name] = 0
            if int(cev.get("visible_frames", 0)) >= 2:
                rendered_usable_by_class[cls_name] += 1

        comp_classes = sorted(
            set(ideal_usable_by_class.keys()) | set(rendered_usable_by_class.keys()),
            key=lambda c: (standard_order.index(c) if c in standard_order else 99, c),
        )

        comparison_by_class = {}
        for c in comp_classes:
            iu = ideal_usable_by_class.get(c, 0)
            ru = rendered_usable_by_class.get(c, 0)
            ratio = (ru / iu) if iu > 0 else (1.0 if ru == 0 else None)
            diff = ru - iu
            comparison_by_class[c] = {
                "ideal_usable": iu,
                "rendered_usable": ru,
                "ratio": round(ratio, 4) if ratio is not None else None,
                "difference": diff,
            }

        total_iu = sum(ideal_usable_by_class.values())
        total_ru = sum(rendered_usable_by_class.values())
        total_ratio = (total_ru / total_iu) if total_iu > 0 else (1.0 if total_ru == 0 else None)
        total_diff = total_ru - total_iu

        ideal_comparison_data = {
            "ideal_dir": str(ideal_path),
            "max_run_frames": max_run_frames,
            "by_orbit_class": comparison_by_class,
            "totals": {
                "ideal_usable": total_iu,
                "rendered_usable": total_ru,
                "ratio": round(total_ratio, 4) if total_ratio is not None else None,
                "difference": total_diff,
            },
            "note": "理想層不考慮像素大小，差異的原因可用 tools/compare_events.py 逐影格歸因。",
        }

    # ─────────────────────────────────────────────────────────────────────────────
    # 7. 帶回檔案清單 (Bring-back List)
    # ─────────────────────────────────────────────────────────────────────────────
    bench_file_to_check = None
    if benchmark is not None and not isinstance(benchmark, dict):
        bench_file_to_check = Path(benchmark)
    elif (run_path / "benchmark.json").is_file():
        bench_file_to_check = run_path / "benchmark.json"

    env_check_path = _SIM_ROOT / ".setup-cache" / "environment-check.json"

    target_files = [
        ("acceptance-report.md", run_path / "acceptance-report.md", "驗收報告 Markdown 檔"),
        ("acceptance-report.json", run_path / "acceptance-report.json", "驗收報告結構化 JSON 檔"),
        ("manifest.json", run_path / "manifest.json", "執行摘要與環境紀錄"),
        ("timing.json", run_path / "timing.json", "各階段牆鐘計時"),
        ("validation.json", run_path / "validation.json", "產出資料一致性驗證結果"),
        ("run-config.json", run_path / "run-config.json", "執行設定檔複本"),
        ("geometry-report.md", run_path / "geometry-report.md", "影像幾何驗證（計畫書第 3.2 節）"),
        ("geometry-report.json", run_path / "geometry-report.json", "影像幾何驗證的數值"),
    ]
    if bench_file_to_check is not None:
        target_files.append(("benchmark.json", bench_file_to_check, "硬體跑分結果"))
    else:
        target_files.append(("benchmark.json", run_path / "benchmark.json", "硬體跑分結果（若有）"))

    target_files.append(("environment-check.json", env_check_path, "實驗室環境檢查紀錄（若存在）"))

    bring_back_list = []
    for name, p, desc in target_files:
        exists = p.is_file()
        if name in ("acceptance-report.md", "acceptance-report.json"):
            exists = True
        sz = p.stat().st_size if p.is_file() else 0
        try:
            rel_p = str(p.relative_to(run_path)).replace("\\", "/")
        except ValueError:
            try:
                rel_p = str(p.relative_to(_REPO_ROOT)).replace("\\", "/")
            except ValueError:
                rel_p = str(p).replace("\\", "/")

        bring_back_list.append({
            "name": name,
            "path": rel_p,
            "absolute_path": str(p).replace("\\", "/"),
            "description": desc,
            "exists": exists,
            "size_bytes": sz,
            "size_formatted": _format_bytes(sz) if sz > 0 else ("(本工具產生)" if name.startswith("acceptance-report") else "-"),
        })

    # Written by tools/verify_image_geometry.py before this report; the per-crossing list stays in that file.
    geometry_path = run_path / "geometry-report.json"
    geometry_data, geometry_lines = None, [
        "*沒有 `geometry-report.json`：還沒有檢查，或最近一次檢查中途停止。先執行 `tools/verify_image_geometry.py --run <這次執行>`，再重做本報告。*"]
    if geometry_path.is_file():
        try:
            geometry_data = {k: v for k, v in json.loads(geometry_path.read_text(encoding="utf-8")).items() if k != "crossings"}
            geometry_lines = geometry_section(geometry_data)
        except Exception as error:  # damaged, or written by a version with other fields: the rest of this report is still needed
            reason = f"{type(error).__name__}: {error}"
            geometry_data = {"status": "unusable", "reason": reason}
            geometry_lines = [f"**無法使用**：`geometry-report.json` 讀不懂（{reason}），這次沒有影像幾何的結論。重新執行 `tools/verify_image_geometry.py --run <這次執行>`，再重做本報告。"]

    # Assemble structured dict
    report_dict = {
        "schema": "bastion.acceptance-report/1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "run_dir": str(run_path).replace("\\", "/"),
        "summary": summary_data,
        "data_size": data_size_data,
        "phase_timing": phase_timing_data,
        "bottleneck": bottleneck_data,
        "events": events_data,
        "ideal_comparison": ideal_comparison_data,
        "image_geometry": geometry_data,
        "bring_back_files": bring_back_list,
    }

    # ─────────────────────────────────────────────────────────────────────────────
    # Format Markdown Report
    # ─────────────────────────────────────────────────────────────────────────────
    md_lines = []
    md_lines.append(f"# 驗收報告 (Acceptance Report): `{scenario_id}`\n")
    md_lines.append(f"- 產生時間 (UTC)：`{report_dict['generated_at_utc']}`")
    md_lines.append(f"- 執行目錄：`{report_dict['run_dir']}`\n")

    # 1. 概要
    md_lines.append("## 1. 概要\n")
    tag_str = f" (tag: `{tag}`)" if tag else ""
    dirty_str = " (dirty)" if dirty else ""
    commit_display = f"`{commit}`{tag_str}{dirty_str}"
    md_lines.append("| 項目 | 數值 |")
    md_lines.append("|---|---|")
    md_lines.append(f"| 執行狀態 (Status) | `{status}` |")
    md_lines.append(f"| 程式版本 (Commit / Tag) | {commit_display} |")
    md_lines.append(f"| 情境識別碼 (Scenario ID) | `{scenario_id}` |")
    md_lines.append(f"| 觀測者數量 (Observers) | {observers_cnt} |")
    md_lines.append(f"| 目標數量 (Targets) | {targets_cnt} |")
    md_lines.append(f"| 模擬時長 (Duration) | {duration_s:.1f} 秒 ({duration_s / 3600.0:.2f} 小時) |")
    md_lines.append(f"| 牆鐘時間 (Wall Time) | {wall_s:.2f} 秒 ({wall_s / 60.0:.2f} 分鐘) |")
    md_lines.append(f"| 模擬對牆鐘速度 (Speed Ratio) | {speed_x:.2f}× |")
    md_lines.append("")

    # 2. 資料大小
    md_lines.append("## 2. 資料大小\n")
    md_lines.append("| 類別 (Category) | 大小 (MB) | 佔比 (%) | 說明 |")
    md_lines.append("|---|---|---|---|")
    cat_desc = {
        "events_m1": "m1_subset 精簡事件資料夾",
        "events_full": "full 完整事件資料夾",
        "measurements": "capture/measurements 二進位量測表",
        "world": "world/ 物理真值日誌與地圖",
        "native": "native/ 軌跡與 Unreal 輸出（含 trajectory.bin）",
        "other": "其餘設定檔、摘要與執行報告",
    }
    for c_name in ("events_m1", "events_full", "measurements", "world", "native", "other"):
        c_info = cat_details.get(c_name, {"mb": 0.0, "ratio_pct": 0.0})
        md_lines.append(f"| `{c_name}` | {c_info['mb']:.2f} MB | {c_info['ratio_pct']:.2f}% | {cat_desc[c_name]} |")
    md_lines.append(f"| **總計 (Total)** | **{data_size_data['total']['mb']:.2f} MB** | **100.00%** | **全目錄總量** |")
    md_lines.append("")

    md_lines.append("### M1 儲存推估")
    md_lines.append(f"- **M1 每幀平均位元組**：{bytes_per_m1_frame:.1f} bytes/frame")
    md_lines.append(f"- **總錄影影格數**：{total_event_frames} frames")
    md_lines.append(f"- **每模擬小時錄影影格數**：{event_frames_per_sim_hour:.1f} frames/小時")
    md_lines.append(f"- **每模擬小時推估 M1 儲存量**：{data_size_data['projection']['projected_m1_mb_per_sim_hour']:.2f} MB/小時")
    md_lines.append("")

    # 3. 各階段用時
    md_lines.append("## 3. 各階段用時\n")
    md_lines.append("| 階段 (Phase) | 牆鐘用時 (秒) | 佔比 (%) | 計算依據 |")
    md_lines.append("|---|---|---|---|")
    total_w = phase_timing_data["total_wall_s"] if phase_timing_data["total_wall_s"] > 0 else 1.0
    p_traj_pct = (phase_timing_data["trajectory_precompute_s"] / total_w) * 100.0
    p_native_pct = (phase_timing_data["native_execution_s"] / total_w) * 100.0
    p_consumer_pct = (phase_timing_data["consumer_drain_s"] / total_w) * 100.0
    p_final_pct = (phase_timing_data["finalization_s"] / total_w) * 100.0

    md_lines.append(f"| 軌跡準備 (Trajectory Precompute) | {phase_timing_data['trajectory_precompute_s']:.2f} s | {p_traj_pct:.1f}% | `trajectory_precompute_wall_s` |")
    md_lines.append(f"| Unreal 跑完 (Unreal Simulation) | {phase_timing_data['native_execution_s']:.2f} s | {p_native_pct:.1f}% | `native_finished_at_wall_s` |")
    md_lines.append(f"| consumer 收完 (Consumer Drain) | {phase_timing_data['consumer_drain_s']:.2f} s | {p_consumer_pct:.1f}% | `consumer_drained_at_wall_s - native_finished_at_wall_s` |")
    md_lines.append(f"| 收尾（篩選、補欄位、驗證）(Finalization) | {phase_timing_data['finalization_s']:.2f} s | {p_final_pct:.1f}% | `total_wall_s - consumer_drained_at_wall_s` |")
    md_lines.append(f"| **總牆鐘時間 (Total Wall Time)** | **{phase_timing_data['total_wall_s']:.2f} s** | **100.0%** | `total_wall_s` |")
    md_lines.append("")

    # 4. 瓶頸分析
    md_lines.append("## 4. 瓶頸分析\n")
    md_lines.append(f"- **判定瓶頸**：`{bottleneck_judgment}`")
    md_lines.append(f"- **判定依據**：{basis}")
    md_lines.append(f"- **佇列積壓最大值 (Max Backlog)**：`{max_backlog}`（門檻：`{half_capacity:.1f}`，`max_in_flight`: `{max_in_flight}`）")
    md_lines.append(f"- **背壓次數 (Backpressure Ticks)**：`{backpressure_ticks}`")
    if bench_bottleneck:
        md_lines.append(f"- **硬體跑分瓶頸 (Benchmark Bottleneck)**：`{bench_bottleneck}`")
    md_lines.append("")

    # 5. 事件統計
    md_lines.append("## 5. 事件統計\n")
    md_lines.append("### 依軌道類別統計")
    md_lines.append("| 軌道類別 (Orbit Class) | Context Events 總數 | 可見影格 ≥ 2 數 | 所在錄影被篩選保留數 |")
    md_lines.append("|---|---|---|---|")
    for cls_name, c_cnts in events_by_class.items():
        md_lines.append(f"| `{cls_name}` | {c_cnts['context_events']} | {c_cnts['visible_ge_2']} | {c_cnts['retained_by_filter']} |")
    md_lines.append(f"| **總計 (Total)** | **{events_totals['context_events']}** | **{events_totals['visible_ge_2']}** | **{events_totals['retained_by_filter']}** |")
    md_lines.append("")

    md_lines.append("### 每台相機事件統計")
    md_lines.append("| 觀測者 ID (Observer ID) | 篩選保留事件數 (Kept) | 被篩選剔除數 (Rejected) | 總錄影事件數 (Total) |")
    md_lines.append("|---|---|---|---|")
    for oid, cam_counts in per_camera_events.items():
        md_lines.append(f"| `{oid}` | {cam_counts['kept_events']} | {cam_counts['rejected_events']} | {cam_counts['total_events']} |")
    md_lines.append(f"| **總計 (Total)** | **{events_totals['camera_kept']}** | **{events_totals['camera_rejected']}** | **{events_totals['camera_total']}** |")
    md_lines.append("")

    # 6. 和理想層預期的比較
    md_lines.append("## 6. 和理想層預期的比較\n")
    if ideal_comparison_data is not None:
        md_lines.append(f"- **理想層目錄**：`{ideal_comparison_data['ideal_dir']}`")
        md_lines.append(f"- **模擬影格截止界線**：`< {ideal_comparison_data['max_run_frames']}` 影格\n")
        md_lines.append("| 軌道類別 (Orbit Class) | 理想層可定軌數 (≥2 幀) | 渲染可定軌數 (≥2 幀) | 比例 (Rendered/Ideal) | 差異 (Rendered - Ideal) |")
        md_lines.append("|---|---|---|---|---|")
        for cls_name, row in ideal_comparison_data["by_orbit_class"].items():
            ratio_display = f"{row['ratio'] * 100:.1f}%" if row["ratio"] is not None else "-"
            diff_display = f"{row['difference']:+d}" if row["difference"] != 0 else "0"
            md_lines.append(f"| `{cls_name}` | {row['ideal_usable']} | {row['rendered_usable']} | {ratio_display} | {diff_display} |")
        t_row = ideal_comparison_data["totals"]
        t_ratio_disp = f"{t_row['ratio'] * 100:.1f}%" if t_row["ratio"] is not None else "-"
        t_diff_disp = f"{t_row['difference']:+d}" if t_row["difference"] != 0 else "0"
        md_lines.append(f"| **總計 (Total)** | **{t_row['ideal_usable']}** | **{t_row['rendered_usable']}** | **{t_ratio_disp}** | **{t_diff_disp}** |")
        md_lines.append("")
        md_lines.append(f"> **說明**：{ideal_comparison_data['note']}")
    else:
        md_lines.append("*未指定 `--ideal`，跳過與理想層之比對。*")
    md_lines.append("")

    # 7. 影像幾何驗證
    md_lines.append("## 7. 影像幾何驗證\n")
    md_lines.extend(geometry_lines)
    md_lines.append("")

    # 8. 帶回清單
    md_lines.append("## 8. 帶回清單\n")
    md_lines.append("| 檔案名稱 | 相對／參照路徑 | 是否存在 | 檔案大小 | 說明 |")
    md_lines.append("|---|---|---|---|---|")
    for item in bring_back_list:
        exists_str = "是" if item["exists"] else "否"
        md_lines.append(f"| `{item['name']}` | `{item['path']}` | {exists_str} | {item['size_formatted']} | {item['description']} |")
    md_lines.append("")

    md_text = "\n".join(md_lines)
    json_text = json.dumps(report_dict, indent=2, ensure_ascii=False)

    json_path = run_path / "acceptance-report.json"
    md_path = run_path / "acceptance-report.md"

    json_path.write_text(json_text, encoding="utf-8")
    md_path.write_text(md_text, encoding="utf-8")

    return report_dict


def main():
    parser = argparse.ArgumentParser(description="產生渲染 run 的驗收報告 (acceptance-report.md 與 acceptance-report.json)")
    parser.add_argument("--run", type=Path, required=True, help="渲染 run 目錄")
    parser.add_argument("--ideal", type=Path, default=None, help="理想層 run 目錄 (選填)")
    parser.add_argument("--benchmark", type=Path, default=None, help="硬體跑分 benchmark.json 路徑 (選填)")
    args = parser.parse_args()

    summarize(args.run, ideal_dir=args.ideal, benchmark=args.benchmark)
    report_md_path = Path(args.run).resolve() / "acceptance-report.md"
    print(str(report_md_path))


if __name__ == "__main__":
    main()
