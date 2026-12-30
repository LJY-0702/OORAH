"""Automatic BUG.md generation for failed runs (T14)."""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import sys
from typing import Any

# Ensure Simulation root is on sys.path
_TOOLS_DIR = Path(__file__).resolve().parent
_SIM_ROOT = _TOOLS_DIR.parent
_REPO_ROOT = _SIM_ROOT.parent

if str(_SIM_ROOT) not in sys.path:
    sys.path.insert(0, str(_SIM_ROOT))

from adapter.provenance import git_state


def _ps_quote(arg: str) -> str:
    """Quote an argument safely for PowerShell invocation."""
    if re.fullmatch(r"[A-Za-z0-9_.\-/:\\\\]+", arg):
        return arg
    escaped = arg.replace('`', '``').replace('"', '`"').replace('$', '`$')
    return f'"{escaped}"'


def _get_git_info(repo_root: Path, run_dir: Path) -> str:
    commit_str = ""
    tag_str = ""
    dirty_str = ""
    try:
        st = git_state(repo_root)
        commit_str = st.get("commit") or ""
        tag_str = st.get("tag") or ""
        if st.get("dirty"):
            dirty_str = " (dirty)"
    except Exception:
        pass

    manifest_path = run_dir / "manifest.json"
    pv_str = ""
    if manifest_path.is_file():
        try:
            m = json.loads(manifest_path.read_text(encoding="utf-8"))
            pv = m.get("program_version")
            if pv:
                pv_str = json.dumps(pv, ensure_ascii=False)
        except Exception:
            pass

    parts = []
    if tag_str:
        parts.append(tag_str)
    if commit_str:
        parts.append(commit_str + dirty_str)

    base = " / ".join(parts) if parts else (commit_str or "unknown")
    if pv_str:
        return f"{base} (program_version: {pv_str})"
    return base or "unknown"


def _get_command_info(run_dir: Path) -> tuple[str, list[str] | None, str | None]:
    cmd_path = run_dir / "command.json"
    if cmd_path.is_file():
        try:
            c = json.loads(cmd_path.read_text(encoding="utf-8"))
            argv = c.get("argv") or []
            fault = c.get("BASTION_FAULT")
            argv_str = " ".join(_ps_quote(arg) for arg in argv)
            if fault:
                display = f"$env:BASTION_FAULT='{fault}'; {argv_str}"
            else:
                display = argv_str
            return display or "未記錄", argv, fault
        except Exception:
            pass

    launch_path = run_dir / "launch.json"
    if launch_path.is_file():
        try:
            l_data = json.loads(launch_path.read_text(encoding="utf-8"))
            return f"未記錄（launch.json: {json.dumps(l_data, ensure_ascii=False)}）", None, None
        except Exception:
            pass

    return "未記錄", None, None


def _get_computer_info(run_dir: Path) -> str:
    # CPU
    cpu_name = platform.processor() or "Unknown CPU"
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
            ) as key:
                val, _ = winreg.QueryValueEx(key, "ProcessorNameString")
                if val:
                    cpu_name = str(val).strip()
        except Exception:
            pass
    cores = os.cpu_count() or 1
    cpu_info = f"{cpu_name} ({cores} 邏輯核心)"

    # GPU
    gpu_info = "未知"
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}\0000"
            ) as key:
                val, _ = winreg.QueryValueEx(key, "DriverDesc")
                if val:
                    gpu_info = str(val).strip()
        except Exception:
            pass

    # RAM
    ram_info = "未知"
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", wintypes.DWORD),
                    ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_uint64),
                    ("ullAvailPhys", ctypes.c_uint64),
                    ("ullTotalPageFile", ctypes.c_uint64),
                    ("ullAvailPageFile", ctypes.c_uint64),
                    ("ullTotalVirtual", ctypes.c_uint64),
                    ("ullAvailVirtual", ctypes.c_uint64),
                    ("sullAvailExtendedVirtual", ctypes.c_uint64),
                ]
            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                total_gb = stat.ullTotalPhys / (1024**3)
                avail_gb = stat.ullAvailPhys / (1024**3)
                ram_info = f"{total_gb:.1f} GB (可用 {avail_gb:.1f} GB)"
        except Exception:
            pass

    # Disk
    try:
        disk = shutil.disk_usage(run_dir)
        free_gb = disk.free / (1024**3)
        total_gb = disk.total / (1024**3)
        disk_info = f"剩餘 {free_gb:.1f} GB / 總共 {total_gb:.1f} GB"
    except Exception:
        disk_info = "未知"

    return f"CPU: {cpu_info} / GPU: {gpu_info} / RAM: {ram_info} / 剩餘磁碟: {disk_info}"


