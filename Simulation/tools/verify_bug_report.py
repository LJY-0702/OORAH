"""Acceptance tests for T14 automatic BUG.md report generation (verify_bug_report.py).

判準：
1. consumer_fault：BASTION_FAULT=consumer@20 跑一次；runner 非 0 結束；manifest status failed；
   <暫存>/lab-reports/<run-id>/BUG.md 存在；九個欄位都在且除了「已嘗試過的處理」都非空；
   「第一個錯誤」含 BASTION_FAULT injected consumer failure；檔案 < 1 MB。
2. native_fault：BASTION_FAULT=native@10 同上，「第一個錯誤」含 BASTION_FAULT injected native failure。
3. vanish_ps_wait：用 powershell -NoProfile -ExecutionPolicy Bypass -File Simulation/tools/Start-AutonomousWorld.ps1
   -Scenario <s> -Output <新目錄> -DurationSeconds 30 -Wait -BugReportDir <暫存>/lab-reports，
   -AllowDirty，環境 BASTION_FAULT=vanish@20；結束後沒有 manifest.json，且 BUG.md 存在、九個欄位齊全、「第一個錯誤」說明沒有寫出 manifest。
4. multi_world：python Simulation/tools/run_autonomous_worlds.py --scenario <s> --scenario <s> --output <新目錄>
   --duration 30 --parallel-worlds 1 --bug-report-dir <暫存>/lab-reports，環境 BASTION_FAULT=consumer@20；
   兩個子世界都有 BUG.md 且「第一個錯誤」含注入訊息。
5. reproduce：從判準 1 與 2 的 BUG.md 取出重現指令（若指令中的輸出目錄已存在就換成新的暫存目錄名稱，只改這個參數），
   用 powershell -NoProfile -Command 執行；必須非 0 結束，且新 run 的 manifest error.message 含同一段注入訊息。
6. no_fault_no_report：不設 BASTION_FAULT 跑 10 秒；runner 0 結束、status completed、<暫存>/lab-reports 下沒有這個 run 的 BUG.md。
"""

from __future__ import annotations

import argparse
import atexit
import json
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

_RUN_RUNNER = _SIM_ROOT / "tools" / "run_autonomous_world.py"
_RUN_WORLDS = _SIM_ROOT / "tools" / "run_autonomous_worlds.py"
_START_PS1 = _SIM_ROOT / "tools" / "Start-AutonomousWorld.ps1"
_TOTAL_CHECKS = 6
_ACTIVE_SUBPROCESSES: list[subprocess.Popen] = []

