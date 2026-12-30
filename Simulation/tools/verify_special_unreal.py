"""Acceptance tests for T08 special orbits and model scaling in Unreal (verify_special_unreal.py).

判準：
1. scaling：照 A 逐個目標比對 scene.json 的 scale_xyz 與 world.json motion 的 scale、radius_m（相對差 < 1e-9）；至少一個目標有 size_m。
2. ideal_acceleration_bound：照 B 檢查 acc_bound 與 manifest 逐項相同；再做獨立暴力檢查：對渲染 run 的 scenario 與 trajectory，在 600 秒內每一幀（frame/fps）、每個觀測者、每個目標，用與 IdealGeometry.evaluate 相同的公式（Cameras(observers).pose、投影 u, v、在影像內 = z > 0 且 0 ≤ u < width 且 0 ≤ v < height、受光、未被地球擋）算可見列（分批向量化，不要逐列迴圈），與理想層 run 的 l1 + truth 列（以 measurement_id 對應 instance_id）比對：暴力可見的 (frame, observer, instance_id) 必須全部出現在理想層（篩選不得漏列）。回報兩邊列數。
3. families_in_unreal：渲染 run 的 manifest status completed；對 hyperbolic、comet、high_ellipse、debris 四類，各至少有一個 context_event：其目標屬於該類、visible_frames ≥ 2、directories 中至少一個事件資料夾在 capture manifest 的 events 裡且該事件 boundary_complete 為 true。回報每類的事件數。
4. compare_unclassified：對同一 scenario 與 trajectory 跑 600 秒理想層，compare(渲染 run, 理想 run, min_visible_pixels, merge_gap_frames = 2·pad_frames（取自 run 的 manifest run_config）)，unclassified_frames == 0 且 unclassified_events == 0。回報 counts 與 reasons。完整結果存到暫存資料夾的 compare-special.json。
5. debris_separate_masks：量測表中同一 (觀測者, frame) 有 ≥ 2 個碎片目標（orbit_class debris）pixels > 0 的影格至少 1 個；這些影格中每個碎片的 target 值都不同、每個 (觀測者, frame, target) 只有一列、instance_id 與 scenario 一致。回報這種影格數與同時出現的最多碎片數。
6. validation：渲染 run 的 validation.json 通過（passed 為 true）。
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime
import json
import math
from pathlib import Path
import sys
import traceback
from typing import Any

import numpy as np

# ── sys.path：讓 tools.*, adapter.*, blocks.* 等都找得到 ──────────────────────────
_SIM_ROOT = Path(__file__).resolve().parents[1]
if str(_SIM_ROOT) not in sys.path:
    sys.path.insert(0, str(_SIM_ROOT))

_TOTAL_CHECKS = 6


# ═══════════════════════════════════════════════════════════════════════════════
# 判準執行框架
# ═══════════════════════════════════════════════════════════════════════════════

class CheckResult:
    def __init__(self, name: str):
        self.name = name
        self.passed = False
        self.detail = ""
        self.value: Any = None
        self.threshold: Any = None


def _banner(idx: int, name: str) -> None:
    pct = int(round((idx - 1) / _TOTAL_CHECKS * 100))
    print(f"\n[{idx}/{_TOTAL_CHECKS} {pct}%] {name}")


def _result_line(cr: CheckResult) -> None:
    tag = "PASS" if cr.passed else "FAIL"
    print(f"  value={cr.value}  threshold={cr.threshold}  → {tag}")
    if cr.detail:
        print(f"  {cr.detail}")


def _make_output_root() -> Path:
    ts = datetime.now().strftime("%Y%m%dT%H%M%S")
    p = _SIM_ROOT / "outputs" / f"verify-special-unreal-{ts}"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _get_model_info(model_id: str, scenario: dict[str, Any], rendered_run: Path) -> tuple[list[float], list[float]]:
    """取得目標模型的 dimensions_m 與 body_from_asset.translation_m。"""
    # 1. 優先檢查 rendered_run 內封包路徑
    pkg_native = rendered_run / "native" / "packages" / model_id
    for candidate in [pkg_native / "model.json", pkg_native / "package.json"]:
        if candidate.exists():
            try:
                doc = json.loads(candidate.read_text(encoding="utf-8"))
                if "dimensions_m" in doc:
                    dims = [float(x) for x in doc["dimensions_m"]]
                    trans = [float(x) for x in doc.get("body_from_asset", {}).get("translation_m", [0.0, 0.0, 0.0])]
                    return dims, trans
            except Exception:
                pass

    # 2. 依 scenario.json 的 model_packages 定位
    for pkg in scenario.get("model_packages", []):
        if pkg.get("model_id") == model_id:
            rel_man = pkg.get("manifest", "")
            cand_paths = [
                (rendered_run / "scenario.json").parent / rel_man,
                _SIM_ROOT / rel_man.lstrip("/\\"),
                _SIM_ROOT / rel_man,
            ]
            for cp in cand_paths:
                if cp.exists():
                    try:
                        doc = json.loads(cp.read_text(encoding="utf-8"))
                        if "dimensions_m" in doc:
                            dims = [float(x) for x in doc["dimensions_m"]]
                            trans = [float(x) for x in doc.get("body_from_asset", {}).get("translation_m", [0.0, 0.0, 0.0])]
                            return dims, trans
                    except Exception:
                        pass

    # 3. 專案標準路徑 fallback
    cand_roots = [
        _SIM_ROOT / "model-packages" / model_id / "model.json",
        _SIM_ROOT / "model-packages" / f"{model_id}-source-pbr" / "model.json",
    ]
    for cp in cand_roots:
        if cp.exists():
            try:
                doc = json.loads(cp.read_text(encoding="utf-8"))
                if "dimensions_m" in doc:
                    dims = [float(x) for x in doc["dimensions_m"]]
                    trans = [float(x) for x in doc.get("body_from_asset", {}).get("translation_m", [0.0, 0.0, 0.0])]
                    return dims, trans
            except Exception:
                pass

    raise FileNotFoundError(f"Could not find model.json with dimensions_m for model_id '{model_id}'")


def _ensure_ideal_run(rendered_run: Path, out_root: Path) -> Path:
    """在暫存目錄執行 600 秒理想層量測（out_dir 必須在執行前不存在）。"""
    ideal_dir = out_root / "ideal_600s"
    manifest_path = ideal_dir / "manifest.json"
    if not manifest_path.exists():
        from tools.run_ideal_measurements import run as run_ideal

        scen_path = rendered_run / "scenario.json"
        traj_path = rendered_run / "native" / "trajectory.bin"
        if not scen_path.exists():
            raise FileNotFoundError(f"Missing scenario.json: {scen_path}")
        if not traj_path.exists():
            raise FileNotFoundError(f"Missing trajectory.bin: {traj_path}")
        run_ideal(str(scen_path), str(traj_path), str(ideal_dir), duration=600)
    return ideal_dir


# ═══════════════════════════════════════════════════════════════════════════════
# 檢查函式
# ═══════════════════════════════════════════════════════════════════════════════

def check_scaling(rendered_run: Path | None) -> CheckResult:
    """判準 1：scaling。

    照 A 逐個目標比對 scene.json 的 scale_xyz 與 world.json motion 的 scale、radius_m（相對差 < 1e-9）；
    至少一個目標有 size_m。
    """
    cr = CheckResult("scaling")
    cr.threshold = (
        "scene.json scale_xyz == [k, k, k] and world.json motion scale == k, "
        "radius_m == hypot(dims)/2*k + hypot(trans)*k (rel_diff < 1e-9); >= 1 target has size_m"
    )
    if rendered_run is None or not rendered_run.exists():
        cr.passed = False
        cr.value = "MISSING_RENDERED_RUN"
        cr.detail = f"--rendered-run not provided or does not exist ({rendered_run})"
        return cr

    scen_path = rendered_run / "scenario.json"
    scene_path = rendered_run / "native" / "scene.json"
    world_path = rendered_run / "native" / "world.json"

    if not scen_path.exists():
        raise FileNotFoundError(f"Missing scenario.json: {scen_path}")
    if not scene_path.exists():
        raise FileNotFoundError(f"Missing native/scene.json: {scene_path}")
    if not world_path.exists():
        raise FileNotFoundError(f"Missing native/world.json: {world_path}")

    scenario = json.loads(scen_path.read_text(encoding="utf-8"))
    scene = json.loads(scene_path.read_text(encoding="utf-8"))
    world = json.loads(world_path.read_text(encoding="utf-8"))

    scen_objects = scenario.get("objects", [])
    scene_objects = scene.get("objects", [])
    world_motion = world.get("motion", [])

    if len(scene_objects) != len(scen_objects):
        raise ValueError(
            f"scene.json objects count {len(scene_objects)} != scenario objects count {len(scen_objects)}"
        )
    if len(world_motion) < len(scen_objects):
        raise ValueError(
            f"world.json motion count {len(world_motion)} < scenario objects count {len(scen_objects)}"
        )

    model_cache: dict[str, tuple[list[float], list[float]]] = {}
    has_any_size_m = False
    scaled_targets = 0

    for i, obj in enumerate(scen_objects):
        m_id = obj.get("model_id", "")
        if m_id not in model_cache:
            model_cache[m_id] = _get_model_info(m_id, scenario, rendered_run)
        dims, trans = model_cache[m_id]
        hypot_dims = math.hypot(*dims)
        hypot_trans = math.hypot(*trans)

        size_m = obj.get("size_m")
        scene_obj = scene_objects[i]
        motion = world_motion[i]

        if size_m is not None:
            has_any_size_m = True
            scaled_targets += 1
            k = float(size_m) / hypot_dims

            if "scale_xyz" not in scene_obj:
                raise ValueError(
                    f"Target #{i} (instance_id={obj.get('instance_id')}) has size_m={size_m} but scene.json lacks scale_xyz"
                )
            scale_xyz = scene_obj["scale_xyz"]
            if len(scale_xyz) != 3:
                raise ValueError(f"Target #{i} scene scale_xyz length {len(scale_xyz)} != 3")
            for j in range(3):
                val = float(scale_xyz[j])
                diff = abs(val - k) / max(abs(k), 1e-12)
                if diff >= 1e-9:
                    raise ValueError(
                        f"Target #{i} scene scale_xyz[{j}]={val} != expected k={k} (rel_diff={diff:.3e} >= 1e-9)"
                    )

            if "scale" not in motion:
                raise ValueError(f"Target #{i} world.json motion lacks scale")
            m_scale = float(motion["scale"])
            diff_scale = abs(m_scale - k) / max(abs(k), 1e-12)
            if diff_scale >= 1e-9:
                raise ValueError(
                    f"Target #{i} motion scale={m_scale} != expected k={k} (rel_diff={diff_scale:.3e} >= 1e-9)"
                )

            expected_radius = (hypot_dims / 2.0) * k + hypot_trans * k
            if "radius_m" not in motion:
                raise ValueError(f"Target #{i} world.json motion lacks radius_m")
            m_radius = float(motion["radius_m"])
            diff_radius = abs(m_radius - expected_radius) / max(abs(expected_radius), 1e-12)
            if diff_radius >= 1e-9:
                raise ValueError(
                    f"Target #{i} motion radius_m={m_radius} != expected {expected_radius} (rel_diff={diff_radius:.3e} >= 1e-9)"
                )
        else:
            if "scale_xyz" in scene_obj:
                raise ValueError(
                    f"Target #{i} has no size_m but scene.json has scale_xyz: {scene_obj['scale_xyz']}"
                )
            if "scale" in motion:
                m_scale = float(motion["scale"])
                diff_scale = abs(m_scale - 1.0)
                if diff_scale >= 1e-9:
                    raise ValueError(
                        f"Target #{i} has no size_m but motion scale={m_scale} != 1.0 (diff={diff_scale:.3e})"
                    )
            expected_radius = (hypot_dims / 2.0) + hypot_trans
            if "radius_m" not in motion:
                raise ValueError(f"Target #{i} world.json motion lacks radius_m")
            m_radius = float(motion["radius_m"])
            diff_radius = abs(m_radius - expected_radius) / max(abs(expected_radius), 1e-12)
            if diff_radius >= 1e-9:
                raise ValueError(
                    f"Target #{i} motion radius_m={m_radius} != expected {expected_radius} (rel_diff={diff_radius:.3e} >= 1e-9)"
                )

    if not has_any_size_m:
        raise ValueError("At least one target must have size_m in scenario.json")

    cr.passed = True
    cr.value = f"targets={len(scen_objects)}, scaled_targets={scaled_targets}, max_rel_diff < 1e-9"
    cr.detail = (
        f"All {len(scen_objects)} targets match A: scene.json scale_xyz and world.json motion "
        f"scale and radius_m verified within relative difference < 1e-9. {scaled_targets} targets have size_m."
    )
    return cr


def check_ideal_acceleration_bound(rendered_run: Path | None, out_root: Path) -> CheckResult:
    """判準 2：ideal_acceleration_bound。

    照 B 檢查 acc_bound 與 manifest 逐項相同；再做獨立暴力檢查：對渲染 run 的 scenario 與 trajectory，
    在 600 秒內每一幀、每個觀測者、每個目標，用與 IdealGeometry.evaluate 相同的公式算可見列（分批向量化），
    比對暴力可見的 (frame, observer, instance_id) 必須全部出現在理想層。
    """
    cr = CheckResult("ideal_acceleration_bound")
    cr.threshold = (
        "acc_bound == bounds[i].max_acceleration_m_s2; acc_bound_source == 'trajectory_manifest'; "
        "brute-force visible rows fully subset of ideal layer visible rows"
    )
    if rendered_run is None or not rendered_run.exists():
        cr.passed = False
        cr.value = "MISSING_RENDERED_RUN"
        cr.detail = f"--rendered-run not provided or does not exist ({rendered_run})"
        return cr

    scen_path = rendered_run / "scenario.json"
    traj_path = rendered_run / "native" / "trajectory.bin"
    man_path = rendered_run / "native" / "manifest.json"

    if not scen_path.exists():
        raise FileNotFoundError(f"Missing scenario.json: {scen_path}")
    if not traj_path.exists():
        raise FileNotFoundError(f"Missing native/trajectory.bin: {traj_path}")
    if not man_path.exists():
        raise FileNotFoundError(f"Missing native/manifest.json: {man_path}")

    scenario = json.loads(scen_path.read_text(encoding="utf-8"))
    nat_manifest = json.loads(man_path.read_text(encoding="utf-8"))
    bounds = nat_manifest.get("bounds", [])

    from blocks.ideal_geometry import Cameras, IdealGeometry, R_EARTH_M
    from blocks.trajectory_reader import TrajectoryReader

    reader = TrajectoryReader(traj_path)
    try:
        geo = IdealGeometry(scenario, reader)
        if geo.acc_bound_source != "trajectory_manifest":
            raise ValueError(
                f"IdealGeometry.acc_bound_source is '{geo.acc_bound_source}', expected 'trajectory_manifest'"
            )
        expected_count = len(scenario["objects"]) + len(scenario["observers"])
        if len(geo.acc_bound) != expected_count:
            raise ValueError(
                f"acc_bound length {len(geo.acc_bound)} != expected {expected_count}"
            )
        for i in range(expected_count):
            expected_val = float(bounds[i]["max_acceleration_m_s2"])
            if not math.isclose(geo.acc_bound[i], expected_val, rel_tol=1e-9):
                raise ValueError(
                    f"acc_bound[{i}]={geo.acc_bound[i]} != manifest bounds[{i}]={expected_val}"
                )
    finally:
        pass

    # 取得 600s 理想層結果
    ideal_dir = _ensure_ideal_run(rendered_run, out_root)
    ideal_rows_set: set[tuple[int, int, int]] = set()

    for l1_path in sorted((ideal_dir / "ideal").glob("l1-*.npz")):
        truth_path = l1_path.with_name(l1_path.name.replace("l1-", "truth-"))
        with np.load(l1_path) as l1_z, np.load(truth_path) as tr_z:
            m_l1 = l1_z["measurement_id"]
            f_l1 = l1_z["frame"]
            obs_l1 = l1_z["observer"]
            m_tr = tr_z["measurement_id"]
            inst_tr = tr_z["instance_id"]
            if len(m_l1) > 0:
                if np.array_equal(m_l1, m_tr):
                    for f_val, o_val, inst_val in zip(f_l1, obs_l1, inst_tr):
                        ideal_rows_set.add((int(f_val), int(o_val), int(inst_val)))
                else:
                    tr_map = dict(zip(m_tr.tolist(), inst_tr.tolist()))
                    for f_val, o_val, mid in zip(f_l1, obs_l1, m_l1):
                        if mid in tr_map:
                            ideal_rows_set.add((int(f_val), int(o_val), int(tr_map[mid])))

    # 獨立暴力檢查：600 秒內分批向量化計算每一幀、每個觀測者、每個目標
    fps = float(scenario.get("fps", 30))
    duration = 600.0
    total_frames = round(duration * fps)
    objects = scenario.get("objects", [])
    observers = scenario.get("observers", [])
    N = len(objects)
    M = len(observers)
    sun_idx = N + M
    cams = Cameras(observers)
    inst_ids = np.array([o["instance_id"] for o in objects], dtype=np.int64)

    brute_force_set: set[tuple[int, int, int]] = set()
    batch_frames = 600  # 20 秒一批（600 幀），30 批跑完 600 秒

    try:
        for f_start in range(0, total_frames, batch_frames):
            f_end = min(f_start + batch_frames, total_frames)
            f_batch = np.arange(f_start, f_end, dtype=np.int64)
            t = f_batch / fps

            # 觀測者相機中心位置與姿態：(B_f, M, 3)
            pc, _ = reader.sample(t[:, None], (N + np.arange(M))[None, :])
            Rwc, off = cams.pose(t[:, None], np.arange(M)[None, :])
            c = pc + off

            # 目標世界位置：(B_f, N, 3)
            po, _ = reader.sample(t[:, None], np.arange(N)[None, :])

            # 太陽世界位置：(B_f, 3)
            ps, _ = reader.sample(t, np.full_like(t, sun_idx, dtype=int))

            # 相機到目標視線向量：(B_f, M, N, 3)
            dp = po[:, None, :, :] - c[:, :, None, :]

            # 轉相機座標：Rwc.T @ dp -> (B_f, M, N, 3)
            cv = np.einsum("fmji,fmnj->fmni", Rwc, dp)
            zc = cv[..., 2]

            with np.errstate(divide="ignore", invalid="ignore"):
                u = cams.fx * cv[..., 0] / zc + cams.width / 2.0
                v = cams.fy * cv[..., 1] / zc + cams.height / 2.0

            inside = (zc > 0) & (u >= 0) & (u < cams.width) & (v >= 0) & (v < cams.height)
            if not np.any(inside):
                continue

            f_idx, m_idx, n_idx = np.where(inside)
            sub_po = po[f_idx, n_idx]
            sub_c = c[f_idx, m_idx]
            sub_dp = dp[f_idx, m_idx, n_idx]
            sub_ps = ps[f_idx]

            ps_norm = np.linalg.norm(sub_ps, axis=1, keepdims=True)
            shat = sub_ps / ps_norm
            along = np.einsum("ki,ki->k", sub_po, shat)
            perp = np.linalg.norm(sub_po - along[:, None] * shat, axis=1)
            sunlit = (along > 0) | (perp > R_EARTH_M)

            dp_dp = np.einsum("ki,ki->k", sub_dp, sub_dp)
            tau = np.clip(-np.einsum("ki,ki->k", sub_c, sub_dp) / dp_dp, 0.0, 1.0)
            occluded = np.linalg.norm(sub_c + tau[:, None] * sub_dp, axis=1) < R_EARTH_M

            vis = sunlit & (~occluded)
            vis_k = np.flatnonzero(vis)
            for k in vis_k:
                brute_force_set.add((
                    int(f_batch[f_idx[k]]),
                    int(m_idx[k]),
                    int(inst_ids[n_idx[k]]),
                ))
    finally:
        reader.close()

    missing_in_ideal = brute_force_set - ideal_rows_set
    if missing_in_ideal:
        raise ValueError(
            f"Brute-force found {len(missing_in_ideal)} visible rows missing in ideal layer! Examples: {list(missing_in_ideal)[:5]}"
        )

    cr.passed = True
    cr.value = (
        f"acc_bound_matches=True, source={geo.acc_bound_source}, "
        f"brute_force_rows={len(brute_force_set)}, ideal_rows={len(ideal_rows_set)}, missing_in_ideal=0"
    )
    cr.detail = (
        f"acc_bound verified against native manifest ({len(bounds)} entities). "
        f"Brute-force check across {total_frames} frames ({M} observers, {N} targets) found "
        f"{len(brute_force_set)} visible rows; ideal layer has {len(ideal_rows_set)} rows; "
        f"all brute-force visible rows are present in the ideal layer (0 omitted)."
    )
    return cr


def check_families_in_unreal(rendered_run: Path | None) -> CheckResult:
    """判準 3：families_in_unreal。

    渲染 run 的 manifest status completed；對 hyperbolic、comet、high_ellipse、debris 四類，
    各至少有一個 context_event：其目標屬於該類、visible_frames ≥ 2、directories 中至少一個事件資料夾
    在 capture manifest 的 events 裡且該事件 boundary_complete 為 true。回報每類的事件數。
    """
    cr = CheckResult("families_in_unreal")
    cr.threshold = (
        "manifest status completed; each family (hyperbolic, comet, high_ellipse, debris) "
        "has >= 1 qualifying context_event (visible_frames >= 2, directory in capture events with boundary_complete == True)"
    )
    if rendered_run is None or not rendered_run.exists():
        cr.passed = False
        cr.value = "MISSING_RENDERED_RUN"
        cr.detail = f"--rendered-run not provided or does not exist ({rendered_run})"
        return cr

    man_path = rendered_run / "manifest.json"
    if not man_path.exists():
        raise FileNotFoundError(f"Missing manifest.json: {man_path}")
    manifest = json.loads(man_path.read_text(encoding="utf-8"))
    if manifest.get("status") != "completed":
        raise ValueError(f"Manifest status is not completed: {manifest.get('status')}")

    cap_man_path = rendered_run / "capture" / "manifest.json"
    if not cap_man_path.exists():
        raise FileNotFoundError(f"Missing capture/manifest.json: {cap_man_path}")
    cap_manifest = json.loads(cap_man_path.read_text(encoding="utf-8"))

    boundary_complete_dirs: set[str] = set()
    for ev in cap_manifest.get("events", []):
        if ev.get("boundary_complete") is True:
            d_str = ev.get("directory", "")
            p = Path(d_str)
            p = (rendered_run / p).resolve() if not p.is_absolute() else p.resolve()
            boundary_complete_dirs.add(str(p))

    scen_path = rendered_run / "scenario.json"
    scenario = json.loads(scen_path.read_text(encoding="utf-8"))
    inst_to_family = {
        obj["instance_id"]: obj.get("orbit_class") for obj in scenario.get("objects", [])
    }

    target_families = ("hyperbolic", "comet", "high_ellipse", "debris")
    counts_by_family = {fam: 0 for fam in target_families}

    for ce in cap_manifest.get("context_events", []):
        inst = ce.get("instance_id")
        fam = inst_to_family.get(inst)
        if fam not in counts_by_family:
            continue

        vis_frames = ce.get("visible_frames", 0)
        if vis_frames < 2:
            continue

        has_boundary_complete = False
        for d in ce.get("directories", []):
            dp = Path(d)
            dp = (rendered_run / dp).resolve() if not dp.is_absolute() else dp.resolve()
            if str(dp) in boundary_complete_dirs:
                has_boundary_complete = True
                break

        if has_boundary_complete:
            counts_by_family[fam] += 1

    missing_families = [fam for fam in target_families if counts_by_family[fam] < 1]
    if missing_families:
        raise ValueError(
            f"Families with 0 qualifying context_events: {missing_families}. Current counts: {counts_by_family}"
        )

    cr.passed = True
    cr.value = f"counts={counts_by_family}"
    cr.detail = (
        f"Manifest status is completed. Qualifying context_events count per special family: "
        f"{counts_by_family}. All 4 families have >= 1 event with visible_frames >= 2 and boundary_complete == True."
    )
    return cr


def check_compare_unclassified(rendered_run: Path | None, out_root: Path) -> CheckResult:
    """判準 4：compare_unclassified。

    對同一 scenario 與 trajectory 跑 600 秒理想層，compare(渲染 run, 理想 run, min_visible_pixels,
    merge_gap_frames = 2·pad_frames（取自 run 的 manifest run_config）)，unclassified_frames == 0 且 unclassified_events == 0。
    回報 counts 與 reasons。完整結果存到暫存資料夾的 compare-special.json。
    """
    cr = CheckResult("compare_unclassified")
    cr.threshold = "unclassified_frames == 0 and unclassified_events == 0"
    if rendered_run is None or not rendered_run.exists():
        cr.passed = False
        cr.value = "MISSING_RENDERED_RUN"
        cr.detail = f"--rendered-run not provided or does not exist ({rendered_run})"
        return cr

    ideal_dir = _ensure_ideal_run(rendered_run, out_root)

    man_path = rendered_run / "manifest.json"
    manifest = json.loads(man_path.read_text(encoding="utf-8"))
    run_cfg = manifest.get("run_config", {})
    trigger_cfg = run_cfg.get("trigger", {})
    min_visible_pixels = int(trigger_cfg.get("min_visible_pixels", 1))
    pad_frames = int(trigger_cfg.get("pad_frames", 5))
    merge_gap_frames = 2 * pad_frames

    from tools.compare_events import compare

    cmp_res = compare(
        str(rendered_run),
        str(ideal_dir),
        min_visible_pixels=min_visible_pixels,
        merge_gap_frames=merge_gap_frames,
    )

    save_path = out_root / "compare-special.json"
    save_path.write_text(json.dumps(cmp_res, indent=2, ensure_ascii=False), encoding="utf-8")

    counts = cmp_res.get("counts", {})
    reasons = cmp_res.get("reasons", {})
    unclass_frames = cmp_res.get("unclassified_frames", -1)
    unclass_events = cmp_res.get("unclassified_events", -1)

    if unclass_frames != 0:
        raise ValueError(f"unclassified_frames expected 0, got {unclass_frames}")
    if unclass_events != 0:
        raise ValueError(f"unclassified_events expected 0, got {unclass_events}")

    cr.passed = True
    cr.value = (
        f"unclassified_frames={unclass_frames}, unclassified_events={unclass_events}, "
        f"matched_events={counts.get('matched_events', 0)}"
    )
    cr.detail = f"counts={counts}, reasons={reasons}, saved={save_path}"
    return cr


def check_debris_separate_masks(rendered_run: Path | None) -> CheckResult:
    """判準 5：debris_separate_masks。

    量測表中同一 (觀測者, frame) 有 ≥ 2 個碎片目標（orbit_class debris）pixels > 0 的影格至少 1 個；
    這些影格中每個碎片的 target 值都不同、每個 (觀測者, frame, target) 只有一列、instance_id 與 scenario 一致。
    回報這種影格數與同時出現的最多碎片數。
    """
    cr = CheckResult("debris_separate_masks")
    cr.threshold = (
        ">= 1 (observer, frame) has >= 2 debris targets with pixels > 0; "
        "distinct target values per frame; 1 row per (obs, frame, target); instance_id consistent with scenario"
    )
    if rendered_run is None or not rendered_run.exists():
        cr.passed = False
        cr.value = "MISSING_RENDERED_RUN"
        cr.detail = f"--rendered-run not provided or does not exist ({rendered_run})"
        return cr

    scen_path = rendered_run / "scenario.json"
    scenario = json.loads(scen_path.read_text(encoding="utf-8"))
    debris_tgt_to_inst: dict[int, int] = {}
    for idx, obj in enumerate(scenario.get("objects", [])):
        if obj.get("orbit_class") == "debris":
            debris_tgt_to_inst[idx + 1] = int(obj["instance_id"])

    if not debris_tgt_to_inst:
        raise ValueError("Scenario contains no debris objects (orbit_class == 'debris')")

    from adapter.measurements import read_measurements

    meas_dir = rendered_run / "capture" / "measurements"
    if not meas_dir.exists():
        raise FileNotFoundError(f"Missing measurements directory: {meas_dir}")
    table = read_measurements(meas_dir)

    observers = np.asarray(table.get("observer", []))
    frames = np.asarray(table.get("frame", []))
    targets = np.asarray(table.get("target", []))
    pixels = np.asarray(table.get("pixels", []))
    has_inst = "instance_id" in table and len(table["instance_id"]) == len(frames)
    insts = np.asarray(table["instance_id"]) if has_inst else None

    debris_target_set = set(debris_tgt_to_inst.keys())
    debris_mask = (pixels > 0) & np.isin(targets, list(debris_target_set))

    sel_obs = observers[debris_mask]
    sel_frames = frames[debris_mask]
    sel_targets = targets[debris_mask]
    sel_insts = insts[debris_mask] if insts is not None else None

    frames_map: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)
    for i in range(len(sel_obs)):
        o = int(sel_obs[i])
        f = int(sel_frames[i])
        t = int(sel_targets[i])
        inst = int(sel_insts[i]) if sel_insts is not None else debris_tgt_to_inst[t]
        frames_map[(o, f)].append((t, inst))

    qualifying_frames = {k: v for k, v in frames_map.items() if len(v) >= 2}

    if not qualifying_frames:
        raise ValueError(
            "Found 0 (observer, frame) occurrences with >= 2 debris targets having pixels > 0"
        )

    for (o, f), t_inst_list in qualifying_frames.items():
        tgts = [t for t, _ in t_inst_list]
        if len(tgts) != len(set(tgts)):
            raise ValueError(f"Observer {o} frame {f} has duplicate target values: {tgts}")
        for t, inst in t_inst_list:
            expected_inst = debris_tgt_to_inst[t]
            if inst != expected_inst:
                raise ValueError(
                    f"Observer {o} frame {f} target {t} instance_id={inst} != expected {expected_inst}"
                )

    debris_triplets = list(zip(sel_obs.tolist(), sel_frames.tolist(), sel_targets.tolist()))
    if len(debris_triplets) != len(set(debris_triplets)):
        raise ValueError("Duplicate (observer, frame, target) rows detected in measurement table for debris")

    qualifying_count = len(qualifying_frames)
    max_debris_count = max(len(v) for v in qualifying_frames.values())

    cr.passed = True
    cr.value = f"qualifying_frames={qualifying_count}, max_simultaneous_debris={max_debris_count}"
    cr.detail = (
        f"Found {qualifying_count} (observer, frame) occurrences with >= 2 debris targets (max {max_debris_count} concurrent). "
        f"All targets distinct per frame, exactly one row per (obs, frame, target), and instance_id matches scenario."
    )
    return cr


def check_validation(rendered_run: Path | None) -> CheckResult:
    """判準 6：validation。

    渲染 run 的 validation.json 通過（passed 為 true）。
    """
    cr = CheckResult("validation")
    cr.threshold = "rendered run validation.json passed == True"
    if rendered_run is None or not rendered_run.exists():
        cr.passed = False
        cr.value = "MISSING_RENDERED_RUN"
        cr.detail = f"--rendered-run not provided or does not exist ({rendered_run})"
        return cr

    val_path = rendered_run / "validation.json"
    if not val_path.exists():
        raise FileNotFoundError(f"Missing validation.json: {val_path}")

    val_doc = json.loads(val_path.read_text(encoding="utf-8"))
    passed = val_doc.get("passed")
    if passed is not True:
        raise ValueError(f"validation.json passed is not True: {passed}")

    cr.passed = True
    cr.value = f"passed={passed}"
    summary = val_doc.get("summary", "")
    cr.detail = f"validation.json passed is True. {summary}"
    return cr


# ═══════════════════════════════════════════════════════════════════════════════
# main
# ═══════════════════════════════════════════════════════════════════════════════

def main() -> None:
    parser = argparse.ArgumentParser(
        description="verify_special_unreal.py — T08 acceptance tests for special orbits and model scaling in Unreal"
    )
    parser.add_argument(
        "--rendered-run",
        type=Path,
        default=None,
        help="T08 渲染 run 目錄路徑（必填；若不存在或未提供，相關判準 FAIL 並說明）",
    )
    parser.add_argument(
        "--quick",
        action="store_true",
        help="快速模式（相容旗標）",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=_SIM_ROOT / "docs" / "validation" / "special-unreal.json",
        help="JSON 報告輸出路徑（預設：Simulation/docs/validation/special-unreal.json）",
    )
    args = parser.parse_args()

    out_root = _make_output_root()

    print(f"Output root  : {out_root}")
    print(f"Rendered run : {args.rendered_run}")
    print(f"Quick mode   : {args.quick}")

    results: list[CheckResult] = []

    # ── 1. scaling ───────────────────────────────────────────────────────────
    _banner(1, "scaling")
    cr1 = CheckResult("scaling")
    try:
        cr1 = check_scaling(args.rendered_run)
    except Exception:
        cr1.passed = False
        cr1.detail = traceback.format_exc()
        cr1.value = "ERROR"
    _result_line(cr1)
    results.append(cr1)

    # ── 2. ideal_acceleration_bound ──────────────────────────────────────────
    _banner(2, "ideal_acceleration_bound")
    cr2 = CheckResult("ideal_acceleration_bound")
    try:
        cr2 = check_ideal_acceleration_bound(args.rendered_run, out_root)
    except Exception:
        cr2.passed = False
        cr2.detail = traceback.format_exc()
        cr2.value = "ERROR"
    _result_line(cr2)
    results.append(cr2)

    # ── 3. families_in_unreal ────────────────────────────────────────────────
    _banner(3, "families_in_unreal")
    cr3 = CheckResult("families_in_unreal")
    try:
        cr3 = check_families_in_unreal(args.rendered_run)
    except Exception:
        cr3.passed = False
        cr3.detail = traceback.format_exc()
        cr3.value = "ERROR"
    _result_line(cr3)
    results.append(cr3)

    # ── 4. compare_unclassified ──────────────────────────────────────────────
    _banner(4, "compare_unclassified")
    cr4 = CheckResult("compare_unclassified")
    try:
        cr4 = check_compare_unclassified(args.rendered_run, out_root)
    except Exception:
        cr4.passed = False
        cr4.detail = traceback.format_exc()
        cr4.value = "ERROR"
    _result_line(cr4)
    results.append(cr4)

    # ── 5. debris_separate_masks ─────────────────────────────────────────────
    _banner(5, "debris_separate_masks")
    cr5 = CheckResult("debris_separate_masks")
    try:
        cr5 = check_debris_separate_masks(args.rendered_run)
    except Exception:
        cr5.passed = False
        cr5.detail = traceback.format_exc()
        cr5.value = "ERROR"
    _result_line(cr5)
    results.append(cr5)

    # ── 6. validation ────────────────────────────────────────────────────────
    _banner(6, "validation")
    cr6 = CheckResult("validation")
    try:
        cr6 = check_validation(args.rendered_run)
    except Exception:
        cr6.passed = False
        cr6.detail = traceback.format_exc()
        cr6.value = "ERROR"
    _result_line(cr6)
    results.append(cr6)

    # ── 彙總報告 ─────────────────────────────────────────────────────────────
    all_passed = all(r.passed for r in results)
    status = "passed" if all_passed else "failed"

    checks_dict: dict[str, Any] = {}
    for r in results:
        checks_dict[r.name] = {
            "value": r.value,
            "threshold": r.threshold,
            "passed": r.passed,
            "detail": r.detail,
        }

    report = {
        "status": status,
        "evidence_label": "project-validated",
        "thresholds_label": "inference",
        "quick_mode": args.quick,
        "output_root": str(out_root),
        "rendered_run": str(args.rendered_run) if args.rendered_run else None,
        "checks": checks_dict,
    }

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    print(f"\n{'='*60}")
    print(f"結果：{status.upper()}  ({sum(r.passed for r in results)}/{len(results)} 通過)")
    print(f"報告：{args.report}")
    print(f"暫存：{out_root}")

    if not all_passed:
        sys.exit(1)


if __name__ == "__main__":
    main()
