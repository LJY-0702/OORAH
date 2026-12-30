"""Acceptance tests for T03 orbit generator (verify_orbit_generator.py).

判準與獨立參考解來源
====================
1. kepler_hyperbolic / kepler_high_ellipse
   參考解：腳本內自行實作解析 Kepler 傳播。
   - 橢圓（e < 1）：用偏近點角 E，Kepler 方程 M = E - e sin E，
     牛頓法收斂至相對精度 1e-14。
   - 雙曲（e > 1）：用雙曲近點角 H，Kepler 方程 M = e sinh H - H，
     牛頓法收斂至相對精度 1e-14。
   位置速度公式依標準軌道力學教科書（Bate/Mueller/White, Vallado）。
   門檻 < 1 m：GMAT point_mass 積分精度設定 1e-12，預期遠低於門檻（inference）。

2. comet_third_body
   參考解：腳本內自行實作 RK4 固定步長 0.5 秒，含地球點質量 + 太陽/月球第三體。
   第三體加速度公式：a_3b = mu_b * ((r_b - r)/|r_b - r|^3 - r_b/|r_b|^3)
   mu_sun = 1.32712440018e20 m^3/s^2（DE440s）
   mu_moon = 4.9028000661e12 m^3/s^2（DE440s）
   門檻：與 trajectory 差 < 100 m；純二體差 > 100 m（inference）。

3. debris_breakup
   參考解：腳本內自行用解析 Kepler 把每片往回推 |breakup_time_s| 秒，
   確認所有碎片在解體時刻的位置距離 < 1 m（inference）。

4. class_energy
   比能量 v^2/2 - mu/r：hyperbolic > 0，其餘束縛類別 < 0（inference）。

5. same_seed
   兩次獨立呼叫 build_scenario，scenario.json 和 elements.json 的 SHA-256 相同（project-validated 後改）。

6. special_orbits_ideal
   用 v1-special-orbits.json（check=True）跑 600 秒理想層，
   每類（hyperbolic, comet, high_ellipse, debris）至少 1 個可定軌事件（project-validated 後改）。

7. scale_50x30000
   用 scale-50x30000.json（check=False）產生、60 秒軌跡、60 秒理想層，
   完成不報錯即通過；記錄各段用時與記憶體峰值（inference）。

8. not_implemented
   force_model j2 / full 時 build_trajectory 丟 NotImplementedError，訊息含 not implemented（project-validated 後改）。

9. breakup_after_epoch
   breakup_time_s > 0 時 build_scenario 丟 ValueError（project-validated 後改）。
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import math
import os
import platform
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

# ── sys.path：讓 tools.*, adapter.*, dynamics.* 都找得到 ─────────────────────
_SIM_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_SIM_ROOT))

# ── 常數 ─────────────────────────────────────────────────────────────────────
MU_SUN  = 1.32712440018e20   # m^3/s^2，DE440s
MU_MOON = 4.9028000661e12    # m^3/s^2，DE440s
_TOTAL_CHECKS = 10


# ═══════════════════════════════════════════════════════════════════════════════
# 解析 Kepler 傳播（橢圓 + 雙曲，不依賴外部函式庫）
# ═══════════════════════════════════════════════════════════════════════════════

def _stumpff(z: float):
    """Stumpff C(z), S(z) (Curtis, Orbital Mechanics for Engineering Students, eq. 3.52-3.53)."""
    if z > 1e-8:
        s = math.sqrt(z); return (1 - math.cos(s)) / z, (s - math.sin(s)) / s**3
    if z < -1e-8:
        s = math.sqrt(-z); return (math.cosh(s) - 1) / -z, (math.sinh(s) - s) / s**3
    return 0.5 - z / 24 + z * z / 720, 1 / 6 - z / 120 + z * z / 5040


def _kepler(r0, v0, mu: float, dt: float):
    """Universal-variable two-body propagation (Curtis Alg. 3.3/3.4); any conic, dt may be negative.

    Independent of the generator's own orbital-element code. Newton on chi to 1e-14 relative.
    """
    r0 = np.asarray(r0, float); v0 = np.asarray(v0, float)
    r0n = float(np.linalg.norm(r0)); vr0 = float(r0 @ v0) / r0n
    alpha = 2 / r0n - float(v0 @ v0) / mu
    sq = math.sqrt(mu)
    chi = sq * abs(alpha) * dt if abs(alpha) > 1e-12 else sq * dt / r0n
    for _ in range(200):
        z = alpha * chi * chi; C, S = _stumpff(z)
        F = r0n * vr0 / sq * chi * chi * C + (1 - alpha * r0n) * chi**3 * S + r0n * chi - sq * dt
        dF = r0n * vr0 / sq * chi * (1 - z * S) + (1 - alpha * r0n) * chi * chi * C + r0n
        step = F / dF; chi -= step
        if abs(step) <= 1e-14 * max(1.0, abs(chi)):
            break
    z = alpha * chi * chi; C, S = _stumpff(z)
    f = 1 - chi * chi / r0n * C; g = dt - chi**3 / sq * S
    r = f * r0 + g * v0; rn = float(np.linalg.norm(r))
    fd = sq / (rn * r0n) * (alpha * chi**3 * S - chi); gd = 1 - chi * chi / rn * C
    return r, fd * r0 + gd * v0


# ═══════════════════════════════════════════════════════════════════════════════
# RK4 積分（彗星用）
# ═══════════════════════════════════════════════════════════════════════════════

def _rk4_step(r: np.ndarray, v: np.ndarray, t: float, dt: float,
              mu: float, sun_v: np.ndarray, moon_v: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """RK4 一步，sun_v/moon_v 是以 t 為中心的 (3,) 向量（已線性內插）。"""
    def accel(pos, t_):
        # 地球點質量
        rr = math.sqrt(pos[0]**2 + pos[1]**2 + pos[2]**2)
        a  = -mu / rr**3 * pos
        # 太陽第三體
        sun_pos  = sun_v
        moon_pos = moon_v
        for body_pos, body_mu in [(sun_pos, MU_SUN), (moon_pos, MU_MOON)]:
            d = body_pos - pos
            d_mag = math.sqrt(d[0]**2 + d[1]**2 + d[2]**2)
            b_mag = math.sqrt(body_pos[0]**2 + body_pos[1]**2 + body_pos[2]**2)
            a += body_mu * (d / d_mag**3 - body_pos / b_mag**3)
        return a

    k1r = v.copy()
    k1v = accel(r, t)
    k2r = v + 0.5 * dt * k1v
    k2v = accel(r + 0.5 * dt * k1r, t + 0.5 * dt)
    k3r = v + 0.5 * dt * k2v
    k3v = accel(r + 0.5 * dt * k2r, t + 0.5 * dt)
    k4r = v + dt * k3v
    k4v = accel(r + dt * k3r, t + dt)
    r_new = r + dt / 6.0 * (k1r + 2*k2r + 2*k3r + k4r)
    v_new = v + dt / 6.0 * (k1v + 2*k2v + 2*k3v + k4v)
    return r_new, v_new


# ═══════════════════════════════════════════════════════════════════════════════
# 記憶體峰值
# ═══════════════════════════════════════════════════════════════════════════════

def _peak_working_set_bytes() -> int:
    """回傳目前程序的記憶體峰值（bytes）。Windows 用 psapi，其他平台用 resource。"""
    if platform.system() == 'Windows':
        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb",                          ctypes.c_ulong),
                ("PageFaultCount",              ctypes.c_ulong),
                ("PeakWorkingSetSize",          ctypes.c_size_t),
                ("WorkingSetSize",              ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage",     ctypes.c_size_t),
                ("QuotaPagedPoolUsage",         ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage",  ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage",      ctypes.c_size_t),
                ("PagefileUsage",               ctypes.c_size_t),
                ("PeakPagefileUsage",           ctypes.c_size_t),
            ]
        pmc = PROCESS_MEMORY_COUNTERS()
        pmc.cb = ctypes.sizeof(pmc)
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = ctypes.c_void_p  # 64-bit pseudo-handle; default c_int truncates it
        k32.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESS_MEMORY_COUNTERS), ctypes.c_ulong]
        if not k32.K32GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
            raise OSError('K32GetProcessMemoryInfo failed')
        return pmc.PeakWorkingSetSize
    else:
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024


# ═══════════════════════════════════════════════════════════════════════════════
# SHA-256 of JSON file (content comparison)
# ═══════════════════════════════════════════════════════════════════════════════

def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


# ═══════════════════════════════════════════════════════════════════════════════
# 輸出目錄
# ═══════════════════════════════════════════════════════════════════════════════

def _make_output_root() -> Path:
    ts = datetime.now().strftime("%Y%m%dT%H%M%S")
    p  = _SIM_ROOT / "outputs" / f"verify-orbit-generator-{ts}"
    p.mkdir(parents=True, exist_ok=True)
    return p


# ═══════════════════════════════════════════════════════════════════════════════
# 判準執行框架
# ═══════════════════════════════════════════════════════════════════════════════

class CheckResult:
    def __init__(self, name: str):
        self.name    = name
        self.passed  = False
        self.detail  = ""
        self.value   = None
        self.threshold = None


def _banner(idx: int, name: str) -> None:
    pct = int(round((idx - 1) / _TOTAL_CHECKS * 100))
    print(f"\n[{idx}/{_TOTAL_CHECKS} {pct}%] {name}")


def _result_line(cr: CheckResult) -> None:
    tag = "PASS" if cr.passed else "FAIL"
    print(f"  value={cr.value}  threshold={cr.threshold}  → {tag}")
    if cr.detail:
        print(f"  {cr.detail}")


# ═══════════════════════════════════════════════════════════════════════════════
# 建立測試用 spec
# ═══════════════════════════════════════════════════════════════════════════════

_BASE_EPOCH = "2026-01-01T00:00:00Z"

def _make_spec(targets: list[dict], seed: int = 7, force_model: str = "point_mass",
               observers_count: int = 5, duration_s: int = 10800) -> dict:
    return {
        "scenario_id": f"verify-test-{seed}",
        "seed": seed,
        "epoch_utc": _BASE_EPOCH,
        "duration_s": duration_s,
        "fps": 30,
        "force_model": force_model,
        "camera_profile": "wide",
        "target_model": "nasa-landsat7",
        "observers": {"count": observers_count, "source": "stargaze-gmat-50-10.json"},
        "targets": targets,
    }


# ═══════════════════════════════════════════════════════════════════════════════
# 主檢查函式
# ═══════════════════════════════════════════════════════════════════════════════

def check_kepler(family: str, out_root: Path, duration_s: int) -> CheckResult:
    """判準 1：解析 Kepler 解 vs trajectory（橢圓或雙曲）。"""
    from tools.build_scenario  import build as build_scenario
    from adapter.trajectory    import build as build_trajectory, Trajectory

    cr = CheckResult(f"kepler_{family}")
    cr.threshold = 1.0  # m

    spec = _make_spec(
        targets=[{"family": family, "count": 2}],
        duration_s=duration_s,
    )

    scen_dir = out_root / f"kepler_{family}_scenario"
    traj_dir = out_root / f"kepler_{family}_trajectory"
    traj_dir.mkdir(parents=True, exist_ok=True)

    build_scenario(spec, scen_dir, check=False)
    scenario = json.loads((scen_dir / "scenario.json").read_text(encoding="utf-8"))
    mu = scenario["dynamics"]["gravity_mu_m3_s2"]

    # The criterion is "point mass vs analytic Kepler". orbit_class=hyperbolic switches on
    # Sun/Moon automatically (T03 design 2), so drop the optional label here to propagate
    # the same conic under Earth point mass only. Third-body behaviour is checked by
    # comet_third_body.
    for obj in scenario["objects"]:
        obj.pop("orbit_class", None)
    point_mass_path = scen_dir / "scenario-point-mass.json"
    point_mass_path.write_text(json.dumps(scenario), encoding="utf-8")

    build_trajectory(str(point_mass_path), str(traj_dir), duration_s, step=2)
    traj = Trajectory(str(traj_dir / 'trajectory.bin'))

    objects = scenario["objects"]
    max_err = 0.0

    for obj_idx, obj in enumerate(objects):
        s0 = obj["initial_state"]
        r0 = s0["position_m"]
        v0 = s0["velocity_m_s"]
        for sample_idx in range(traj.states.shape[0]):
            dt = sample_idx * traj.step
            r_ref, _ = _kepler(r0, v0, mu, dt)
            r_got = traj.states[sample_idx, obj_idx, :3].tolist()
            err = math.sqrt(sum((r_ref[k] - r_got[k])**2 for k in range(3)))
            if err > max_err:
                max_err = err

    cr.value   = round(max_err, 4)
    cr.passed  = max_err < cr.threshold
    cr.detail  = f"family={family}, samples={traj.states.shape[0]}, objects={len(objects)}"
    return cr


def check_comet_third_body(out_root: Path, duration_s: int) -> CheckResult:
    """判準 2：彗星含日月引力，RK4 獨立積分 vs trajectory；二體差 > 門檻。"""
    from tools.build_scenario  import build as build_scenario
    from adapter.trajectory    import build as build_trajectory, Trajectory

    cr = CheckResult("comet_third_body")
    cr.threshold = 100.0  # m

    spec = _make_spec(
        targets=[{"family": "comet", "count": 1}],
        duration_s=duration_s,
    )

    scen_dir = out_root / "comet_scenario"
    traj_dir = out_root / "comet_trajectory"
    traj_dir.mkdir(parents=True, exist_ok=True)

    build_scenario(spec, scen_dir, check=False)
    scenario = json.loads((scen_dir / "scenario.json").read_text(encoding="utf-8"))
    mu = scenario["dynamics"]["gravity_mu_m3_s2"]

    build_trajectory(str(scen_dir / "scenario.json"), str(traj_dir), duration_s, step=2)
    traj = Trajectory(str(traj_dir / 'trajectory.bin'))

    # trajectory 最後兩個實體是太陽和月球（地心，單位 m）
    n_total = traj.states.shape[1]
    sun_states  = traj.states[:, n_total - 2, :3]  # (N, 3)
    moon_states = traj.states[:, n_total - 1, :3]  # (N, 3)

    objects = scenario["objects"]
    obj = objects[0]
    s0  = obj["initial_state"]
    r0  = np.array(s0["position_m"], dtype=float)
    v0  = np.array(s0["velocity_m_s"], dtype=float)

    n_samples  = traj.states.shape[0]
    total_time = (n_samples - 1) * traj.step
    rk4_step   = 0.5   # 秒

    # RK4 積分（含日月引力）
    r_rk4 = r0.copy()
    v_rk4 = v0.copy()
    t_cur  = 0.0
    sample_idx = 0
    max_err_rk4   = 0.0
    max_err_2body = 0.0

    # 二體解析解（只用地球點質量）

    while t_cur <= total_time + 1e-9:
        # 比較 trajectory 在對應樣本
        if sample_idx < n_samples and abs(t_cur - sample_idx * traj.step) < rk4_step * 0.5 + 1e-9:
            r_traj = traj.states[sample_idx, 0, :3]
            err_rk4 = float(np.linalg.norm(r_rk4 - r_traj))
            if err_rk4 > max_err_rk4:
                max_err_rk4 = err_rk4

            # 二體解析解
            dt_total = sample_idx * traj.step
            r_2b, _ = _kepler(r0, v0, mu, dt_total)
            err_2b = float(np.linalg.norm(np.array(r_2b) - r_traj))
            if err_2b > max_err_2body:
                max_err_2body = err_2b

            sample_idx += 1

        if t_cur >= total_time - 1e-9:
            break

        # 決定下一步的日月位置（線性內插）
        t_mid = t_cur + rk4_step * 0.5
        def _interp_body(states: np.ndarray, t_q: float) -> np.ndarray:
            idx_f  = t_q / traj.step
            idx_lo = max(0, min(n_samples - 2, int(idx_f)))
            frac   = idx_f - idx_lo
            return states[idx_lo] + frac * (states[idx_lo + 1] - states[idx_lo])

        sun_mid  = _interp_body(sun_states,  t_mid)
        moon_mid = _interp_body(moon_states, t_mid)

        r_rk4, v_rk4 = _rk4_step(r_rk4, v_rk4, t_cur, rk4_step, mu, sun_mid, moon_mid)
        t_cur += rk4_step

    cr.value   = round(max_err_rk4, 4)
    cr.passed  = (max_err_rk4 < cr.threshold) and (max_err_2body > cr.threshold)
    cr.detail  = (f"rk4_vs_traj_max_m={round(max_err_rk4, 4)}, "
                  f"twobody_vs_traj_max_m={round(max_err_2body, 4)}, "
                  f"third_body_active={max_err_2body > cr.threshold}")
    return cr


def check_debris_breakup(out_root: Path) -> CheckResult:
    """判準 3：碎片群往回推到解體時刻，所有碎片位置差 < 1 m。"""
    from tools.build_scenario import build as build_scenario

    cr = CheckResult("debris_breakup")
    cr.threshold = 1.0  # m

    breakup_time_s = -600.0

    spec = _make_spec(
        targets=[{
            "family": "debris_cloud",
            "count": 8,
            "breakup_time_s": breakup_time_s,
            "dv_sigma_m_s": 30.0,
        }],
        duration_s=1800,
    )

    scen_dir = out_root / "debris_scenario"

    build_scenario(spec, scen_dir, check=False)
    scenario = json.loads((scen_dir / "scenario.json").read_text(encoding="utf-8"))
    mu = scenario["dynamics"]["gravity_mu_m3_s2"]

    # 找出同一 debris_cloud_id 的物體
    objects = scenario["objects"]
    cloud_groups: dict[str, list] = {}
    for obj in objects:
        cid = obj.get("debris_cloud_id")
        if cid is not None:
            cloud_groups.setdefault(cid, []).append(obj)

    max_pair_dist = 0.0
    dt_back = abs(breakup_time_s)

    for cid, members in cloud_groups.items():
        # 每片往回推 dt_back 秒
        positions_back = []
        for obj in members:
            s0 = obj["initial_state"]
            r0 = s0["position_m"]
            v0 = s0["velocity_m_s"]
            r_back, _ = _kepler(r0, v0, mu, -dt_back)
            positions_back.append(r_back)

        # 兩兩距離
        n = len(positions_back)
        for i in range(n):
            for j in range(i + 1, n):
                ri, rj = positions_back[i], positions_back[j]
                d = math.sqrt(sum((ri[k] - rj[k])**2 for k in range(3)))
                if d > max_pair_dist:
                    max_pair_dist = d

    cr.value  = round(max_pair_dist, 4)
    cr.passed = max_pair_dist < cr.threshold
    cr.detail = f"cloud_groups={len(cloud_groups)}, max_pairwise_dist_m={round(max_pair_dist, 4)}"
    return cr


def check_class_energy(out_root: Path, specs_dir: Path) -> CheckResult:
    """判準 4：比能量符號依類別；用 v1-5x50 spec。"""
    from tools.build_scenario import build as build_scenario

    cr = CheckResult("class_energy")
    cr.threshold = "hyperbolic>0, bound<0"

    spec_path = specs_dir / "v1-5x50.json"
    if spec_path.exists():
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
    else:
        # spec 尚未建立，用內建的替代 spec 以免整個 check 崩潰
        spec = _make_spec(
            targets=[
                {"family": "leo_mixed",   "count": 10},
                {"family": "high_ellipse","count": 3},
                {"family": "hyperbolic",  "count": 3},
                {"family": "comet",       "count": 1},
                {"family": "debris_cloud","count": 3, "breakup_time_s": -300, "dv_sigma_m_s": 20},
            ],
            seed=7,
            duration_s=1800,
        )
        cr.detail += "[spec not found, using built-in fallback] "

    scen_dir = out_root / "energy_scenario"
    build_scenario(spec, scen_dir, check=False)
    scenario = json.loads((scen_dir / "scenario.json").read_text(encoding="utf-8"))
    mu = scenario["dynamics"]["gravity_mu_m3_s2"]

    energy_by_class: dict[str, list[float]] = {}
    failures = []

    for obj in scenario["objects"]:
        s0  = obj["initial_state"]
        r   = math.sqrt(sum(x*x for x in s0["position_m"]))
        v2  = sum(x*x for x in s0["velocity_m_s"])
        eps = 0.5 * v2 - mu / r
        oclass = obj.get("orbit_class", "unknown")
        energy_by_class.setdefault(oclass, []).append(eps)

        if oclass == "hyperbolic" and eps <= 0:
            failures.append(f"{obj.get('instance_id','?')}: hyperbolic but energy={eps:.3e}")
        elif oclass in ("bound", "high_ellipse", "debris") and eps >= 0:
            failures.append(f"{obj.get('instance_id','?')}: {oclass} but energy={eps:.3e}")
        # comet 對地球可能是雙曲（不檢查）

    summary = {
        cls: {"min": round(min(vals), 3), "max": round(max(vals), 3)}
        for cls, vals in energy_by_class.items()
    }
    cr.value  = json.dumps(summary)
    cr.passed = len(failures) == 0
    cr.detail += f"failures={failures}, energy_summary={summary}"
    return cr


def check_same_seed(out_root: Path) -> CheckResult:
    """判準 5：同 seed 兩次 SHA-256 相同；換 seed 後必須不同。"""
    from tools.build_scenario import build as build_scenario

    cr = CheckResult("same_seed")
    cr.threshold = "SHA-256 identical for same seed, different for different seed"

    spec_a = _make_spec([{"family": "leo_mixed", "count": 5},
                          {"family": "hyperbolic", "count": 2}],
                         seed=42, duration_s=1800)
    spec_b = _make_spec([{"family": "leo_mixed", "count": 5},
                          {"family": "hyperbolic", "count": 2}],
                         seed=42, duration_s=1800)
    spec_c = _make_spec([{"family": "leo_mixed", "count": 5},
                          {"family": "hyperbolic", "count": 2}],
                         seed=99, duration_s=1800)

    dirs = [out_root / f"seed_run_{x}" for x in ("a", "b", "c")]
    for d, sp in zip(dirs, [spec_a, spec_b, spec_c]):
        build_scenario(sp, d, check=False)

    def _hashes(d: Path):
        return (_sha256_file(d / "scenario.json"),
                _sha256_file(d / "elements.json"))

    ha, hb, hc = _hashes(dirs[0]), _hashes(dirs[1]), _hashes(dirs[2])
    same = (ha == hb)
    diff = (ha != hc)

    cr.value  = f"same_seed_match={same}, diff_seed_differs={diff}"
    cr.passed = same and diff
    cr.detail = f"hash_a={ha[0][:12]}…, hash_b={hb[0][:12]}…, hash_c={hc[0][:12]}…"
    return cr


def check_special_orbits_ideal(out_root: Path, specs_dir: Path) -> CheckResult:
    """判準 6：v1-special-orbits 理想層 600 秒，每類至少 1 個可定軌事件。"""
    from tools.build_scenario        import build as build_scenario
    from adapter.trajectory          import build as build_trajectory
    from tools.run_ideal_measurements import run as run_ideal

    cr = CheckResult("special_orbits_ideal")
    cr.threshold = "each class >= 1 orbit-usable event"

    spec_path = specs_dir / "v1-special-orbits.json"
    duration  = 600

    if spec_path.exists():
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
    else:
        # spec 尚未建立，用內建替代
        spec = _make_spec(
            targets=[
                {"family": "hyperbolic",   "count": 2},
                {"family": "comet",        "count": 2},
                {"family": "high_ellipse", "count": 2},
                {"family": "debris_cloud", "count": 5, "breakup_time_s": -300, "dv_sigma_m_s": 20},
            ],
            seed=7,
            duration_s=duration,
        )
        cr.detail += "[spec not found, using built-in fallback] "

    scen_dir = out_root / "special_scenario"
    traj_dir = out_root / "special_trajectory"
    ideal_dir = out_root / "special_ideal"
    traj_dir.mkdir(parents=True, exist_ok=True)  # scen_dir/ideal_dir must not exist: their builders refuse existing folders

    build_scenario(spec, scen_dir, check=True)
    scenario = json.loads((scen_dir / "scenario.json").read_text(encoding="utf-8"))

    build_trajectory(str(scen_dir / "scenario.json"), str(traj_dir), duration, step=2)
    run_ideal(str(scen_dir / "scenario.json"), str(traj_dir / "trajectory.bin"), str(ideal_dir), duration=duration)

    # 讀 events.jsonl
    events_path = ideal_dir / "events.jsonl"
    events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines() if line.strip()]

    # 建立 instance_id → orbit_class 映射
    class_map: dict[str, str] = {obj["instance_id"]: obj.get("orbit_class", "unknown")
                                  for obj in scenario["objects"]}

    # 統計可定軌事件（last - first >= 1）
    class_counts: dict[str, int] = {}
    for ev in events:
        iid = ev.get("instance_id")
        oclass = class_map.get(iid, "unknown")
        if ev.get("last_visible_frame", 0) - ev.get("first_visible_frame", 0) >= 1:
            class_counts[oclass] = class_counts.get(oclass, 0) + 1

    required = {"hyperbolic", "comet", "high_ellipse", "debris"}
    missing  = [c for c in required if class_counts.get(c, 0) < 1]

    cr.value  = json.dumps(class_counts)
    cr.passed = len(missing) == 0
    cr.detail = f"class_counts={class_counts}, missing={missing}"
    return cr


def check_scale_50x30000(out_root: Path, specs_dir: Path) -> CheckResult:
    """判準 7：50×30000 產生、60 秒軌跡、60 秒理想層（--quick 時 skipped）。"""
    from tools.build_scenario        import build as build_scenario
    from adapter.trajectory          import build as build_trajectory
    from tools.run_ideal_measurements import run as run_ideal

    cr = CheckResult("scale_50x30000")
    cr.threshold = "complete without error"

    spec_path = specs_dir / "scale-50x30000.json"
    duration  = 60

    if spec_path.exists():
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
    else:
        spec = _make_spec(
            targets=[{"family": "leo_mixed", "count": 30000}],
            seed=1,
            observers_count=50,
            duration_s=duration,
        )
        cr.detail += "[spec not found, using built-in fallback] "

    scen_dir  = out_root / "scale_scenario"
    traj_dir  = out_root / "scale_trajectory"
    ideal_dir = out_root / "scale_ideal"
    traj_dir.mkdir(parents=True, exist_ok=True)  # scen_dir/ideal_dir must not exist: their builders refuse existing folders

    mem_before = _peak_working_set_bytes()
    t0 = time.perf_counter()

    build_scenario(spec, scen_dir, check=False)
    t1 = time.perf_counter()

    build_trajectory(str(scen_dir / "scenario.json"), str(traj_dir), duration, step=2)
    t2 = time.perf_counter()

    run_ideal(str(scen_dir / "scenario.json"), str(traj_dir / "trajectory.bin"), str(ideal_dir), duration=duration)
    t3 = time.perf_counter()

    mem_peak = _peak_working_set_bytes()

    times = {
        "build_scenario_s":   round(t1 - t0, 2),
        "build_trajectory_s": round(t2 - t1, 2),
        "run_ideal_s":        round(t3 - t2, 2),
        "total_s":            round(t3 - t0, 2),
    }
    cr.value  = json.dumps({**times, "peak_memory_mb": round(mem_peak / 1024**2, 1)})
    cr.passed = True   # 完成不報錯即通過
    cr.detail = f"times={times}, peak_memory_bytes={mem_peak}"
    return cr


def check_not_implemented(out_root: Path) -> CheckResult:
    """判準 8：force_model j2 / full 時 build_trajectory 丟 NotImplementedError。"""
    from tools.build_scenario import build as build_scenario
    from adapter.trajectory   import build as build_trajectory

    cr = CheckResult("not_implemented")
    cr.threshold = "NotImplementedError with 'not implemented' in message"

    failures = []

    for fm in ("j2", "full"):
        spec = _make_spec([{"family": "leo_mixed", "count": 1}],
                           force_model=fm, duration_s=600)
        scen_dir = out_root / f"notimpl_{fm}_scenario"
        traj_dir = out_root / f"notimpl_{fm}_trajectory"
        build_scenario(spec, scen_dir, check=False)
        try:
            build_trajectory(str(scen_dir / "scenario.json"), str(traj_dir), 600, step=2)
            failures.append(f"force_model={fm}: no exception raised")
        except NotImplementedError as exc:
            msg = str(exc).lower()
            if "not implemented" not in msg:
                failures.append(f"force_model={fm}: NotImplementedError raised but message missing 'not implemented': {exc}")
        except Exception as exc:
            failures.append(f"force_model={fm}: wrong exception type {type(exc).__name__}: {exc}")

    cr.value  = f"tested=['j2','full'], failures={len(failures)}"
    cr.passed = len(failures) == 0
    cr.detail = "; ".join(failures) if failures else "both j2 and full raised NotImplementedError with correct message"
    return cr


def check_breakup_after_epoch(out_root: Path) -> CheckResult:
    """判準 9：breakup_time_s > 0 時 build_scenario 丟 ValueError。"""
    from tools.build_scenario import build as build_scenario

    cr = CheckResult("breakup_after_epoch")
    cr.threshold = "ValueError when breakup_time_s > 0"

    spec = _make_spec(
        targets=[{
            "family": "debris_cloud",
            "count": 3,
            "breakup_time_s": 60,   # > 0，應該報錯
            "dv_sigma_m_s": 20.0,
        }],
        duration_s=600,
    )
    scen_dir = out_root / "breakup_after_epoch_scenario"

    try:
        build_scenario(spec, scen_dir, check=False)
        cr.value  = "no exception"
        cr.passed = False
        cr.detail = "build_scenario did not raise ValueError for breakup_time_s=60"
    except ValueError as exc:
        cr.value  = f"ValueError raised: {str(exc)[:120]}"
        cr.passed = True
        cr.detail = f"correct exception: {exc}"
    except Exception as exc:
        cr.value  = f"wrong exception: {type(exc).__name__}"
        cr.passed = False
        cr.detail = f"expected ValueError, got {type(exc).__name__}: {exc}"

    return cr


# ═══════════════════════════════════════════════════════════════════════════════
# main
# ═══════════════════════════════════════════════════════════════════════════════

def main() -> None:
    parser = argparse.ArgumentParser(
        description="verify_orbit_generator.py — T03 acceptance tests"
    )
    parser.add_argument("--quick",  action="store_true",
                        help="縮短積分時間（kepler: 1800 s）並跳過 scale_50x30000")
    parser.add_argument("--report", type=Path,
                        default=_SIM_ROOT / "docs" / "validation" / "orbit-generator.json",
                        help="JSON 報告輸出路徑")
    args = parser.parse_args()

    duration_kepler = 1800 if args.quick else 10800
    # Always 3 h: the "differs from two-body by > 100 m" half needs the full span (2 m at 30 min).
    duration_comet  = 10800

    out_root  = _make_output_root()
    specs_dir = _SIM_ROOT / "scenarios" / "specs"

    print(f"Output root : {out_root}")
    print(f"Specs dir   : {specs_dir}")
    print(f"Quick mode  : {args.quick}")

    results: list[CheckResult] = []

    # ── 1. kepler_hyperbolic ─────────────────────────────────────────────────
    _banner(1, "kepler_hyperbolic")
    cr = CheckResult("kepler_hyperbolic")
    try:
        cr = check_kepler("hyperbolic", out_root, duration_kepler)
    except Exception:
        cr.passed = False
        cr.detail = traceback.format_exc()
        cr.value  = "ERROR"
    _result_line(cr)
    results.append(cr)

    # ── 2. kepler_high_ellipse ───────────────────────────────────────────────
    _banner(2, "kepler_high_ellipse")
    cr = CheckResult("kepler_high_ellipse")
    try:
        cr = check_kepler("high_ellipse", out_root, duration_kepler)
    except Exception:
        cr.passed = False
        cr.detail = traceback.format_exc()
        cr.value  = "ERROR"
    _result_line(cr)
    results.append(cr)

    # ── 3. comet_third_body ──────────────────────────────────────────────────
    _banner(3, "comet_third_body")
    cr = CheckResult("comet_third_body")
    try:
        cr = check_comet_third_body(out_root, duration_comet)
    except Exception:
        cr.passed = False
        cr.detail = traceback.format_exc()
        cr.value  = "ERROR"
    _result_line(cr)
    results.append(cr)

    # ── 4. debris_breakup ────────────────────────────────────────────────────
    _banner(4, "debris_breakup")
    cr = CheckResult("debris_breakup")
    try:
        cr = check_debris_breakup(out_root)
    except Exception:
        cr.passed = False
        cr.detail = traceback.format_exc()
        cr.value  = "ERROR"
    _result_line(cr)
    results.append(cr)

    # ── 5. class_energy ──────────────────────────────────────────────────────
    _banner(5, "class_energy")
    cr = CheckResult("class_energy")
    try:
        cr = check_class_energy(out_root, specs_dir)
    except Exception:
        cr.passed = False
        cr.detail = traceback.format_exc()
        cr.value  = "ERROR"
    _result_line(cr)
    results.append(cr)

    # ── 6. same_seed ─────────────────────────────────────────────────────────
    _banner(6, "same_seed")
    cr = CheckResult("same_seed")
    try:
        cr = check_same_seed(out_root)
    except Exception:
        cr.passed = False
        cr.detail = traceback.format_exc()
        cr.value  = "ERROR"
    _result_line(cr)
    results.append(cr)

    # ── 7. special_orbits_ideal ──────────────────────────────────────────────
    _banner(7, "special_orbits_ideal")
    cr = CheckResult("special_orbits_ideal")
    try:
        cr = check_special_orbits_ideal(out_root, specs_dir)
    except Exception:
        cr.passed = False
        cr.detail = traceback.format_exc()
        cr.value  = "ERROR"
    _result_line(cr)
    results.append(cr)

    # ── 8. scale_50x30000 ────────────────────────────────────────────────────
    _banner(8, "scale_50x30000")
    cr = CheckResult("scale_50x30000")
    if args.quick:
        cr.value  = "skipped"
        cr.passed = True          # skipped 不算 FAIL
        cr.detail = "--quick 模式略過"
        cr.threshold = "skipped"
    else:
        try:
            cr = check_scale_50x30000(out_root, specs_dir)
        except Exception:
            cr.passed = False
            cr.detail = traceback.format_exc()
            cr.value  = "ERROR"
    _result_line(cr)
    results.append(cr)

    # ── 9. not_implemented ───────────────────────────────────────────────────
    _banner(9, "not_implemented")
    cr = CheckResult("not_implemented")
    try:
        cr = check_not_implemented(out_root)
    except Exception:
        cr.passed = False
        cr.detail = traceback.format_exc()
        cr.value  = "ERROR"
    _result_line(cr)
    results.append(cr)

    # ── breakup_after_epoch（附加，第 9b 項，對應需求第 9 點）─────────────────
    # 注意：用戶要求的 9 項裡，第 8 是 not_implemented，第 9 是 breakup_after_epoch
    # 我們重新對齊：results[8] = not_implemented（上面已做），
    # 現在補做 breakup_after_epoch 並把它加進 checks dict（獨立 key）
    _banner(10, "breakup_after_epoch")
    cr_bae = CheckResult("breakup_after_epoch")
    try:
        cr_bae = check_breakup_after_epoch(out_root)
    except Exception:
        cr_bae.passed = False
        cr_bae.detail = traceback.format_exc()
        cr_bae.value  = "ERROR"
    _result_line(cr_bae)
    results.append(cr_bae)

    # ── 彙總報告 ─────────────────────────────────────────────────────────────
    all_passed = all(r.passed for r in results)
    status = "passed" if all_passed else "failed"

    checks_dict: dict[str, Any] = {}
    for r in results:
        checks_dict[r.name] = {
            "value":     r.value,
            "threshold": r.threshold,
            "passed":    r.passed,
            "detail":    r.detail,
        }

    report = {
        "status":           status,
        "evidence_label":   "project-validated",
        "thresholds_label": "inference",
        "quick_mode":       args.quick,
        "output_root":      str(out_root),
        "checks":           checks_dict,
    }

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                            encoding="utf-8")

    print(f"\n{'='*60}")
    print(f"結果：{status.upper()}  ({sum(r.passed for r in results)}/{len(results)} 通過)")
    print(f"報告：{args.report}")
    print(f"暫存：{out_root}")

    if not all_passed:
        sys.exit(1)


if __name__ == "__main__":
    main()