EXPECTED_FIELDS = [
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
    p = _SIM_ROOT / "outputs" / f"verify-bug-report-{ts}"
    p.mkdir(parents=True, exist_ok=True)
    return p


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

    if field_order != EXPECTED_FIELDS:
        raise ValueError(
            f"BUG.md field list/order mismatch.\nExpected: {EXPECTED_FIELDS}\nFound: {field_order}"
        )

    result: dict[str, str] = {}
    for k, v in fields.items():
        val = "\n".join(v).strip()
        result[k] = val

    for k in EXPECTED_FIELDS:
        val = result.get(k, "")
        if k == "已嘗試過的處理":
            if val != "":
                raise ValueError(f"Field '已嘗試過的處理' must be empty, got: {val!r}")
        else:
            if val == "":
                raise ValueError(f"Field '{k}' must not be empty in BUG.md")

    return result


def extract_reproduction_command(repro_field: str) -> str:
    """自 BUG.md『能否重現』欄位中取出第一個以 ``` 包住的一行 PowerShell 重現指令。"""
    m = re.search(r"```(?:powershell|pwsh|[a-zA-Z0-9_-]+)?\s*\r?\n?(.*?)\r?\n?```", repro_field, re.DOTALL)
    if not m:
        raise ValueError(f"Could not find ``` code block in '能否重現':\n{repro_field}")
    code = m.group(1).strip()
    lines = [ln.strip() for ln in code.splitlines() if ln.strip()]
    if not lines:
        raise ValueError("Reproduction code block is empty")
    return lines[0] if len(lines) == 1 else " ; ".join(lines)


def patch_reproduction_output_dir(cmd: str, new_output_dir: Path) -> tuple[str, Path]:
    """若指令中的輸出目錄已存在就換成新的暫存目錄名稱，只改這個參數。"""
    pattern = re.compile(r'(-{1,2}output)\s+("([^"]+)"|\'([^\']+)\'|(\S+))', re.IGNORECASE)
    m = pattern.search(cmd)
    if not m:
        raise ValueError(f"Cannot find --output or -Output in reproduction command:\n{cmd}")

    flag = m.group(1)
    orig_path_str = m.group(3) or m.group(4) or m.group(5)
    orig_path = Path(orig_path_str)

    if orig_path.exists():
        start, end = m.span()
        replacement = f'{flag} "{new_output_dir}"'
        patched = cmd[:start] + replacement + cmd[end:]
        return patched, new_output_dir
    return cmd, orig_path


def _find_subworld_bug_md(lab_reports: Path, multi_run: Path, sub_id: str) -> Path:
    """尋找多世界子世界的 BUG.md 檔案路徑。"""
    candidates = [
        lab_reports / sub_id / "BUG.md",
        lab_reports / multi_run.name / sub_id / "BUG.md",
    ]
    for c in candidates:
        if c.is_file():
            return c
    for p in lab_reports.rglob("BUG.md"):
        if sub_id in p.parent.name:
            return p
    raise FileNotFoundError(f"BUG.md for subworld {sub_id} not found in {lab_reports}")


# ═══════════════════════════════════════════════════════════════════════════════
# 各判準實作
# ═══════════════════════════════════════════════════════════════════════════════

def check_consumer_fault(
    scenario_path: Path,
    cfg_path: Path,
    duration: float,
    out_root: Path,
    lab_reports_dir: Path,
    runtime_arg: Path | None,
) -> tuple[CheckResult, Path | None]:
    """判準 1：BASTION_FAULT=consumer@20 跑一次；runner 非 0 結束；manifest status failed；
    <暫存>/lab-reports/<run-id>/BUG.md 存在；九個欄位都在且除了「已嘗試過的處理」都非空；
    「第一個錯誤」含 BASTION_FAULT injected consumer failure；檔案 < 1 MB。
    """
    cr = CheckResult("consumer_fault")
    cr.threshold = (
        "Runner exits non-zero under BASTION_FAULT=consumer@20; manifest status == 'failed'; "
        "<temp>/lab-reports/<run-id>/BUG.md exists (<1MB) with 9 fields, '已嘗試過的處理' empty, "
        "other 8 non-empty, and '第一個錯誤' contains 'BASTION_FAULT injected consumer failure'"
    )

    run_dir = out_root / "run_consumer"
    cmd = [
        sys.executable,
        str(_RUN_RUNNER),
        "--scenario", str(scenario_path),
        "--output", str(run_dir),
        "--duration", str(duration),
        "--config", str(cfg_path),
        "--allow-dirty",
        "--bug-report-dir", str(lab_reports_dir),
    ]
    if runtime_arg is not None:
        cmd += ["--runtime", str(runtime_arg)]

    env = os.environ.copy()
    env["BASTION_FAULT"] = "consumer@20"

    stdout_path = out_root / "consumer_fault.stdout.log"
    stderr_path = out_root / "consumer_fault.stderr.log"
    with stdout_path.open("wb") as out_f, stderr_path.open("wb") as err_f:
        proc = subprocess.Popen(cmd, env=env, stdout=out_f, stderr=err_f, cwd=str(_REPO_ROOT))
        _ACTIVE_SUBPROCESSES.append(proc)
        try:
            ret = proc.wait(timeout=180)
        finally:
            if proc in _ACTIVE_SUBPROCESSES:
                _ACTIVE_SUBPROCESSES.remove(proc)

    if ret == 0:
        raise AssertionError(f"Runner unexpectedly exited with 0 under consumer fault injection")

    manifest_path = run_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing manifest.json in {run_dir}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    status = manifest.get("status")
    if status != "failed":
        raise ValueError(f"Manifest status is {status!r}, expected 'failed'")

    bug_md_path = lab_reports_dir / run_dir.name / "BUG.md"
    fields = parse_bug_report(bug_md_path)

    expected_msg = "BASTION_FAULT injected consumer failure"
    first_err = fields["第一個錯誤"]
    if expected_msg not in first_err:
        raise AssertionError(
            f"BUG.md '第一個錯誤' ({first_err!r}) does not contain {expected_msg!r}"
        )

    cr.passed = True
    cr.value = {
        "exit_code": ret,
        "manifest_status": status,
        "bug_md_path": str(bug_md_path),
        "bug_md_size_bytes": bug_md_path.stat().st_size,
        "first_error_snippet": first_err[:120],
    }
    cr.detail = (
        f"Runner failed as expected (exit code {ret}); manifest status={status}; "
        f"BUG.md verified ({bug_md_path.stat().st_size} bytes) with injected message."
    )
    return cr, bug_md_path


def check_native_fault(
    scenario_path: Path,
    cfg_path: Path,
    duration: float,
    out_root: Path,
    lab_reports_dir: Path,
    runtime_arg: Path | None,
) -> tuple[CheckResult, Path | None]:
    """判準 2：BASTION_FAULT=native@10 同上，「第一個錯誤」含 BASTION_FAULT injected native failure。"""
    cr = CheckResult("native_fault")
    cr.threshold = (
        "Runner exits non-zero under BASTION_FAULT=native@10; manifest status == 'failed'; "
        "<temp>/lab-reports/<run-id>/BUG.md exists (<1MB) with 9 fields and "
        "'第一個錯誤' contains 'BASTION_FAULT injected native failure'"
    )

    run_dir = out_root / "run_native"
    cmd = [
        sys.executable,
        str(_RUN_RUNNER),
        "--scenario", str(scenario_path),
        "--output", str(run_dir),
        "--duration", str(duration),
        "--config", str(cfg_path),
        "--allow-dirty",
        "--bug-report-dir", str(lab_reports_dir),
    ]
    if runtime_arg is not None:
        cmd += ["--runtime", str(runtime_arg)]

    env = os.environ.copy()
    env["BASTION_FAULT"] = "native@10"

    stdout_path = out_root / "native_fault.stdout.log"
    stderr_path = out_root / "native_fault.stderr.log"
    with stdout_path.open("wb") as out_f, stderr_path.open("wb") as err_f:
        proc = subprocess.Popen(cmd, env=env, stdout=out_f, stderr=err_f, cwd=str(_REPO_ROOT))
        _ACTIVE_SUBPROCESSES.append(proc)
        try:
            ret = proc.wait(timeout=180)
        finally:
            if proc in _ACTIVE_SUBPROCESSES:
                _ACTIVE_SUBPROCESSES.remove(proc)

    if ret == 0:
        raise AssertionError("Runner unexpectedly exited with 0 under native fault injection")

    manifest_path = run_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing manifest.json in {run_dir}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    status = manifest.get("status")
    if status != "failed":
        raise ValueError(f"Manifest status is {status!r}, expected 'failed'")

    bug_md_path = lab_reports_dir / run_dir.name / "BUG.md"
    fields = parse_bug_report(bug_md_path)

    expected_msg = "BASTION_FAULT injected native failure"
    first_err = fields["第一個錯誤"]
    if expected_msg not in first_err:
        raise AssertionError(
            f"BUG.md '第一個錯誤' ({first_err!r}) does not contain {expected_msg!r}"
        )

    cr.passed = True
    cr.value = {
        "exit_code": ret,
        "manifest_status": status,
        "bug_md_path": str(bug_md_path),
        "bug_md_size_bytes": bug_md_path.stat().st_size,
        "first_error_snippet": first_err[:120],
    }
    cr.detail = (
        f"Runner failed as expected (exit code {ret}); manifest status={status}; "
        f"BUG.md verified ({bug_md_path.stat().st_size} bytes) with injected native failure."
    )
    return cr, bug_md_path


def check_vanish_ps_wait(
    scenario_path: Path,
    duration: float,
    out_root: Path,
    lab_reports_dir: Path,
) -> CheckResult:
    """判準 3：用 powershell -NoProfile -ExecutionPolicy Bypass -File Simulation/tools/Start-AutonomousWorld.ps1
    -Scenario <s> -Output <新目錄> -DurationSeconds 30 -Wait -BugReportDir <暫存>/lab-reports，環境 BASTION_FAULT=vanish@20；
    結束後沒有 completed 的 manifest，且 BUG.md 存在、九個欄位齊全、「第一個錯誤」非空。
    """
    cr = CheckResult("vanish_ps_wait")
    cr.threshold = (
        "Start-AutonomousWorld.ps1 with -Wait and BASTION_FAULT=vanish@20 terminates without completed manifest; "
        "BUG.md exists (<1MB) with 9 fields and non-empty '第一個錯誤'"
    )

    run_dir = out_root / "run_vanish"
    cmd = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-File", str(_START_PS1),
        "-Scenario", str(scenario_path),
        "-Output", str(run_dir),
        "-DurationSeconds", str(int(duration)),
        "-Wait",
        "-AllowDirty",
        "-BugReportDir", str(lab_reports_dir),
    ]

    env = os.environ.copy()
    env["BASTION_FAULT"] = "vanish@20"

    stdout_path = out_root / "vanish_ps.stdout.log"
    stderr_path = out_root / "vanish_ps.stderr.log"
    with stdout_path.open("wb") as out_f, stderr_path.open("wb") as err_f:
        proc = subprocess.Popen(cmd, env=env, stdout=out_f, stderr=err_f, cwd=str(_REPO_ROOT))
        _ACTIVE_SUBPROCESSES.append(proc)
        try:
            ret = proc.wait(timeout=180)
        finally:
            if proc in _ACTIVE_SUBPROCESSES:
                _ACTIVE_SUBPROCESSES.remove(proc)

    # 檢查結束後沒有 completed 的 manifest
    manifest_path = run_dir / "manifest.json"
    if manifest_path.is_file():
        m_data = json.loads(manifest_path.read_text(encoding="utf-8"))
        if m_data.get("status") == "completed":
            raise ValueError(f"Run produced completed manifest unexpectedly: {m_data}")

    bug_md_path = lab_reports_dir / run_dir.name / "BUG.md"
    fields = parse_bug_report(bug_md_path)

    first_err = fields["第一個錯誤"]
    if not first_err.strip():
        raise AssertionError("BUG.md '第一個錯誤' must not be empty")
    # 真的走到 vanish：Python 在第 20 個 capture 直接結束，所以沒有 manifest，也沒有 runner 的 Traceback；
    # BUG.md 由 PowerShell 的 -Wait 收尾檢查產生，「第一個錯誤」是「沒有寫出 manifest.json」那一句。
    if manifest_path.is_file():
        raise AssertionError(f"vanish should leave no manifest.json, found {manifest_path}")
    if "manifest" not in first_err:
        raise AssertionError(f"BUG.md '第一個錯誤' should report the missing manifest, got {first_err!r}")

    cr.passed = True
    cr.value = {
        "ps_exit_code": ret,
        "manifest_exists": manifest_path.is_file(),
        "manifest_completed": False,
        "bug_md_path": str(bug_md_path),
        "first_error_snippet": first_err[:120],
    }
    cr.detail = (
        f"Start-AutonomousWorld.ps1 -Wait completed; no completed manifest; "
        f"BUG.md verified with 9 fields and non-empty first error."
    )
    return cr