def _get_progress_info(run_dir: Path) -> tuple[str, float, float]:
    for cand in [run_dir / "world" / "progress.json", run_dir / "native" / "progress.json"]:
        if cand.is_file():
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
                elapsed = data.get("elapsed_s", 0.0)
                total = data.get("total_s", 0.0)
                wall = data.get("wall_s")
                wall_str = f"，牆鐘時間 {wall:.1f} 秒" if wall is not None else ""
                source_note = f"（來自 {cand.parent.name}/progress.json）"
                text = f"{elapsed} / {total} 秒{wall_str} {source_note}"
                return text, float(elapsed or 0.0), float(total or 0.0)
            except Exception:
                pass
    return "0 / ?（未找到 progress.json）", 0.0, 0.0


def _extract_first_traceback(text: str) -> str | None:
    tb_header = "Traceback (most recent call last):"
    if tb_header not in text:
        return None
    after = text.split(tb_header, 1)[1]
    for line in after.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if line.startswith(" ") or line.startswith("\t"):
            continue
        return stripped
    return None


def _get_first_error(run_dir: Path) -> str:
    # (a) runner-error.txt
    err_txt_path = run_dir / "runner-error.txt"
    if err_txt_path.is_file():
        try:
            content = err_txt_path.read_text(encoding="utf-8", errors="replace")
            tb_err = _extract_first_traceback(content)
            if tb_err:
                return tb_err
        except Exception:
            pass

    # (b) native/native-world.json error
    for nw_path in [run_dir / "native" / "native-world.json", run_dir / "native-world.json"]:
        if nw_path.is_file():
            try:
                nw_data = json.loads(nw_path.read_text(encoding="utf-8"))
                err = nw_data.get("error")
                if err:
                    err_msg = str(err).strip()
                    if err_msg:
                        return err_msg
            except Exception:
                pass

    # (c) native.stderr.log
    for nlog in [run_dir / "native" / "native.stderr.log", run_dir / "native.stderr.log"]:
        if nlog.is_file():
            try:
                lines = nlog.read_text(encoding="utf-8", errors="replace").splitlines()
                for line in lines:
                    if re.search(r"error|fatal|exception", line, re.IGNORECASE):
                        if line.strip():
                            return line.strip()
            except Exception:
                pass

    # (d) runner stderr file
    stderr_candidates = [
        run_dir.parent / f"{run_dir.name}.stderr.log",
        run_dir / "stderr.log",
        run_dir / "runner.stderr.log",
    ]
    for sc in stderr_candidates:
        if sc.is_file():
            try:
                content = sc.read_text(encoding="utf-8", errors="replace")
                tb_err = _extract_first_traceback(content)
                if tb_err:
                    return tb_err
            except Exception:
                pass

    # (e) Fallback
    return "runner 結束但沒有寫出 manifest.json（程序被終止或直接結束）"


def _get_last_30_log_lines(run_dir: Path) -> str:
    stderr_candidates = [
        run_dir.parent / f"{run_dir.name}.stderr.log",
        run_dir / "stderr.log",
        run_dir / "runner.stderr.log",
        run_dir / "native" / "native.stderr.log",
        run_dir / "native.stderr.log",
    ]
    raw_text = ""
    for cand in stderr_candidates:
        if cand.is_file():
            try:
                t = cand.read_text(encoding="utf-8", errors="replace")
                if t.strip():
                    raw_text = t
                    break
            except Exception:
                pass

    if not raw_text.strip():
        ret_path = run_dir / "runner-error.txt"
        if ret_path.is_file():
            try:
                raw_text = ret_path.read_text(encoding="utf-8", errors="replace")
            except Exception:
                pass

    raw_lines = re.split(r"[\r\n]+", raw_text)
    filtered = []
    for line in raw_lines:
        s = line.strip()
        if not s:
            continue
        if re.search(r"% \[[#-]{20}\]", s):  # progress_line of adapter/provenance.py; its Chinese words may be unreadable here
            continue
        filtered.append(s)

    last_30 = filtered[-30:] if filtered else ["(無日誌輸出)"]
    return "\n".join(last_30)


