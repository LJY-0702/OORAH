"""Acceptance tests for T11 camera profiles and object size/albedo (verify_camera_profiles.py).

判準：
1. profiles_files: 每個設定檔（wide、star_tracker、star_tracker_new、star_tracker_terma）存在、欄位齊全、數值合理，source 欄位非空字串。
2. generate_wide: 用 wide profile 產生情境，物體含 size_m/albedo，相機欄位齊全，schema 通過。
3. generate_star_tracker: 用 star_tracker profile 產生情境，物體與相機欄位齊全，schema 通過。
4. fps_mismatch: spec fps 與設定檔 fps 不同時 build_scenario 丟 ValueError。
5. ideal_60s: wide 與 star_tracker 各跑 60 秒軌跡與理想層，manifest 含相機全文與物體統計（相對差 < 1e-12）。
6. size_albedo_by_family: 依 family 分組，每組 size_m 落在 size_albedo_defaults 範圍，albedo 在 0..1。
7. old_scenarios: scenarios/*.json 所有 contract 為 bastion.scenario 的情境仍通過 validate。
8. same_seed: 同一 spec 產生兩次，scenario.json 的 SHA-256 相同。
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

# ── sys.path：讓 tools.*, adapter.*, contracts.* 等都找得到 ─────────────────────
_SIM_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_SIM_ROOT))

_TOTAL_CHECKS = 8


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


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def _make_output_root() -> Path:
    ts = datetime.now().strftime("%Y%m%dT%H%M%S")
    p = _SIM_ROOT / "outputs" / f"verify-camera-profiles-{ts}"
    p.mkdir(parents=True, exist_ok=True)
    return p


# ═══════════════════════════════════════════════════════════════════════════════
# 檢查函式
# ═══════════════════════════════════════════════════════════════════════════════

def check_profiles_files() -> CheckResult:
    """判準 1：每個設定檔存在、欄位齊全、數值合理，source 欄位非空字串。"""
    cr = CheckResult("profiles_files")
    cr.threshold = (
        "every camera profile exists; fields: profile, horizontal_fov_deg>0, "
        "width>0, height>0, exposure_s>0, 1<=fps<=120, aperture_m>0, source non-empty"
    )

    profiles_dir = _SIM_ROOT / "contracts" / "camera-profiles"
    required_profiles = ("wide", "star_tracker", "star_tracker_new", "star_tracker_terma")
    required_fields = (
        "profile",
        "horizontal_fov_deg",
        "width",
        "height",
        "exposure_s",
        "fps",
        "aperture_m",
        "source",
    )

    errors: list[str] = []
    profiles_summary: dict[str, Any] = {}

    for name in required_profiles:
        p_path = profiles_dir / f"{name}.json"
        if not p_path.exists():
            errors.append(f"Profile file missing: {p_path}")
            continue

        try:
            data = json.loads(p_path.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"{name}.json parse error: {exc}")
            continue

        if not isinstance(data, dict):
            errors.append(f"{name}.json root must be a dict")
            continue

        missing = [f for f in required_fields if f not in data]
        if missing:
            errors.append(f"{name}.json missing fields: {missing}")

        prof_field = data.get("profile")
        if prof_field != name:
            errors.append(f"{name}.json profile field {prof_field!r} != {name!r}")

        fov = data.get("horizontal_fov_deg")
        if not isinstance(fov, (int, float)) or fov <= 0:
            errors.append(f"{name}.json horizontal_fov_deg must be > 0 (got {fov})")

        w = data.get("width")
        if not isinstance(w, int) or w <= 0:
            errors.append(f"{name}.json width must be positive integer (got {w})")

        h = data.get("height")
        if not isinstance(h, int) or h <= 0:
            errors.append(f"{name}.json height must be positive integer (got {h})")

        exp_s = data.get("exposure_s")
        if not isinstance(exp_s, (int, float)) or exp_s <= 0:
            errors.append(f"{name}.json exposure_s must be > 0 (got {exp_s})")

        fps = data.get("fps")
        if not isinstance(fps, (int, float)) or not (1 <= fps <= 120):
            errors.append(f"{name}.json fps must be in 1..120 (got {fps})")

        ap_m = data.get("aperture_m")
        if not isinstance(ap_m, (int, float)) or ap_m <= 0:
            errors.append(f"{name}.json aperture_m must be > 0 (got {ap_m})")

        src = data.get("source")
        if not isinstance(src, str) or not src.strip():
            errors.append(f"{name}.json source must be non-empty string (got {src!r})")

        profiles_summary[name] = {
            "fov": fov,
            "res": f"{w}x{h}",
            "fps": fps,
            "exp_s": exp_s,
            "aperture_m": ap_m,
        }

    cr.passed = len(errors) == 0 and len(profiles_summary) == len(required_profiles)
    cr.value = json.dumps(profiles_summary) if cr.passed else f"errors={len(errors)}"
    cr.detail = "; ".join(errors) if errors else "all profiles exist and valid"
    return cr


def check_generate_profile(
    profile_name: str, out_root: Path, specs_dir: Path
) -> tuple[CheckResult, Path | None]:
    """判準 2/3：產生特定相機設定檔情境，檢查欄位與 schema。"""
    cr = CheckResult(f"generate_{profile_name}")
    cr.threshold = (
        f"scenario generated with {profile_name}; objects have size_m>0 & albedo in [0,1]; "
        f"camera has profile, exposure_s, aperture_m, fov, width, height; validate() passes"
    )

    from tools.build_scenario import build as build_scenario
    from contracts.validate import validate

    spec_path = specs_dir / "v1-5x50.json"
    if not spec_path.exists():
        raise FileNotFoundError(f"Spec file not found: {spec_path}")
    spec_base = json.loads(spec_path.read_text(encoding="utf-8"))

    profile_path = _SIM_ROOT / "contracts" / "camera-profiles" / f"{profile_name}.json"
    if not profile_path.exists():
        raise FileNotFoundError(f"Camera profile not found: {profile_path}")
    prof_data = json.loads(profile_path.read_text(encoding="utf-8"))

    spec = copy.deepcopy(spec_base)
    spec["scenario_id"] = f"verify-camera-{profile_name}"
    spec["camera_profile"] = profile_name
    spec["fps"] = prof_data["fps"]
    spec["duration_s"] = 60
    for t in spec.get("targets", []):
        t["count"] = max(1, t["count"] // 5)

    scen_dir = out_root / f"gen_{profile_name}"
    # build_scenario requires output_dir to NOT exist yet
    build_scenario(spec, scen_dir, check=False)

    scenario_file = scen_dir / "scenario.json"
    if not scenario_file.exists():
        raise FileNotFoundError(f"scenario.json not found in {scen_dir}")
    scenario = json.loads(scenario_file.read_text(encoding="utf-8"))

    # C 欄位檢查：每個物體多 size_m (> 0) 與 albedo (0..1)
    objects = scenario.get("objects", [])
    if not objects:
        raise ValueError("scenario['objects'] is empty")

    for obj in objects:
        iid = obj.get("instance_id")
        sz = obj.get("size_m")
        if sz is None or not isinstance(sz, (int, float)) or sz <= 0:
            raise ValueError(f"Object {iid} invalid size_m: {sz} (expected > 0)")
        alb = obj.get("albedo")
        if alb is None or not isinstance(alb, (int, float)) or not (0.0 <= alb <= 1.0):
            raise ValueError(f"Object {iid} invalid albedo: {alb} (expected 0..1)")

    # 每個觀測者的 camera 多 profile, exposure_s, aperture_m
    # 且 horizontal_fov_deg, width, height 等於設定檔的值
    observers = scenario.get("observers", [])
    if not observers:
        raise ValueError("scenario['observers'] is empty")

    for obs in observers:
        oid = obs.get("observer_id")
        cam = obs.get("camera", {})
        if cam.get("profile") != profile_name:
            raise ValueError(f"Observer {oid} camera profile mismatch: expected {profile_name}, got {cam.get('profile')}")
        if cam.get("exposure_s") != prof_data.get("exposure_s"):
            raise ValueError(f"Observer {oid} camera exposure_s mismatch: expected {prof_data.get('exposure_s')}, got {cam.get('exposure_s')}")
        if cam.get("aperture_m") != prof_data.get("aperture_m"):
            raise ValueError(f"Observer {oid} camera aperture_m mismatch: expected {prof_data.get('aperture_m')}, got {cam.get('aperture_m')}")
        if cam.get("horizontal_fov_deg") != prof_data.get("horizontal_fov_deg"):
            raise ValueError(f"Observer {oid} camera horizontal_fov_deg mismatch: expected {prof_data.get('horizontal_fov_deg')}, got {cam.get('horizontal_fov_deg')}")
        if cam.get("width") != prof_data.get("width"):
            raise ValueError(f"Observer {oid} camera width mismatch: expected {prof_data.get('width')}, got {cam.get('width')}")
        if cam.get("height") != prof_data.get("height"):
            raise ValueError(f"Observer {oid} camera height mismatch: expected {prof_data.get('height')}, got {cam.get('height')}")

    # Schema 驗證
    validate(scenario, f"{profile_name}-scenario", scen_dir, True)

    cr.passed = True
    cr.value = f"objects={len(objects)}, observers={len(observers)}, schema_validated=True"
    cr.detail = f"all objects have size_m and albedo; cameras match {profile_name} profile; validate() passed"
    return cr, scen_dir


def check_fps_mismatch(out_root: Path, specs_dir: Path) -> CheckResult:
    """判準 3：spec 的 fps 和設定檔 fps 不同時，build_scenario 丟 ValueError。"""
    cr = CheckResult("fps_mismatch")
    cr.threshold = "build_scenario raises ValueError when spec.fps != profile.fps"

    from tools.build_scenario import build as build_scenario

    spec_path = specs_dir / "v1-5x50.json"
    if not spec_path.exists():
        raise FileNotFoundError(f"Spec file not found: {spec_path}")
    spec_base = json.loads(spec_path.read_text(encoding="utf-8"))

    profile_path = _SIM_ROOT / "contracts" / "camera-profiles" / "wide.json"
    prof_fps = 30
    if profile_path.exists():
        try:
            prof = json.loads(profile_path.read_text(encoding="utf-8"))
            prof_fps = prof.get("fps", 30)
        except Exception:
            pass

    mismatch_fps = 25 if prof_fps != 25 else 50
    spec = copy.deepcopy(spec_base)
    spec["scenario_id"] = "verify-fps-mismatch"
    spec["camera_profile"] = "wide"
    spec["fps"] = mismatch_fps
    spec["duration_s"] = 60
    for t in spec.get("targets", []):
        t["count"] = max(1, t["count"] // 5)

    scen_dir = out_root / "fps_mismatch_scenario"

    try:
        build_scenario(spec, scen_dir, check=False)
        cr.value = "no exception"
        cr.passed = False
        cr.detail = f"build_scenario did not raise ValueError when spec fps ({mismatch_fps}) != profile fps ({prof_fps})"
    except ValueError as exc:
        cr.value = f"ValueError: {str(exc)[:100]}"
        cr.passed = True
        cr.detail = f"correctly raised ValueError on fps mismatch: {exc}"
    except Exception as exc:
        cr.value = f"wrong exception: {type(exc).__name__}"
        cr.passed = False
        cr.detail = f"expected ValueError, got {type(exc).__name__}: {exc}"

    return cr


def check_ideal_60s(
    out_root: Path, scen_dirs: dict[str, Path | None]
) -> CheckResult:
    """判準 4：對上一步兩個情境各跑 60 秒軌跡與理想層，都完成；
    manifest 有 camera_profile 與 target_physical，摘要等於 scenario.json 算出的值（相對差 < 1e-12）。
    """
    cr = CheckResult("ideal_60s")
    cr.threshold = (
        "trajectory 60s + ideal 60s complete for wide & star_tracker; "
        "manifest camera_profile & target_physical match scenario (rel_diff < 1e-12)"
    )

    from adapter.trajectory import build as build_trajectory
    from tools.run_ideal_measurements import run as run_ideal

    tested_profiles = ("wide", "star_tracker")
    max_rel_diff_overall = 0.0

    for profile_name in tested_profiles:
        scen_dir = scen_dirs.get(profile_name)
        if scen_dir is None or not (scen_dir / "scenario.json").exists():
            raise FileNotFoundError(
                f"Prerequisite scenario for {profile_name} not found from generate step ({scen_dir})"
            )

        scenario_path = scen_dir / "scenario.json"
        scenario = json.loads(scenario_path.read_text(encoding="utf-8"))

        prof_file = _SIM_ROOT / "contracts" / "camera-profiles" / f"{profile_name}.json"
        if not prof_file.exists():
            raise FileNotFoundError(f"Profile file not found: {prof_file}")
        prof_data = json.loads(prof_file.read_text(encoding="utf-8"))

        run_base = out_root / f"ideal_{profile_name}"
        native_dir = run_base / "native"
        world_dir = run_base / "world"
        world_dir.mkdir(parents=True, exist_ok=True)  # (要先建立 out_dir/world 資料夾)
        native_dir.mkdir(parents=True, exist_ok=True)

        build_trajectory(str(scenario_path), str(native_dir), 60, step=2)
        traj_bin = native_dir / "trajectory.bin"
        if not traj_bin.exists():
            raise FileNotFoundError(f"Trajectory binary missing: {traj_bin}")

        ideal_dir = run_base / "ideal"
        manifest = run_ideal(
            str(scenario_path), str(traj_bin), str(ideal_dir), duration=60
        )
        if manifest is None:
            manifest_path = ideal_dir / "manifest.json"
            if not manifest_path.exists():
                raise FileNotFoundError(f"Ideal manifest not found: {manifest_path}")
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        # 檢查 camera_profile（設定檔全文 dict，含 profile 欄）
        cam_prof = manifest.get("camera_profile")
        if not isinstance(cam_prof, dict):
            raise ValueError(
                f"{profile_name} manifest missing camera_profile dict (got {type(cam_prof).__name__})"
            )
        if cam_prof.get("profile") != profile_name:
            raise ValueError(
                f"{profile_name} manifest camera_profile['profile'] mismatch: expected {profile_name}, got {cam_prof.get('profile')}"
            )
        for k, v in prof_data.items():
            if cam_prof.get(k) != v:
                raise ValueError(
                    f"{profile_name} manifest camera_profile[{k!r}] mismatch: expected {v!r}, got {cam_prof.get(k)!r}"
                )

        # 檢查 target_physical（含 size_m 與 albedo 的 min、max、median）
        tp = manifest.get("target_physical")
        if not isinstance(tp, dict):
            raise ValueError(
                f"{profile_name} manifest missing target_physical dict (got {type(tp).__name__})"
            )

        for fld in ("size_m", "albedo"):
            if fld not in tp or not isinstance(tp[fld], dict):
                raise ValueError(f"{profile_name} manifest target_physical missing {fld} dict")
            for stat in ("min", "max", "median"):
                if stat not in tp[fld]:
                    raise ValueError(f"{profile_name} manifest target_physical[{fld}] missing {stat}")

        sizes = np.array([float(obj["size_m"]) for obj in scenario["objects"]], dtype=float)
        albedos = np.array([float(obj["albedo"]) for obj in scenario["objects"]], dtype=float)

        expected = {
            ("size_m", "min"): float(np.min(sizes)),
            ("size_m", "max"): float(np.max(sizes)),
            ("size_m", "median"): float(np.median(sizes)),
            ("albedo", "min"): float(np.min(albedos)),
            ("albedo", "max"): float(np.max(albedos)),
            ("albedo", "median"): float(np.median(albedos)),
        }

        for (fld, stat), exp_v in expected.items():
            got_v = float(tp[fld][stat])
            denom = max(1.0, abs(exp_v), abs(got_v))
            rel_diff = abs(got_v - exp_v) / denom
            if rel_diff > max_rel_diff_overall:
                max_rel_diff_overall = rel_diff
            if rel_diff >= 1e-12:
                raise ValueError(
                    f"{profile_name} target_physical[{fld}][{stat}] rel_diff={rel_diff:.3e} >= 1e-12 "
                    f"(manifest={got_v}, scenario={exp_v})"
                )

    cr.passed = True
    cr.value = f"max_rel_diff={max_rel_diff_overall:.3e}"
    cr.detail = f"both profiles completed 60s trajectory & ideal run; manifest target_physical rel_diff={max_rel_diff_overall:.3e} < 1e-12"
    return cr


def check_size_albedo_by_family(out_root: Path, specs_dir: Path) -> CheckResult:
    """判準 5：產生 v1-5x50（check=False、duration 60）情境，
    依 elements.json 的 family 分組，每組 size_m 都落在 size_albedo_defaults 範圍內，albedo 在 0..1。
    """
    cr = CheckResult("size_albedo_by_family")
    cr.threshold = (
        "v1-5x50 generated (duration 60); grouped by elements.json family; "
        "size_m in build-manifest.json size_albedo_defaults; albedo in [0, 1]"
    )

    from tools.build_scenario import build as build_scenario

    spec_path = specs_dir / "v1-5x50.json"
    if not spec_path.exists():
        raise FileNotFoundError(f"Spec file not found: {spec_path}")
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    spec["duration_s"] = 60
    spec["scenario_id"] = "verify-family-size-albedo"

    scen_dir = out_root / "family_size_albedo_scenario"
    build_scenario(spec, scen_dir, check=False)

    scenario = json.loads((scen_dir / "scenario.json").read_text(encoding="utf-8"))
    elements = json.loads((scen_dir / "elements.json").read_text(encoding="utf-8"))
    manifest = json.loads((scen_dir / "build-manifest.json").read_text(encoding="utf-8"))

    defaults = manifest.get("size_albedo_defaults")
    if not isinstance(defaults, dict) or not defaults:
        raise ValueError("build-manifest.json missing 'size_albedo_defaults' mapping")

    family_map = {item["instance_id"]: item.get("family") for item in elements}
    objects = scenario.get("objects", [])
    if not objects:
        raise ValueError("scenario['objects'] is empty")

    checked_counts: dict[str, int] = {}
    for obj in objects:
        iid = obj["instance_id"]
        fam = family_map.get(iid)
        if fam is None:
            raise ValueError(f"Object {iid} not found in elements.json")
        if fam not in defaults:
            raise ValueError(f"Family {fam!r} not in size_albedo_defaults: {list(defaults.keys())}")

        checked_counts[fam] = checked_counts.get(fam, 0) + 1
        fam_bounds = defaults[fam]

        sz = obj.get("size_m")
        if sz is None or not isinstance(sz, (int, float)):
            raise ValueError(f"Object {iid} ({fam}) size_m is missing or non-numeric: {sz}")
        sz_range = fam_bounds.get("size_m")
        if sz_range:
            min_s, max_s = sz_range[0], sz_range[1]
            if not (min_s - 1e-9 <= sz <= max_s + 1e-9):
                raise ValueError(
                    f"Object {iid} ({fam}) size_m={sz} outside range [{min_s}, {max_s}]"
                )

        alb = obj.get("albedo")
        if alb is None or not isinstance(alb, (int, float)):
            raise ValueError(f"Object {iid} ({fam}) albedo is missing or non-numeric: {alb}")
        if not (0.0 <= alb <= 1.0):
            raise ValueError(f"Object {iid} ({fam}) albedo={alb} outside [0, 1]")
        alb_range = fam_bounds.get("albedo")
        if alb_range:
            min_a, max_a = alb_range[0], alb_range[1]
            if not (min_a - 1e-9 <= alb <= max_a + 1e-9):
                raise ValueError(
                    f"Object {iid} ({fam}) albedo={alb} outside range [{min_a}, {max_a}]"
                )

    cr.passed = True
    cr.value = json.dumps(checked_counts)
    cr.detail = f"checked {len(objects)} objects across {len(checked_counts)} families: {checked_counts}"
    return cr


def check_old_scenarios() -> CheckResult:
    """判準 6：Simulation/scenarios/ 底下所有 .json（不含子資料夾）中，
    contract 為 bastion.scenario 的檔案都仍通過 validate（其餘的跳過並記錄檔名）。
    """
    cr = CheckResult("old_scenarios")
    cr.threshold = "all top-level scenarios with contract=bastion.scenario pass validate()"

    from contracts.validate import validate

    scenarios_dir = _SIM_ROOT / "scenarios"
    json_files = sorted([p for p in scenarios_dir.iterdir() if p.is_file() and p.suffix.lower() == ".json"])

    tested: list[str] = []
    skipped: list[str] = []
    failed: list[str] = []

    for p in json_files:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception as exc:
            skipped.append(f"{p.name} (parse error: {exc})")
            continue

        if isinstance(data, dict) and data.get("contract") == "bastion.scenario":
            try:
                validate(data, p.name, p.parent, True)
                tested.append(p.name)
            except Exception as exc:
                failed.append(f"{p.name}: {exc}")
        else:
            skipped.append(p.name)

    cr.passed = len(failed) == 0 and len(tested) > 0
    cr.value = f"tested={len(tested)}, skipped={len(skipped)}, failed={len(failed)}"
    if failed:
        cr.detail = f"Failed: {failed}; Tested: {tested}; Skipped: {skipped}"
    else:
        cr.detail = f"All {len(tested)} bastion.scenario files passed validate; Skipped: {skipped}"
    return cr


def check_same_seed(out_root: Path, specs_dir: Path) -> CheckResult:
    """判準 7：同一 spec 產生兩次，scenario.json 的 SHA-256 相同。"""
    cr = CheckResult("same_seed")
    cr.threshold = "scenario.json SHA-256 identical for two runs with identical spec & seed"

    from tools.build_scenario import build as build_scenario

    spec_path = specs_dir / "v1-5x50.json"
    if not spec_path.exists():
        raise FileNotFoundError(f"Spec file not found: {spec_path}")
    spec_base = json.loads(spec_path.read_text(encoding="utf-8"))

    spec = copy.deepcopy(spec_base)
    spec["duration_s"] = 60
    spec["scenario_id"] = "verify-same-seed"
    for t in spec.get("targets", []):
        t["count"] = max(1, t["count"] // 5)

    dir_a = out_root / "same_seed_a"
    dir_b = out_root / "same_seed_b"

    build_scenario(spec, dir_a, check=False)
    build_scenario(spec, dir_b, check=False)

    ha = _sha256_file(dir_a / "scenario.json")
    hb = _sha256_file(dir_b / "scenario.json")
    match = (ha == hb)

    cr.passed = match
    cr.value = f"match={match}, sha256={ha[:16]}..."
    cr.detail = f"hash_a={ha}, hash_b={hb}"
    return cr


# ═══════════════════════════════════════════════════════════════════════════════
# main
# ═══════════════════════════════════════════════════════════════════════════════

def main() -> None:
    parser = argparse.ArgumentParser(
        description="verify_camera_profiles.py — T11 acceptance tests"
    )
    parser.add_argument(
        "--quick",
        action="store_true",
        help="快速模式（相容旗標）",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=_SIM_ROOT / "docs" / "validation" / "camera-profiles.json",
        help="JSON 報告輸出路徑",
    )
    args = parser.parse_args()

    out_root = _make_output_root()
    specs_dir = _SIM_ROOT / "scenarios" / "specs"

    print(f"Output root : {out_root}")
    print(f"Specs dir   : {specs_dir}")
    print(f"Quick mode  : {args.quick}")

    results: list[CheckResult] = []

    # ── 1. profiles_files ────────────────────────────────────────────────────
    _banner(1, "profiles_files")
    cr = CheckResult("profiles_files")
    try:
        cr = check_profiles_files()
    except Exception:
        cr.passed = False
        cr.detail = traceback.format_exc()
        cr.value = "ERROR"
    _result_line(cr)
    results.append(cr)

    # ── 2. generate_wide ─────────────────────────────────────────────────────
    _banner(2, "generate_wide")
    cr_wide = CheckResult("generate_wide")
    scen_dir_wide: Path | None = None
    try:
        cr_wide, scen_dir_wide = check_generate_profile("wide", out_root, specs_dir)
    except Exception:
        cr_wide.passed = False
        cr_wide.detail = traceback.format_exc()
        cr_wide.value = "ERROR"
    _result_line(cr_wide)
    results.append(cr_wide)

    # ── 3. generate_star_tracker ─────────────────────────────────────────────
    _banner(3, "generate_star_tracker")
    cr_st = CheckResult("generate_star_tracker")
    scen_dir_st: Path | None = None
    try:
        cr_st, scen_dir_st = check_generate_profile("star_tracker", out_root, specs_dir)
    except Exception:
        cr_st.passed = False
        cr_st.detail = traceback.format_exc()
        cr_st.value = "ERROR"
    _result_line(cr_st)
    results.append(cr_st)

    # ── 4. fps_mismatch ──────────────────────────────────────────────────────
    _banner(4, "fps_mismatch")
    cr = CheckResult("fps_mismatch")
    try:
        cr = check_fps_mismatch(out_root, specs_dir)
    except Exception:
        cr.passed = False
        cr.detail = traceback.format_exc()
        cr.value = "ERROR"
    _result_line(cr)
    results.append(cr)

    # ── 5. ideal_60s ─────────────────────────────────────────────────────────
    _banner(5, "ideal_60s")
    cr = CheckResult("ideal_60s")
    try:
        scen_dirs = {"wide": scen_dir_wide, "star_tracker": scen_dir_st}
        cr = check_ideal_60s(out_root, scen_dirs)
    except Exception:
        cr.passed = False
        cr.detail = traceback.format_exc()
        cr.value = "ERROR"
    _result_line(cr)
    results.append(cr)

    # ── 6. size_albedo_by_family ─────────────────────────────────────────────
    _banner(6, "size_albedo_by_family")
    cr = CheckResult("size_albedo_by_family")
    try:
        cr = check_size_albedo_by_family(out_root, specs_dir)
    except Exception:
        cr.passed = False
        cr.detail = traceback.format_exc()
        cr.value = "ERROR"
    _result_line(cr)
    results.append(cr)

    # ── 7. old_scenarios ─────────────────────────────────────────────────────
    _banner(7, "old_scenarios")
    cr = CheckResult("old_scenarios")
    try:
        cr = check_old_scenarios()
    except Exception:
        cr.passed = False
        cr.detail = traceback.format_exc()
        cr.value = "ERROR"
    _result_line(cr)
    results.append(cr)

    # ── 8. same_seed ─────────────────────────────────────────────────────────
    _banner(8, "same_seed")
    cr = CheckResult("same_seed")
    try:
        cr = check_same_seed(out_root, specs_dir)
    except Exception:
        cr.passed = False
        cr.detail = traceback.format_exc()
        cr.value = "ERROR"
    _result_line(cr)
    results.append(cr)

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
