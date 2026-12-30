"""Acceptance tests for T13 tracklets and error injection interfaces (verify_tracklets_errors.py).

判準：
1. all_off_identical：對理想 run 呼叫 build(..., ideal)（無 errors）與 build(..., ideal, errors=全部 enabled false 的設定)；
   兩邊 tracklets.npz、truth.npz、measurements.npz 的每個陣列逐位元相同（np.array_equal，形狀與 dtype 也相同）。
2. rendered_vs_ideal：對暫存渲染 run 呼叫 build(..., rendered)；
   用 measurements.npz 依（observer 索引、frame、instance_id）和理想 run 的 measurements.npz 配對（渲染那邊的 observer 已經是 scenario 的觀測者索引）；
   只對點狀目標（遮罩像素數 <= POINT_LIKE_MAX_PIXELS = 4）判定：點狀配對數 > 0；每筆的角距離（兩方向向量夾角）
   <= 1 個像素對應的角度 = radians(horizontal_fov_deg)/width。
   延展目標（> 4 px）：渲染量的是遮罩重心、理想層量的是模型參考點，本來就不同（見 01 待做「延展目標量測真實化」），
   只依像素數分桶回報偏差，不判 FAIL。回報配對數、中位數、第 95 百分位、最大值（單位 px）。
3. error_injection：各誤差單獨打開（其餘關閉，seed 固定），對理想 run 各跑一次 build（每次把 tracklets-noisy 改名為 tracklets-noisy-<名稱>，不可刪除）。
   用 source_row 和無誤差的 measurements.npz 合併後檢查（樣本數都要 >= 10,000，否則 FAIL）：
   a. angle_noise sigma 2 角秒：兩個切向分量各自的標準差在 2 角秒 +-5% 內（切向基底自己用視線方向建立）。
   b. missed_detection probability 0.1：真實列的漏掉比例與 0.1 的差 <= 3*sqrt(0.1*0.9/n)。
   c. false_alarm mean 0.5：假警報總數除以（觀測者數 * 總影格數）與 0.5 的差 <= 3*sqrt(0.5/(觀測者數*總影格數))；
      觀測者數用 scenario 的 observers 數，總影格數 = 600*fps。
   d. timestamp sigma 0.001 s：t 差的標準差在 +-5% 內，平均的絕對值 <= 3*sigma/sqrt(n)。
   e. observer_position min 0.085 max 5：每列 |obs_pos 差| 都落在 [0.085, 5]。
   f. attitude pitch 1 yaw 1 roll 10 角秒：每筆的視線偏移平方的平均，與期望值的平均之比在 1 +- 0.05 內
      （theta 由腳本用相機姿態算：from blocks.ideal_geometry import Cameras；Rwc, _ = Cameras(scenario[observers]).pose(t, observer)；視軸 = Rwc[..., :, 2]）。
4. truth_unchanged：所有帶誤差的 build 前後，理想 run 的 ideal/truth-*.npz 與 tracklets/truth.npz 的 SHA-256 不變。
5. min_frames_and_rates：tracklets.npz 每段 count >= 2；對無誤差的理想 tracklets，挑 count >= 10 的段，
   用腳本自己的 numpy.polyfit 算 ra（unwrap 後）與 dec 對 t 的斜率，與 ra_rate、dec_rate 相對差 < 1e-9。
6. existing_folder：對已經有 tracklets/ 的 run 再呼叫 build（無 errors）丟 FileExistsError。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
import sys
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

# 點狀目標門檻（遮罩像素數）；延展目標的偏差只回報，見 01 待做「延展目標量測真實化」
POINT_LIKE_MAX_PIXELS = 4

# ── sys.path：讓 blocks.*, tools.*, adapter.*, contracts.* 等都找得到 ─────────────
_SIM_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_SIM_ROOT))
from adapter.fsutil import link_or_copy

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
    p = _SIM_ROOT / "outputs" / f"verify-tracklets-errors-{ts}"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _get_truth_hashes(ideal_run: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    ideal_dir = ideal_run / "ideal"
    if ideal_dir.exists():
        for p in sorted(ideal_dir.glob("truth-*.npz")):
            hashes[str(p.relative_to(ideal_run))] = _compute_sha256(p)
    truth_npz = ideal_run / "tracklets" / "truth.npz"
    if truth_npz.exists():
        hashes[str(truth_npz.relative_to(ideal_run))] = _compute_sha256(truth_npz)
    return hashes


def make_error_config(
    seed: int = 42,
    angle_noise: dict[str, Any] | None = None,
    missed_detection: dict[str, Any] | None = None,
    false_alarm: dict[str, Any] | None = None,
    timestamp: dict[str, Any] | None = None,
    observer_position: dict[str, Any] | None = None,
    attitude: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cfg: dict[str, Any] = {
        "schema": "bastion.errors/1",
        "seed": seed,
        "angle_noise": {"enabled": False, "sigma_arcsec": 2.0},
        "missed_detection": {"enabled": False, "probability": 0.1},
        "false_alarm": {"enabled": False, "mean_per_frame": 0.5},
        "timestamp": {"enabled": False, "sigma_s": 0.001},
        "observer_position": {"enabled": False, "residual_min_m": 0.085, "residual_max_m": 5.0},
        "attitude": {"enabled": False, "pitch_arcsec": 1.0, "yaw_arcsec": 1.0, "roll_arcsec": 10.0},
    }
    if angle_noise is not None:
        cfg["angle_noise"].update(angle_noise)
    if missed_detection is not None:
        cfg["missed_detection"].update(missed_detection)
    if false_alarm is not None:
        cfg["false_alarm"].update(false_alarm)
    if timestamp is not None:
        cfg["timestamp"].update(timestamp)
    if observer_position is not None:
        cfg["observer_position"].update(observer_position)
    if attitude is not None:
        cfg["attitude"].update(attitude)
    return cfg


def prepare_test_runs(out_root: Path) -> tuple[Path, Path]:
    """複製 T01 渲染 run 並執行 600s 理想層產生真實測試資料。"""
    src_run = _SIM_ROOT / "outputs" / "t01-tracer-20261106b"
    if not src_run.exists():
        raise FileNotFoundError(f"Source rendered run not found: {src_run}")

    temp_run = out_root / "temp_rendered_run"
    (temp_run / "native").mkdir(parents=True, exist_ok=True)
    link_or_copy(src_run / "native" / "trajectory.bin", temp_run / "native" / "trajectory.bin")
    shutil.copy2(src_run / "scenario.json", temp_run / "scenario.json")
    shutil.copytree(
        src_run / "capture" / "measurements",
        temp_run / "capture" / "measurements",
        dirs_exist_ok=True,
    )

    ideal_dir = out_root / "ideal_run"
    from tools.run_ideal_measurements import run as run_ideal
    run_ideal(
        str(temp_run / "scenario.json"),
        str(temp_run / "native" / "trajectory.bin"),
        str(ideal_dir),
        duration=600,
    )
    return temp_run, ideal_dir


# ═══════════════════════════════════════════════════════════════════════════════
# 檢查函式
# ═══════════════════════════════════════════════════════════════════════════════

def check_all_off_identical(ideal_run: Path | None) -> tuple[CheckResult, dict[str, str]]:
    """判準 1：全部誤差關閉時輸出與無 errors 結果逐位元相同。"""
    cr = CheckResult("all_off_identical")
    cr.threshold = (
        "build(..., 'ideal') vs build(..., 'ideal', errors=all_off): "
        "tracklets.npz, truth.npz, measurements.npz identical bitwise (shape, dtype, np.array_equal)"
    )

    from tools.build_tracklets import build

    if ideal_run is None or not ideal_run.exists():
        raise FileNotFoundError(f"Prerequisite ideal_run not available ({ideal_run})")

    # 1. 建立基準無誤差 tracklets
    build(str(ideal_run), source="ideal", errors=None)

    # 記錄基準真值 SHA-256
    initial_truth_hashes = _get_truth_hashes(ideal_run)

    # 2. 建立全部關閉的誤差 tracklets
    all_off_cfg = make_error_config(seed=42)
    build(str(ideal_run), source="ideal", errors=all_off_cfg)

    # 3. 比對三個 npz 檔的所有陣列
    target_files = ["tracklets.npz", "truth.npz", "measurements.npz"]
    total_arrays = 0
    mismatches: list[str] = []

    for fname in target_files:
        p1 = ideal_run / "tracklets" / fname
        p2 = ideal_run / "tracklets-noisy" / fname
        if not p1.exists():
            raise FileNotFoundError(f"Missing baseline file: {p1}")
        if not p2.exists():
            raise FileNotFoundError(f"Missing noisy file: {p2}")

        with np.load(p1) as z1, np.load(p2) as z2:
            keys1 = set(z1.files)
            keys2 = set(z2.files)
            if keys1 != keys2:
                raise ValueError(f"{fname} key set mismatch: {keys1} vs {keys2}")
            for k in sorted(keys1):
                total_arrays += 1
                a1 = z1[k]
                a2 = z2[k]
                if a1.shape != a2.shape:
                    mismatches.append(f"{fname}[{k}] shape mismatch: {a1.shape} != {a2.shape}")
                elif a1.dtype != a2.dtype:
                    mismatches.append(f"{fname}[{k}] dtype mismatch: {a1.dtype} != {a2.dtype}")
                elif not np.array_equal(a1, a2):
                    mismatches.append(f"{fname}[{k}] content not equal")

    if mismatches:
        raise ValueError("; ".join(mismatches))

    # 改名備份 tracklets-noisy，避免干擾後續測試
    noisy_dir = ideal_run / "tracklets-noisy"
    if noisy_dir.exists():
        shutil.move(str(noisy_dir), str(ideal_run / "tracklets-noisy-all-off"))

    cr.passed = True
    cr.value = f"arrays_checked={total_arrays}, bitwise_identical=True"
    cr.detail = (
        f"all {len(target_files)} npz files and {total_arrays} arrays matched identically "
        "(shape, dtype, np.array_equal)"
    )
    return cr, initial_truth_hashes


def check_rendered_vs_ideal(temp_rendered_run: Path | None, ideal_run: Path | None) -> CheckResult:
    """判準 2：渲染量測與理想量測配對後視線角距離 <= 1 像素對應的角度。"""
    cr = CheckResult("rendered_vs_ideal")
    cr.threshold = (
        f"point-like rows (mask pixels <= {POINT_LIKE_MAX_PIXELS}) paired > 0; their angular distance "
        "(LOS vectors) <= 1 px angle (= radians(horizontal_fov_deg)/width); extended targets reported only"
    )

    from tools.build_tracklets import build

    if temp_rendered_run is None or not temp_rendered_run.exists():
        raise FileNotFoundError(f"Prerequisite temp_rendered_run not available ({temp_rendered_run})")
    if ideal_run is None or not ideal_run.exists():
        raise FileNotFoundError(f"Prerequisite ideal_run not available ({ideal_run})")

    # 1. 執行 build rendered
    build(str(temp_rendered_run), source="rendered", errors=None)

    rend_meas_path = temp_rendered_run / "tracklets" / "measurements.npz"
    ideal_meas_path = ideal_run / "tracklets" / "measurements.npz"

    if not rend_meas_path.exists():
        raise FileNotFoundError(f"Missing rendered measurements: {rend_meas_path}")
    if not ideal_meas_path.exists():
        raise FileNotFoundError(f"Missing ideal measurements: {ideal_meas_path}")

    # 讀取相機規格計算 1 像素對應角度
    scen_path = temp_rendered_run / "scenario.json"
    scen = json.loads(scen_path.read_text(encoding="utf-8"))
    cam = scen["observers"][0]["camera"]
    hfov_deg = float(cam["horizontal_fov_deg"])
    width_px = float(cam["width"])
    rad_per_px = math.radians(hfov_deg) / width_px

    rm = dict(np.load(rend_meas_path))
    im = dict(np.load(ideal_meas_path))

    # 排除假警報與無效 instance_id
    r_is_fa = rm.get("is_false_alarm", np.zeros(len(rm["frame"]), dtype=bool)).astype(bool)
    i_is_fa = im.get("is_false_alarm", np.zeros(len(im["frame"]), dtype=bool)).astype(bool)

    r_valid = (~r_is_fa) & (rm["instance_id"] >= 0)
    i_valid = (~i_is_fa) & (im["instance_id"] >= 0)

    # 依 (observer 索引, frame, instance_id) 配對
    ideal_map: dict[tuple[int, int, int], int] = {}
    for idx in np.flatnonzero(i_valid):
        key = (int(im["observer"][idx]), int(im["frame"][idx]), int(im["instance_id"][idx]))
        ideal_map[key] = int(idx)

    matched_r: list[int] = []
    matched_i: list[int] = []
    for idx in np.flatnonzero(r_valid):
        key = (int(rm["observer"][idx]), int(rm["frame"][idx]), int(rm["instance_id"][idx]))
        if key in ideal_map:
            matched_r.append(int(idx))
            matched_i.append(ideal_map[key])

    n_matched = len(matched_r)
    if n_matched <= 0:
        raise ValueError("0 matched rows between rendered table and ideal layer")

    idx_r = np.array(matched_r, dtype=np.int64)
    idx_i = np.array(matched_i, dtype=np.int64)

    ra_r = rm["ra"][idx_r]
    dec_r = rm["dec"][idx_r]
    ra_i = im["ra"][idx_i]
    dec_i = im["dec"][idx_i]

    ur = np.stack([
        np.cos(dec_r) * np.cos(ra_r),
        np.cos(dec_r) * np.sin(ra_r),
        np.sin(dec_r),
    ], axis=-1)

    ui = np.stack([
        np.cos(dec_i) * np.cos(ra_i),
        np.cos(dec_i) * np.sin(ra_i),
        np.sin(dec_i),
    ], axis=-1)

    dot = np.sum(ur * ui, axis=-1)
    dot = np.clip(dot, -1.0, 1.0)
    ang_rad = np.arccos(dot)
    ang_px = ang_rad / rad_per_px

    # 依渲染列的遮罩像素數分出點狀與延展目標（source_row = 量測表列號）
    from adapter.measurements import read_measurements
    table = read_measurements(temp_rendered_run / "capture" / "measurements")
    pixels = np.asarray(table["pixels"])[rm["source_row"][idx_r]]
    point = pixels <= POINT_LIKE_MAX_PIXELS
    if not np.any(point):
        raise ValueError(f"0 point-like matched rows (pixels <= {POINT_LIKE_MAX_PIXELS})")

    def _stats(a: np.ndarray) -> str:
        if a.size == 0:
            return "n=0"
        return (f"n={a.size}, median={np.median(a):.3f}, p95={np.percentile(a, 95):.3f}, "
                f"max={np.max(a):.3f}")

    buckets = [(POINT_LIKE_MAX_PIXELS + 1, 20), (21, 200), (201, 2000), (2001, None)]
    extended = "; ".join(
        f"{lo}-{hi if hi else 'inf'} px: "
        + _stats(ang_px[(pixels >= lo) & ((pixels <= hi) if hi else True)])
        for lo, hi in buckets
    )
    print(f"  extended targets (report only): {extended}", flush=True)

    ang_px = ang_px[point]
    n_matched = int(point.sum())
    med_px = float(np.median(ang_px))
    p95_px = float(np.percentile(ang_px, 95))
    max_px = float(np.max(ang_px))

    if max_px > 1.0:
        raise ValueError(
            f"Angular distance exceeds 1 pixel: max_px={max_px:.4f} > 1.0 "
            f"(median_px={med_px:.4f}, p95_px={p95_px:.4f}, rad_per_px={rad_per_px:.3e})"
        )

    cr.passed = True
    cr.value = (
        f"matched_rows={n_matched}, median_px={med_px:.4f}, "
        f"p95_px={p95_px:.4f}, max_px={max_px:.4f}"
    )
    cr.detail = (
        f"matched {n_matched} rows; LOS angular distances in pixels: "
        f"median={med_px:.4f} px, p95={p95_px:.4f} px, max={max_px:.4f} px "
        f"(1 px = {rad_per_px:.4e} rad); all point-like <= 1 px. "
        f"Extended targets (report only, mask centroid vs reference point): {extended}"
    )
    return cr


def check_error_injection(ideal_run: Path | None, scenario_path: Path | None) -> CheckResult:
    """判準 3：六種誤差單獨打開（樣本數 >= 10,000）統計量驗證。"""
    cr = CheckResult("error_injection")
    cr.threshold = (
        "Each of 6 errors tested isolated with fixed seed (sample size >= 10,000): "
        "(a) angle_noise: tangential std in 2 arcsec +-5%; "
        "(b) missed_detection: missed fraction diff from 0.1 <= 3*sqrt(0.1*0.9/n); "
        "(c) false_alarm: mean fa per frame diff from 0.5 <= 3*sqrt(0.5/(N_obs*N_frames)); "
        "(d) timestamp: dt std in 0.001s +-5%, |mean(dt)| <= 3*0.001/sqrt(n); "
        "(e) observer_position: all |dp| in [0.085, 5] m; "
        "(f) attitude: mean(actual_sq_offset) / mean(expected_sq_offset) in 1 +- 0.05"
    )

    from tools.build_tracklets import build
    from blocks.ideal_geometry import Cameras

    if ideal_run is None or not ideal_run.exists():
        raise FileNotFoundError(f"Prerequisite ideal_run not available ({ideal_run})")
    if scenario_path is None or not scenario_path.exists():
        raise FileNotFoundError(f"Scenario not found: {scenario_path}")

    scen = json.loads(scenario_path.read_text(encoding="utf-8"))
    base_meas_path = ideal_run / "tracklets" / "measurements.npz"
    if not base_meas_path.exists():
        raise FileNotFoundError(f"Missing baseline measurements: {base_meas_path}")

    base_meas = dict(np.load(base_meas_path))
    base_srow = base_meas["source_row"]
    n_base = len(base_srow)
    if n_base < 10000:
        raise ValueError(f"Base measurements sample count {n_base} < 10000")
    base_srow_map = {int(s): i for i, s in enumerate(base_srow)}

    arcsec_to_rad = math.pi / (180.0 * 3600.0)
    rad_to_arcsec = (180.0 * 3600.0) / math.pi

    sub_results: dict[str, str] = {}

    # ── 3a. angle_noise ──────────────────────────────────────────────────────
    cfg_a = make_error_config(seed=101, angle_noise={"enabled": True, "sigma_arcsec": 2.0})
    build(str(ideal_run), source="ideal", errors=cfg_a)
    noisy_path_a = ideal_run / "tracklets-noisy" / "measurements.npz"
    noisy_a = dict(np.load(noisy_path_a))
    shutil.move(str(ideal_run / "tracklets-noisy"), str(ideal_run / "tracklets-noisy-angle-noise"))

    mask_a = (~noisy_a.get("is_false_alarm", np.zeros(len(noisy_a["frame"]), dtype=bool)).astype(bool))
    match_noisy_a: list[int] = []
    match_base_a: list[int] = []
    for idx in np.flatnonzero(mask_a):
        s = int(noisy_a["source_row"][idx])
        if s in base_srow_map:
            match_noisy_a.append(int(idx))
            match_base_a.append(base_srow_map[s])

    n_a = len(match_noisy_a)
    if n_a < 10000:
        raise ValueError(f"3a angle_noise sample count {n_a} < 10000")

    idx_na = np.array(match_noisy_a, dtype=np.int64)
    idx_ba = np.array(match_base_a, dtype=np.int64)

    ra0 = base_meas["ra"][idx_ba]
    dec0 = base_meas["dec"][idx_ba]
    ra = noisy_a["ra"][idx_na]
    dec = noisy_a["dec"][idx_na]

    u0 = np.stack([np.cos(dec0) * np.cos(ra0), np.cos(dec0) * np.sin(ra0), np.sin(dec0)], axis=-1)
    u = np.stack([np.cos(dec) * np.cos(ra), np.cos(dec) * np.sin(ra), np.sin(dec)], axis=-1)

    ref_a = np.zeros_like(u0)
    near_pole = np.abs(u0[:, 2]) >= 0.9
    ref_a[~near_pole, 2] = 1.0
    ref_a[near_pole, 0] = 1.0
    e1 = np.cross(ref_a, u0)
    e1 /= np.linalg.norm(e1, axis=-1, keepdims=True)
    e2 = np.cross(u0, e1)
    e2 /= np.linalg.norm(e2, axis=-1, keepdims=True)

    du = u - u0
    d1 = np.sum(du * e1, axis=-1)
    d2 = np.sum(du * e2, axis=-1)

    std1_arcsec = float(np.std(d1) * rad_to_arcsec)
    std2_arcsec = float(np.std(d2) * rad_to_arcsec)

    if not (2.0 * 0.95 <= std1_arcsec <= 2.0 * 1.05 and 2.0 * 0.95 <= std2_arcsec <= 2.0 * 1.05):
        raise ValueError(
            f"3a angle_noise: std1={std1_arcsec:.3f}\", std2={std2_arcsec:.3f}\" "
            "not within 2 arcsec +-5% [1.90, 2.10]"
        )
    sub_results["angle_noise"] = f"std=({std1_arcsec:.3f},{std2_arcsec:.3f})\""

    # ── 3b. missed_detection ─────────────────────────────────────────────────
    cfg_b = make_error_config(seed=102, missed_detection={"enabled": True, "probability": 0.1})
    build(str(ideal_run), source="ideal", errors=cfg_b)
    noisy_path_b = ideal_run / "tracklets-noisy" / "measurements.npz"
    noisy_b = dict(np.load(noisy_path_b))
    shutil.move(str(ideal_run / "tracklets-noisy"), str(ideal_run / "tracklets-noisy-missed-detection"))

    mask_b = (~noisy_b.get("is_false_alarm", np.zeros(len(noisy_b["frame"]), dtype=bool)).astype(bool))
    survived_srows = set(noisy_b["source_row"][mask_b].tolist())
    n_b = n_base
    if n_b < 10000:
        raise ValueError(f"3b missed_detection base sample count {n_b} < 10000")

    survived_count = len(survived_srows.intersection(set(base_srow.tolist())))
    missed_count = n_b - survived_count
    missed_ratio = missed_count / n_b
    se_b = math.sqrt(0.1 * 0.9 / n_b)
    diff_b = abs(missed_ratio - 0.1)

    if diff_b > 3.0 * se_b:
        raise ValueError(
            f"3b missed_detection: missed_ratio={missed_ratio:.5f}, diff={diff_b:.5f} > 3*SE={3.0*se_b:.5f} "
            f"(n={n_b}, missed={missed_count})"
        )
    sub_results["missed_detection"] = f"missed_ratio={missed_ratio:.4f} (diff={diff_b:.4e} <= {3.0*se_b:.4e})"

    # ── 3c. false_alarm ──────────────────────────────────────────────────────
    cfg_c = make_error_config(seed=103, false_alarm={"enabled": True, "mean_per_frame": 0.5})
    build(str(ideal_run), source="ideal", errors=cfg_c)
    noisy_path_c = ideal_run / "tracklets-noisy" / "measurements.npz"
    noisy_c = dict(np.load(noisy_path_c))
    shutil.move(str(ideal_run / "tracklets-noisy"), str(ideal_run / "tracklets-noisy-false-alarm"))

    num_obs = len(scen["observers"])
    fps = int(scen["fps"])
    total_frames = 600 * fps
    total_opportunities = num_obs * total_frames
    if total_opportunities < 10000:
        raise ValueError(f"3c false_alarm total opportunities {total_opportunities} < 10000")

    fa_mask_c = noisy_c.get("is_false_alarm", np.zeros(len(noisy_c["frame"]), dtype=bool)).astype(bool)
    fa_count = int(np.sum(fa_mask_c))
    if fa_count < 10000:
        raise ValueError(f"3c false_alarm total false alarm count {fa_count} < 10000")

    fa_mean = fa_count / total_opportunities
    se_c = math.sqrt(0.5 / total_opportunities)
    diff_c = abs(fa_mean - 0.5)

    if diff_c > 3.0 * se_c:
        raise ValueError(
            f"3c false_alarm: fa_mean={fa_mean:.5f}, diff={diff_c:.5f} > 3*SE={3.0*se_c:.5f} "
            f"(count={fa_count}, total_opps={total_opportunities})"
        )
    sub_results["false_alarm"] = f"fa_mean={fa_mean:.4f} (diff={diff_c:.4e} <= {3.0*se_c:.4e})"

    # ── 3d. timestamp ────────────────────────────────────────────────────────
    cfg_d = make_error_config(seed=104, timestamp={"enabled": True, "sigma_s": 0.001})
    build(str(ideal_run), source="ideal", errors=cfg_d)
    noisy_path_d = ideal_run / "tracklets-noisy" / "measurements.npz"
    noisy_d = dict(np.load(noisy_path_d))
    shutil.move(str(ideal_run / "tracklets-noisy"), str(ideal_run / "tracklets-noisy-timestamp"))

    mask_d = (~noisy_d.get("is_false_alarm", np.zeros(len(noisy_d["frame"]), dtype=bool)).astype(bool))
    match_noisy_d: list[int] = []
    match_base_d: list[int] = []
    for idx in np.flatnonzero(mask_d):
        s = int(noisy_d["source_row"][idx])
        if s in base_srow_map:
            match_noisy_d.append(int(idx))
            match_base_d.append(base_srow_map[s])

    n_d = len(match_noisy_d)
    if n_d < 10000:
        raise ValueError(f"3d timestamp sample count {n_d} < 10000")

    dt = noisy_d["t"][np.array(match_noisy_d, dtype=np.int64)] - base_meas["t"][np.array(match_base_d, dtype=np.int64)]
    std_dt = float(np.std(dt))
    mean_dt = float(np.mean(dt))
    se_mean_d = 3.0 * 0.001 / math.sqrt(n_d)

    if not (0.001 * 0.95 <= std_dt <= 0.001 * 1.05):
        raise ValueError(f"3d timestamp: std_dt={std_dt:.6f} s not within 0.001 s +-5% [0.00095, 0.00105]")
    if abs(mean_dt) > se_mean_d:
        raise ValueError(f"3d timestamp: |mean_dt|={abs(mean_dt):.6f} > 3*sigma/sqrt(n)={se_mean_d:.6f}")
    sub_results["timestamp"] = f"std_dt={std_dt:.5f}s, mean_dt={mean_dt:.2e}s"

    # ── 3e. observer_position ────────────────────────────────────────────────
    cfg_e = make_error_config(seed=105, observer_position={"enabled": True, "residual_min_m": 0.085, "residual_max_m": 5.0})
    build(str(ideal_run), source="ideal", errors=cfg_e)
    noisy_path_e = ideal_run / "tracklets-noisy" / "measurements.npz"
    noisy_e = dict(np.load(noisy_path_e))
    shutil.move(str(ideal_run / "tracklets-noisy"), str(ideal_run / "tracklets-noisy-observer-position"))

    mask_e = (~noisy_e.get("is_false_alarm", np.zeros(len(noisy_e["frame"]), dtype=bool)).astype(bool))
    match_noisy_e: list[int] = []
    match_base_e: list[int] = []
    for idx in np.flatnonzero(mask_e):
        s = int(noisy_e["source_row"][idx])
        if s in base_srow_map:
            match_noisy_e.append(int(idx))
            match_base_e.append(base_srow_map[s])

    n_e = len(match_noisy_e)
    if n_e < 10000:
        raise ValueError(f"3e observer_position sample count {n_e} < 10000")

    dp = (
        noisy_e["obs_pos_m"][np.array(match_noisy_e, dtype=np.int64)]
        - base_meas["obs_pos_m"][np.array(match_base_e, dtype=np.int64)]
    )
    norm_dp = np.linalg.norm(dp, axis=-1)
    min_dp = float(np.min(norm_dp))
    max_dp = float(np.max(norm_dp))

    if min_dp < 0.085 - 1e-6 or max_dp > 5.0 + 1e-6:
        raise ValueError(f"3e observer_position: |dp| range [{min_dp:.4f}, {max_dp:.4f}] outside [0.085, 5.0] m")
    sub_results["observer_position"] = f"norm_dp in [{min_dp:.3f}, {max_dp:.3f}]m"

    # ── 3f. attitude ─────────────────────────────────────────────────────────
    cfg_f = make_error_config(
        seed=106,
        attitude={"enabled": True, "pitch_arcsec": 1.0, "yaw_arcsec": 1.0, "roll_arcsec": 10.0},
    )
    build(str(ideal_run), source="ideal", errors=cfg_f)
    noisy_path_f = ideal_run / "tracklets-noisy" / "measurements.npz"
    noisy_f = dict(np.load(noisy_path_f))
    shutil.move(str(ideal_run / "tracklets-noisy"), str(ideal_run / "tracklets-noisy-attitude"))

    mask_f = (~noisy_f.get("is_false_alarm", np.zeros(len(noisy_f["frame"]), dtype=bool)).astype(bool))
    match_noisy_f: list[int] = []
    match_base_f: list[int] = []
    for idx in np.flatnonzero(mask_f):
        s = int(noisy_f["source_row"][idx])
        if s in base_srow_map:
            match_noisy_f.append(int(idx))
            match_base_f.append(base_srow_map[s])

    n_f = len(match_noisy_f)
    if n_f < 10000:
        raise ValueError(f"3f attitude sample count {n_f} < 10000")

    idx_nf = np.array(match_noisy_f, dtype=np.int64)
    idx_bf = np.array(match_base_f, dtype=np.int64)

    t_f = base_meas["t"][idx_bf]
    obs_f = base_meas["observer"][idx_bf]

    cams = Cameras(scen["observers"])
    Rwc, _ = cams.pose(t_f, obs_f)
    boresight = Rwc[..., :, 2]

    ra0_f = base_meas["ra"][idx_bf]
    dec0_f = base_meas["dec"][idx_bf]
    ra_f = noisy_f["ra"][idx_nf]
    dec_f = noisy_f["dec"][idx_nf]

    u0_f = np.stack([np.cos(dec0_f) * np.cos(ra0_f), np.cos(dec0_f) * np.sin(ra0_f), np.sin(dec0_f)], axis=-1)
    u_f = np.stack([np.cos(dec_f) * np.cos(ra_f), np.cos(dec_f) * np.sin(ra_f), np.sin(dec_f)], axis=-1)

    cos_theta = np.clip(np.sum(u0_f * boresight, axis=-1), -1.0, 1.0)
    theta = np.arccos(cos_theta)

    cos_psi = np.clip(np.sum(u_f * u0_f, axis=-1), -1.0, 1.0)
    psi = np.arccos(cos_psi)
    psi_sq = psi * psi

    sig_pitch = 1.0 * arcsec_to_rad
    sig_yaw = 1.0 * arcsec_to_rad
    sig_roll = 10.0 * arcsec_to_rad
    # Exact small-rotation expectation: E|ω×los|² = Σ σ_i²·|a_i × los|² over camera axes a_i.
    # (σp²+σy²+σr²θ² is its near-boresight limit; off-axis rows differ by up to ~7%.)
    def _cross_sq(axis):
        c = np.cross(axis, u0_f)
        return np.sum(c * c, axis=-1)
    expected_psi_sq = (sig_pitch ** 2) * _cross_sq(Rwc[..., :, 0]) + (sig_yaw ** 2) * _cross_sq(Rwc[..., :, 1]) \
        + (sig_roll ** 2) * _cross_sq(boresight)

    mean_actual_sq = float(np.mean(psi_sq))
    mean_expected_sq = float(np.mean(expected_psi_sq))
    ratio_f = mean_actual_sq / mean_expected_sq

    if not (0.95 <= ratio_f <= 1.05):
        raise ValueError(
            f"3f attitude: ratio={ratio_f:.4f} (actual={mean_actual_sq:.3e}, expected={mean_expected_sq:.3e}) "
            "not within 1 +- 0.05 [0.95, 1.05]"
        )
    sub_results["attitude"] = f"ratio={ratio_f:.4f}"

    cr.passed = True
    cr.value = (
        f"angle_std=({std1_arcsec:.2f},{std2_arcsec:.2f})\", missed_p={missed_ratio:.3f}, "
        f"fa_mean={fa_mean:.3f}, t_std={std_dt:.4f}s, pos_range=[{min_dp:.2f},{max_dp:.2f}]m, "
        f"att_ratio={ratio_f:.4f}"
    )
    cr.detail = (
        f"all 6 errors passed isolated tests (n >= 10,000 each): "
        + "; ".join(f"{k}: {v}" for k, v in sub_results.items())
    )
    return cr


def check_truth_unchanged(ideal_run: Path | None, initial_hashes: dict[str, str]) -> CheckResult:
    """判準 4：所有帶誤差 build 前後 truth npz 檔案之 SHA-256 均不變。"""
    cr = CheckResult("truth_unchanged")
    cr.threshold = "SHA-256 of ideal/truth-*.npz and tracklets/truth.npz unchanged before and after all error builds"

    if ideal_run is None or not ideal_run.exists():
        raise FileNotFoundError(f"Prerequisite ideal_run not available ({ideal_run})")
    if not initial_hashes:
        raise ValueError("Initial truth hashes not recorded (prerequisite build not completed)")

    current_hashes = _get_truth_hashes(ideal_run)
    mismatches: list[str] = []

    for rel_path, init_h in initial_hashes.items():
        curr_h = current_hashes.get(rel_path)
        if curr_h is None:
            mismatches.append(f"{rel_path} missing after error builds")
        elif curr_h != init_h:
            mismatches.append(f"{rel_path} SHA-256 changed: {init_h[:8]}... -> {curr_h[:8]}...")

    for rel_path in current_hashes:
        if rel_path not in initial_hashes:
            mismatches.append(f"{rel_path} newly created unexpectedly")

    if mismatches:
        raise ValueError("; ".join(mismatches))

    cr.passed = True
    cr.value = f"files_checked={len(initial_hashes)}, all_hashes_identical=True"
    cr.detail = f"verified SHA-256 for all {len(initial_hashes)} truth npz files: hashes unchanged before/after error injection"
    return cr


def check_min_frames_and_rates(ideal_run: Path | None) -> CheckResult:
    """判準 5：tracklets 每段 count >= 2；count >= 10 段 polyfit 與 rates 相對差 < 1e-9。"""
    cr = CheckResult("min_frames_and_rates")
    cr.threshold = (
        "tracklets.npz count >= 2 for all rows; for count >= 10, "
        "polyfit ra_rate (unwrapped) and dec_rate rel_diff < 1e-9"
    )

    if ideal_run is None or not ideal_run.exists():
        raise FileNotFoundError(f"Prerequisite ideal_run not available ({ideal_run})")

    trk_path = ideal_run / "tracklets" / "tracklets.npz"
    if not trk_path.exists():
        raise FileNotFoundError(f"Missing tracklets: {trk_path}")

    trk = dict(np.load(trk_path))
    counts = trk["count"]
    if len(counts) == 0:
        raise ValueError("tracklets.npz has 0 tracklet rows")

    min_cnt = int(np.min(counts))
    if min_cnt < 2:
        bad = int(np.sum(counts < 2))
        raise ValueError(f"Found {bad} tracklets with count < 2 (minimum count={min_cnt})")

    starts = trk["start"]
    ra_rates = trk["ra_rate"]
    dec_rates = trk["dec_rate"]
    t_all = trk["t"]
    ra_all = trk["ra"]
    dec_all = trk["dec"]

    long_indices = np.flatnonzero(counts >= 10)
    if len(long_indices) == 0:
        raise ValueError("No tracklets with count >= 10 found to verify rate fitting")

    max_rel_ra = 0.0
    max_rel_dec = 0.0

    for idx in long_indices:
        s = int(starts[idx])
        c = int(counts[idx])

        t_seg = t_all[s : s + c]
        ra_seg = ra_all[s : s + c]
        dec_seg = dec_all[s : s + c]

        ra_unwrapped = np.unwrap(ra_seg)

        poly_ra = np.polyfit(t_seg, ra_unwrapped, deg=1)
        slope_ra = float(poly_ra[0])

        poly_dec = np.polyfit(t_seg, dec_seg, deg=1)
        slope_dec = float(poly_dec[0])

        ref_ra = float(ra_rates[idx])
        ref_dec = float(dec_rates[idx])

        denom_ra = max(abs(slope_ra), abs(ref_ra), 1e-12)
        rel_ra = abs(slope_ra - ref_ra) / denom_ra
        if rel_ra > max_rel_ra:
            max_rel_ra = rel_ra

        denom_dec = max(abs(slope_dec), abs(ref_dec), 1e-12)
        rel_dec = abs(slope_dec - ref_dec) / denom_dec
        if rel_dec > max_rel_dec:
            max_rel_dec = rel_dec

        if rel_ra >= 1e-9:
            raise ValueError(f"Tracklet {idx} ra_rate rel_diff {rel_ra:.3e} >= 1e-9 (fit={slope_ra}, ref={ref_ra})")
        if rel_dec >= 1e-9:
            raise ValueError(f"Tracklet {idx} dec_rate rel_diff {rel_dec:.3e} >= 1e-9 (fit={slope_dec}, ref={ref_dec})")

    cr.passed = True
    cr.value = (
        f"total_tracklets={len(counts)}, min_count={min_cnt}, "
        f"checked_count_ge_10={len(long_indices)}, max_rel_diff={max(max_rel_ra, max_rel_dec):.2e}"
    )
    cr.detail = (
        f"all {len(counts)} tracklets have count >= 2 (min={min_cnt}); "
        f"{len(long_indices)} tracklets (count >= 10) matched polyfit linear rates: "
        f"max_rel_ra={max_rel_ra:.2e}, max_rel_dec={max_rel_dec:.2e}"
    )
    return cr


def check_existing_folder(ideal_run: Path | None) -> CheckResult:
    """判準 6：已存在 tracklets/ 時再次呼叫 build 丟 FileExistsError。"""
    cr = CheckResult("existing_folder")
    cr.threshold = "build(run_dir, 'ideal') raises FileExistsError when run_dir/tracklets already exists"

    from tools.build_tracklets import build

    if ideal_run is None or not ideal_run.exists():
        raise FileNotFoundError(f"Prerequisite ideal_run not available ({ideal_run})")

    tracklets_dir = ideal_run / "tracklets"
    if not tracklets_dir.exists():
        raise FileNotFoundError(f"Expected existing folder does not exist: {tracklets_dir}")

    try:
        build(str(ideal_run), source="ideal", errors=None)
        cr.passed = False
        cr.value = "no_exception"
        cr.detail = f"build() did not raise FileExistsError even though {tracklets_dir} exists"
    except FileExistsError as fee:
        cr.passed = True
        cr.value = "FileExistsError"
        cr.detail = f"correctly raised FileExistsError: {fee}"
    except Exception as exc:
        cr.passed = False
        cr.value = type(exc).__name__
        cr.detail = f"expected FileExistsError, got {type(exc).__name__}: {exc}"

    return cr


# ═══════════════════════════════════════════════════════════════════════════════
# main
# ═══════════════════════════════════════════════════════════════════════════════

def main() -> None:
    parser = argparse.ArgumentParser(
        description="verify_tracklets_errors.py — T13 acceptance tests"
    )
    parser.add_argument(
        "--quick",
        action="store_true",
        help="快速模式（相容旗標）",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=_SIM_ROOT / "docs" / "validation" / "tracklets-errors.json",
        help="JSON 報告輸出路徑",
    )
    args = parser.parse_args()

    out_root = _make_output_root()

    print(f"Output root : {out_root}")
    print(f"Quick mode  : {args.quick}")

    # 資料準備（複製 T01 渲染 run 並執行理想層 600s）
    temp_rendered_run: Path | None = None
    ideal_run: Path | None = None
    initial_truth_hashes: dict[str, str] = {}
    try:
        temp_rendered_run, ideal_run = prepare_test_runs(out_root)
    except Exception as exc:
        print(f"Warning: prepare_test_runs failed: {exc}")

    results: list[CheckResult] = []

    # ── 1. all_off_identical ─────────────────────────────────────────────────
    _banner(1, "all_off_identical")
    cr1 = CheckResult("all_off_identical")
    try:
        cr1, initial_truth_hashes = check_all_off_identical(ideal_run)
    except Exception:
        cr1.passed = False
        cr1.detail = traceback.format_exc()
        cr1.value = "ERROR"
    _result_line(cr1)
    results.append(cr1)

    # ── 2. rendered_vs_ideal ─────────────────────────────────────────────────
    _banner(2, "rendered_vs_ideal")
    cr2 = CheckResult("rendered_vs_ideal")
    try:
        cr2 = check_rendered_vs_ideal(temp_rendered_run, ideal_run)
    except Exception:
        cr2.passed = False
        cr2.detail = traceback.format_exc()
        cr2.value = "ERROR"
    _result_line(cr2)
    results.append(cr2)

    # ── 3. error_injection ───────────────────────────────────────────────────
    _banner(3, "error_injection")
    cr3 = CheckResult("error_injection")
    scen_path = (temp_rendered_run / "scenario.json") if temp_rendered_run else None
    try:
        cr3 = check_error_injection(ideal_run, scen_path)
    except Exception:
        cr3.passed = False
        cr3.detail = traceback.format_exc()
        cr3.value = "ERROR"
    _result_line(cr3)
    results.append(cr3)

    # ── 4. truth_unchanged ───────────────────────────────────────────────────
    _banner(4, "truth_unchanged")
    cr4 = CheckResult("truth_unchanged")
    try:
        cr4 = check_truth_unchanged(ideal_run, initial_truth_hashes)
    except Exception:
        cr4.passed = False
        cr4.detail = traceback.format_exc()
        cr4.value = "ERROR"
    _result_line(cr4)
    results.append(cr4)

    # ── 5. min_frames_and_rates ──────────────────────────────────────────────
    _banner(5, "min_frames_and_rates")
    cr5 = CheckResult("min_frames_and_rates")
    try:
        cr5 = check_min_frames_and_rates(ideal_run)
    except Exception:
        cr5.passed = False
        cr5.detail = traceback.format_exc()
        cr5.value = "ERROR"
    _result_line(cr5)
    results.append(cr5)

    # ── 6. existing_folder ───────────────────────────────────────────────────
    _banner(6, "existing_folder")
    cr6 = CheckResult("existing_folder")
    try:
        cr6 = check_existing_folder(ideal_run)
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
