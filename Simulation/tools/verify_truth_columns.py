"""Acceptance tests for T12 truth columns in measurement table and ideal layer (verify_truth_columns.py).

判準：
1. independent_1000：純 Python（math 模組、逐筆迴圈）按 02 定義實作所有欄位，抽 1000 筆隨機合理幾何比對：
   角度欄最大差 < 1e-9 rad，angular_rate 相對差 < 1e-9，apparent_mag 差 < 1e-6（兩邊 NaN 算相同），in_eclipse 完全相同。
2. hand_cases：手算已知答案：
   (a) 太陽、觀測者在目標同一側同一方向 → 相位角 0，F(0) = 2/(3π)；
   (b) 相位角 90 度幾何 → 相位角 π/2；
   (c) 目標在背日側 R-1 m → in_eclipse True；R+1 m → False；向日側距離 0 → False；
   (d) 觀測者在 x 軸 7e6 m 視線切過地球邊緣 → earth_limb_angle 約 0（|值| < 1e-9）；
   (e) 已知數值星等：size_m 2, albedo 0.2, 距離 1e6 m, 相位角 0 → 期望值式子直接比對差 < 1e-6。
3. rendered_vs_ideal：以 t01-tracer-20261106b 暫存 run 經 augment 與同情境副本（含 size_m/albedo）跑 600s 理想層，
   依 (observer 索引, frame, instance_id) 配對，配對列數 > 0，各欄最大相對差 < 1e-6（in_eclipse 完全相同，apparent_mag NaN 算相同）。
4. table_version：augment 後 index.json 的 table_version == 2，read_measurements 讀得到新欄位；未 augment 的舊表仍能讀。
5. ideal_truth_columns：理想層 truth npz 有全部新欄位，形狀與 measurement_id 一致。
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import os
import random
import shutil
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

# ── sys.path：讓 blocks.*, tools.*, adapter.*, contracts.* 等都找得到 ─────────────
_SIM_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_SIM_ROOT))
from adapter.fsutil import link_or_copy

_TOTAL_CHECKS = 5

R_EARTH_M = 6378137.0
M_SUN = -26.77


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
    p = _SIM_ROOT / "outputs" / f"verify-truth-columns-{ts}"
    p.mkdir(parents=True, exist_ok=True)
    return p


# ═══════════════════════════════════════════════════════════════════════════════
# 純 Python 獨立實作（math 模組，逐筆計算，不用 numpy 向量化）
# ═══════════════════════════════════════════════════════════════════════════════

def _independent_truth_single(
    obs_pos: tuple[float, float, float],
    obs_vel: tuple[float, float, float],
    tgt_pos: tuple[float, float, float],
    tgt_vel: tuple[float, float, float],
    sun_pos: tuple[float, float, float],
    size_m: float,
    albedo: float,
) -> dict[str, Any]:
    """依 02 定義之純 Python 逐筆參考實作。"""
    # 1. phase_angle_rad: 目標看太陽與看觀測者兩個方向的夾角
    ts_x = sun_pos[0] - tgt_pos[0]
    ts_y = sun_pos[1] - tgt_pos[1]
    ts_z = sun_pos[2] - tgt_pos[2]
    d_ts = math.sqrt(ts_x * ts_x + ts_y * ts_y + ts_z * ts_z)

    to_x = obs_pos[0] - tgt_pos[0]
    to_y = obs_pos[1] - tgt_pos[1]
    to_z = obs_pos[2] - tgt_pos[2]
    d_to = math.sqrt(to_x * to_x + to_y * to_y + to_z * to_z)

    cos_phase = (ts_x * to_x + ts_y * to_y + ts_z * to_z) / (d_ts * d_to)
    cos_phase = max(-1.0, min(1.0, cos_phase))
    phase_angle_rad = math.acos(cos_phase)

    # 2. in_eclipse: 圓柱地影（p · s_hat < 0 且 到地日軸距離 < R_EARTH_M）
    d_sun = math.sqrt(sun_pos[0] * sun_pos[0] + sun_pos[1] * sun_pos[1] + sun_pos[2] * sun_pos[2])
    shat_x = sun_pos[0] / d_sun
    shat_y = sun_pos[1] / d_sun
    shat_z = sun_pos[2] / d_sun

    along = tgt_pos[0] * shat_x + tgt_pos[1] * shat_y + tgt_pos[2] * shat_z
    perp_x = tgt_pos[0] - along * shat_x
    perp_y = tgt_pos[1] - along * shat_y
    perp_z = tgt_pos[2] - along * shat_z
    perp_dist = math.sqrt(perp_x * perp_x + perp_y * perp_y + perp_z * perp_z)

    in_eclipse = bool((along < 0.0) and (perp_dist < R_EARTH_M))

    # 3. sun_angle_rad: 視線（觀測者→目標）與「觀測者→太陽」的夾角
    los_x = tgt_pos[0] - obs_pos[0]
    los_y = tgt_pos[1] - obs_pos[1]
    los_z = tgt_pos[2] - obs_pos[2]
    r = math.sqrt(los_x * los_x + los_y * los_y + los_z * los_z)

    os_x = sun_pos[0] - obs_pos[0]
    os_y = sun_pos[1] - obs_pos[1]
    os_z = sun_pos[2] - obs_pos[2]
    d_os = math.sqrt(os_x * os_x + os_y * os_y + os_z * os_z)

    cos_sun = (los_x * os_x + los_y * os_y + los_z * os_z) / (r * d_os)
    cos_sun = max(-1.0, min(1.0, cos_sun))
    sun_angle_rad = math.acos(cos_sun)

    # 4. earth_limb_angle_rad: 視線與地心方向夾角減 asin(R / ||觀測者位置||)
    d_obs = math.sqrt(obs_pos[0] * obs_pos[0] + obs_pos[1] * obs_pos[1] + obs_pos[2] * obs_pos[2])
    dot_oc = -(los_x * obs_pos[0] + los_y * obs_pos[1] + los_z * obs_pos[2])
    cos_oc = dot_oc / (r * d_obs)
    cos_oc = max(-1.0, min(1.0, cos_oc))
    theta = math.acos(cos_oc)
    sin_limb = R_EARTH_M / d_obs
    sin_limb = max(-1.0, min(1.0, sin_limb))
    earth_limb_angle_rad = theta - math.asin(sin_limb)

    # 5. angular_rate_rad_s: ||dv - (dv · l_hat) l_hat|| / range
    lhat_x = los_x / r
    lhat_y = los_y / r
    lhat_z = los_z / r

    dv_x = tgt_vel[0] - obs_vel[0]
    dv_y = tgt_vel[1] - obs_vel[1]
    dv_z = tgt_vel[2] - obs_vel[2]

    dv_dot_l = dv_x * lhat_x + dv_y * lhat_y + dv_z * lhat_z
    dv_perp_x = dv_x - dv_dot_l * lhat_x
    dv_perp_y = dv_y - dv_dot_l * lhat_y
    dv_perp_z = dv_z - dv_dot_l * lhat_z
    norm_dv_perp = math.sqrt(dv_perp_x * dv_perp_x + dv_perp_y * dv_perp_y + dv_perp_z * dv_perp_z)
    angular_rate_rad_s = norm_dv_perp / r

    # 6. apparent_mag: 漫反射球模型；地影中為 NaN
    if in_eclipse:
        apparent_mag = float("nan")
    else:
        f_phi = (2.0 / (3.0 * math.pi * math.pi)) * (
            (math.pi - phase_angle_rad) * math.cos(phase_angle_rad) + math.sin(phase_angle_rad)
        )
        area_term = albedo * math.pi * ((size_m / 2.0) ** 2) * f_phi
        if area_term <= 0.0 or r <= 0.0:
            apparent_mag = float("nan")
        else:
            apparent_mag = M_SUN - 2.5 * math.log10(area_term) + 5.0 * math.log10(r)

    return {
        "phase_angle_rad": phase_angle_rad,
        "in_eclipse": in_eclipse,
        "sun_angle_rad": sun_angle_rad,
        "earth_limb_angle_rad": earth_limb_angle_rad,
        "angular_rate_rad_s": angular_rate_rad_s,
        "apparent_mag": apparent_mag,
        "size_m": float(size_m),
    }


# ═══════════════════════════════════════════════════════════════════════════════
# 檢查函式
# ═══════════════════════════════════════════════════════════════════════════════

def check_independent_1000() -> CheckResult:
    """判準 1：純 Python 逐筆迴圈實作與 truth_columns 向量化實作比對 1000 筆隨機幾何。"""
    cr = CheckResult("independent_1000")
    cr.threshold = (
        "1000 samples: angle diff < 1e-9 rad, angular_rate rel_diff < 1e-9, "
        "apparent_mag diff < 1e-6 (NaNs match), in_eclipse identical"
    )

    from blocks.truth_columns import truth_columns

    rng = np.random.default_rng(1)
    n = 1000

    # 觀測者半徑 6.9e6..7.2e6 m
    u_obs = rng.normal(size=(n, 3))
    u_obs /= np.linalg.norm(u_obs, axis=1, keepdims=True)
    r_obs = rng.uniform(6.9e6, 7.2e6, size=(n, 1))
    obs_pos = u_obs * r_obs

    # 目標在觀測者附近 1e4..2e6 m
    u_rel = rng.normal(size=(n, 3))
    u_rel /= np.linalg.norm(u_rel, axis=1, keepdims=True)
    d_rel = rng.uniform(1e4, 2e6, size=(n, 1))
    tgt_pos = obs_pos + u_rel * d_rel

    # 太陽在 1.496e11 m 隨機方向
    u_sun = rng.normal(size=(n, 3))
    u_sun /= np.linalg.norm(u_sun, axis=1, keepdims=True)
    sun_pos = u_sun * 1.496e11

    # 速度 7e3 量級
    u_vo = rng.normal(size=(n, 3))
    u_vo /= np.linalg.norm(u_vo, axis=1, keepdims=True)
    obs_vel = u_vo * rng.uniform(7.0e3, 7.8e3, size=(n, 1))

    u_vt = rng.normal(size=(n, 3))
    u_vt /= np.linalg.norm(u_vt, axis=1, keepdims=True)
    tgt_vel = u_vt * rng.uniform(7.0e3, 7.8e3, size=(n, 1))

    size_m = rng.uniform(0.5, 5.0, size=n)
    albedo = rng.uniform(0.05, 0.3, size=n)

    # 逐筆純 Python 計算
    ref_phase = np.empty(n, dtype=np.float64)
    ref_ecl = np.empty(n, dtype=bool)
    ref_sun = np.empty(n, dtype=np.float64)
    ref_limb = np.empty(n, dtype=np.float64)
    ref_rate = np.empty(n, dtype=np.float64)
    ref_mag = np.empty(n, dtype=np.float64)
    ref_size = np.empty(n, dtype=np.float64)

    for i in range(n):
        row = _independent_truth_single(
            (float(obs_pos[i, 0]), float(obs_pos[i, 1]), float(obs_pos[i, 2])),
            (float(obs_vel[i, 0]), float(obs_vel[i, 1]), float(obs_vel[i, 2])),
            (float(tgt_pos[i, 0]), float(tgt_pos[i, 1]), float(tgt_pos[i, 2])),
            (float(tgt_vel[i, 0]), float(tgt_vel[i, 1]), float(tgt_vel[i, 2])),
            (float(sun_pos[i, 0]), float(sun_pos[i, 1]), float(sun_pos[i, 2])),
            float(size_m[i]),
            float(albedo[i]),
        )
        ref_phase[i] = row["phase_angle_rad"]
        ref_ecl[i] = row["in_eclipse"]
        ref_sun[i] = row["sun_angle_rad"]
        ref_limb[i] = row["earth_limb_angle_rad"]
        ref_rate[i] = row["angular_rate_rad_s"]
        ref_mag[i] = row["apparent_mag"]
        ref_size[i] = row["size_m"]

    # 被測函式呼叫
    res = truth_columns(obs_pos, obs_vel, tgt_pos, tgt_vel, sun_pos, size_m, albedo)

    # 比對角度欄
    max_diff_phase = float(np.max(np.abs(res["phase_angle_rad"] - ref_phase)))
    max_diff_sun = float(np.max(np.abs(res["sun_angle_rad"] - ref_sun)))
    max_diff_limb = float(np.max(np.abs(res["earth_limb_angle_rad"] - ref_limb)))
    max_diff_angles = max(max_diff_phase, max_diff_sun, max_diff_limb)

    if max_diff_angles >= 1e-9:
        raise ValueError(
            f"Angle diff >= 1e-9 rad (phase={max_diff_phase:.3e}, sun={max_diff_sun:.3e}, limb={max_diff_limb:.3e})"
        )

    # 比對 angular_rate 相對差
    denom_rate = np.maximum(np.maximum(np.abs(res["angular_rate_rad_s"]), np.abs(ref_rate)), 1e-12)
    max_rel_rate = float(np.max(np.abs(res["angular_rate_rad_s"] - ref_rate) / denom_rate))
    if max_rel_rate >= 1e-9:
        raise ValueError(f"angular_rate rel_diff {max_rel_rate:.3e} >= 1e-9")

    # 比對 in_eclipse（完全相同）
    if not np.array_equal(res["in_eclipse"], ref_ecl):
        mismatches = int(np.sum(res["in_eclipse"] != ref_ecl))
        raise ValueError(f"in_eclipse mismatch count: {mismatches}/{n}")

    # 比對 apparent_mag（兩邊 NaN 算相同，其餘差 < 1e-6）
    nan_res = np.isnan(res["apparent_mag"])
    nan_ref = np.isnan(ref_mag)
    if not np.array_equal(nan_res, nan_ref):
        raise ValueError(
            f"apparent_mag NaN mismatch: res has {int(nan_res.sum())} NaNs, ref has {int(nan_ref.sum())} NaNs"
        )
    valid_mag = ~nan_res
    if valid_mag.any():
        max_diff_mag = float(np.max(np.abs(res["apparent_mag"][valid_mag] - ref_mag[valid_mag])))
    else:
        max_diff_mag = 0.0

    if max_diff_mag >= 1e-6:
        raise ValueError(f"apparent_mag diff {max_diff_mag:.3e} >= 1e-6")

    # size_m 比對
    max_diff_size = float(np.max(np.abs(res["size_m"] - ref_size)))
    if max_diff_size >= 1e-9:
        raise ValueError(f"size_m diff {max_diff_size:.3e} >= 1e-9")

    cr.passed = True
    cr.value = (
        f"max_angle_diff={max_diff_angles:.2e}, max_rate_rel={max_rel_rate:.2e}, "
        f"max_mag_diff={max_diff_mag:.2e}, eclipse_identical=True"
    )
    cr.detail = (
        f"1000 items checked: phase_diff={max_diff_phase:.2e}, sun_diff={max_diff_sun:.2e}, "
        f"limb_diff={max_diff_limb:.2e}, rate_rel={max_rel_rate:.2e}, mag_diff={max_diff_mag:.2e}, "
        f"eclipse matches 100% ({int(ref_ecl.sum())} in eclipse)"
    )
    return cr


def check_hand_cases() -> CheckResult:
    """判準 2：手算已知答案幾何測試。"""
    cr = CheckResult("hand_cases")
    cr.threshold = (
        "(a) phase=0, F(0)=2/(3pi); (b) phase=pi/2; "
        "(c) night R-1 -> True, R+1 -> False, day dist 0 -> False; "
        "(d) limb tangent |limb_angle| < 1e-9; (e) apparent_mag known formula diff < 1e-6"
    )

    from blocks.truth_columns import truth_columns

    # 構造 6 筆手算幾何：
    # 0: (a) & (e) 太陽與觀測者在目標同側同方向，size=2, albedo=0.2, dist=1e6
    # 1: (b) 相位角 90 度
    # 2: (c1) 背日側離軸 R-1 -> in_eclipse True
    # 3: (c2) 背日側離軸 R+1 -> in_eclipse False
    # 4: (c3) 向日側離軸 0 -> in_eclipse False
    # 5: (d) 觀測者在 (7e6, 0, 0)，視線切過地球邊緣

    d_obs_x = 7.0e6
    sin_limb = R_EARTH_M / d_obs_x
    cos_limb = math.sqrt(1.0 - sin_limb * sin_limb)
    # 切點 T 滿足 |T| = R 且 OT ⊥ T：T_x = R²/d = R·sinα，T_y = R·cosα（α = asin(R/d)）
    tangent_tgt = [R_EARTH_M * sin_limb, R_EARTH_M * cos_limb, 0.0]

    obs_pos = np.array([
        [0.0, 8.0e6, 0.0],                          # 0: (a), (e)
        [0.0, 8.0e6, 0.0],                          # 1: (b)
        [-7.0e6, R_EARTH_M - 1.0 + 1.0e5, 0.0],     # 2: (c1)
        [-7.0e6, R_EARTH_M + 1.0 + 1.0e5, 0.0],     # 3: (c2)
        [7.0e6 + 1.0e5, 0.0, 0.0],                  # 4: (c3)
        [d_obs_x, 0.0, 0.0],                        # 5: (d)
    ], dtype=np.float64)

    obs_vel = np.zeros((6, 3), dtype=np.float64)

    tgt_pos = np.array([
        [0.0, 7.0e6, 0.0],                          # 0: (a), (e) (dist 1e6 to obs)
        [0.0, 7.0e6, 0.0],                          # 1: (b)
        [-7.0e6, R_EARTH_M - 1.0, 0.0],             # 2: (c1)
        [-7.0e6, R_EARTH_M + 1.0, 0.0],             # 3: (c2)
        [7.0e6, 0.0, 0.0],                          # 4: (c3)
        tangent_tgt,                                # 5: (d)
    ], dtype=np.float64)

    tgt_vel = np.zeros((6, 3), dtype=np.float64)

    sun_pos = np.array([
        [0.0, 7.0e6 + 1.496e11, 0.0],               # 0: (a), (e) tgt->sun is +y, tgt->obs is +y
        [1.496e11, 7.0e6, 0.0],                     # 1: (b) tgt->sun is +x, tgt->obs is +y (90 deg)
        [1.496e11, 0.0, 0.0],                       # 2: (c1) Sun on +x
        [1.496e11, 0.0, 0.0],                       # 3: (c2) Sun on +x
        [1.496e11, 0.0, 0.0],                       # 4: (c3) Sun on +x
        [1.496e11, 0.0, 0.0],                       # 5: (d)
    ], dtype=np.float64)

    size_m = np.array([2.0, 1.0, 1.0, 1.0, 1.0, 1.0], dtype=np.float64)
    albedo = np.array([0.2, 0.1, 0.1, 0.1, 0.1, 0.1], dtype=np.float64)

    res = truth_columns(obs_pos, obs_vel, tgt_pos, tgt_vel, sun_pos, size_m, albedo)

    errors: list[str] = []

    # (a) 相位角 0，F(0) = 2/(3pi)
    phase_0 = float(res["phase_angle_rad"][0])
    if abs(phase_0 - 0.0) >= 1e-12:
        errors.append(f"(a) phase_angle_rad={phase_0} != 0.0")

    # (b) 相位角 90 度 -> pi/2
    phase_90 = float(res["phase_angle_rad"][1])
    if abs(phase_90 - (math.pi / 2.0)) >= 1e-12:
        errors.append(f"(b) phase_angle_rad={phase_90} != pi/2")

    # (c) 背日側與向日側地影
    ecl_c1 = bool(res["in_eclipse"][2])
    ecl_c2 = bool(res["in_eclipse"][3])
    ecl_c3 = bool(res["in_eclipse"][4])
    if not ecl_c1:
        errors.append("(c) night side R-1 m expected in_eclipse=True, got False")
    if ecl_c2:
        errors.append("(c) night side R+1 m expected in_eclipse=False, got True")
    if ecl_c3:
        errors.append("(c) day side dist 0 expected in_eclipse=False, got True")

    # (d) 視線剛好切過地球邊緣 -> earth_limb_angle 約 0
    limb_angle_d = float(res["earth_limb_angle_rad"][5])
    if abs(limb_angle_d) >= 1e-9:
        errors.append(f"(d) earth_limb_angle_rad={limb_angle_d:.3e} (|val| >= 1e-9)")

    # (e) 已知數值星等：m = -26.77 - 2.5·log10(0.2·π·1·2/(3π)) + 30
    # 常數展開直接算期望值，不呼叫被測函式
    expected_mag = -26.77 - 2.5 * math.log10(0.2 * math.pi * 1.0 * (2.0 / (3.0 * math.pi))) + 30.0
    actual_mag = float(res["apparent_mag"][0])
    mag_diff = abs(actual_mag - expected_mag)
    if mag_diff >= 1e-6:
        errors.append(f"(e) apparent_mag diff={mag_diff:.3e} >= 1e-6 (actual={actual_mag}, expected={expected_mag})")

    cr.passed = len(errors) == 0
    cr.value = (
        f"phase0={phase_0:.2e}, phase90_diff={abs(phase_90 - math.pi/2):.2e}, "
        f"eclipse=({ecl_c1},{ecl_c2},{ecl_c3}), limb={limb_angle_d:.2e}, mag_diff={mag_diff:.2e}"
    )
    cr.detail = "; ".join(errors) if errors else "all 5 hand cases matched expected values"
    return cr


def check_rendered_vs_ideal(
    out_root: Path,
) -> tuple[CheckResult, Path | None, Path | None, Path | None]:
    """判準 3：同情境的渲染量測表（經 augment）與理想層 600s 輸出配對比對。"""
    cr = CheckResult("rendered_vs_ideal")
    cr.threshold = (
        "matched_rows > 0; truth columns rel_diff < 1e-6 "
        "(in_eclipse identical, apparent_mag NaNs match)"
    )

    from tools.augment_measurements import augment
    from tools.run_ideal_measurements import run as run_ideal
    from adapter.measurements import read_measurements

    src_run = _SIM_ROOT / "outputs" / "t01-tracer-20261106b"
    if not src_run.exists():
        raise FileNotFoundError(f"Source rendered run not found: {src_run}")

    # 1. 複製 run 資料夾到暫存 run
    temp_run = out_root / "temp_run"
    (temp_run / "native").mkdir(parents=True, exist_ok=True)
    link_or_copy(src_run / "native" / "trajectory.bin", temp_run / "native" / "trajectory.bin")
    shutil.copy2(src_run / "scenario.json", temp_run / "scenario.json")
    shutil.copytree(
        src_run / "capture" / "measurements",
        temp_run / "capture" / "measurements",
        dirs_exist_ok=True,
    )

    # 2. 寫一份補上 size_m 與 albedo 的情境副本（random.Random(5)）
    orig_scenario = json.loads((src_run / "scenario.json").read_text(encoding="utf-8"))
    scenario_copy = copy.deepcopy(orig_scenario)
    scenario_copy["duration_s"] = 600
    rng = random.Random(5)
    for obj in scenario_copy.get("objects", []):
        obj["size_m"] = rng.uniform(0.5, 5.0)
        obj["albedo"] = rng.uniform(0.05, 0.3)

    scen_copy_path = out_root / "scenario_with_physical.json"
    scen_copy_path.write_text(json.dumps(scenario_copy, indent=2), encoding="utf-8")

    # 3. augment(暫存 run, 情境副本)
    augment(str(temp_run), scenario_path=str(scen_copy_path))

    # 4. 對同一份情境副本與同一個 trajectory.bin 跑理想層，duration = 600
    ideal_dir = out_root / "ideal_run"
    traj_bin_path = temp_run / "native" / "trajectory.bin"
    run_ideal(str(scen_copy_path), str(traj_bin_path), str(ideal_dir), duration=600)

    # 5. 讀取渲染表
    rend_table = read_measurements(temp_run / "capture" / "measurements")

    # 6. 讀取理想層 truth-*.npz 與 l1-*.npz，合併
    ideal_ideal_dir = ideal_dir / "ideal"
    l1_files = sorted(ideal_ideal_dir.glob("l1-*.npz"))
    truth_files = sorted(ideal_ideal_dir.glob("truth-*.npz"))
    if not l1_files or not truth_files:
        raise FileNotFoundError(f"Missing l1 or truth npz in {ideal_ideal_dir}")

    l1_parts = [dict(np.load(f)) for f in l1_files]
    truth_parts = [dict(np.load(f)) for f in truth_files]
    l1_all = {k: np.concatenate([p[k] for p in l1_parts]) for k in l1_parts[0]}
    truth_all = {k: np.concatenate([p[k] for p in truth_parts]) for k in truth_parts[0]}

    if not np.array_equal(l1_all["measurement_id"], truth_all["measurement_id"]):
        truth_mid_idx = {int(mid): i for i, mid in enumerate(truth_all["measurement_id"])}
        aligned_indices = np.array(
            [truth_mid_idx[int(mid)] for mid in l1_all["measurement_id"] if int(mid) in truth_mid_idx],
            dtype=np.int64,
        )
        truth_aligned = {k: truth_all[k][aligned_indices] for k in truth_all}
        l1_aligned = l1_all
    else:
        truth_aligned = truth_all
        l1_aligned = l1_all

    # 7. 轉換鍵值進行配對
    # 渲染表的 observer 名稱轉成情境 observers 的索引（依 observer_id）
    scen_obs_map = {obs["observer_id"]: idx for idx, obs in enumerate(scenario_copy["observers"])}
    rend_obs_idx_to_scen = np.array([scen_obs_map[name] for name in rend_table["observers"]], dtype=np.int64)
    rend_obs = rend_obs_idx_to_scen[rend_table["observer"]]
    rend_frame = rend_table["frame"]

    # target 轉成 instance_id（objects[target-1]）
    obj_inst_map = np.array([obj["instance_id"] for obj in scenario_copy["objects"]], dtype=np.int64)
    rend_inst = obj_inst_map[rend_table["target"] - 1]

    ideal_obs = l1_aligned["observer"]
    ideal_frame = l1_aligned["frame"]
    ideal_inst = truth_aligned["instance_id"]

    ideal_key_map = {}
    for j in range(len(ideal_frame)):
        key = (int(ideal_obs[j]), int(ideal_frame[j]), int(ideal_inst[j]))
        ideal_key_map[key] = j

    rend_sel = []
    ideal_sel = []
    for i in range(len(rend_frame)):
        key = (int(rend_obs[i]), int(rend_frame[i]), int(rend_inst[i]))
        if key in ideal_key_map:
            rend_sel.append(i)
            ideal_sel.append(ideal_key_map[key])

    rend_sel = np.array(rend_sel, dtype=np.int64)
    ideal_sel = np.array(ideal_sel, dtype=np.int64)
    n_matched = len(rend_sel)

    if n_matched <= 0:
        raise ValueError("0 matched rows between rendered table and ideal layer")

    # 8. 比對各欄相對差
    # in_eclipse 必須完全相同
    rend_ecl = rend_table["in_eclipse"][rend_sel].astype(bool)
    ideal_ecl = truth_aligned["in_eclipse"][ideal_sel].astype(bool)
    if not np.array_equal(rend_ecl, ideal_ecl):
        diff_count = int(np.sum(rend_ecl != ideal_ecl))
        raise ValueError(f"in_eclipse mismatch: {diff_count} rows differ out of {n_matched}")

    float_cols = [
        "phase_angle_rad",
        "sun_angle_rad",
        "earth_limb_angle_rad",
        "angular_rate_rad_s",
        "apparent_mag",
        "size_m",
    ]
    max_rel_diffs: dict[str, float] = {"in_eclipse": 0.0}

    for col in float_cols:
        if col not in rend_table:
            raise ValueError(f"Rendered table missing column {col}")
        if col not in truth_aligned:
            raise ValueError(f"Ideal truth missing column {col}")

        r_vals = np.asarray(rend_table[col], dtype=np.float64)[rend_sel]
        i_vals = np.asarray(truth_aligned[col], dtype=np.float64)[ideal_sel]

        if col == "apparent_mag":
            r_nan = np.isnan(r_vals)
            i_nan = np.isnan(i_vals)
            if not np.array_equal(r_nan, i_nan):
                raise ValueError(
                    f"apparent_mag NaN mismatch: rendered has {int(r_nan.sum())} NaNs, ideal has {int(i_nan.sum())} NaNs"
                )
            valid = ~r_nan
            if valid.any():
                diff = np.abs(r_vals[valid] - i_vals[valid])
                denom = np.maximum(np.maximum(np.abs(r_vals[valid]), np.abs(i_vals[valid])), 1e-12)
                mrd = float(np.max(diff / denom))
            else:
                mrd = 0.0
        else:
            diff = np.abs(r_vals - i_vals)
            denom = np.maximum(np.maximum(np.abs(r_vals), np.abs(i_vals)), 1e-12)
            mrd = float(np.max(diff / denom))

        max_rel_diffs[col] = mrd
        if mrd >= 1e-6:
            raise ValueError(f"Column {col} max relative diff {mrd:.3e} >= 1e-6")

    cr.passed = True
    cr.value = f"matched_rows={n_matched}, max_rel_diff={max(max_rel_diffs.values()):.3e}"
    cr.detail = (
        f"matched {n_matched} rows; rel_diffs: "
        + ", ".join(f"{k}={v:.2e}" for k, v in max_rel_diffs.items())
    )
    return cr, temp_run, ideal_dir, scen_copy_path


def check_table_version(out_root: Path, temp_run: Path | None) -> CheckResult:
    """判準 4：augment 後 table_version == 2 且讀得到新欄位；未 augment 的舊表仍能讀。"""
    cr = CheckResult("table_version")
    cr.threshold = (
        "augmented index.json table_version == 2; read_measurements reads new columns; "
        "un-augmented legacy table without table_version still readable"
    )

    from adapter.measurements import read_measurements

    if temp_run is None or not temp_run.exists():
        raise FileNotFoundError(f"Prerequisite temp_run not available ({temp_run})")

    # 1. 檢查 augment 後的 index.json
    aug_meas_dir = temp_run / "capture" / "measurements"
    idx_path = aug_meas_dir / "index.json"
    idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
    tver = idx_data.get("table_version")
    if tver != 2:
        raise ValueError(f"Augmented index.json table_version is {tver!r}, expected 2")

    # 2. read_measurements 讀得到新欄位
    aug_tbl = read_measurements(aug_meas_dir)
    new_cols = (
        "phase_angle_rad",
        "in_eclipse",
        "sun_angle_rad",
        "earth_limb_angle_rad",
        "angular_rate_rad_s",
        "apparent_mag",
        "size_m",
        "instance_id",
    )
    missing_cols = [c for c in new_cols if c not in aug_table_keys(aug_tbl)]
    if missing_cols:
        raise ValueError(f"Augmented table missing columns: {missing_cols}")

    n_rows = len(aug_tbl["frame"])
    for c in new_cols:
        if len(aug_tbl[c]) != n_rows:
            raise ValueError(f"Column {c} len {len(aug_tbl[c])} != frame len {n_rows}")

    # 3. 對一份沒有 table_version 的舊表 read_measurements 仍能讀
    src_meas = _SIM_ROOT / "outputs" / "t01-tracer-20261106b" / "capture" / "measurements"
    old_copy_dir = out_root / "old_table_copy"
    shutil.copytree(src_meas, old_copy_dir, dirs_exist_ok=True)

    old_idx = json.loads((old_copy_dir / "index.json").read_text(encoding="utf-8"))
    if "table_version" in old_index_data_check(old_idx):
        raise ValueError(f"Source run already has table_version={old_idx.get('table_version')}")

    old_tbl = read_measurements(old_copy_dir)
    if len(old_tbl["frame"]) == 0:
        raise ValueError("Legacy table read 0 rows")

    required_legacy = ("frame", "t", "target", "u", "v", "pixels", "obs_pos_m", "tgt_pos_m")
    missing_legacy = [c for c in required_legacy if c not in old_tbl]
    if missing_legacy:
        raise ValueError(f"Legacy table missing columns: {missing_legacy}")

    cr.passed = True
    cr.value = f"table_version=2, new_columns_count={len(new_cols)}, legacy_rows={len(old_tbl['frame'])}"
    cr.detail = "table_version == 2 validated with all new columns; un-augmented legacy table read successfully"
    return cr


def aug_table_keys(tbl: dict[str, Any]) -> list[str]:
    return list(tbl.keys())


def old_index_data_check(idx: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in idx.items() if k == "table_version" and v == 2}


def check_ideal_truth_columns(ideal_dir: Path | None) -> CheckResult:
    """判準 5：理想層 truth npz 有全部新欄位，形狀與 measurement_id 一致。"""
    cr = CheckResult("ideal_truth_columns")
    cr.threshold = "ideal truth-*.npz has all new columns, shapes match measurement_id, in_eclipse is bool"

    if ideal_dir is None or not ideal_dir.exists():
        raise FileNotFoundError(f"Prerequisite ideal_dir not available ({ideal_dir})")

    ideal_ideal_dir = ideal_dir / "ideal"
    truth_files = sorted(ideal_ideal_dir.glob("truth-*.npz"))
    if not truth_files:
        raise FileNotFoundError(f"No truth-*.npz files in {ideal_ideal_dir}")

    required_cols = (
        "phase_angle_rad",
        "in_eclipse",
        "sun_angle_rad",
        "earth_limb_angle_rad",
        "angular_rate_rad_s",
        "apparent_mag",
        "size_m",
    )

    total_truth_rows = 0
    for tf in truth_files:
        with np.load(tf) as z:
            mid = z["measurement_id"]
            n_mid = len(mid)
            total_truth_rows += n_mid

            for col in required_cols:
                if col not in z.files:
                    raise ValueError(f"{tf.name} missing required column {col}")
                if z[col].shape != (n_mid,):
                    raise ValueError(f"{tf.name} column {col} shape {z[col].shape} != ({n_mid},)")

            ecl = z["in_eclipse"]
            if ecl.dtype != bool and ecl.dtype != np.bool_:
                raise ValueError(f"{tf.name} column in_eclipse dtype {ecl.dtype} != bool")

    cr.passed = True
    cr.value = f"truth_files={len(truth_files)}, total_rows={total_truth_rows}, all_columns_present=True"
    cr.detail = f"all {len(truth_files)} truth npz files have all new columns with matching shapes and boolean in_eclipse"
    return cr


# ═══════════════════════════════════════════════════════════════════════════════
# main
# ═══════════════════════════════════════════════════════════════════════════════

def main() -> None:
    parser = argparse.ArgumentParser(
        description="verify_truth_columns.py — T12 acceptance tests"
    )
    parser.add_argument(
        "--quick",
        action="store_true",
        help="快速模式（相容旗標）",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=_SIM_ROOT / "docs" / "validation" / "truth-columns.json",
        help="JSON 報告輸出路徑",
    )
    args = parser.parse_args()

    out_root = _make_output_root()

    print(f"Output root : {out_root}")
    print(f"Quick mode  : {args.quick}")

    results: list[CheckResult] = []

    # ── 1. independent_1000 ──────────────────────────────────────────────────
    _banner(1, "independent_1000")
    cr1 = CheckResult("independent_1000")
    try:
        cr1 = check_independent_1000()
    except Exception:
        cr1.passed = False
        cr1.detail = traceback.format_exc()
        cr1.value = "ERROR"
    _result_line(cr1)
    results.append(cr1)

    # ── 2. hand_cases ────────────────────────────────────────────────────────
    _banner(2, "hand_cases")
    cr2 = CheckResult("hand_cases")
    try:
        cr2 = check_hand_cases()
    except Exception:
        cr2.passed = False
        cr2.detail = traceback.format_exc()
        cr2.value = "ERROR"
    _result_line(cr2)
    results.append(cr2)

    # ── 3. rendered_vs_ideal ─────────────────────────────────────────────────
    _banner(3, "rendered_vs_ideal")
    cr3 = CheckResult("rendered_vs_ideal")
    temp_run_dir: Path | None = None
    ideal_dir: Path | None = None
    try:
        cr3, temp_run_dir, ideal_dir, _ = check_rendered_vs_ideal(out_root)
    except Exception:
        cr3.passed = False
        cr3.detail = traceback.format_exc()
        cr3.value = "ERROR"
    _result_line(cr3)
    results.append(cr3)

    # ── 4. table_version ─────────────────────────────────────────────────────
    _banner(4, "table_version")
    cr4 = CheckResult("table_version")
    try:
        cr4 = check_table_version(out_root, temp_run_dir)
    except Exception:
        cr4.passed = False
        cr4.detail = traceback.format_exc()
        cr4.value = "ERROR"
    _result_line(cr4)
    results.append(cr4)

    # ── 5. ideal_truth_columns ───────────────────────────────────────────────
    _banner(5, "ideal_truth_columns")
    cr5 = CheckResult("ideal_truth_columns")
    try:
        cr5 = check_ideal_truth_columns(ideal_dir)
    except Exception:
        cr5.passed = False
        cr5.detail = traceback.format_exc()
        cr5.value = "ERROR"
    _result_line(cr5)
    results.append(cr5)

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