def _get_related_files(run_dir: Path) -> str:
    candidates = [
        run_dir / "manifest.json",
        run_dir / "world" / "progress.json",
        run_dir / "pipeline-observations.jsonl",
        run_dir / "native" / "native-world.json" if (run_dir / "native" / "native-world.json").is_file() else run_dir / "native-world.json",
        run_dir / "runner-error.txt",
    ]
    existing = [str(p.resolve()) for p in candidates if p.is_file()]
    if not existing:
        return " (無)"
    return "\n" + "\n".join(f"  - {f}" for f in existing)


def _build_reproduction_command(
    run_dir: Path,
    argv: list[str] | None,
    fault: str | None,
    elapsed_s: float,
    total_s: float
) -> str:
    if not fault:
        fault = os.environ.get("BASTION_FAULT")

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")

    if not argv:
        py = sys.executable
        runner = str(_SIM_ROOT / "tools" / "run_autonomous_world.py")
        argv = [py, runner, "--scenario", str(run_dir / "scenario.json"), "--output", f"{run_dir}-repro-{ts}", "--duration", "10", "--allow-dirty"]

    args = list(argv)

    # Check if --resume is present
    has_resume = any(arg.lower() in ("--resume", "-resume") for arg in args)

    if not has_resume:
        out_idx = -1
        for idx, arg in enumerate(args):
            if arg.lower() in ("--output", "-output"):
                out_idx = idx
                break
        repro_out = f"{run_dir}-repro-{ts}"
        if out_idx != -1 and out_idx + 1 < len(args):
            orig_val = args[out_idx + 1]
            args[out_idx + 1] = f"{orig_val}-repro-{ts}"
        else:
            args += ["--output", repro_out]

        # Calculate duration: min(原時長, ceil(失敗時已模擬秒數) + 10)（至少 10）
        orig_dur = total_s if total_s > 0 else 86400.0
        dur_idx = -1
        days_idx = -1
        for idx, arg in enumerate(args):
            if arg.lower() in ("--duration", "-duration", "-durationseconds"):
                dur_idx = idx
            elif arg.lower() in ("--days", "-days"):
                days_idx = idx

        if dur_idx != -1 and dur_idx + 1 < len(args):
            try:
                orig_dur = float(args[dur_idx + 1])
            except ValueError:
                pass
        elif days_idx != -1 and days_idx + 1 < len(args):
            try:
                orig_dur = float(args[days_idx + 1]) * 86400.0
            except ValueError:
                pass

        cand_dur = math.ceil(elapsed_s) + 10
        new_dur = min(orig_dur, cand_dur)
        if new_dur < 10:
            new_dur = 10
        dur_str = str(int(new_dur)) if new_dur == int(new_dur) else f"{new_dur:.1f}"

        if dur_idx != -1 and dur_idx + 1 < len(args):
            args[dur_idx + 1] = dur_str
        elif days_idx != -1 and days_idx + 1 < len(args):
            args[days_idx] = "--duration"
            args[days_idx + 1] = dur_str
        else:
            args += ["--duration", dur_str]

    exe = args[0]
    rest = args[1:]
    rest_parts = []
    i = 0
    while i < len(rest):
        arg = rest[i]
        if arg.lower() in ("--output", "-output") and i + 1 < len(rest):
            rest_parts.append(arg)
            rest_parts.append(f'"{rest[i+1]}"')
            i += 2
        else:
            rest_parts.append(_ps_quote(arg))
            i += 1
    rest_str = " ".join(rest_parts)
    cmd_body = f'& "{exe}" {rest_str}'

    if fault:
        full_cmd = f"$env:BASTION_FAULT='{fault}'; {cmd_body}"
    else:
        full_cmd = cmd_body

    return full_cmd


def _write_bug_md(path: Path, title: str, git_info: str, command: str, computer: str, progress: str,
                  first_error: str, log_text: str, related: str, reproducible: str) -> None:
    """Write the nine fields of 03 section 4; the log is cut so the file stays under 1 MB."""
    def render(log: str) -> str:
        return f"""# {title}

- tag / commit：{git_info}
- 指令：{command}
- 電腦：{computer}
- 失敗時進度：{progress}
- 第一個錯誤：{first_error}
- 最後 30 行日誌：
```text
{log}
```
- 相關檔案：{related}
- 已嘗試過的處理：
- 能否重現：{reproducible}
"""
    content = render(log_text)
    if len(content.encode("utf-8")) >= 1024 * 1024:
        content = render(log_text[:300 * 1024] + "\n...(日誌過長已截短)...")
    path.write_text(content, encoding="utf-8")


