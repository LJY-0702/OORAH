"""Acceptance tests for T07 multi-world execution (verify_multi_world.py).

判準：
1. parallel_matches_alone：A、B 各自單獨跑 120 秒（alone_a、alone_b）；再用多世界 --parallel-worlds 2 一起跑（multi）。
   頂層 manifest status completed、parallel_worlds 2、兩個世界 completed。
   multi/world-01 對 alone_a、multi/world-02 對 alone_b 各做 mask 層級比對（同 verify_resume 判準 5：
   篩選前事件鍵相同；排除篩選結果不同的事件視窗後量測列鍵相同、pixels 相同、u/v 差 < 0.01 px；亮度差只回報）。
   回報兩組的事件數、列數、篩選翻轉數、u/v 最大差。另確認兩個世界的輸出目錄、native/spool 互不相同。
2. one_fails_other_completes：設 BASTION_FAULT_WORLDS="world-02:consumer@20" 跑多世界（fault_run，--parallel-worlds 2，--bug-report-dir <暫存>/lab-reports）；
   runner 非 0 結束；頂層 status failed；world-01 completed 且 manifest status completed；world-02 failed；
   <暫存>/lab-reports/world-02/BUG.md 存在且「第一個錯誤」含 BASTION_FAULT injected consumer failure；world-01 沒有 BUG.md。
3. resume_only_failed：記下 fault_run/world-01/manifest.json 的 SHA-256 與修改時間；不設 BASTION_FAULT_WORLDS，對 fault_run 執行 --resume；
   結束 0；頂層 status completed；world-02 completed 且 resumed 為 true；world-01 的 manifest SHA-256 與修改時間不變、resumed 為 false。
4. auto_from_benchmark：寫一份暫存 benchmark.json（schema bastion.benchmark/1，recommendations.parallel_worlds = 2，其他鍵可簡化），
   用 --parallel-worlds auto --benchmark <它> 跑多世界 10 秒（--duration 10）；頂層 parallel_worlds == 2、parallel_worlds_source == benchmark、status completed。
"""

from __future__ import annotations

import argparse
import atexit
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import traceback
from datetime import datetime
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(errors="replace")

# ── sys.path：讓 tools.*, adapter.*, blocks.* 等都找得到 ──────────────────────────
_SIM_ROOT = Path(__file__).resolve().parents[1]
if str(_SIM_ROOT) not in sys.path:
    sys.path.insert(0, str(_SIM_ROOT))

_RUN_RUNNER = _SIM_ROOT / "tools" / "run_autonomous_world.py"
_RUN_WORLDS = _SIM_ROOT / "tools" / "run_autonomous_worlds.py"
_DEFAULT_SCENARIO_A = _SIM_ROOT / "outputs" / "t01-tracer-20261106b" / "scenario.json"
_DEFAULT_CONFIG = _SIM_ROOT / "contracts" / "run-config-default.json"
_DEFAULT_REPORT = _SIM_ROOT / "docs" / "validation" / "multi-world.json"

_TOTAL_CHECKS = 4
_ACTIVE_SUBPROCESSES: list[subprocess.Popen] = []

EXPECTED_BUG_FIELDS = [
    "tag / commit",
    "指令",
    "電腦",
    "失敗時進度",
    "第一個錯誤",
    "最後 30 行日誌",
    "相關檔案",
    "已嘗試過的處理",
    "能否重現",
]


def _kill_process_tree(pid: int) -> None:
    """終止指定 PID 及其所有子程序。"""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
    else:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def _cleanup_all_processes() -> None:
    """確保退出前終止所有由本腳本啟動的背景程序。"""
    for p in list(_ACTIVE_SUBPROCESSES):
        if p.poll() is None:
            try:
                _kill_process_tree(p.pid)
                p.wait(timeout=2)
            except Exception:
                pass


atexit.register(_cleanup_all_processes)


# ═══════════════════════════════════════════════════════════════════════════════
# 輔助函式與解析工具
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
    p = _SIM_ROOT / "outputs" / f"verify-multi-world-{ts}"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _run_cmd(
    cmd: list[str],
    stdout_file: Path,
    stderr_file: Path,
    env: dict[str, str] | None = None,
) -> int:
    stdout_file.parent.mkdir(parents=True, exist_ok=True)
    stderr_file.parent.mkdir(parents=True, exist_ok=True)
    with stdout_file.open("wb") as out_f, stderr_file.open("wb") as err_f:
        proc = subprocess.Popen(cmd, stdout=out_f, stderr=err_f, env=env)
        _ACTIVE_SUBPROCESSES.append(proc)
        ret = proc.wait()
        if proc in _ACTIVE_SUBPROCESSES:
            _ACTIVE_SUBPROCESSES.remove(proc)
    return ret