def check_multi_world(
    scenario_path: Path,
    duration: float,
    out_root: Path,
    lab_reports_dir: Path,
) -> CheckResult:
    """判準 4：python Simulation/tools/run_autonomous_worlds.py --scenario <s> --scenario <s> --output <新目錄>
    --duration 30 --parallel-worlds 1 --bug-report-dir <暫存>/lab-reports，環境 BASTION_FAULT=consumer@20；
    兩個子世界都有 BUG.md 且「第一個錯誤」含注入訊息。
    """
    cr = CheckResult("multi_world")
    cr.threshold = (
        "run_autonomous_worlds.py with BASTION_FAULT=consumer@20 produces BUG.md for both child worlds, "
        "and '第一個錯誤' in each contains 'BASTION_FAULT injected consumer failure'"
    )

    run_dir = out_root / "run_multi_world"
    cmd = [
        sys.executable,
        str(_RUN_WORLDS),
        "--scenario", str(scenario_path),
        "--scenario", str(scenario_path),
        "--output", str(run_dir),
        "--duration", str(int(duration)),
        "--parallel-worlds", "1",
        "--bug-report-dir", str(lab_reports_dir),
    ]

    env = os.environ.copy()
    env["BASTION_FAULT"] = "consumer@20"

    stdout_path = out_root / "multi_world.stdout.log"
    stderr_path = out_root / "multi_world.stderr.log"
    with stdout_path.open("wb") as out_f, stderr_path.open("wb") as err_f:
        proc = subprocess.Popen(cmd, env=env, stdout=out_f, stderr=err_f, cwd=str(_REPO_ROOT))
        _ACTIVE_SUBPROCESSES.append(proc)
        try:
            ret = proc.wait(timeout=300)
        finally:
            if proc in _ACTIVE_SUBPROCESSES:
                _ACTIVE_SUBPROCESSES.remove(proc)

    expected_msg = "BASTION_FAULT injected consumer failure"
    subworld_ids = ["world-01", "world-02"]
    verified_paths: dict[str, str] = {}

    for sw in subworld_ids:
        bug_path = _find_subworld_bug_md(lab_reports_dir, run_dir, sw)
        fields = parse_bug_report(bug_path)
        first_err = fields["第一個錯誤"]
        if expected_msg not in first_err:
            raise AssertionError(
                f"Subworld {sw} BUG.md '第一個錯誤' ({first_err!r}) does not contain {expected_msg!r}"
            )
        verified_paths[sw] = str(bug_path)

    cr.passed = True
    cr.value = {
        "multi_world_exit_code": ret,
        "subworld_bug_reports": verified_paths,
        "injected_message_verified": True,
    }
    cr.detail = (
        f"Multi-world completed with {len(verified_paths)} subworlds verified: "
        f"{list(verified_paths.keys())}; each BUG.md contains injected failure."
    )
    return cr


