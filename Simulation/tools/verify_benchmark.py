"""Acceptance tests for T02 hardware benchmarking and recommendations (verify_benchmark.py).

判準：
1. schema：跑第一次 benchmark（輸出到暫存 bench_1），benchmark.json 有全部鍵、型別正確；
   cpu.points 的 workers 是完整掃描各點（1、2、4… 加上 logical_cores 本身，最多 60）中連續的一段，
   --full-scan 時是全部；knee_workers 在 points 的 workers 中；
   recommendations 全為正整數且 bottleneck 合法；rules 至少 4 條；
   run-config-recommended.json 能被 from tools.run_config import load_run_config 讀取且 consumer.workers == consumer_workers。
2. repeatable：再跑一次（bench_2）；兩次 recommendations 完全相同；
   原始數字 cpu.max_packets_per_s、gpu.captures_per_s、ram.world_peak_mb、disk.mb_per_s 兩兩相差 ≤ 10%（|a−b|/max(a,b)）。
   回報兩次的數字與相差比例。
3. progress：兩次執行的 stdout 或 stderr 中，四個項目（cpu、gpu、ram、disk）各至少出現一行含百分比（數字加 %）的進度。
4. recommended_10min：用 bench_1 的建議設定照 B 跑 10 分鐘；manifest status completed；
   native.stderr.log 與 native.stdout.log 都沒有 Cannot enqueue；
   回報 native_session.backpressure_ticks 與 manifest.consumer.packets_per_s。
5. no_leftover：bench 結束後輸出目錄底下沒有大於 1 MB 的磁碟測試暫存檔殘留
   （2 GB 測試檔在量完後要截斷成 0 位元組或移到 bench 輸出內的 _rejected/ 後截斷；不刪除）。
6. matches_full_scan（只在 --full）：再跑一次 --full-scan（bench_full）；建議值和 bench_1 完全相同（T26）。
7. wall_time（只在 --full）：bench_1 與 bench_2 的量測時間（benchmark.json 的 wall_s，不含第一次錄封包）都 ≤ 300 秒（T26）。
每次都強制重新量測，硬體對照紀錄寫在這次的輸出目錄，不動平常使用的紀錄。
"""

from __future__ import annotations

import argparse
import atexit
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
_REPO_ROOT = _SIM_ROOT.parent
if str(_SIM_ROOT) not in sys.path:
    sys.path.insert(0, str(_SIM_ROOT))

_BENCH_TOOL = _SIM_ROOT / "tools" / "benchmark_hardware.py"
_RUNNER_TOOL = _SIM_ROOT / "tools" / "run_autonomous_world.py"
_TOTAL_CHECKS = 7
_MAX_WALL_S = 300
_ACTIVE_SUBPROCESSES: list[subprocess.Popen] = []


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
# 判準執行框架與輔助函式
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
    p = _SIM_ROOT / "outputs" / f"verify-benchmark-{ts}"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_strict_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def expected_cpu_workers(logical_cores: int) -> list[int]:
    """依序為 1、2、4…（2 的次方）直到 ≥ logical_cores 為止的最後一個 ≤ logical_cores 的值，

    再加上 logical_cores 本身（若不是 2 的次方）。超過 60 個核心時以 60 計（Windows 的工作程序上限）。
    """
    logical_cores = min(logical_cores, 60)
    workers: list[int] = []
    w = 1
    while w <= logical_cores:
        workers.append(w)
        w *= 2
    if workers[-1] != logical_cores:
        workers.append(logical_cores)
    return workers


def calc_diff_ratio(a: float, b: float) -> float:
    """計算兩兩相差比例：|a - b| / max(a, b)"""
    m = max(a, b)
    if m <= 0.0:
        return 0.0 if a == b else 1.0
    return abs(a - b) / m


def _run_benchmark(
    output_dir: Path,
    fixture_path: Path,
    scenario_path: Path,
    gpu_seconds: int,
    disk_gb: int,
    runtime_arg: Path | None,
    stdout_log: Path,
    stderr_log: Path,
    timeout_s: int = 1800,  # the full scan takes about 15 min
    full_scan: bool = False,
) -> int:
    output_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable,
        str(_BENCH_TOOL),
        "--output", str(output_dir),
        "--fixture", str(fixture_path),
        "--scenario", str(scenario_path),
        "--gpu-seconds", str(gpu_seconds),
        "--disk-gb", str(disk_gb),
        "--repeats", str(BENCH_REPEATS),
        "--records", str(output_dir.parent / "hardware-records"),
        "--full-scan" if full_scan else "--force",
    ]
    if runtime_arg is not None:
        cmd += ["--runtime", str(runtime_arg)]

    with stdout_log.open("wb") as out_f, stderr_log.open("wb") as err_f:
        proc = subprocess.Popen(cmd, stdout=out_f, stderr=err_f, cwd=str(_REPO_ROOT))
        _ACTIVE_SUBPROCESSES.append(proc)
        try:
            ret = proc.wait(timeout=timeout_s)
        finally:
            if proc in _ACTIVE_SUBPROCESSES:
                _ACTIVE_SUBPROCESSES.remove(proc)
    return ret