def prepare_scenario_b(scenario_a_path: Path, output_path: Path) -> Path:
    """讀入情境 A，修改為情境 B；相對路徑改成相對於新檔位置（schema 要求可搬移的相對路徑，不能用絕對路徑）。"""
    if not scenario_a_path.is_file():
        raise FileNotFoundError(f"Scenario A file not found: {scenario_a_path}")

    base_dir = scenario_a_path.resolve().parent
    data = json.loads(scenario_a_path.read_text(encoding="utf-8"))

    orig_id = str(data.get("scenario_id", "scenario"))
    data["scenario_id"] = f"{orig_id}-bennu"

    for obj in data.get("objects", []):
        if isinstance(obj, dict):
            obj["model_id"] = "nasa-bennu-shaped"

    for pkg in data.get("model_packages", []):
        if isinstance(pkg, dict) and "manifest" in pkg:
            m_path = pkg["manifest"]
            if isinstance(m_path, str) and not os.path.isabs(m_path):
                pkg["manifest"] = os.path.relpath((base_dir / m_path).resolve(), output_path.resolve().parent).replace("\\", "/")

    env = data.get("environment", {})
    if isinstance(env, dict):
        for k, v in env.items():
            if isinstance(v, str) and not os.path.isabs(v):
                if "/" in v or "\\" in v or v.endswith(".json"):
                    resolved = (base_dir / v).resolve()
                    env[k] = os.path.relpath(resolved, output_path.resolve().parent).replace("\\", "/")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return output_path


def parse_bug_report(path: Path) -> dict[str, str]:
    """解析並驗證 BUG.md 的九個欄位與檔案大小限制。"""
    if not path.is_file():
        raise FileNotFoundError(f"BUG.md missing: {path}")

    size = path.stat().st_size
    if size >= 1024 * 1024:
        raise ValueError(f"BUG.md size ({size} bytes) >= 1 MB threshold")

    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()

    field_order: list[str] = []
    fields: dict[str, list[str]] = {}
    current_field: str | None = None

    field_header_re = re.compile(
        r"^ {0,3}-\s*(tag\s*/\s*commit|指令|電腦|失敗時進度|第一個錯誤|最後\s*30\s*行日誌|相關檔案|已嘗試過的處理|能否重現)\s*[:：]\s*(.*)$"
    )

    for line in lines:
        m = field_header_re.match(line)
        if m:
            raw_name = m.group(1)
            norm_name = raw_name
            if "tag" in raw_name:
                norm_name = "tag / commit"
            elif "30" in raw_name:
                norm_name = "最後 30 行日誌"
            current_field = norm_name
            field_order.append(norm_name)
            fields[current_field] = [m.group(2)]
        elif current_field is not None:
            fields[current_field].append(line)

    if field_order != EXPECTED_BUG_FIELDS:
        raise ValueError(
            f"BUG.md field list/order mismatch.\nExpected: {EXPECTED_BUG_FIELDS}\nFound: {field_order}"
        )

    result: dict[str, str] = {}
    for k, v in fields.items():
        result[k] = "\n".join(v).strip()

    for k in EXPECTED_BUG_FIELDS:
        val = result.get(k, "")
        if k == "已嘗試過的處理":
            if val != "":
                raise ValueError(f"Field '已嘗試過的處理' must be empty, got: {val!r}")
        else:
            if val == "":
                raise ValueError(f"Field '{k}' must not be empty in BUG.md")

    return result


def _find_measurements_folder(run_dir: Path) -> Path:
    p1 = run_dir / "capture" / "measurements"
    if (p1 / "index.json").is_file():
        return p1
    p2 = run_dir / "measurements"
    if (p2 / "index.json").is_file():
        return p2
    return p1


def _mask_events(cap: dict[str, Any]) -> tuple[set, set]:
    kept = set()
    for e in cap.get("events", []):
        frames = e.get("frames", [])
        if frames:
            kept.add((
                str(e.get("observer_id", "")),
                int(frames[0].get("world_frame_index", 0)),
                int(frames[-1].get("world_frame_index", 0)),
            ))
    rejected = {
        (
            str(r.get("observer_id", "")),
            int(r.get("first_frame", 0)),
            int(r.get("last_frame", 0)),
        )
        for r in cap.get("orbit_usable_filter", {}).get("rejected_events", [])
    }
    return kept, rejected