def check_reproduce(
    bug_md_consumer: Path | None,
    bug_md_native: Path | None,
    out_root: Path,
) -> CheckResult:
    """判準 5：從判準 1 與 2 的 BUG.md 取出重現指令（若指令中的輸出目錄已存在就換成新的暫存目錄名稱，只改這個參數），
    用 powershell -NoProfile -Command 執行；必須非 0 結束，且新 run 的 manifest error.message 含同一段注入訊息。
    """
    cr = CheckResult("reproduce")
    cr.threshold = (
        "Reproduction command extracted from BUG.md (both consumer and native) executed via powershell "
        "exits non-zero, and new run's manifest error.message contains the injected failure string"
    )

    targets = [
        ("consumer", bug_md_consumer, "BASTION_FAULT injected consumer failure"),
        ("native", bug_md_native, "BASTION_FAULT injected native failure"),
    ]

    reproduced_info: dict[str, Any] = {}

    for label, bug_path, expected_msg in targets:
        if bug_path is None or not bug_path.is_file():
            raise RuntimeError(f"BUG.md for {label} is missing; cannot verify reproduction")

        fields = parse_bug_report(bug_path)
        raw_cmd = extract_reproduction_command(fields["能否重現"])

        idx = 1
        candidate_dir = out_root / f"repro_{label}_{idx}"
        while candidate_dir.exists():
            idx += 1
            candidate_dir = out_root / f"repro_{label}_{idx}"

        patched_cmd, target_out = patch_reproduction_output_dir(raw_cmd, candidate_dir)

        stdout_path = out_root / f"repro_{label}.stdout.log"
        stderr_path = out_root / f"repro_{label}.stderr.log"
        with stdout_path.open("wb") as out_f, stderr_path.open("wb") as err_f:
            proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-Command", patched_cmd],
                stdout=out_f,
                stderr=err_f,
                cwd=str(_REPO_ROOT),
            )
            _ACTIVE_SUBPROCESSES.append(proc)
            try:
                ret = proc.wait(timeout=180)
            finally:
                if proc in _ACTIVE_SUBPROCESSES:
                    _ACTIVE_SUBPROCESSES.remove(proc)

        if ret == 0:
            raise AssertionError(
                f"Reproduction command for {label} exited with 0, expected non-zero. Command: {patched_cmd}"
            )

        manifest_path = target_out / "manifest.json"
        if not manifest_path.is_file():
            raise FileNotFoundError(f"Reproduction run manifest.json missing at {manifest_path}")

        m_data = json.loads(manifest_path.read_text(encoding="utf-8"))
        err_obj = m_data.get("error", {})
        err_msg = str(err_obj.get("message", "")) if isinstance(err_obj, dict) else str(err_obj or "")

        if expected_msg not in err_msg:
            raise AssertionError(
                f"Reproduction manifest error.message ({err_msg!r}) does not contain {expected_msg!r}"
            )

        reproduced_info[label] = {
            "exit_code": ret,
            "target_dir": str(target_out),
            "manifest_status": m_data.get("status"),
            "error_message_snippet": err_msg[:120],
        }

    cr.passed = True
    cr.value = reproduced_info
    cr.detail = "Both consumer and native reproduction commands successfully reproduced the injected faults."
    return cr