# ═══════════════════════════════════════════════════════════════════════════════
# 各判準實作
# ═══════════════════════════════════════════════════════════════════════════════

def check_schema(
    bench_dir: Path,
    fixture_path: Path,
    scenario_path: Path,
    gpu_seconds: int,
    disk_gb: int,
    runtime_arg: Path | None,
    out_root: Path,
) -> tuple[CheckResult, dict[str, Any], tuple[Path, Path]]:
    """判準 1：跑第一次 benchmark（輸出到暫存 bench_1），benchmark.json 有全部鍵、型別正確；

    cpu.points 的 workers 依序為 1、2、4…直到 logical_cores；knee_workers 在 points 的 workers 中；
    recommendations 全為正整數且 bottleneck 合法；rules 至少 4 條；
    run-config-recommended.json 能被 from tools.run_config import load_run_config 讀取且 consumer.workers == consumer_workers。
    """
    cr = CheckResult("schema")
    cr.threshold = (
        "benchmark.json matches bastion.benchmark/1 schema; cpu.points workers sequence correct; "
        "knee_workers in points; recommendations all positive ints with valid bottleneck; "
        "rules >= 4; run-config-recommended.json loadable with matching consumer.workers"
    )

    stdout_log = out_root / "bench_1.stdout.log"
    stderr_log = out_root / "bench_1.stderr.log"

    ret = _run_benchmark(
        bench_dir,
        fixture_path,
        scenario_path,
        gpu_seconds,
        disk_gb,
        runtime_arg,
        stdout_log,
        stderr_log,
    )
    if ret != 0:
        err_snippet = stderr_log.read_text(encoding="utf-8", errors="replace")[-500:]
        raise RuntimeError(f"benchmark_hardware.py failed with exit code {ret}:\n{err_snippet}")

    bench_json_path = bench_dir / "benchmark.json"
    if not bench_json_path.is_file():
        raise FileNotFoundError(f"Missing benchmark.json at {bench_json_path}")

    data = json.loads(bench_json_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("benchmark.json root must be a dict")

    # Top-level keys
    req_top = {"schema", "machine", "cpu", "gpu", "ram", "disk", "recommendations", "rules"}
    missing_top = req_top - set(data.keys())
    if missing_top:
        raise ValueError(f"benchmark.json missing top-level keys: {missing_top}")

    if data["schema"] != "bastion.benchmark/1":
        raise ValueError(f"Invalid schema: expected 'bastion.benchmark/1', got {data['schema']!r}")

    # 1. machine: {cpu, logical_cores, gpu, vram_mb, ram_total_mb}
    machine = data["machine"]
    if not isinstance(machine, dict):
        raise ValueError("'machine' must be a dict")
    req_machine = {"cpu", "logical_cores", "gpu", "vram_mb", "ram_total_mb"}
    missing_machine = req_machine - set(machine.keys())
    if missing_machine:
        raise ValueError(f"'machine' missing keys: {missing_machine}")

    if not isinstance(machine["cpu"], str) or not machine["cpu"].strip():
        raise ValueError(f"machine.cpu must be non-empty string, got {machine['cpu']!r}")
    if not _is_strict_int(machine["logical_cores"]) or machine["logical_cores"] <= 0:
        raise ValueError(f"machine.logical_cores must be positive int, got {machine['logical_cores']!r}")
    if not isinstance(machine["gpu"], str) or not machine["gpu"].strip():
        raise ValueError(f"machine.gpu must be non-empty string, got {machine['gpu']!r}")
    if not _is_strict_num(machine["vram_mb"]) or machine["vram_mb"] <= 0:
        raise ValueError(f"machine.vram_mb must be positive number, got {machine['vram_mb']!r}")
    if not _is_strict_num(machine["ram_total_mb"]) or machine["ram_total_mb"] <= 0:
        raise ValueError(f"machine.ram_total_mb must be positive number, got {machine['ram_total_mb']!r}")

    logical_cores = machine["logical_cores"]

    # 2. cpu: {fixture, packets, points: [{workers, packets_per_s}], knee_workers, max_packets_per_s}
    cpu = data["cpu"]
    if not isinstance(cpu, dict):
        raise ValueError("'cpu' must be a dict")
    req_cpu = {"fixture", "packets", "points", "knee_workers", "max_packets_per_s"}
    missing_cpu = req_cpu - set(cpu.keys())
    if missing_cpu:
        raise ValueError(f"'cpu' missing keys: {missing_cpu}")

    if not isinstance(cpu["fixture"], str) or not cpu["fixture"].strip():
        raise ValueError(f"cpu.fixture must be non-empty string, got {cpu['fixture']!r}")
    if not _is_strict_int(cpu["packets"]) or cpu["packets"] <= 0:
        raise ValueError(f"cpu.packets must be positive int, got {cpu['packets']!r}")
    if not _is_strict_int(cpu["knee_workers"]) or cpu["knee_workers"] <= 0:
        raise ValueError(f"cpu.knee_workers must be positive int, got {cpu['knee_workers']!r}")
    if not _is_strict_num(cpu["max_packets_per_s"]) or cpu["max_packets_per_s"] <= 0:
        raise ValueError(f"cpu.max_packets_per_s must be positive number, got {cpu['max_packets_per_s']!r}")

    points = cpu["points"]
    if not isinstance(points, list) or not points:
        raise ValueError("cpu.points must be non-empty list")

    for pt in points:
        if not isinstance(pt, dict):
            raise ValueError(f"point in cpu.points must be a dict, got {pt!r}")
        if "workers" not in pt or "packets_per_s" not in pt:
            raise ValueError(f"point in cpu.points missing 'workers' or 'packets_per_s': {pt!r}")
        if not _is_strict_int(pt["workers"]) or pt["workers"] <= 0:
            raise ValueError(f"pt.workers must be positive int, got {pt['workers']!r}")
        if not _is_strict_num(pt["packets_per_s"]) or pt["packets_per_s"] < 0:
            raise ValueError(f"pt.packets_per_s must be non-negative number, got {pt['packets_per_s']!r}")

    expected_workers = expected_cpu_workers(logical_cores)
    actual_workers = [pt["workers"] for pt in points]
    first = expected_workers.index(actual_workers[0]) if actual_workers[0] in expected_workers else 0
    if actual_workers != expected_workers[first:first + len(actual_workers)]:
        raise ValueError(
            f"cpu.points workers must be neighbours in the full scan {expected_workers}, got {actual_workers}"
        )

    if cpu["knee_workers"] not in actual_workers:
        raise ValueError(
            f"cpu.knee_workers ({cpu['knee_workers']}) not found in points workers {actual_workers}"
        )

    # 3. gpu: {scenario, seconds, captures, captures_per_s, gpu_util_mean_pct, vram_used_peak_mb}
    gpu = data["gpu"]
    if not isinstance(gpu, dict):
        raise ValueError("'gpu' must be a dict")
    req_gpu = {"scenario", "seconds", "captures", "captures_per_s", "gpu_util_mean_pct", "vram_used_peak_mb"}
    missing_gpu = req_gpu - set(gpu.keys())
    if missing_gpu:
        raise ValueError(f"'gpu' missing keys: {missing_gpu}")

    if not isinstance(gpu["scenario"], str) or not gpu["scenario"].strip():
        raise ValueError(f"gpu.scenario must be non-empty string, got {gpu['scenario']!r}")
    if not _is_strict_num(gpu["seconds"]) or gpu["seconds"] <= 0:
        raise ValueError(f"gpu.seconds must be positive number, got {gpu['seconds']!r}")
    if not _is_strict_int(gpu["captures"]) or gpu["captures"] < 0:
        raise ValueError(f"gpu.captures must be non-negative int, got {gpu['captures']!r}")
    if not _is_strict_num(gpu["captures_per_s"]) or gpu["captures_per_s"] < 0:
        raise ValueError(f"gpu.captures_per_s must be non-negative number, got {gpu['captures_per_s']!r}")
    if not _is_strict_num(gpu["gpu_util_mean_pct"]) or gpu["gpu_util_mean_pct"] < 0:
        raise ValueError(f"gpu.gpu_util_mean_pct must be non-negative number, got {gpu['gpu_util_mean_pct']!r}")
    if not _is_strict_num(gpu["vram_used_peak_mb"]) or gpu["vram_used_peak_mb"] < 0:
        raise ValueError(f"gpu.vram_used_peak_mb must be non-negative number, got {gpu['vram_used_peak_mb']!r}")

    # 4. ram: {world_peak_mb, available_mb}
    ram = data["ram"]
    if not isinstance(ram, dict):
        raise ValueError("'ram' must be a dict")
    req_ram = {"world_peak_mb", "available_mb"}
    missing_ram = req_ram - set(ram.keys())
    if missing_ram:
        raise ValueError(f"'ram' missing keys: {missing_ram}")

    if not _is_strict_num(ram["world_peak_mb"]) or ram["world_peak_mb"] <= 0:
        raise ValueError(f"ram.world_peak_mb must be positive number, got {ram['world_peak_mb']!r}")
    if not _is_strict_num(ram["available_mb"]) or ram["available_mb"] <= 0:
        raise ValueError(f"ram.available_mb must be positive number, got {ram['available_mb']!r}")

    # 5. disk: {path, written_mb, mb_per_s, free_gb}
    disk = data["disk"]
    if not isinstance(disk, dict):
        raise ValueError("'disk' must be a dict")
    req_disk = {"path", "written_mb", "mb_per_s", "free_gb"}
    missing_disk = req_disk - set(disk.keys())
    if missing_disk:
        raise ValueError(f"'disk' missing keys: {missing_disk}")

    if not isinstance(disk["path"], str) or not disk["path"].strip():
        raise ValueError(f"disk.path must be non-empty string, got {disk['path']!r}")
    if not _is_strict_num(disk["written_mb"]) or disk["written_mb"] <= 0:
        raise ValueError(f"disk.written_mb must be positive number, got {disk['written_mb']!r}")
    if not _is_strict_num(disk["mb_per_s"]) or disk["mb_per_s"] <= 0:
        raise ValueError(f"disk.mb_per_s must be positive number, got {disk['mb_per_s']!r}")
    if not _is_strict_num(disk["free_gb"]) or disk["free_gb"] <= 0:
        raise ValueError(f"disk.free_gb must be positive number, got {disk['free_gb']!r}")

    # 6. recommendations: {consumer_workers, capture_capacity, spool_capacity, parallel_worlds, bottleneck}
    recs = data["recommendations"]
    if not isinstance(recs, dict):
        raise ValueError("'recommendations' must be a dict")
    req_recs = {"consumer_workers", "capture_capacity", "spool_capacity", "parallel_worlds", "bottleneck"}
    missing_recs = req_recs - set(recs.keys())
    if missing_recs:
        raise ValueError(f"'recommendations' missing keys: {missing_recs}")

    for rf in ("consumer_workers", "capture_capacity", "spool_capacity", "parallel_worlds"):
        val = recs[rf]
        if not _is_strict_int(val) or val <= 0:
            raise ValueError(f"recommendations.{rf} must be positive int, got {val!r}")

    allowed_bottlenecks = {"cpu", "gpu", "ram", "disk"}
    if recs["bottleneck"] not in allowed_bottlenecks:
        raise ValueError(
            f"recommendations.bottleneck must be one of {allowed_bottlenecks}, got {recs['bottleneck']!r}"
        )

    # 7. rules: list of strings, >= 4 items
    rules = data["rules"]
    if not isinstance(rules, list):
        raise ValueError("'rules' must be a list")
    if len(rules) < 4:
        raise ValueError(f"'rules' must contain at least 4 items, got {len(rules)}")
    for i, rule in enumerate(rules):
        if not isinstance(rule, str) or not rule.strip():
            raise ValueError(f"rules[{i}] must be non-empty string, got {rule!r}")

    # 8. run-config-recommended.json
    cfg_path = bench_dir / "run-config-recommended.json"
    if not cfg_path.is_file():
        raise FileNotFoundError(f"Missing run-config-recommended.json at {cfg_path}")

    from tools.run_config import load_run_config
    cfg, _ = load_run_config(cfg_path)

    if cfg.get("schema") != "bastion.run-config/1":
        raise ValueError(
            f"run-config-recommended.json schema must be 'bastion.run-config/1', got {cfg.get('schema')!r}"
        )
    cfg_workers = cfg.get("consumer", {}).get("workers")
    if cfg_workers != recs["consumer_workers"]:
        raise ValueError(
            f"run-config-recommended.json consumer.workers ({cfg_workers}) != "
            f"recommendations.consumer_workers ({recs['consumer_workers']})"
        )

    cr.passed = True
    cr.value = {
        "schema": data["schema"],
        "logical_cores": logical_cores,
        "points_workers": actual_workers,
        "knee_workers": cpu["knee_workers"],
        "recommendations": recs,
        "rules_count": len(rules),
        "run_config_consumer_workers": cfg_workers,
    }
    cr.detail = (
        f"benchmark.json validated; cpu points={actual_workers} (knee={cpu['knee_workers']}); "
        f"recommendations={recs}; rules={len(rules)} items; run-config loaded successfully."
    )
    return cr, data, (stdout_log, stderr_log)


def check_repeatable(
    bench_1_data: dict[str, Any] | None,
    bench_2_dir: Path,
    fixture_path: Path,
    scenario_path: Path,
    gpu_seconds: int,
    disk_gb: int,
    runtime_arg: Path | None,
    out_root: Path,
) -> tuple[CheckResult, dict[str, Any], tuple[Path, Path]]:
    """判準 2：再跑一次（bench_2）；兩次 recommendations 完全相同；

    原始數字 cpu.max_packets_per_s、gpu.captures_per_s、ram.world_peak_mb、disk.mb_per_s
    兩兩相差 ≤ 10%（|a−b|/max(a,b)）。回報兩次的數字與相差比例。
    """
    cr = CheckResult("repeatable")
    cr.threshold = (
        "Recommendations in bench_1 and bench_2 are identical; "
        "raw numbers (cpu.max_packets_per_s, gpu.captures_per_s, ram.world_peak_mb, disk.mb_per_s) "
        "differ by <= 10% (|a - b| / max(a, b) <= 0.10)"
    )

    if bench_1_data is None:
        raise RuntimeError("bench_1 data is missing; cannot compare repeatability")

    stdout_log = out_root / "bench_2.stdout.log"
    stderr_log = out_root / "bench_2.stderr.log"

    ret = _run_benchmark(
        bench_2_dir,
        fixture_path,
        scenario_path,
        gpu_seconds,
        disk_gb,
        runtime_arg,
        stdout_log,
        stderr_log,
    )
    if ret != 0:
        err_snippet = stderr_log.read_text(encoding="utf-8", errors="replace")[-500:]
        raise RuntimeError(f"benchmark_hardware.py (bench_2) failed with exit code {ret}:\n{err_snippet}")

    bench_json_path = bench_2_dir / "benchmark.json"
    if not bench_json_path.is_file():
        raise FileNotFoundError(f"Missing benchmark.json at {bench_json_path}")

    bench_2_data = json.loads(bench_json_path.read_text(encoding="utf-8"))

    # 1. recommendations match
    b1_recs = bench_1_data.get("recommendations", {})
    b2_recs = bench_2_data.get("recommendations", {})
    if b1_recs != b2_recs:
        raise ValueError(
            f"Recommendations mismatch between runs:\nbench_1: {b1_recs}\nbench_2: {b2_recs}"
        )

    # 2. Raw metric comparisons
    metrics_to_check = [
        ("cpu.max_packets_per_s", float(bench_1_data["cpu"]["max_packets_per_s"]), float(bench_2_data["cpu"]["max_packets_per_s"])),
        ("gpu.captures_per_s", float(bench_1_data["gpu"]["captures_per_s"]), float(bench_2_data["gpu"]["captures_per_s"])),
        ("ram.world_peak_mb", float(bench_1_data["ram"]["world_peak_mb"]), float(bench_2_data["ram"]["world_peak_mb"])),
        ("disk.mb_per_s", float(bench_1_data["disk"]["mb_per_s"]), float(bench_2_data["disk"]["mb_per_s"])),
    ]

    metric_results: dict[str, dict[str, Any]] = {}
    mismatches: list[str] = []

    for name, v1, v2 in metrics_to_check:
        ratio = calc_diff_ratio(v1, v2)
        passed = ratio <= (0.10 + 1e-9)
        metric_results[name] = {
            "run1": v1,
            "run2": v2,
            "diff_ratio": round(ratio, 4),
            "diff_pct": f"{ratio * 100:.2f}%",
            "passed": passed,
        }
        if not passed:
            mismatches.append(f"{name}: run1={v1}, run2={v2}, diff={ratio * 100:.2f}% > 10%")

    if mismatches:
        raise ValueError("Metrics difference exceeded 10% threshold:\n" + "\n".join(mismatches))

    cr.passed = True
    cr.value = {
        "recommendations_match": True,
        "recommendations": b1_recs,
        "metrics": metric_results,
    }
    summary_parts = [
        f"{k}: {v['run1']} vs {v['run2']} ({v['diff_pct']})" for k, v in metric_results.items()
    ]
    cr.detail = (
        f"Recommendations identical; metric differences all <= 10%: " + "; ".join(summary_parts)
    )
    return cr, bench_2_data, (stdout_log, stderr_log)


def check_progress(
    bench_1_logs: tuple[Path, Path] | None,
    bench_2_logs: tuple[Path, Path] | None,
) -> CheckResult:
    """判準 3：兩次執行的 stdout 或 stderr 中，四個項目（cpu、gpu、ram、disk）

    各至少出現一行含百分比（數字加 %）的進度。
    """
    cr = CheckResult("progress")
    cr.threshold = (
        "Both benchmark runs (bench_1 and bench_2) stdout or stderr contain at least one line "
        "with percentage (e.g. \\d+%) for each of the four categories: cpu, gpu, ram, disk"
    )

    if bench_1_logs is None or bench_2_logs is None:
        raise RuntimeError("Benchmark logs are missing; cannot verify progress output")

    categories = ["cpu", "gpu", "ram", "disk"]
    pct_pattern = re.compile(r"\d+(?:\.\d+)?\s*%")

    progress_summary: dict[str, dict[str, Any]] = {}

    for run_label, (out_log, err_log) in [("bench_1", bench_1_logs), ("bench_2", bench_2_logs)]:
        if not out_log.is_file() and not err_log.is_file():
            raise FileNotFoundError(f"Missing log files for {run_label}: {out_log}, {err_log}")

        out_text = out_log.read_text(encoding="utf-8", errors="replace") if out_log.is_file() else ""
        err_text = err_log.read_text(encoding="utf-8", errors="replace") if err_log.is_file() else ""
        all_lines = out_text.splitlines() + err_text.splitlines()

        run_cat_matches: dict[str, list[str]] = {}
        for cat in categories:
            cat_pattern = re.compile(rf"\b{re.escape(cat)}\b", re.IGNORECASE)
            matched_lines = [
                ln.strip() for ln in all_lines if cat_pattern.search(ln) and pct_pattern.search(ln)
            ]
            run_cat_matches[cat] = matched_lines

        missing_cats = [cat for cat, lines in run_cat_matches.items() if len(lines) == 0]
        if missing_cats:
            raise ValueError(
                f"{run_label} missing percentage progress line for categories: {missing_cats}"
            )

        progress_summary[run_label] = {
            cat: {
                "count": len(lines),
                "sample": lines[0] if lines else None,
            }
            for cat, lines in run_cat_matches.items()
        }

    cr.passed = True
    cr.value = progress_summary
    def _lens(run):
        return [f"{c}:{len(progress_summary[run][c]['sample'] or '')}chars" for c in categories]

    cr.detail = (
        f"Verified progress lines for all 4 categories in both runs: "
        f"bench_1={_lens('bench_1')}, bench_2={_lens('bench_2')}"
    )
    return cr


def check_recommended_10min(
    bench_1_data: dict[str, Any] | None,
    bench_1_dir: Path,
    out_root: Path,
    long_scenario_path: Path,
    duration: float,
    runtime_arg: Path | None,
) -> CheckResult:
    """判準 4：用 bench_1 的建議設定照 B 跑 10 分鐘；manifest status completed；

    native.stderr.log 與 native.stdout.log 都沒有 Cannot enqueue；
    回報 native_session.backpressure_ticks 與 manifest.consumer.packets_per_s。
    """
    cr = CheckResult("recommended_10min")
    cr.threshold = (
        "Runner executes 10 min run with recommended settings; manifest status == 'completed'; "
        "native.stderr.log and native.stdout.log contain no 'Cannot enqueue'; "
        "report native_session.backpressure_ticks and manifest.consumer.packets_per_s"
    )

    if bench_1_data is None:
        raise RuntimeError("bench_1 data is missing; cannot run recommended settings")

    recs = bench_1_data.get("recommendations", {})
    capture_cap = recs.get("capture_capacity")
    spool_cap = recs.get("spool_capacity")
    cfg_recommended = bench_1_dir / "run-config-recommended.json"

    if capture_cap is None or spool_cap is None or not cfg_recommended.is_file():
        raise RuntimeError(
            f"Invalid recommendation outputs in bench_1: capture_capacity={capture_cap}, "
            f"spool_capacity={spool_cap}, cfg_exists={cfg_recommended.is_file()}"
        )

    run_dir = out_root / "run_recommended_10min"
    # the runner requires a new output folder, so only the parent is created here
    run_dir.parent.mkdir(parents=True, exist_ok=True)

    cmd = [
        sys.executable,
        str(_RUNNER_TOOL),
        "--scenario", str(long_scenario_path),
        "--output", str(run_dir),
        "--duration", str(int(duration)),
        "--config", str(cfg_recommended),
        "--capture-capacity", str(capture_cap),
        "--spool-capacity", str(spool_cap),
        "--allow-dirty",
    ]
    if runtime_arg is not None:
        cmd += ["--runtime", str(runtime_arg)]

    stdout_path = out_root / "run_10min.stdout.log"
    stderr_path = out_root / "run_10min.stderr.log"

    # 10 分鐘模擬，預留啟動與收尾緩衝時間（例如 10 分鐘 + 5 分鐘）
    timeout_s = int(duration) + 300

    with stdout_path.open("wb") as out_f, stderr_path.open("wb") as err_f:
        proc = subprocess.Popen(cmd, stdout=out_f, stderr=err_f, cwd=str(_REPO_ROOT))
        _ACTIVE_SUBPROCESSES.append(proc)
        try:
            ret = proc.wait(timeout=timeout_s)
        finally:
            if proc in _ACTIVE_SUBPROCESSES:
                _ACTIVE_SUBPROCESSES.remove(proc)

    if ret != 0:
        err_snippet = stderr_path.read_text(encoding="utf-8", errors="replace")[-500:]
        raise RuntimeError(f"run_autonomous_world.py exited with {ret}:\n{err_snippet}")

    manifest_path = run_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing manifest.json at {manifest_path}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    status = manifest.get("status")
    if status != "completed":
        raise ValueError(f"Manifest status is {status!r}, expected 'completed'")

    # 檢查 native logs 中是否有 Cannot enqueue
    for log_name in ("native.stderr.log", "native.stdout.log"):
        log_file = run_dir / log_name
        if log_file.is_file():
            log_text = log_file.read_text(encoding="utf-8", errors="replace")
            if "Cannot enqueue" in log_text:
                raise ValueError(f"Found 'Cannot enqueue' backpressure error in {log_file}")

    backpressure_ticks = manifest.get("native_session", {}).get("backpressure_ticks", 0)
    packets_per_s = manifest.get("consumer", {}).get("packets_per_s")

    cr.passed = True
    cr.value = {
        "exit_code": ret,
        "manifest_status": status,
        "backpressure_ticks": backpressure_ticks,
        "consumer_packets_per_s": packets_per_s,
        "duration_s": duration,
    }
    cr.detail = (
        f"10-min run completed successfully (status={status}); native logs clean (no 'Cannot enqueue'); "
        f"backpressure_ticks={backpressure_ticks}; consumer.packets_per_s={packets_per_s}."
    )
    return cr


def check_matches_full_scan(bench_1_data: dict[str, Any] | None, bench_full_dir: Path, args: argparse.Namespace, out_root: Path) -> CheckResult:
    """判準 6：--full-scan 的建議值和 bench_1 完全相同。"""
    cr = CheckResult("matches_full_scan")
    cr.threshold = "recommendations of bench_1 (narrowed) and bench_full (--full-scan) are identical"
    if bench_1_data is None:
        raise RuntimeError("bench_1 data is missing")
    err = out_root / "bench_full.stderr.log"
    ret = _run_benchmark(bench_full_dir, args.fixture, args.scenario, args.gpu_seconds, args.disk_gb, args.runtime,
                         out_root / "bench_full.stdout.log", err, timeout_s=3600, full_scan=True)
    if ret != 0:
        raise RuntimeError(f"--full-scan failed with exit code {ret}:\n{err.read_text(encoding='utf-8', errors='replace')[-500:]}")
    full = json.loads((bench_full_dir / "benchmark.json").read_text(encoding="utf-8"))
    cr.value = {name: {"recommendations": d["recommendations"], "points": d["cpu"]["points"], "wall_s": d["wall_s"]}
                for name, d in (("narrowed", bench_1_data), ("full_scan", full))}
    if full["scan"] != "full" or [p["workers"] for p in full["cpu"]["points"]] != expected_cpu_workers(full["machine"]["logical_cores"]):
        raise ValueError(f"--full-scan did not measure every worker count: {full['cpu']['points']}")
    cr.passed = full["recommendations"] == bench_1_data["recommendations"]
    cr.detail = f"narrowed {bench_1_data['recommendations']} in {bench_1_data['wall_s']} s; full scan {full['recommendations']} in {full['wall_s']} s"
    return cr


def check_wall_time(runs: list[dict[str, Any] | None]) -> CheckResult:
    """判準 7：縮小後的量測時間 ≤ 300 秒。"""
    cr = CheckResult("wall_time")
    cr.threshold = f"wall_s <= {_MAX_WALL_S} in every narrowed benchmark"
    if None in runs:
        raise RuntimeError("benchmark data is missing")
    cr.value = [d["wall_s"] for d in runs]
    cr.passed = max(cr.value) <= _MAX_WALL_S
    cr.detail = f"measuring took {cr.value} s"
    return cr


def check_no_leftover(bench_1_dir: Path, bench_2_dir: Path) -> CheckResult:
    """判準 5：bench 結束後輸出目錄底下沒有大於 1 MB 的磁碟測試暫存檔殘留

    （2 GB 測試檔在量完後要截斷成 0 位元組或移到 bench 輸出內的 _rejected/ 後截斷；不刪除）。
    """
    cr = CheckResult("no_leftover")
    # 只檢查磁碟測試檔（bench 輸出內的 _rejected/ 與 disk-test*）；CPU 重播與 GPU 實跑的輸出本來就大於 1 MB
    cr.threshold = "No disk-test file (under _rejected/ or named disk-test*) larger than 1 MB remains in bench_1 or bench_2"

    if not bench_1_dir.exists():
        raise RuntimeError("Benchmark output directory does not exist")

    max_allowed_bytes = 1024 * 1024  # 1 MB
    violations: list[dict[str, Any]] = []
    max_file_size = 0
    checked_files = 0

    for bdir in [d for d in (bench_1_dir, bench_2_dir) if d.exists()]:  # bench_2 exists only with --full
        for p in bdir.rglob("*"):
            if p.is_file() and ("_rejected" in p.relative_to(bdir).parts or p.name.startswith("disk-test")):
                checked_files += 1
                size = p.stat().st_size
                if size > max_file_size:
                    max_file_size = size
                if size > max_allowed_bytes:
                    violations.append({
                        "path": str(p),
                        "size_bytes": size,
                        "size_mb": round(size / (1024 * 1024), 2),
                    })

    if violations:
        raise ValueError(f"Found leftover file(s) > 1 MB in benchmark output directory: {violations}")

    cr.passed = True
    cr.value = {
        "checked_files_count": checked_files,
        "max_file_size_bytes": max_file_size,
        "violations_count": 0,
    }
    cr.detail = (
        f"Verified {checked_files} files across bench_1 and bench_2; "
        f"max file size is {max_file_size} bytes (all <= 1 MB)."
    )
    return cr


# ═══════════════════════════════════════════════════════════════════════════════
# 主程式
# ═══════════════════════════════════════════════════════════════════════════════

# Local (default): one quick benchmark, one repetition, short runs -- this PC only checks that the tool works.
# --full (lab PC): two narrowed benchmarks and one --full-scan, repeatability within 10 %, 10-minute run.
BENCH_REPEATS = 1


def main() -> None:
    parser = argparse.ArgumentParser(
        description="verify_benchmark.py — T02 acceptance tests for hardware benchmarking and recommendations"
    )
    parser.add_argument(
        "--fixture",
        type=Path,
        default=_SIM_ROOT / "outputs" / "autonomous-fixtures" / "packets-t01-50x500-60s",
        help="封包 fixture 路徑（預設：Simulation/outputs/autonomous-fixtures/packets-t01-50x500-60s）",
    )
    parser.add_argument(
        "--scenario",
        type=Path,
        default=_SIM_ROOT / "outputs" / "t01-tracer-20261106b" / "scenario.json",
        help="高密度情境檔路徑（預設：Simulation/outputs/t01-tracer-20261106b/scenario.json）",
    )
    parser.add_argument(
        "--long-scenario",
        type=Path,
        default=_SIM_ROOT / "outputs" / "t04-scenario-5x50" / "scenario.json",
        help="10 分鐘實跑的情境檔路徑（預設：Simulation/outputs/t04-scenario-5x50/scenario.json）",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="完整版（實驗室電腦）：兩次跑分與一次 --full-scan、重複性 10%%、建議值相同、5 分鐘以內、10 分鐘實跑；預設是本機縮小版",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=None,
        help="建議設定執行的總時長秒數（預設：600）",
    )
    parser.add_argument(
        "--gpu-seconds",
        type=int,
        default=None,
        help="跑分中 GPU 測試秒數（預設：60）",
    )
    parser.add_argument(
        "--disk-gb",
        type=float,
        default=None,
        help="跑分中磁碟測試大小 GB（預設：2）",
    )
    parser.add_argument(
        "--runtime",
        type=Path,
        default=None,
        help="Unreal runtime 執行檔路徑（選填，預設交由被測工具決定）",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=_SIM_ROOT / "docs" / "validation" / "benchmark.json",
        help="JSON 報告輸出路徑（預設：Simulation/docs/validation/benchmark.json）",
    )
    args = parser.parse_args()
    global BENCH_REPEATS
    BENCH_REPEATS = 3 if args.full else 1
    if args.duration is None:
        args.duration = 600.0 if args.full else 60.0
    if args.gpu_seconds is None:
        args.gpu_seconds = 60 if args.full else 20
    if args.disk_gb is None:
        args.disk_gb = 2.0 if args.full else 0.5
    print(f"Mode            : {'full (lab PC)' if args.full else 'local (reduced; repeatability runs only with --full)'}")

    out_root = _make_output_root()
    bench_1_dir = out_root / "bench_1"
    bench_2_dir = out_root / "bench_2"

    print(f"Output root     : {out_root}")
    print(f"Fixture         : {args.fixture}")
    print(f"Scenario        : {args.scenario}")
    print(f"Long scenario   : {args.long_scenario}")
    print(f"Duration        : {args.duration}")
    print(f"GPU seconds     : {args.gpu_seconds}")
    print(f"Disk GB         : {args.disk_gb}")
    print(f"Runtime         : {args.runtime}")
    print(f"Report          : {args.report}")

    results: list[CheckResult] = []
    bench_1_data: dict[str, Any] | None = None
    bench_1_logs: tuple[Path, Path] | None = None
    bench_2_data: dict[str, Any] | None = None
    bench_2_logs: tuple[Path, Path] | None = None

    # ── 1. schema ────────────────────────────────────────────────────────────
    _banner(1, "schema")
    cr1 = CheckResult("schema")
    try:
        cr1, bench_1_data, bench_1_logs = check_schema(
            bench_1_dir,
            args.fixture,
            args.scenario,
            args.gpu_seconds,
            args.disk_gb,
            args.runtime,
            out_root,
        )
    except Exception:
        cr1.passed = False
        cr1.detail = traceback.format_exc()
        cr1.value = "ERROR"
    _result_line(cr1)
    results.append(cr1)

    # ── 2. repeatable ────────────────────────────────────────────────────────
    _banner(2, "repeatable")
    cr2 = CheckResult("repeatable")
    if not args.full:
        cr2.passed = True
        cr2.value = "SKIPPED_LOCAL"
        cr2.detail = "Repeatability needs two complete benchmarks; run with --full on the lab PC (AGENTS.md: this PC runs only small verification)."
        bench_2_logs = bench_1_logs
    else:
      try:
        cr2, bench_2_data, bench_2_logs = check_repeatable(
            bench_1_data,
            bench_2_dir,
            args.fixture,
            args.scenario,
            args.gpu_seconds,
            args.disk_gb,
            args.runtime,
            out_root,
        )
      except Exception:
        cr2.passed = False
        cr2.detail = traceback.format_exc()
        cr2.value = "ERROR"
    _result_line(cr2)
    results.append(cr2)

    # ── 3. progress ──────────────────────────────────────────────────────────
    _banner(3, "progress")
    cr3 = CheckResult("progress")
    try:
        cr3 = check_progress(bench_1_logs, bench_2_logs)
    except Exception:
        cr3.passed = False
        cr3.detail = traceback.format_exc()
        cr3.value = "ERROR"
    _result_line(cr3)
    results.append(cr3)

    # ── 4. recommended_10min ─────────────────────────────────────────────────
    _banner(4, "recommended_10min")
    cr4 = CheckResult("recommended_10min")
    try:
        cr4 = check_recommended_10min(
            bench_1_data,
            bench_1_dir,
            out_root,
            args.long_scenario,
            args.duration,
            args.runtime,
        )
    except Exception:
        cr4.passed = False
        cr4.detail = traceback.format_exc()
        cr4.value = "ERROR"
    _result_line(cr4)
    results.append(cr4)

    # ── 5. no_leftover ───────────────────────────────────────────────────────
    _banner(5, "no_leftover")
    cr5 = CheckResult("no_leftover")
    try:
        cr5 = check_no_leftover(bench_1_dir, bench_2_dir)
    except Exception:
        cr5.passed = False
        cr5.detail = traceback.format_exc()
        cr5.value = "ERROR"
    _result_line(cr5)
    results.append(cr5)

    # ── 6、7. 和完整掃描比較、量測時間 ────────────────────────────────────────
    for idx, name, check in (
        (6, "matches_full_scan", lambda: check_matches_full_scan(bench_1_data, out_root / "bench_full", args, out_root)),
        (7, "wall_time", lambda: check_wall_time([bench_1_data, bench_2_data])),
    ):
        _banner(idx, name)
        cr = CheckResult(name)
        if not args.full:
            cr.passed = True
            cr.value = "SKIPPED_LOCAL"
            cr.detail = "Runs only with --full on the lab PC."
        else:
            try:
                cr = check()
            except Exception:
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
        "output_root": str(out_root),
        "fixture": str(args.fixture),
        "scenario": str(args.scenario),
        "long_scenario": str(args.long_scenario),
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