def compare_runs_mask_level(run_alone: Path, run_multi: Path, label: str) -> dict[str, Any]:
    """比對單獨跑與多世界跑的 mask 層級事件清單與量測表。"""
    cap_a_file = run_alone / "capture" / "manifest.json"
    cap_b_file = run_multi / "capture" / "manifest.json"
    if not cap_a_file.is_file():
        raise FileNotFoundError(f"Missing capture/manifest.json in {run_alone}")
    if not cap_b_file.is_file():
        raise FileNotFoundError(f"Missing capture/manifest.json in {run_multi}")

    cap_a = json.loads(cap_a_file.read_text(encoding="utf-8"))
    cap_b = json.loads(cap_b_file.read_text(encoding="utf-8"))

    kept_a, rej_a = _mask_events(cap_a)
    kept_b, rej_b = _mask_events(cap_b)
    mask_a, mask_b = kept_a | rej_a, kept_b | rej_b
    if mask_a != mask_b:
        raise ValueError(
            f"[{label}] Mask-level event list mismatch: only in alone {sorted(mask_a - mask_b)[:10]}, only in multi {sorted(mask_b - mask_a)[:10]}"
        )
    flips = sorted(kept_a ^ kept_b)

    from adapter.measurements import read_measurements

    tbl_a = read_measurements(_find_measurements_folder(run_alone))
    tbl_b = read_measurements(_find_measurements_folder(run_multi))

    def _rows(tbl: dict[str, Any], src_lbl: str) -> dict[tuple[str, int, int], tuple[int, float, float, float]]:
        names = tbl["observers"]
        out: dict[tuple[str, int, int], tuple[int, float, float, float]] = {}
        for i in range(len(tbl["frame"])):
            k = (names[int(tbl["observer"][i])], int(tbl["frame"][i]), int(tbl["target"][i]))
            if k in out:
                raise ValueError(f"Duplicate measurement key in {src_lbl}: {k}")
            out[k] = (int(tbl["pixels"][i]), float(tbl["u"][i]), float(tbl["v"][i]), float(tbl["brightness"][i]))
        return out

    def _in_flip(k: tuple[str, int, int]) -> bool:
        return any(k[0] == o and lo <= k[1] <= hi for o, lo, hi in flips)

    all_a = _rows(tbl_a, f"{label}_alone")
    all_b = _rows(tbl_b, f"{label}_multi")
    keys_a = {k: v for k, v in all_a.items() if not _in_flip(k)}
    keys_b = {k: v for k, v in all_b.items() if not _in_flip(k)}
    excluded_rows = (len(all_a) - len(keys_a), len(all_b) - len(keys_b))

    if set(keys_a.keys()) != set(keys_b.keys()):
        diff_a = set(keys_a.keys()) - set(keys_b.keys())
        diff_b = set(keys_b.keys()) - set(keys_a.keys())
        raise ValueError(
            f"[{label}] Measurement table row key mismatch: only in alone: {len(diff_a)} {sorted(diff_a)[:5]}, only in multi: {len(diff_b)} {sorted(diff_b)[:5]}"
        )

    rel_b = [abs(keys_a[k][3] - keys_b[k][3]) / max(abs(keys_a[k][3]), 1e-9) for k in keys_a]
    brightness_diff_rows = sum(1 for x in rel_b if x > 0)
    sorted_a = sorted(mask_a)
    max_uv_diff = 0.0

    for k, (pa, ua, va, _ba) in keys_a.items():
        pb, ub, vb, _bb = keys_b[k]
        if pa != pb:
            raise ValueError(f"[{label}] Pixels mismatch for key {k}: alone={pa}, multi={pb}")

        if math.isnan(ua) and math.isnan(ub):
            du = 0.0
        elif math.isnan(ua) or math.isnan(ub):
            raise ValueError(f"[{label}] u NaN mismatch for key {k}: alone={ua}, multi={ub}")
        else:
            du = abs(ua - ub)

        if math.isnan(va) and math.isnan(vb):
            dv = 0.0
        elif math.isnan(va) or math.isnan(vb):
            raise ValueError(f"[{label}] v NaN mismatch for key {k}: alone={va}, multi={vb}")
        else:
            dv = abs(va - vb)

        if du > max_uv_diff:
            max_uv_diff = du
        if dv > max_uv_diff:
            max_uv_diff = dv

    if max_uv_diff >= 0.01:
        raise ValueError(f"[{label}] Max u/v diff {max_uv_diff:.6f} px >= 0.01 px threshold")

    return {
        "mask_event_count": len(sorted_a),
        "orbit_filter_flips": len(flips),
        "excluded_rows_alone_multi": list(excluded_rows),
        "brightness_diff_rows": brightness_diff_rows,
        "brightness_max_rel_diff": max(rel_b) if rel_b else 0.0,
        "row_count": len(keys_a),
        "max_uv_diff_px": max_uv_diff,
    }