def check_no_fault_no_report(
    scenario_path: Path,
    cfg_path: Path,
    out_root: Path,
    lab_reports_dir: Path,
    runtime_arg: Path | None,
) -> CheckResult:
    """判準 6：不設 BASTION_FAULT 跑 10 秒；runner 0 結束、status completed、<暫存>/lab-reports 下沒有這個 run 的 BUG.md。"""
    cr = CheckResult("no_fault_no_report")
    cr.threshold = (
        "Runner without BASTION_FAULT runs 10s and exits 0; manifest status == 'completed'; "
        "no BUG.md exists for this run under <temp>/lab-reports"
    )

    run_dir = out_root / "run_clean"
    cmd = [
        sys.executable,
        str(_RUN_RUNNER),
        "--scenario", str(scenario_path),
        "--output", str(run_dir),
        "--duration", "10",
        "--config", str(cfg_path),
        "--allow-dirty",
        "--bug-report-dir", str(lab_reports_dir),
    ]
    if runtime_arg is not None:
        cmd += ["--runtime", str(runtime_arg)]

    env = os.environ.copy()
    env.pop("BASTION_FAULT", None)

    stdout_path = out_root / "no_fault.stdout.log"
    stderr_path = out_root / "no_fault.stderr.log"
    with stdout_path.open("wb") as out_f, stderr_path.open("wb") as err_f:
        proc = subprocess.Popen(cmd, env=env, stdout=out_f, stderr=err_f, cwd=str(_REPO_ROOT))
        _ACTIVE_SUBPROCESSES.append(proc)
        try:
            ret = proc.wait(timeout=180)
        finally:
            if proc in _ACTIVE_SUBPROCESSES:
                _ACTIVE_SUBPROCESSES.remove(proc)

    if ret != 0:
        err_txt = stderr_path.read_text(encoding="utf-8", errors="replace")[-1000:]
        raise RuntimeError(f"Clean run failed with exit code {ret}:\n{err_txt}")

    manifest_path = run_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Clean run manifest.json missing: {manifest_path}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    status = manifest.get("status")
    if status != "completed":
        raise ValueError(f"Clean run manifest status is {status!r}, expected 'completed'")

    direct_bug_md = lab_reports_dir / run_dir.name / "BUG.md"
    if direct_bug_md.exists():
        raise AssertionError(f"BUG.md unexpectedly generated for clean run: {direct_bug_md}")

    for p in lab_reports_dir.rglob("BUG.md"):
        if run_dir.name in str(p):
            raise AssertionError(f"BUG.md for clean run unexpectedly found at: {p}")

    cr.passed = True
    cr.value = {
        "exit_code": ret,
        "manifest_status": status,
        "bug_md_found": False,
    }
    cr.detail = f"Clean run finished successfully (status={status}); verified no BUG.md generated."
    return cr


