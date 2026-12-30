"""Autonomous world resume planner and executor (T06)."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sys
from typing import Any

import numpy as np

# ROOT for imports
_SIM_ROOT = Path(__file__).resolve().parents[1]
if str(_SIM_ROOT) not in sys.path:
    sys.path.insert(0, str(_SIM_ROOT))

from adapter.provenance import sha256_file, git_state
from adapter.live_world import atomic_json
from blocks.ideal_geometry import camera_rates, one_rate


def _is_pid_alive_windows(pid: int) -> bool:
    if pid <= 0:
        return False
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        exit_code = wintypes.DWORD()
        if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return exit_code.value == 259  # STILL_ACTIVE
        return False
    finally:
        kernel32.CloseHandle(handle)


def is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        return _is_pid_alive_windows(pid)
    else:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False


def acquire_lock(run_dir: str | Path) -> None:
    """Acquire run.lock in run_dir.

    Raises RuntimeError if run.lock exists and its PID is still alive.
    Otherwise writes {pid: os.getpid(), start_utc: ...}.
    """
    run_dir = Path(run_dir).resolve()
    lock_file = run_dir / "run.lock"
    if lock_file.is_file():
        try:
            lock_data = json.loads(lock_file.read_text(encoding="utf-8"))
            pid = lock_data.get("pid")
            if isinstance(pid, int) and is_pid_alive(pid):
                raise RuntimeError(
                    f"Directory {run_dir} is locked by active process with PID {pid} (run.lock)"
                )
        except json.JSONDecodeError:
            pass

    run_dir.mkdir(parents=True, exist_ok=True)
    tmp_lock = run_dir / f"run.lock.tmp.{os.getpid()}"
    data = {
        "pid": os.getpid(),
        "start_utc": datetime.now(timezone.utc).isoformat(),
    }
    tmp_lock.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_lock, lock_file)


def release_lock(run_dir: str | Path) -> None:
    """Release run.lock in run_dir by replacing it with run.lock.released."""
    run_dir = Path(run_dir).resolve()
    lock_file = run_dir / "run.lock"
    released_file = run_dir / "run.lock.released"
    if lock_file.is_file():
        os.replace(lock_file, released_file)


def record_inputs(
    run_dir: str | Path,
    duration: float,
    runtime: str | Path,
    capture_capacity: int,
    spool_capacity: int,
    version: dict[str, Any] | str,
) -> None:
    """Record input file hashes and run parameters into resume-inputs.json."""
    run_dir = Path(run_dir).resolve()
    scenario_path = run_dir / "scenario.json"
    traj_path = run_dir / "native" / "trajectory.bin"
    cfg_path = run_dir / "run-config.json"

    commit = version.get("commit") if isinstance(version, dict) else str(version)
    inputs_data = {
        "scenario_sha256": sha256_file(scenario_path),
        "trajectory_sha256": sha256_file(traj_path),
        "run_config_sha256": sha256_file(cfg_path),
        "commit": commit,
        "duration": float(duration),
        "runtime": str(runtime),
        "capture_capacity": int(capture_capacity),
        "spool_capacity": int(spool_capacity),
        "version": version,
    }
    atomic_json(run_dir / "resume-inputs.json", inputs_data)


def plan_resume(run_dir: str | Path, current_commit: str | None = None) -> dict[str, Any]:
    """Plan resuming an autonomous world run according to Interface D. Read-only."""
    run_dir = Path(run_dir).resolve()
    inputs_file = run_dir / "resume-inputs.json"
    if not inputs_file.is_file():
        raise ValueError(f"Missing resume-inputs.json in {run_dir}")

    inputs = json.loads(inputs_file.read_text(encoding="utf-8"))

    if current_commit is None:
        try:
            current_commit = git_state(_SIM_ROOT.parent).get("commit")
        except Exception as e:
            raise ValueError(f"Could not determine current git commit: {e}")

    recorded_commit = inputs.get("commit")
    if current_commit != recorded_commit:
        raise ValueError(f"Commit mismatch: current {current_commit} != recorded {recorded_commit}")

    # Check SHA-256 of scenario.json, native/trajectory.bin, run-config.json
    scen_file = run_dir / "scenario.json"
    if not scen_file.is_file():
        raise ValueError(f"Missing scenario.json in {run_dir}")
    if sha256_file(scen_file) != inputs.get("scenario_sha256"):
        raise ValueError(f"scenario.json SHA-256 mismatch in {run_dir}")

    traj_file = run_dir / "native" / "trajectory.bin"
    if not traj_file.is_file():
        raise ValueError(f"Missing native/trajectory.bin in {run_dir}")
    if sha256_file(traj_file) != inputs.get("trajectory_sha256"):
        raise ValueError(f"native/trajectory.bin SHA-256 mismatch in {run_dir}")

    cfg_file = run_dir / "run-config.json"
    if not cfg_file.is_file():
        raise ValueError(f"Missing run-config.json in {run_dir}")
    if sha256_file(cfg_file) != inputs.get("run_config_sha256"):
        raise ValueError(f"run-config.json SHA-256 mismatch in {run_dir}")

    # Read scenario to get fps
    scenario = json.loads(scen_file.read_text(encoding="utf-8"))
    fps = one_rate(camera_rates(scenario))
    H = math.ceil(0.5 * fps) + 2

    # Check resume-state.json for resume_number
    state_file = run_dir / "resume-state.json"
    if state_file.is_file():
        try:
            rstate = json.loads(state_file.read_text(encoding="utf-8"))
            resume_count = rstate.get("resume_count", 0)
        except Exception:
            resume_count = 0
    else:
        resume_count = 0
    resume_number = resume_count + 1

    checkpoint_file = run_dir / "capture" / "checkpoint.json"
    if not checkpoint_file.is_file():
        # No checkpoint -> restart_frame 0, discard everything
        restart = 0
        warmup_start_frame = 0
        capture_index_base = 0
        discard_events = []
        keep_events = []
        chk = {}
    else:
        chk = json.loads(checkpoint_file.read_text(encoding="utf-8"))
        last_committed = chk.get("last_committed_world_frame", -1)
        committed_captures = chk.get("committed_captures", 0)
        closed_events = chk.get("closed_events", [])
        open_events = chk.get("open_events", [])

        # 事件的前緩衝是重啟影格之後才餵給 recorder 的影格：checkpoint 之後才入鏡的事件，最早在 last_committed + 1 入鏡，
        # 它的 pad_frames 幀前緩衝必須也在重啟影格之後，所以候選重啟影格往前留 pad_frames。
        pad = 5
        cfg_file = run_dir / "run-config.json"
        if cfg_file.is_file():
            pad = int(json.loads(cfg_file.read_text(encoding="utf-8")).get("trigger", {}).get("pad_frames", 5))
        restart = max(0, last_committed + 1 - pad)
        for ev in open_events:
            w_start = ev.get("window_start_frame")
            if w_start is not None:
                restart = min(restart, w_start)

        changed = True
        while changed:
            changed = False
            for ev in closed_events:
                w_end = ev.get("window_end_frame", 0)
                w_start = ev.get("window_start_frame", 0)
                if w_end >= restart and w_start < restart:
                    restart = w_start
                    changed = True

        discard_closed = [ev for ev in closed_events if ev.get("window_end_frame", 0) >= restart]
        keep_events = [ev for ev in closed_events if ev.get("window_end_frame", 0) < restart]
        discard_events = list(discard_closed) + list(open_events)
        warmup_start_frame = max(0, restart - H)
        capture_index_base = committed_captures

    # Check measurement chunks
    meas_folder = run_dir / "capture" / "measurements"
    if not (meas_folder / "index.json").is_file():
        alt_folder = run_dir / "measurements"
        if (alt_folder / "index.json").is_file():
            meas_folder = alt_folder

    keep_chunks = []
    split_chunks = []
    if meas_folder.is_dir():
        for chunk_file in sorted(meas_folder.glob("measurements-*.npz")):
            try:
                num = int(chunk_file.stem.split("-")[-1])
            except ValueError:
                continue
            try:
                with np.load(chunk_file) as z:
                    frames = z["frame"]
                if len(frames) > 0 and np.any(frames >= restart):
                    split_chunks.append(num)
                else:
                    keep_chunks.append(num)
            except Exception:
                split_chunks.append(num)

    keep_chunks.sort()
    split_chunks.sort()

    return {
        "restart_frame": restart,
        "warmup_start_frame": warmup_start_frame,
        "capture_index_base": capture_index_base,
        "discard_events": discard_events,
        "keep_events": keep_events,
        "keep_chunks": keep_chunks,
        "split_chunks": split_chunks,
        "resume_number": resume_number,
        "checkpoint": chk,
        "measurement_chunks": chk.get("measurement_chunks", 0),
        "measurement_observers": chk.get("measurement_observers", []),
        "last_committed_world_frame": chk.get("last_committed_world_frame", -1),
    }


def apply_resume(run_dir: str | Path, plan: dict[str, Any]) -> None:
    """Apply the resume plan: supersede displaced files and prepare directory for resume."""
    run_dir = Path(run_dir).resolve()
    resume_number = plan["resume_number"]
    superseded_dir = run_dir / "_superseded" / str(resume_number)
    superseded_dir.mkdir(parents=True, exist_ok=True)

    restart = plan["restart_frame"]
    chk = plan.get("checkpoint", {})
    chk_chunks = chk.get("measurement_chunks", 0)

    # 1. Measurement chunks
    meas_folder = run_dir / "capture" / "measurements"
    if not (meas_folder / "index.json").is_file() and (run_dir / "measurements" / "index.json").is_file():
        meas_folder = run_dir / "measurements"

    if meas_folder.is_dir():
        sup_meas = superseded_dir / meas_folder.relative_to(run_dir)
        sup_meas.mkdir(parents=True, exist_ok=True)

        split_set = set(plan.get("split_chunks", []))
        for chunk_file in list(meas_folder.glob("measurements-*.npz")):
            try:
                ci = int(chunk_file.stem.split("-")[-1])
            except ValueError:
                continue

            if ci in split_set or ci > chk_chunks:
                dest = sup_meas / chunk_file.name
                shutil.move(str(chunk_file), str(dest))
                if ci in split_set:
                    # Write back rows where frame < restart
                    with np.load(dest) as z:
                        cols = {k: z[k] for k in z.files}
                    mask = cols["frame"] < restart
                    if np.any(mask):
                        new_cols = {k: cols[k][mask] for k in cols}
                        np.savez_compressed(chunk_file, **new_cols)

        # Update index.json chunks count if index.json exists
        idx_path = meas_folder / "index.json"
        if idx_path.is_file():
            try:
                idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
                remaining = list(meas_folder.glob("measurements-*.npz"))
                idx_data["chunks"] = len(remaining)
                idx_path.write_text(json.dumps(idx_data, indent=2) + "\n", encoding="utf-8")
            except Exception:
                pass

    # 2. Events folders: capture/rendered/fleet/events/
    events_root = run_dir / "capture" / "rendered" / "fleet" / "events"
    if events_root.is_dir():
        keep_dirs = set()
        for ev in plan.get("keep_events", []):
            if "directory" in ev:
                keep_dirs.add(Path(ev["directory"]).resolve())
            if "folder" in ev:
                keep_dirs.add(Path(ev["folder"]).resolve())

        for obs_dir in events_root.iterdir():
            if obs_dir.is_dir():
                for ev_dir in obs_dir.iterdir():
                    if ev_dir.is_dir() and ev_dir.name.startswith("event-"):
                        if ev_dir.resolve() not in keep_dirs:
                            dest = superseded_dir / ev_dir.relative_to(run_dir)
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(str(ev_dir), str(dest))

    # 3. capture/scratch/ and native/spool/
    for rel in ("capture/scratch", "native/spool"):
        d = run_dir / rel
        if d.exists():
            dest = superseded_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(d), str(dest))
        d.mkdir(parents=True, exist_ok=True)

    # 4. native/progress.json, native-world.json, consumer-progress.json
    for rel_f in ("native/progress.json", "native/native-world.json", "native/consumer-progress.json"):
        f = run_dir / rel_f
        if f.is_file():
            dest = superseded_dir / rel_f
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(f), str(dest))

    # 5. world/worldstate.jsonl
    ws = run_dir / "world" / "worldstate.jsonl"
    if ws.is_file():
        dest = superseded_dir / "world" / "worldstate.jsonl"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(ws), str(dest))
        kept_lines = []
        with dest.open("r", encoding="utf-8") as rf:
            for line in rf:
                if line.strip():
                    try:
                        item = json.loads(line)
                        if item.get("frame_index", 0) < restart:
                            kept_lines.append(line)
                    except Exception:
                        pass
        with ws.open("w", encoding="utf-8") as wf:
            for line in kept_lines:
                wf.write(line)

    # 6. Modify native/world.json: start_frame = warmup_start_frame, capture_index_base
    w_file = run_dir / "native" / "world.json"
    if w_file.is_file():
        w_data = json.loads(w_file.read_text(encoding="utf-8"))
        w_data["start_frame"] = plan["warmup_start_frame"]
        w_data["capture_index_base"] = plan["capture_index_base"]
        atomic_json(w_file, w_data)

    # 7. consumer-progress.json: consumed_captures = capture_index_base
    atomic_json(
        run_dir / "native" / "consumer-progress.json",
        {"consumed_captures": plan["capture_index_base"]},
    )