# ═══════════════════════════════════════════════════════════════════════════════
# 各判準實作
# ═══════════════════════════════════════════════════════════════════════════════

def check_parallel_matches_alone(
    scenario_a: Path,
    scenario_b: Path,
    config_path: Path,
    duration: float,
    out_root: Path,
    runtime_arg: Path | None,
) -> CheckResult:
    """判準 1：A、B 單獨跑 120 秒與多世界 --parallel-worlds 2 一起跑，mask 層級比對一致，目錄互不相同。"""
    cr = CheckResult("parallel_matches_alone")
    cr.threshold = (
        "Top-level manifest status completed, parallel_worlds 2, two worlds completed; "
        "world-01 matches alone_a and world-02 matches alone_b at mask level (identical event keys, "
        "matching measurement row keys/pixels, du/dv < 0.01 px); distinct output and native/spool dirs"
    )

    alone_a = out_root / "alone_a"
    alone_b = out_root / "alone_b"
    multi = out_root / "multi"

    # 1. 跑 alone_a
    cmd_alone_a = [
        sys.executable,
        str(_RUN_RUNNER),
        "--scenario", str(scenario_a),
        "--output", str(alone_a),
        "--duration", str(duration),
        "--config", str(config_path),
        "--allow-dirty",
    ]
    if runtime_arg is not None:
        cmd_alone_a += ["--runtime", str(runtime_arg)]

    ret_a = _run_cmd(cmd_alone_a, out_root / "alone_a.stdout.log", out_root / "alone_a.stderr.log")
    if ret_a != 0:
        err = (out_root / "alone_a.stderr.log").read_text(encoding="utf-8", errors="replace")[-1000:]
        raise RuntimeError(f"Run alone_a failed with exit code {ret_a}:\n{err}")

    # 2. 跑 alone_b
    cmd_alone_b = [
        sys.executable,
        str(_RUN_RUNNER),
        "--scenario", str(scenario_b),
        "--output", str(alone_b),
        "--duration", str(duration),
        "--config", str(config_path),
        "--allow-dirty",
    ]
    if runtime_arg is not None:
        cmd_alone_b += ["--runtime", str(runtime_arg)]

    ret_b = _run_cmd(cmd_alone_b, out_root / "alone_b.stdout.log", out_root / "alone_b.stderr.log")
    if ret_b != 0:
        err = (out_root / "alone_b.stderr.log").read_text(encoding="utf-8", errors="replace")[-1000:]
        raise RuntimeError(f"Run alone_b failed with exit code {ret_b}:\n{err}")

    # 3. 跑 multi (--parallel-worlds 2)
    cmd_multi = [
        sys.executable,
        str(_RUN_WORLDS),
        "--scenario", str(scenario_a),
        "--scenario", str(scenario_b),
        "--output", str(multi),
        "--duration", str(duration),
        "--config", str(config_path),
        "--parallel-worlds", "2",
    ]
    if runtime_arg is not None:
        cmd_multi += ["--runtime", str(runtime_arg)]

    ret_multi = _run_cmd(cmd_multi, out_root / "multi.stdout.log", out_root / "multi.stderr.log")
    if ret_multi != 0:
        err = (out_root / "multi.stderr.log").read_text(encoding="utf-8", errors="replace")[-1000:]
        raise RuntimeError(f"Run multi failed with exit code {ret_multi}:\n{err}")

    # 4. 驗證頂層 manifest
    multi_manifest_file = multi / "manifest.json"
    if not multi_manifest_file.is_file():
        raise FileNotFoundError(f"Missing multi manifest.json: {multi_manifest_file}")
    multi_manifest = json.loads(multi_manifest_file.read_text(encoding="utf-8"))

    if multi_manifest.get("status") != "completed":
        raise ValueError(f"Multi manifest status is {multi_manifest.get('status')!r}, expected 'completed'")
    if multi_manifest.get("parallel_worlds") != 2:
        raise ValueError(f"Multi manifest parallel_worlds is {multi_manifest.get('parallel_worlds')!r}, expected 2")

    worlds = multi_manifest.get("worlds", [])
    if len(worlds) != 2:
        raise ValueError(f"Expected 2 worlds in multi manifest, got {len(worlds)}")
    for w in worlds:
        if w.get("status") != "completed":
            raise ValueError(f"World {w.get('world')!r} status is {w.get('status')!r}, expected 'completed'")

    # 5. 確認兩個世界的輸出目錄與 native/spool 互不相同
    w1_dir = multi / "world-01"
    w2_dir = multi / "world-02"
    if w1_dir.resolve() == w2_dir.resolve():
        raise AssertionError(f"world-01 and world-02 output directories are identical: {w1_dir}")

    w1_spool = w1_dir / "spool"
    w2_spool = w2_dir / "spool"
    if w1_spool.resolve() == w2_spool.resolve():
        raise AssertionError(f"world-01 and world-02 spool directories are identical: {w1_spool}")

    w1_native = w1_dir / "native"
    w2_native = w2_dir / "native"
    if w1_native.resolve() == w2_native.resolve():
        raise AssertionError(f"world-01 and world-02 native directories are identical: {w1_native}")

    # 6. multi/world-01 對 alone_a、multi/world-02 對 alone_b 做 mask 層級比對
    cmp_01 = compare_runs_mask_level(alone_a, w1_dir, "world-01")
    cmp_02 = compare_runs_mask_level(alone_b, w2_dir, "world-02")

    cr.passed = True
    cr.value = {
        "status": multi_manifest.get("status"),
        "parallel_worlds": multi_manifest.get("parallel_worlds"),
        "world_01": cmp_01,
        "world_02": cmp_02,
        "directories_distinct": True,
    }
    cr.detail = (
        f"Multi status=completed, parallel_worlds=2; "
        f"world-01 (events={cmp_01['mask_event_count']}, rows={cmp_01['row_count']}, flips={cmp_01['orbit_filter_flips']}, max_uv_diff={cmp_01['max_uv_diff_px']:.6f} px); "
        f"world-02 (events={cmp_02['mask_event_count']}, rows={cmp_02['row_count']}, flips={cmp_02['orbit_filter_flips']}, max_uv_diff={cmp_02['max_uv_diff_px']:.6f} px); "
        f"output, native and spool directories verified mutually distinct."
    )
    return cr