# ═══════════════════════════════════════════════════════════════════════════════
# 主程式
# ═══════════════════════════════════════════════════════════════════════════════

def main() -> None:
    parser = argparse.ArgumentParser(
        description="verify_bug_report.py — T14 acceptance tests for automatic BUG.md generation"
    )
    parser.add_argument(
        "--scenario",
        type=Path,
        default=_SIM_ROOT / "outputs" / "t01-tracer-20261106b" / "scenario.json",
        help="情境檔路徑（預設：Simulation/outputs/t01-tracer-20261106b/scenario.json）",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=30.0,
        help="世界模擬總時長秒數（預設：30）",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=_SIM_ROOT / "contracts" / "run-config-default.json",
        help="Run 設定檔路徑（預設：Simulation/contracts/run-config-default.json）",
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
        default=_SIM_ROOT / "docs" / "validation" / "bug-report.json",
        help="JSON 報告輸出路徑（預設：Simulation/docs/validation/bug-report.json）",
    )
    args = parser.parse_args()

    out_root = _make_output_root()
    lab_reports_dir = out_root / "lab-reports"
    lab_reports_dir.mkdir(parents=True, exist_ok=True)

    print(f"Output root     : {out_root}")
    print(f"Lab reports dir : {lab_reports_dir}")
    print(f"Scenario        : {args.scenario}")
    print(f"Duration        : {args.duration}")
    print(f"Config          : {args.config}")
    print(f"Runtime         : {args.runtime}")
    print(f"Report          : {args.report}")

    results: list[CheckResult] = []
    bug_md_consumer: Path | None = None
    bug_md_native: Path | None = None

    # ── 1. consumer_fault ────────────────────────────────────────────────────
    _banner(1, "consumer_fault")
    cr1 = CheckResult("consumer_fault")
    try:
        cr1, bug_md_consumer = check_consumer_fault(
            args.scenario, args.config, args.duration, out_root, lab_reports_dir, args.runtime
        )
    except Exception:
        cr1.passed = False
        cr1.detail = traceback.format_exc()
        cr1.value = "ERROR"
    _result_line(cr1)
    results.append(cr1)

    # ── 2. native_fault ──────────────────────────────────────────────────────
    _banner(2, "native_fault")
    cr2 = CheckResult("native_fault")
    try:
        cr2, bug_md_native = check_native_fault(
            args.scenario, args.config, args.duration, out_root, lab_reports_dir, args.runtime
        )
    except Exception:
        cr2.passed = False
        cr2.detail = traceback.format_exc()
        cr2.value = "ERROR"
    _result_line(cr2)
    results.append(cr2)

    # ── 3. vanish_ps_wait ────────────────────────────────────────────────────
    _banner(3, "vanish_ps_wait")
    cr3 = CheckResult("vanish_ps_wait")
    try:
        cr3 = check_vanish_ps_wait(args.scenario, args.duration, out_root, lab_reports_dir)
    except Exception:
        cr3.passed = False
        cr3.detail = traceback.format_exc()
        cr3.value = "ERROR"
    _result_line(cr3)
    results.append(cr3)

    # ── 4. multi_world ───────────────────────────────────────────────────────
    _banner(4, "multi_world")
    cr4 = CheckResult("multi_world")
    try:
        cr4 = check_multi_world(args.scenario, args.duration, out_root, lab_reports_dir)
    except Exception:
        cr4.passed = False
        cr4.detail = traceback.format_exc()
        cr4.value = "ERROR"
    _result_line(cr4)
    results.append(cr4)

    # ── 5. reproduce ─────────────────────────────────────────────────────────
    _banner(5, "reproduce")
    cr5 = CheckResult("reproduce")
    try:
        cr5 = check_reproduce(bug_md_consumer, bug_md_native, out_root)
    except Exception:
        cr5.passed = False
        cr5.detail = traceback.format_exc()
        cr5.value = "ERROR"
    _result_line(cr5)
    results.append(cr5)

    # ── 6. no_fault_no_report ────────────────────────────────────────────────
    _banner(6, "no_fault_no_report")
    cr6 = CheckResult("no_fault_no_report")
    try:
        cr6 = check_no_fault_no_report(
            args.scenario, args.config, out_root, lab_reports_dir, args.runtime
        )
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
        "output_root": str(out_root),
        "scenario": str(args.scenario),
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
