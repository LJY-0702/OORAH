"""Acceptance tests for T06 resume autonomous world (verify_resume.py).

判準：
1. config_checkpoint：load_run_config(None) 的 consumer.checkpoint_interval_s == 60；
   設定 0 與 -1 各自 raise ValueError。
2. uninterrupted：跑一次不中斷（A），manifest status completed、resume_count 為 0 或沒有此欄。
3. interrupted_and_lock：用 subprocess.Popen 啟動 B（輸出到暫存資料夾），輪詢 B/native/progress.json 的 elapsed_s；
   在 B 執行中（elapsed_s > 5 之後）用同樣參數 --resume B 啟動第二個 runner，必須在 60 秒內以非 0 結束且 stderr 含 lock（不分大小寫）；
   等 elapsed_s >= kill-at 且 B/capture/checkpoint.json 存在後，強制結束 Python（taskkill /F /T /PID）與
   native-process.json 記的 Unreal pid（taskkill /F /PID，已結束就略過），確認兩個程序都不在了。
4. resume_refusal：
   (a) plan_resume(B, current_commit=40 個 0) 必須 raise ValueError；
   (b) 讀出 B/run-config.json 原始位元組，在結尾加一個換行寫回，plan_resume(B) 必須 raise ValueError，再寫回原始位元組並確認 SHA-256 與原本相同；
   (c) plan_resume(B) 正常回傳，restart_frame <= checkpoint 的 last_committed_world_frame + 1，warmup_start_frame <= restart_frame。回報 plan 的內容。
5. resumed_matches：執行 --resume B 到完成。比對 A 與 B：
   mask 層級的事件清單（可定軌篩選保留的事件加上被剔除的事件，以觀測者與視窗起訖影格為鍵）完全相同；
   續跑後 RGB 亮度有微小差異（使用者決定 2026-11-15：只回報，問題記在 01 待做），所以可定軌篩選結果不同的事件只回報，
   其視窗內的列排除後，量測表的列鍵 (觀測者名稱, frame, target) 集合相同且沒有重複鍵；每個鍵的 pixels 相同；
   u、v 差的最大值 < 0.01 px（兩邊都是 NaN 視為相同）。
   B 的 manifest resume_count == 1、segments 長度 2；B/_superseded/1/ 存在；A 與 B 的 validation.json 都通過。
   回報事件數、列數、u/v 最大差。
6. no_lock_left：A 與 B 完成後都沒有 run.lock。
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
import subprocess
import sys
import time
import traceback
from datetime import datetime
from typing import Any

# ── sys.path：讓 tools.*, adapter.*, blocks.* 等都找得到 ──────────────────────────
_SIM_ROOT = Path(__file__).resolve().parents[1]
if str(_SIM_ROOT) not in sys.path:
    sys.path.insert(0, str(_SIM_ROOT))

_RUN_RUNNER = _SIM_ROOT / "tools" / "run_autonomous_world.py"
_TOTAL_CHECKS = 6
_ACTIVE_SUBPROCESSES: list[subprocess.Popen] = []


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
    p = _SIM_ROOT / "outputs" / f"verify-resume-{ts}"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _prepare_test_config(out_root: Path) -> Path:
    default_cfg_path = _SIM_ROOT / "contracts" / "run-config-default.json"
    if not default_cfg_path.is_file():
        raise FileNotFoundError(f"Missing default config file: {default_cfg_path}")
    cfg = json.loads(default_cfg_path.read_text(encoding="utf-8"))
    if "consumer" not in cfg or not isinstance(cfg["consumer"], dict):
        cfg["consumer"] = {}
    cfg["consumer"]["checkpoint_interval_s"] = 2
    cfg_out = out_root / "run-config.json"
    cfg_out.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return cfg_out


def _kill_process_tree(pid: int) -> None:
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
    else:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def _kill_single_process(pid: int) -> None:
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
    else:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def _is_pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        res = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            text=True,
        )
        return str(pid) in res.stdout
    else:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False


def _clean_event_for_comparison(ev: dict[str, Any], run_root: Path) -> dict[str, Any]:
    """去掉 run_root 路徑差異及暫存絕對路徑，保留邏輯事件結構比對。"""
    ev_c = copy.deepcopy(ev)
    ev_c.pop("directory", None)
    ev_c.pop("video", None)
    root_str = str(run_root).replace("\\", "/")
    if "frames" in ev_c and isinstance(ev_c["frames"], list):
        for fr in ev_c["frames"]:
            if isinstance(fr, dict):
                for k in list(fr.keys()):
                    if k.startswith("source_"):
                        fr.pop(k, None)
                    elif isinstance(fr[k], str):
                        val = fr[k].replace("\\", "/")
                        if root_str in val or os.path.isabs(val) or ":" in val[:3]:
                            fr.pop(k, None)
    return ev_c


def _normalize_event(ev: dict[str, Any], run_root: Path) -> dict[str, Any]:
    """將事件字典中的 run_root 替換為 <RUN_ROOT> 記號。"""
    ev_c = copy.deepcopy(ev)
    root_str = str(run_root).replace("\\", "/")
    root_bs = str(run_root)

    def _norm(val: Any) -> Any:
        if isinstance(val, str):
            v = val.replace("\\", "/")
            v = v.replace(root_str, "<RUN_ROOT>")
            return v.replace(root_bs, "<RUN_ROOT>")
        elif isinstance(val, dict):
            return {k: _norm(v) for k, v in val.items()}
        elif isinstance(val, list):
            return [_norm(x) for x in val]
        return val

    return _norm(ev_c)


def _find_measurements_folder(run_dir: Path) -> Path:
    p1 = run_dir / "capture" / "measurements"
    if (p1 / "index.json").is_file():
        return p1
    p2 = run_dir / "measurements"
    if (p2 / "index.json").is_file():
        return p2
    return p1


# ═══════════════════════════════════════════════════════════════════════════════
# 各判準實作
# ═══════════════════════════════════════════════════════════════════════════════

def check_config_checkpoint(out_root: Path) -> CheckResult:
    """判準 1：load_run_config(None) 的 consumer.checkpoint_interval_s == 60；設定 0 與 -1 各自 ValueError。"""
    cr = CheckResult("config_checkpoint")
    cr.threshold = (
        "load_run_config(None) has consumer.checkpoint_interval_s == 60; "
        "setting checkpoint_interval_s to 0 and -1 each raise ValueError"
    )

    from tools.run_config import load_run_config

    res = load_run_config(None)
    cfg = res[0] if isinstance(res, tuple) else res
    consumer = cfg.get("consumer", {}) if isinstance(cfg, dict) else getattr(cfg, "consumer", {})
    val = (
        consumer.get("checkpoint_interval_s")
        if isinstance(consumer, dict)
        else getattr(consumer, "checkpoint_interval_s", None)
    )
    if val != 60:
        raise ValueError(f"Expected consumer.checkpoint_interval_s == 60 in default config, got {val!r}")

    for bad_val in (0, -1):
        # 1. 透過 overrides
        raised_override = False
        try:
            load_run_config(None, overrides={"consumer.checkpoint_interval_s": bad_val})
        except ValueError:
            raised_override = True
        except Exception as e:
            raise ValueError(
                f"Setting checkpoint_interval_s={bad_val} via overrides raised {type(e).__name__} instead of ValueError: {e}"
            )

        # 2. 透過設定檔
        bad_cfg = copy.deepcopy(cfg)
        if isinstance(bad_cfg, dict) and "consumer" in bad_cfg:
            bad_cfg["consumer"]["checkpoint_interval_s"] = bad_val
        temp_cfg = out_root / f"bad_config_{bad_val}.json"
        temp_cfg.write_text(json.dumps(bad_cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        raised_file = False
        try:
            load_run_config(str(temp_cfg))
        except ValueError:
            raised_file = True
        except Exception as e:
            raise ValueError(
                f"Loading config with checkpoint_interval_s={bad_val} raised {type(e).__name__} instead of ValueError: {e}"
            )

        if not (raised_override or raised_file):
            raise AssertionError(f"Setting checkpoint_interval_s={bad_val} did not raise ValueError")

    cr.passed = True
    cr.value = "default_60=True, zero_rejected=True, negative_rejected=True"
    cr.detail = (
        "load_run_config(None) consumer.checkpoint_interval_s is 60; "
        "0 and -1 each correctly raised ValueError."
    )
    return cr


def check_uninterrupted(
    scenario_path: Path,
    cfg_path: Path,
    duration: float,
    out_root: Path,
    runtime_arg: Path | None,
) -> CheckResult:
    """判準 2：跑一次不中斷（A），manifest status completed、resume_count 為 0 或沒有此欄。"""
    cr = CheckResult("uninterrupted")
    cr.threshold = (
        "Run A completes uninterrupted; manifest status == 'completed', "
        "resume_count is 0 or absent"
    )

    run_a = out_root / "run_a"
    cmd_a = [
        sys.executable,
        str(_RUN_RUNNER),
        "--scenario",
        str(scenario_path),
        "--output",
        str(run_a),
        "--duration",
        str(duration),
        "--config",
        str(cfg_path),
        "--allow-dirty",
    ]
    if runtime_arg is not None:
        cmd_a += ["--runtime", str(runtime_arg)]

    stdout_path = out_root / "run_a.stdout.log"
    stderr_path = out_root / "run_a.stderr.log"
    with stdout_path.open("wb") as out_f, stderr_path.open("wb") as err_f:
        proc_a = subprocess.Popen(cmd_a, stdout=out_f, stderr=err_f)
        _ACTIVE_SUBPROCESSES.append(proc_a)
        ret = proc_a.wait()
        if proc_a in _ACTIVE_SUBPROCESSES:
            _ACTIVE_SUBPROCESSES.remove(proc_a)

    if ret != 0:
        err_txt = stderr_path.read_text(encoding="utf-8", errors="replace")[-1000:]
        raise RuntimeError(f"Run A failed with exit code {ret}:\n{err_txt}")

    manifest_path = run_a / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Run A manifest.json missing: {manifest_path}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    status = manifest.get("status")
    if status != "completed":
        raise ValueError(f"Run A manifest status is {status!r}, expected 'completed'")

    resume_count = manifest.get("resume_count")
    if resume_count not in (0, None):
        raise ValueError(f"Run A manifest resume_count must be 0 or absent, got {resume_count!r}")

    cr.passed = True
    cr.value = {"status": status, "resume_count": resume_count}
    cr.detail = f"Run A completed successfully; status={status}, resume_count={resume_count}."
    return cr


def check_interrupted_and_lock(
    scenario_path: Path,
    cfg_path: Path,
    duration: float,
    kill_at: float,
    out_root: Path,
    runtime_arg: Path | None,
) -> CheckResult:
    """判準 3：啟動 B 並在執行中以 --resume 啟動第二個 runner 檢查 lock 互斥；到 kill-at 強制結束並確認行程不存在。"""
    cr = CheckResult("interrupted_and_lock")
    cr.threshold = (
        "Second runner with --resume B terminates non-zero within 60s with stderr containing 'lock'; "
        "at elapsed_s >= kill-at with checkpoint.json present, Python and Unreal are killed and absent"
    )

    run_b = out_root / "run_b"
    cmd_b = [
        sys.executable,
        str(_RUN_RUNNER),
        "--scenario",
        str(scenario_path),
        "--output",
        str(run_b),
        "--duration",
        str(duration),
        "--config",
        str(cfg_path),
        "--allow-dirty",
    ]
    if runtime_arg is not None:
        cmd_b += ["--runtime", str(runtime_arg)]

    stdout_path = out_root / "run_b_first.stdout.log"
    stderr_path = out_root / "run_b_first.stderr.log"
    out_f = stdout_path.open("wb")
    err_f = stderr_path.open("wb")

    proc_b = subprocess.Popen(cmd_b, stdout=out_f, stderr=err_f)
    _ACTIVE_SUBPROCESSES.append(proc_b)

    progress_file = run_b / "native" / "progress.json"
    checkpoint_file = run_b / "capture" / "checkpoint.json"
    native_proc_file = run_b / "native-process.json"

    second_runner_checked = False
    lock_stderr = ""
    elapsed_s = 0.0

    start_wall = time.monotonic()
    max_wait_wall = max(duration * 3, 300.0)

    try:
        while True:
            if proc_b.poll() is not None:
                err_f.flush()
                err_txt = stderr_path.read_text(encoding="utf-8", errors="replace")[-1000:]
                raise RuntimeError(
                    f"Run B terminated prematurely with exit code {proc_b.returncode} before kill condition:\n{err_txt}"
                )

            if time.monotonic() - start_wall > max_wait_wall:
                raise TimeoutError(f"Run B timed out after {max_wait_wall}s waiting for progress/checkpoint")

            if progress_file.is_file():
                try:
                    p_data = json.loads(progress_file.read_text(encoding="utf-8"))
                    elapsed_s = float(p_data.get("elapsed_s", 0.0))
                except Exception:
                    pass

            # (1) 當 elapsed_s > 5 且尚未測試 lock 互斥時，啟動第二個 runner
            if elapsed_s > 5.0 and not second_runner_checked:
                cmd_lock = [
                    sys.executable,
                    str(_RUN_RUNNER),
                    "--resume",
                    str(run_b),
                    "--allow-dirty",
                ]
                if runtime_arg is not None:
                    cmd_lock += ["--runtime", str(runtime_arg)]

                proc_lock = subprocess.Popen(
                    cmd_lock,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                _ACTIVE_SUBPROCESSES.append(proc_lock)
                try:
                    _, err_l = proc_lock.communicate(timeout=60)
                except subprocess.TimeoutExpired:
                    _kill_process_tree(proc_lock.pid)
                    raise AssertionError("Second runner did not exit within 60s while run.lock was held")
                finally:
                    if proc_lock in _ACTIVE_SUBPROCESSES:
                        _ACTIVE_SUBPROCESSES.remove(proc_lock)

                if proc_lock.returncode == 0:
                    raise AssertionError("Second runner exited with returncode 0 instead of non-zero")
                if "lock" not in err_l.lower():
                    raise AssertionError(f"Second runner stderr did not contain 'lock': {err_l}")

                second_runner_checked = True
                lock_stderr = err_l.strip()

            # (2) 檢查是否達到中斷條件：elapsed_s >= kill_at 且 checkpoint.json 存在
            if second_runner_checked and elapsed_s >= kill_at and checkpoint_file.is_file():
                break

            time.sleep(0.5)

        # 讀取 native-process.json 中的 Unreal pid
        unreal_pid = None
        if native_proc_file.is_file():
            try:
                np_info = json.loads(native_proc_file.read_text(encoding="utf-8"))
                unreal_pid = np_info.get("pid")
            except Exception:
                pass

        # 強制結束 Python 與 Unreal 程序
        _kill_process_tree(proc_b.pid)
        try:
            proc_b.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass

        if proc_b in _ACTIVE_SUBPROCESSES:
            _ACTIVE_SUBPROCESSES.remove(proc_b)

        if unreal_pid is not None:
            _kill_single_process(unreal_pid)
            time.sleep(0.5)

        # 確認兩者都不再存活
        python_alive = (proc_b.poll() is None)
        unreal_alive = (unreal_pid is not None and _is_pid_alive(unreal_pid))

        if python_alive:
            raise AssertionError(f"Python process {proc_b.pid} is still alive after kill")
        if unreal_alive:
            raise AssertionError(f"Unreal process {unreal_pid} is still alive after kill")

    finally:
        out_f.close()
        err_f.close()

    cr.passed = True
    cr.value = {
        "second_runner_rejected": True,
        "lock_stderr_snippet": lock_stderr[:100],
        "kill_elapsed_s": elapsed_s,
        "checkpoint_exists": True,
        "python_terminated": True,
        "unreal_terminated": True,
    }
    cr.detail = (
        f"Second runner rejected with 'lock' in stderr; "
        f"interrupted B at elapsed_s={elapsed_s:.1f} >= {kill_at}; "
        f"checkpoint.json verified; Python and Unreal processes killed and confirmed absent."
    )
    return cr


def check_resume_refusal(run_b: Path) -> CheckResult:
    """判準 4：plan_resume 檢查 commit 與設定檔變更拒絕，正常呼叫符合 checkpoint 影格約束。"""
    cr = CheckResult("resume_refusal")
    cr.threshold = (
        "plan_resume(B, current_commit='0'*40) raises ValueError; "
        "tampered run-config.json raises ValueError and restores byte-identically; "
        "plan_resume(B) succeeds with restart_frame <= checkpoint last_committed_world_frame + 1 "
        "and warmup_start_frame <= restart_frame"
    )

    from tools.resume_world import plan_resume

    # (a) commit 不符拒絕
    try:
        plan_resume(run_b, current_commit="0" * 40)
        raise AssertionError("plan_resume with mismatched commit did not raise ValueError")
    except ValueError:
        pass

    # (b) 修改 run-config.json 拒絕並還原確認
    cfg_file = run_b / "run-config.json"
    if not cfg_file.is_file():
        raise FileNotFoundError(f"Missing run-config.json in Run B: {cfg_file}")
    orig_bytes = cfg_file.read_bytes()
    orig_sha = hashlib.sha256(orig_bytes).hexdigest()

    cfg_file.write_bytes(orig_bytes + b"\n")
    tampered_raised = False
    try:
        plan_resume(run_b)
    except ValueError:
        tampered_raised = True
    finally:
        cfg_file.write_bytes(orig_bytes)

    restored_sha = hashlib.sha256(cfg_file.read_bytes()).hexdigest()
    if not tampered_raised:
        raise AssertionError("plan_resume with tampered run-config.json did not raise ValueError")
    if restored_sha != orig_sha:
        raise RuntimeError(f"Restored run-config.json SHA-256 mismatch: {restored_sha} != {orig_sha}")

    # (c) 正常回傳並檢查 restart_frame / warmup_start_frame
    plan = plan_resume(run_b)
    chk_file = run_b / "capture" / "checkpoint.json"
    if not chk_file.is_file():
        raise FileNotFoundError(f"Missing checkpoint.json in {run_b}: {chk_file}")
    chk = json.loads(chk_file.read_text(encoding="utf-8"))

    last_committed = chk.get("last_committed_world_frame")
    if last_committed is None:
        raise ValueError(f"checkpoint.json missing 'last_committed_world_frame': {chk}")

    restart_frame = plan.get("restart_frame")
    warmup_start_frame = plan.get("warmup_start_frame")

    if restart_frame is None or warmup_start_frame is None:
        raise ValueError(f"plan_resume missing restart_frame or warmup_start_frame: {plan}")

    if restart_frame > last_committed + 1:
        raise ValueError(
            f"restart_frame {restart_frame} > checkpoint last_committed_world_frame {last_committed} + 1"
        )

    if warmup_start_frame > restart_frame:
        raise ValueError(f"warmup_start_frame {warmup_start_frame} > restart_frame {restart_frame}")

    cr.passed = True
    cr.value = {
        "restart_frame": restart_frame,
        "warmup_start_frame": warmup_start_frame,
        "capture_index_base": plan.get("capture_index_base"),
        "discard_events_count": len(plan.get("discard_events", [])),
        "keep_events_count": len(plan.get("keep_events", [])),
    }
    cr.detail = (
        f"Mismatched commit and tampered run-config.json correctly raised ValueError; "
        f"plan_resume: restart_frame={restart_frame} (<= {last_committed + 1}), "
        f"warmup_start_frame={warmup_start_frame} (<= {restart_frame}), "
        f"discard_events={len(plan.get('discard_events', []))}, "
        f"keep_events={len(plan.get('keep_events', []))}."
    )
    return cr


def check_resumed_matches(
    run_a: Path,
    run_b: Path,
    out_root: Path,
    runtime_arg: Path | None,
) -> CheckResult:
    """判準 5：執行 --resume B 到完成，比對 A 與 B 的事件清單、量測表、manifest resume 資訊及 validation。"""
    cr = CheckResult("resumed_matches")
    cr.threshold = (
        "Run B resumed to completion; mask-level events (kept + orbit-filter rejected, keyed by observer and window) match identically; "
        "measurement table keys (obs, frame, target) match outside orbit-filter flips, no duplicates; pixels match; "
        "RGB brightness differences and orbit-filter flips reported only (user decision 2026-11-15); "
        "max |du|, |dv| < 0.01 px; B manifest resume_count == 1, segments length 2; "
        "B/_superseded/1/ exists; both A and B validation.json passed"
    )

    # 1. 執行 --resume B 到完成
    cmd_resume = [
        sys.executable,
        str(_RUN_RUNNER),
        "--resume",
        str(run_b),
        "--allow-dirty",
    ]
    if runtime_arg is not None:
        cmd_resume += ["--runtime", str(runtime_arg)]

    stdout_path = out_root / "run_b_resume.stdout.log"
    stderr_path = out_root / "run_b_resume.stderr.log"
    with stdout_path.open("wb") as out_f, stderr_path.open("wb") as err_f:
        proc_resume = subprocess.Popen(cmd_resume, stdout=out_f, stderr=err_f)
        _ACTIVE_SUBPROCESSES.append(proc_resume)
        ret = proc_resume.wait()
        if proc_resume in _ACTIVE_SUBPROCESSES:
            _ACTIVE_SUBPROCESSES.remove(proc_resume)

    if ret != 0:
        err_txt = stderr_path.read_text(encoding="utf-8", errors="replace")[-1000:]
        raise RuntimeError(f"Run B resume failed with exit code {ret}:\n{err_txt}")

    # 2. 檢查 B manifest 與 _superseded/1/
    b_manifest_file = run_b / "manifest.json"
    if not b_manifest_file.is_file():
        raise FileNotFoundError(f"Missing Run B manifest.json: {b_manifest_file}")
    b_manifest = json.loads(b_manifest_file.read_text(encoding="utf-8"))

    if b_manifest.get("status") != "completed":
        raise ValueError(f"Run B status is {b_manifest.get('status')!r}, expected 'completed'")
    if b_manifest.get("resume_count") != 1:
        raise ValueError(f"Run B resume_count must be 1, got {b_manifest.get('resume_count')!r}")

    segments = b_manifest.get("segments", [])
    if len(segments) != 2:
        raise ValueError(f"Run B segments length must be 2, got {len(segments)}")
    if segments[0].get("start_frame") != 0:
        raise ValueError(f"Run B first segment start_frame must be 0, got {segments[0].get('start_frame')!r}")

    superseded_dir = run_b / "_superseded" / "1"
    if not superseded_dir.is_dir():
        raise FileNotFoundError(f"Run B _superseded/1/ directory missing: {superseded_dir}")

    # 3. 檢查 validation.json
    val_a_file = run_a / "validation.json"
    val_b_file = run_b / "validation.json"
    if not val_a_file.is_file():
        raise FileNotFoundError(f"Missing Run A validation.json: {val_a_file}")
    if not val_b_file.is_file():
        raise FileNotFoundError(f"Missing Run B validation.json: {val_b_file}")

    val_a = json.loads(val_a_file.read_text(encoding="utf-8"))
    val_b = json.loads(val_b_file.read_text(encoding="utf-8"))

    def _val_passed(v: dict[str, Any]) -> bool:
        return v.get("passed") is True or v.get("status") == "passed"

    if not _val_passed(val_a):
        raise ValueError(f"Run A validation.json did not pass: {val_a}")
    if not _val_passed(val_b):
        raise ValueError(f"Run B validation.json did not pass: {val_b}")

    # 4. 比對 mask 層級的事件清單（使用者決定，2026-11-15）：
    #    續跑後 RGB 亮度有微小差異（渲染快取狀態，見 01 待做），可定軌篩選用 brightness > 0 判斷受光，
    #    會讓接近全黑的事件在兩次之間保留／剔除不同。所以比「篩選前」的事件：保留的事件加上被剔除的事件，
    #    以 (observer_id, 視窗起影格, 視窗訖影格) 為鍵；篩選結果不同的事件只回報。
    cap_a_file = run_a / "capture" / "manifest.json"
    cap_b_file = run_b / "capture" / "manifest.json"
    cap_a = json.loads(cap_a_file.read_text(encoding="utf-8"))
    cap_b = json.loads(cap_b_file.read_text(encoding="utf-8"))

    def _mask_events(cap: dict[str, Any]) -> tuple[set, set]:
        kept = {(str(e["observer_id"]), int(e["frames"][0]["world_frame_index"]), int(e["frames"][-1]["world_frame_index"]))
                for e in cap.get("events", [])}
        rejected = {(str(r["observer_id"]), int(r["first_frame"]), int(r["last_frame"]))
                    for r in cap.get("orbit_usable_filter", {}).get("rejected_events", [])}
        return kept, rejected

    kept_a, rej_a = _mask_events(cap_a)
    kept_b, rej_b = _mask_events(cap_b)
    mask_a, mask_b = kept_a | rej_a, kept_b | rej_b
    if mask_a != mask_b:
        raise ValueError(
            f"Mask-level event list mismatch: only in A {sorted(mask_a - mask_b)[:10]}, only in B {sorted(mask_b - mask_a)[:10]}"
        )
    flips = sorted(kept_a ^ kept_b)  # 同一個 mask 事件，可定軌篩選結果不同

    # 5. 比對量測表（篩選結果不同的事件，其視窗內的列只在一邊存在，排除後再比）
    from adapter.measurements import read_measurements

    tbl_a = read_measurements(_find_measurements_folder(run_a))
    tbl_b = read_measurements(_find_measurements_folder(run_b))

    def _rows(tbl: dict[str, Any], label: str) -> dict[tuple[str, int, int], tuple[int, float, float, float]]:
        names = tbl["observers"]
        out: dict[tuple[str, int, int], tuple[int, float, float, float]] = {}
        for i in range(len(tbl["frame"])):
            k = (names[int(tbl["observer"][i])], int(tbl["frame"][i]), int(tbl["target"][i]))
            if k in out:
                raise ValueError(f"Duplicate measurement key in Run {label}: {k}")
            out[k] = (int(tbl["pixels"][i]), float(tbl["u"][i]), float(tbl["v"][i]), float(tbl["brightness"][i]))
        return out

    def _in_flip(k: tuple[str, int, int]) -> bool:
        return any(k[0] == o and lo <= k[1] <= hi for o, lo, hi in flips)

    all_a, all_b = _rows(tbl_a, "A"), _rows(tbl_b, "B")
    keys_a = {k: v for k, v in all_a.items() if not _in_flip(k)}
    keys_b = {k: v for k, v in all_b.items() if not _in_flip(k)}
    excluded_rows = (len(all_a) - len(keys_a), len(all_b) - len(keys_b))

    if set(keys_a.keys()) != set(keys_b.keys()):
        diff_a = set(keys_a.keys()) - set(keys_b.keys())
        diff_b = set(keys_b.keys()) - set(keys_a.keys())
        raise ValueError(
            f"Measurement table row key mismatch: only in A: {len(diff_a)} {sorted(diff_a)[:5]}, only in B: {len(diff_b)} {sorted(diff_b)[:5]}"
        )

    rel_b = [abs(keys_a[k][3] - keys_b[k][3]) / max(abs(keys_a[k][3]), 1e-9) for k in keys_a]
    brightness_diff_rows = sum(1 for x in rel_b if x > 0)
    sorted_a = sorted(mask_a)
    max_uv_diff = 0.0
    for k, (pa, ua, va, _ba) in keys_a.items():
        pb, ub, vb, _bb = keys_b[k]
        if pa != pb:
            raise ValueError(f"Pixels mismatch for key {k}: A={pa}, B={pb}")

        if math.isnan(ua) and math.isnan(ub):
            du = 0.0
        elif math.isnan(ua) or math.isnan(ub):
            raise ValueError(f"u NaN mismatch for key {k}: A={ua}, B={ub}")
        else:
            du = abs(ua - ub)

        if math.isnan(va) and math.isnan(vb):
            dv = 0.0
        elif math.isnan(va) or math.isnan(vb):
            raise ValueError(f"v NaN mismatch for key {k}: A={va}, B={vb}")
        else:
            dv = abs(va - vb)

        if du > max_uv_diff:
            max_uv_diff = du
        if dv > max_uv_diff:
            max_uv_diff = dv

    if max_uv_diff >= 0.01:
        raise ValueError(f"Max u/v diff {max_uv_diff:.6f} px >= 0.01 px threshold")

    cr.passed = True
    cr.value = {
        "mask_event_count": len(sorted_a),
        "orbit_filter_flips": len(flips),
        "excluded_rows_a_b": list(excluded_rows),
        "brightness_diff_rows": brightness_diff_rows,
        "brightness_max_rel_diff": max(rel_b) if rel_b else 0.0,
        "row_count": len(keys_a),
        "max_uv_diff_px": max_uv_diff,
        "b_resume_count": b_manifest.get("resume_count"),
        "b_segments_count": len(segments),
    }
    cr.detail = (
        f"mask events={len(sorted_a)} identical; orbit-filter flips (brightness near 0, report only)={len(flips)} {flips}; "
        f"rows compared={len(keys_a)} (excluded in flipped windows A/B={excluded_rows}), pixels identical, max_uv_diff={max_uv_diff:.6f} px; "
        f"RGB brightness differs on {brightness_diff_rows} rows, max rel {max(rel_b) if rel_b else 0.0:.3g} (report only, 01 todo); "
        f"Run B resume_count=1, segments=2, _superseded/1/ exists; both validations passed."
    )
    return cr


def check_no_lock_left(run_a: Path, run_b: Path) -> CheckResult:
    """判準 6：A 與 B 完成後都沒有 run.lock。"""
    cr = CheckResult("no_lock_left")
    cr.threshold = "Neither Run A nor Run B has run.lock after completion"

    lock_a = run_a / "run.lock"
    lock_b = run_b / "run.lock"
    if lock_a.exists():
        raise ValueError(f"run.lock still exists in Run A: {lock_a}")
    if lock_b.exists():
        raise ValueError(f"run.lock still exists in Run B: {lock_b}")

    cr.passed = True
    cr.value = "locks_cleaned=True"
    cr.detail = "No run.lock found in either Run A or Run B."
    return cr


# ═══════════════════════════════════════════════════════════════════════════════
# 主程式
# ═══════════════════════════════════════════════════════════════════════════════

def main() -> None:
    parser = argparse.ArgumentParser(
        description="verify_resume.py — T06 acceptance tests for resume autonomous world"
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
        default=120.0,
        help="世界模擬總時長秒數（預設：120）",
    )
    parser.add_argument(
        "--kill-at",
        type=float,
        default=60.0,
        help="中斷時間（世界模擬秒數，預設：60）",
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
        default=_SIM_ROOT / "docs" / "validation" / "resume.json",
        help="JSON 報告輸出路徑（預設：Simulation/docs/validation/resume.json）",
    )
    args = parser.parse_args()

    out_root = _make_output_root()

    print(f"Output root : {out_root}")
    print(f"Scenario    : {args.scenario}")
    print(f"Duration    : {args.duration}")
    print(f"Kill-at     : {args.kill_at}")
    print(f"Runtime     : {args.runtime}")
    print(f"Report      : {args.report}")

    cfg_path = _prepare_test_config(out_root)
    run_a = out_root / "run_a"
    run_b = out_root / "run_b"

    results: list[CheckResult] = []

    # ── 1. config_checkpoint ─────────────────────────────────────────────────
    _banner(1, "config_checkpoint")
    cr1 = CheckResult("config_checkpoint")
    try:
        cr1 = check_config_checkpoint(out_root)
    except Exception:
        cr1.passed = False
        cr1.detail = traceback.format_exc()
        cr1.value = "ERROR"
    _result_line(cr1)
    results.append(cr1)

    # ── 2. uninterrupted ─────────────────────────────────────────────────────
    _banner(2, "uninterrupted")
    cr2 = CheckResult("uninterrupted")
    try:
        cr2 = check_uninterrupted(args.scenario, cfg_path, args.duration, out_root, args.runtime)
    except Exception:
        cr2.passed = False
        cr2.detail = traceback.format_exc()
        cr2.value = "ERROR"
    _result_line(cr2)
    results.append(cr2)

    # ── 3. interrupted_and_lock ──────────────────────────────────────────────
    _banner(3, "interrupted_and_lock")
    cr3 = CheckResult("interrupted_and_lock")
    try:
        cr3 = check_interrupted_and_lock(
            args.scenario, cfg_path, args.duration, args.kill_at, out_root, args.runtime
        )
    except Exception:
        cr3.passed = False
        cr3.detail = traceback.format_exc()
        cr3.value = "ERROR"
    _result_line(cr3)
    results.append(cr3)

    # ── 4. resume_refusal ────────────────────────────────────────────────────
    _banner(4, "resume_refusal")
    cr4 = CheckResult("resume_refusal")
    try:
        cr4 = check_resume_refusal(run_b)
    except Exception:
        cr4.passed = False
        cr4.detail = traceback.format_exc()
        cr4.value = "ERROR"
    _result_line(cr4)
    results.append(cr4)

    # ── 5. resumed_matches ───────────────────────────────────────────────────
    _banner(5, "resumed_matches")
    cr5 = CheckResult("resumed_matches")
    try:
        cr5 = check_resumed_matches(run_a, run_b, out_root, args.runtime)
    except Exception:
        cr5.passed = False
        cr5.detail = traceback.format_exc()
        cr5.value = "ERROR"
    _result_line(cr5)
    results.append(cr5)

    # ── 6. no_lock_left ──────────────────────────────────────────────────────
    _banner(6, "no_lock_left")
    cr6 = CheckResult("no_lock_left")
    try:
        cr6 = check_no_lock_left(run_a, run_b)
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
        "kill_at": args.kill_at,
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