def check_one_fails_other_completes(
    scenario_a: Path,
    scenario_b: Path,
    config_path: Path,
    duration: float,
    out_root: Path,
    runtime_arg: Path | None,
) -> tuple[CheckResult, Path]:
    """判準 2：故障注入 world-02 失敗，world-01 正常完成並產生 BUG.md。"""
    cr = CheckResult("one_fails_other_completes")
    cr.threshold = (
        "Runner exits non-zero; top-level manifest status failed; world-01 completed and manifest completed; "
        "world-02 failed; lab-reports/world-02/BUG.md exists with '第一個錯誤' containing injected consumer failure; "
        "world-01 has no BUG.md"
    )

    fault_run = out_root / "fault_run"
    bug_report_dir = out_root / "lab-reports"

    env = os.environ.copy()
    env["BASTION_FAULT_WORLDS"] = "world-02:consumer@20"

    cmd_fault = [
        sys.executable,
        str(_RUN_WORLDS),
        "--scenario", str(scenario_a),
        "--scenario", str(scenario_b),
        "--output", str(fault_run),
        "--duration", str(duration),
        "--config", str(config_path),
        "--parallel-worlds", "2",
        "--bug-report-dir", str(bug_report_dir),
    ]
    if runtime_arg is not None:
        cmd_fault += ["--runtime", str(runtime_arg)]

    ret_fault = _run_cmd(cmd_fault, out_root / "fault.stdout.log", out_root / "fault.stderr.log", env=env)
    if ret_fault == 0:
        raise AssertionError(f"Expected runner to exit non-zero when fault is injected, got {ret_fault}")

    # 檢查頂層 manifest
    manifest_file = fault_run / "manifest.json"
    if not manifest_file.is_file():
        raise FileNotFoundError(f"Missing fault_run manifest.json: {manifest_file}")
    m_fault = json.loads(manifest_file.read_text(encoding="utf-8"))

    if m_fault.get("status") != "failed":
        raise ValueError(f"Top-level manifest status is {m_fault.get('status')!r}, expected 'failed'")

    worlds = m_fault.get("worlds", [])
    if len(worlds) != 2:
        raise ValueError(f"Expected 2 worlds in fault_run manifest, got {len(worlds)}")

    w_map = {w.get("world"): w for w in worlds}
    w1 = w_map.get("world-01", worlds[0])
    w2 = w_map.get("world-02", worlds[1])

    if w1.get("status") != "completed":
        raise ValueError(f"world-01 status in manifest is {w1.get('status')!r}, expected 'completed'")
    if w2.get("status") != "failed":
        raise ValueError(f"world-02 status in manifest is {w2.get('status')!r}, expected 'failed'")

    # 確認 world-01 子目錄內的 manifest status 亦為 completed
    w1_sub_manifest_file = fault_run / "world-01" / "manifest.json"
    if not w1_sub_manifest_file.is_file():
        raise FileNotFoundError(f"Missing world-01 manifest.json: {w1_sub_manifest_file}")
    w1_sub_manifest = json.loads(w1_sub_manifest_file.read_text(encoding="utf-8"))
    if w1_sub_manifest.get("status") != "completed":
        raise ValueError(f"world-01 sub-manifest status is {w1_sub_manifest.get('status')!r}, expected 'completed'")

    # 檢查 BUG.md
    bug_02_path = bug_report_dir / "world-02" / "BUG.md"
    if not bug_02_path.is_file():
        raise FileNotFoundError(f"Expected BUG.md at {bug_02_path}")
    bug_fields = parse_bug_report(bug_02_path)

    first_err = bug_fields.get("第一個錯誤", "")
    if "BASTION_FAULT injected consumer failure" not in first_err:
        raise ValueError(
            f"BUG.md '第一個錯誤' does not contain 'BASTION_FAULT injected consumer failure':\n{first_err}"
        )

    bug_01_path = bug_report_dir / "world-01" / "BUG.md"
    if bug_01_path.exists():
        raise AssertionError(f"BUG.md for world-01 should not exist: {bug_01_path}")

    cr.passed = True
    cr.value = {
        "exit_code": ret_fault,
        "top_status": m_fault.get("status"),
        "world_01_status": w1.get("status"),
        "world_02_status": w2.get("status"),
        "world_02_bug_report_verified": True,
        "world_01_has_no_bug_report": True,
    }
    cr.detail = (
        f"Runner exited non-zero ({ret_fault}); top status=failed; world-01 completed, world-02 failed; "
        f"world-02 BUG.md verified with injected message; world-01 has no BUG.md."
    )
    return cr, fault_run