def write_step_report(log_path: str | Path, exit_code: int, wall_s: float | None = None, out_root: str | Path | None = None) -> Path:
    """BUG.md for a lab menu step that has no run folder of its own (benchmark, scenario, ideal layer, report).

    Everything comes from the step log; its first line is "# command: ...". What the log does not say is written as 不明.
    """
    log_path = Path(log_path).resolve()
    text = log_path.read_text(encoding="utf-8-sig", errors="replace") if log_path.is_file() else ""
    lines = [line.strip() for line in re.split(r"[\r\n]+", text) if line.strip()]
    command = ""
    if lines and lines[0].startswith("# command: "):
        command = lines.pop(0).removeprefix("# command: ")
    first_error = _extract_first_traceback(text) or next(
        (line for line in lines if re.search(r"error|fatal|exception|錯誤|失敗", line, re.IGNORECASE)), None)
    wall = f"，牆鐘時間 {wall_s:.1f} 秒" if wall_s is not None else ""

    target = Path(out_root).resolve() if out_root else _REPO_ROOT / "lab-reports"
    bug_md_path = target / log_path.stem / "BUG.md"
    bug_md_path.parent.mkdir(parents=True, exist_ok=True)
    _write_bug_md(
        bug_md_path, log_path.stem, _get_git_info(_REPO_ROOT, bug_md_path.parent), command or "不明",
        _get_computer_info(bug_md_path.parent), f"不明（這一步沒有進度檔）{wall}",
        first_error or f"不明（日誌裡沒有錯誤訊息，exit {exit_code}）",
        "\n".join(lines[-30:]) or "(無日誌輸出)", f"\n  - {log_path}",
        f"不明\n```powershell\n{command}\n```" if command else "不明",
    )
    return bug_md_path


def write_report(run_dir: str | Path, out_root: str | Path | None = None) -> Path:
    run_path = Path(run_dir).resolve()
    run_id = run_path.name

    if out_root is None:
        target_root = _REPO_ROOT / "lab-reports"
    else:
        target_root = Path(out_root).resolve()

    target_dir = target_root / run_id
    target_dir.mkdir(parents=True, exist_ok=True)
    bug_md_path = target_dir / "BUG.md"

    git_info = _get_git_info(_REPO_ROOT, run_path)
    cmd_disp, argv, fault = _get_command_info(run_path)
    comp_info = _get_computer_info(run_path)
    prog_disp, elapsed_s, total_s = _get_progress_info(run_path)
    first_err = _get_first_error(run_path)
    log_text = _get_last_30_log_lines(run_path)
    rel_files = _get_related_files(run_path)
    repro_cmd = _build_reproduction_command(run_path, argv, fault, elapsed_s, total_s)

    _write_bug_md(bug_md_path, run_id, git_info, cmd_disp, comp_info, prog_disp, first_err, log_text, rel_files,
                  f"是（未驗證）\n```powershell\n{repro_cmd}\n```")

    print(f"git switch -c lab/{run_id}")
    print(f"git add lab-reports/{run_id}/BUG.md")
    print(f'git commit -m "report: {run_id} failure" && git push -u origin lab/{run_id}')

    return bug_md_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate BUG.md for a failed run")
    parser.add_argument("--run", type=Path, help="Path to run output directory")
    parser.add_argument("--log", type=Path, help="Log of a lab menu step without a run directory")
    parser.add_argument("--exit-code", type=int, default=1, help="Exit code of that step")
    parser.add_argument("--wall-seconds", type=float, default=None, help="Wall time of that step")
    parser.add_argument("--out-root", type=Path, default=None, help="Root directory for bug reports (default: lab-reports/)")
    args = parser.parse_args()

    if (args.run is None) == (args.log is None):
        parser.error("give either --run or --log")
    if args.log:
        print(write_step_report(args.log, args.exit_code, args.wall_seconds, args.out_root))
    else:
        write_report(args.run, args.out_root)


if __name__ == "__main__":
    main()