def check_resume_only_failed(
    fault_run: Path,
    scenario_a: Path,
    scenario_b: Path,
    config_path: Path,
    duration: float,
    out_root: Path,
    runtime_arg: Path | None,
) -> CheckResult:
    """判準 3：不設故障對 fault_run 執行 --resume，world-02 重跑完成，world-01 完全不動。"""
    cr = CheckResult("resume_only_failed")
    cr.threshold = (
        "Runner exits 0; top-level manifest status completed; world-02 completed with resumed=True; "
        "world-01 manifest SHA-256 and mtime unchanged, resumed=False"
    )

    w1_manifest_path = fault_run / "world-01" / "manifest.json"
    if not w1_manifest_path.is_file():
        raise FileNotFoundError(f"Missing world-01 manifest: {w1_manifest_path}")

    w1_bytes_before = w1_manifest_path.read_bytes()
    w1_sha_before = hashlib.sha256(w1_bytes_before).hexdigest()
    w1_mtime_before = w1_manifest_path.stat().st_mtime_ns

    # 清除故障注入環境變數
    env = os.environ.copy()
    env.pop("BASTION_FAULT_WORLDS", None)
    env.pop("BASTION_FAULT", None)

    cmd_resume = [
        sys.executable,
        str(_RUN_WORLDS),
        "--scenario", str(scenario_a),
        "--scenario", str(scenario_b),
        "--output", str(fault_run),
        "--duration", str(duration),
        "--config", str(config_path),
        "--parallel-worlds", "2",
        "--resume",
    ]
    if runtime_arg is not None:
        cmd_resume += ["--runtime", str(runtime_arg)]

    ret_resume = _run_cmd(cmd_resume, out_root / "resume.stdout.log", out_root / "resume.stderr.log", env=env)
    if ret_resume != 0:
        err = (out_root / "resume.stderr.log").read_text(encoding="utf-8", errors="replace")[-1000:]
        raise RuntimeError(f"Resume run failed with exit code {ret_resume}:\n{err}")

    # 驗證頂層 manifest 更新
    m_resume_file = fault_run / "manifest.json"
    m_resume = json.loads(m_resume_file.read_text(encoding="utf-8"))

    if m_resume.get("status") != "completed":
        raise ValueError(f"Top-level manifest status is {m_resume.get('status')!r}, expected 'completed'")

    worlds = m_resume.get("worlds", [])
    if len(worlds) != 2:
        raise ValueError(f"Expected 2 worlds in resumed manifest, got {len(worlds)}")

    w_map = {w.get("world"): w for w in worlds}
    w1 = w_map.get("world-01", worlds[0])
    w2 = w_map.get("world-02", worlds[1])

    if w2.get("status") != "completed":
        raise ValueError(f"world-02 status is {w2.get('status')!r}, expected 'completed'")
    if w2.get("resumed") is not True:
        raise ValueError(f"world-02 resumed flag must be True, got {w2.get('resumed')!r}")

    if w1.get("resumed") is not False:
        raise ValueError(f"world-01 resumed flag must be False, got {w1.get('resumed')!r}")

    # 驗證 world-01 manifest 未被更動
    w1_bytes_after = w1_manifest_path.read_bytes()
    w1_sha_after = hashlib.sha256(w1_bytes_after).hexdigest()
    w1_mtime_after = w1_manifest_path.stat().st_mtime_ns

    if w1_sha_after != w1_sha_before:
        raise ValueError(f"world-01 manifest SHA-256 changed after resume: {w1_sha_after} != {w1_sha_before}")
    if w1_mtime_after != w1_mtime_before:
        raise ValueError(f"world-01 manifest mtime changed after resume: {w1_mtime_after} != {w1_mtime_before}")

    cr.passed = True
    cr.value = {
        "exit_code": ret_resume,
        "top_status": m_resume.get("status"),
        "world_02_status": w2.get("status"),
        "world_02_resumed": w2.get("resumed"),
        "world_01_resumed": w1.get("resumed"),
        "world_01_sha_unchanged": True,
        "world_01_mtime_unchanged": True,
    }
    cr.detail = (
        f"Resume exit 0; top status completed; world-02 completed (resumed=True); "
        f"world-01 untouched (resumed=False, SHA-256 and mtime identical)."
    )
    return cr


def check_auto_from_benchmark(
    scenario_a: Path,
    scenario_b: Path,
    config_path: Path,
    out_root: Path,
    runtime_arg: Path | None,
) -> CheckResult:
    """判準 4：寫入 benchmark.json 並使用 --parallel-worlds auto，驗證頂層來源與平行世界數。"""
    cr = CheckResult("auto_from_benchmark")
    cr.threshold = "parallel_worlds == 2, parallel_worlds_source == 'benchmark', status == 'completed'"

    bench_file = out_root / "test_benchmark.json"
    bench_data = {
        "schema": "bastion.benchmark/1",
        "recommendations": {
            "parallel_worlds": 2,
        },
        "timestamp_utc": datetime.now().isoformat() + "Z",
    }
    bench_file.write_text(json.dumps(bench_data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    auto_run = out_root / "auto_run"
    cmd_auto = [
        sys.executable,
        str(_RUN_WORLDS),
        "--scenario", str(scenario_a),
        "--scenario", str(scenario_b),
        "--output", str(auto_run),
        "--duration", "10",
        "--config", str(config_path),
        "--parallel-worlds", "auto",
        "--benchmark", str(bench_file),
    ]
    if runtime_arg is not None:
        cmd_auto += ["--runtime", str(runtime_arg)]

    ret_auto = _run_cmd(cmd_auto, out_root / "auto.stdout.log", out_root / "auto.stderr.log")
    if ret_auto != 0:
        err = (out_root / "auto.stderr.log").read_text(encoding="utf-8", errors="replace")[-1000:]
        raise RuntimeError(f"Auto run failed with exit code {ret_auto}:\n{err}")

    manifest_file = auto_run / "manifest.json"
    if not manifest_file.is_file():
        raise FileNotFoundError(f"Missing auto_run manifest.json: {manifest_file}")
    m_auto = json.loads(manifest_file.read_text(encoding="utf-8"))

    pw = m_auto.get("parallel_worlds")
    pws = m_auto.get("parallel_worlds_source")
    st = m_auto.get("status")

    if pw != 2:
        raise ValueError(f"Expected parallel_worlds == 2, got {pw!r}")
    if pws != "benchmark":
        raise ValueError(f"Expected parallel_worlds_source == 'benchmark', got {pws!r}")
    if st != "completed":
        raise ValueError(f"Expected status == 'completed', got {st!r}")

    cr.passed = True
    cr.value = {
        "parallel_worlds": pw,
        "parallel_worlds_source": pws,
        "status": st,
    }
    cr.detail = f"Auto run completed: parallel_worlds={pw}, parallel_worlds_source={pws}, status={st}."
    return cr


# ═══════════════════════════════════════════════════════════════════════════════
# 主程式
# ═══════════════════════════════════════════════════════════════════════════════

def main() -> None:
    parser = argparse.ArgumentParser(
        description="verify_multi_world.py — T07 acceptance tests for multi-world execution"
    )
    parser.add_argument(
        "--scenario-a",
        type=Path,
        default=_DEFAULT_SCENARIO_A,
        help="情境 A 檔案路徑（預設：Simulation/outputs/t01-tracer-20261106b/scenario.json）",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=None,
        help="模擬時長秒數（預設：本機 30；--full 為 120）",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="完整版（實驗室電腦）：120 秒；預設是本機縮小版 30 秒（AGENTS.md：本機只跑小驗證）",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=_DEFAULT_CONFIG,
        help="設定檔路徑（預設：Simulation/contracts/run-config-default.json）",
    )
    parser.add_argument(
        "--runtime",
        type=Path,
        default=None,
        help="Unreal runtime 執行檔路徑（選填，預設交由 runner 決定）",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=_DEFAULT_REPORT,
        help="JSON 報告輸出路徑（預設：Simulation/docs/validation/multi-world.json）",
    )
    args = parser.parse_args()

    out_root = _make_output_root()

    print(f"Output root : {out_root}")
    print(f"Scenario A  : {args.scenario_a}")
    if args.duration is None:
        args.duration = 120.0 if args.full else 30.0
    print(f"Duration    : {args.duration}")
    print(f"Config      : {args.config}")
    print(f"Runtime     : {args.runtime}")
    print(f"Report      : {args.report}")

    scenario_b = prepare_scenario_b(args.scenario_a, out_root / "scenario-bennu.json")
    print(f"Scenario B  : {scenario_b}")

    results: list[CheckResult] = []
    fault_run_path: Path | None = None

    # ── 1. parallel_matches_alone ────────────────────────────────────────────
    _banner(1, "parallel_matches_alone")
    cr1 = CheckResult("parallel_matches_alone")
    try:
        cr1 = check_parallel_matches_alone(
            args.scenario_a,
            scenario_b,
            args.config,
            args.duration,
            out_root,
            args.runtime,
        )
    except Exception:
        cr1.passed = False
        cr1.detail = traceback.format_exc()
        cr1.value = "ERROR"
    _result_line(cr1)
    results.append(cr1)

    # ── 2. one_fails_other_completes ─────────────────────────────────────────
    _banner(2, "one_fails_other_completes")
    cr2 = CheckResult("one_fails_other_completes")
    try:
        cr2, fault_run_path = check_one_fails_other_completes(
            args.scenario_a,
            scenario_b,
            args.config,
            args.duration,
            out_root,
            args.runtime,
        )
    except Exception:
        cr2.passed = False
        cr2.detail = traceback.format_exc()
        cr2.value = "ERROR"
    _result_line(cr2)
    results.append(cr2)

    # ── 3. resume_only_failed ────────────────────────────────────────────────
    _banner(3, "resume_only_failed")
    cr3 = CheckResult("resume_only_failed")
    try:
        if fault_run_path is None or not fault_run_path.is_dir():
            raise RuntimeError("Previous fault_run directory not available for resume check")
        cr3 = check_resume_only_failed(
            fault_run_path,
            args.scenario_a,
            scenario_b,
            args.config,
            args.duration,
            out_root,
            args.runtime,
        )
    except Exception:
        cr3.passed = False
        cr3.detail = traceback.format_exc()
        cr3.value = "ERROR"
    _result_line(cr3)
    results.append(cr3)

    # ── 4. auto_from_benchmark ───────────────────────────────────────────────
    _banner(4, "auto_from_benchmark")
    cr4 = CheckResult("auto_from_benchmark")
    try:
        cr4 = check_auto_from_benchmark(
            args.scenario_a,
            scenario_b,
            args.config,
            out_root,
            args.runtime,
        )
    except Exception:
        cr4.passed = False
        cr4.detail = traceback.format_exc()
        cr4.value = "ERROR"
    _result_line(cr4)
    results.append(cr4)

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
        "output_root": str(out_root),
        "scenario_a": str(args.scenario_a),
        "scenario_b": str(scenario_b),
        "duration": args.duration,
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
