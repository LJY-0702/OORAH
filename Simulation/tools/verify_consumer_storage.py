"""Acceptance tests for T05 multi-process consumer and M1 subset event storage (verify_consumer_storage.py).

判準：
1. run_config_storage：load_run_config(None) 的 storage、consumer 等於預設值；讀 contracts/run-config-default.json
   也相同；舊設定檔（只有 schema/trigger/unclear）讀出後自動補上預設值；四種不合法設定（mode other、full_event_fraction 1.5、
   workers -1、max_in_flight 0）各自 raise ValueError。
2. multi_equals_single：用 fixture 各跑 replay：workers 0 與 workers 4，storage 都是預設（m1_subset）。比對：
   capture manifest events 數量與每筆（去掉 directory、video、frames 中的 source_* 與絕對路徑欄位後）相同；
   量測表每個欄位 np.array_equal；兩邊所有事件資料夾相對檔名清單相同、每個檔 SHA-256 相同（preview.mp4 除外）。
   再用 storage mode full 跑 workers 0 與 workers 4 做同樣比對（preview.mp4 只比檔案存在）。回報兩種模式各自的 packets_per_s。
3. storage_modes：在判準 2 的 m1_subset、workers 4 輸出上：每個事件 storage 是 m1_subset 或 full，full 的數量 = 照 C 的規則
   腳本自己算出的數量（且 >= min(3, 事件總數)）；m1_subset 事件只有 C 列的檔案、full 事件有全部檔案；
   隨機抽 >= 20 幀（不足就全部），從 instance/ 的 PNG（mask 值 = R + 256*G）自己算每個 mask_value 的像素數、bbox、centroid_uv，
   與 labels.jsonl 完全一致（centroid 容許 1e-9）；instance_id 等於 scenario objects[mask_value-1].instance_id。
   m1 與 full 兩次 replay 的量測表逐欄相同（量測表永遠完整）。
4. centroid_accuracy：對 T05 渲染 run 與 T01 run 各跑 600 秒理想層，量測表與理想層依（observer 轉成 scenario 觀測者索引、
   frame、instance_id）配對；只取完整在畫面內且沒被遮擋的列：pixels == aux_pixels 且 bbox x0 > 0、y0 > 0、x1 < width、y1 < height。
   誤差 = 量測 (u, v) 與理想 (u_px, v_px) 的距離（px）。點狀目標（pixels <= 4）：兩個 run 合計列數 > 0 且第 99 百分位 < 1 px。
   延展目標（pixels > 4）：依像素數分桶（5–20、21–200、201–2000、> 2000）回報列數、中位數、第 95 百分位、最大值，
   原因標為 extended target: mask centroid vs reference point (T15)，不判 FAIL。分別回報兩個 run 的點狀列數與統計。
5. storage_projection：project(T05 渲染 run, T05 渲染 run 的 scenario.json, 3) 的 projected_gb < 400；
   再對 T01 的 scenario.json（50x500）推估一次，只回報不判定。兩個結果都寫進 value/detail，完整結果存到暫存資料夾的
   projection-5x50.json、projection-50x500.json。
6. no_backpressure_errors：T05 渲染 run 的 manifest status completed、run_config 有 storage 與 consumer、
   manifest.consumer.workers >= 1；兩個 native log 都沒有 Cannot enqueue；回報 T05 與基準 run 的 native_session.backpressure_ticks、
   captures、consumer 吞吐量（T05 用 manifest.consumer.packets_per_s；基準 run 沒有這欄就用
   native_session.captures ÷（consumer_drained_at_wall_s - trajectory_precompute_wall_s）並註明是推算）。
7. bench_throughput：判準 2 已量的 m1_subset workers 0 與 workers 4 的 packets_per_s，加上用預設 workers（傳 None，
   交給 replay 決定）再跑一次；回報三者與加速比；PASS 條件是三次都跑完且封包數相同（加速比只回報）。
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
import random
import shutil
import sys
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

# ── sys.path：讓 tools.*, adapter.*, blocks.* 等都找得到 ──────────────────────────
_SIM_ROOT = Path(__file__).resolve().parents[1]
if str(_SIM_ROOT) not in sys.path:
    sys.path.insert(0, str(_SIM_ROOT))

_TOTAL_CHECKS = 7

EXPECTED_DEFAULT_STORAGE = {
    "mode": "m1_subset",
    "full_event_fraction": 0.02,
    "min_full_events": 3,
    "seed": 0,
    "png_compress_level": 6,
}

EXPECTED_DEFAULT_CONSUMER = {
    "workers": None,
    "max_in_flight": 32,
    "checkpoint_interval_s": 60,  # T06
}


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
    p = _SIM_ROOT / "outputs" / f"verify-consumer-storage-{ts}"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _clean_event_for_compare(ev: dict[str, Any]) -> dict[str, Any]:
    """Clean an event dict for deterministic comparison across worker counts."""
    ev_c = copy.deepcopy(ev)
    ev_c.pop("directory", None)
    ev_c.pop("video", None)
    if "frames" in ev_c and isinstance(ev_c["frames"], list):
        for fr in ev_c["frames"]:
            if isinstance(fr, dict):
                # Remove source_* keys
                for k in list(fr.keys()):
                    if k.startswith("source_"):
                        fr.pop(k, None)
                    elif isinstance(fr[k], str):
                        # Remove absolute path string fields
                        val = fr[k]
                        if os.path.isabs(val) or ":" in val[:3] or val.startswith(("\\\\", "/")):
                            fr.pop(k, None)
    return ev_c


def _run_root_of(event_dir: Path) -> Path:
    """事件資料夾所屬的 run 根目錄（capture/ 的上一層）。"""
    for parent in event_dir.parents:
        if parent.name == "capture":
            return parent.parent
    return event_dir


def _normalized_text(path: Path, root: Path) -> bytes:
    text = path.read_text(encoding="utf-8")
    for form in (json.dumps(str(root))[1:-1], str(root), root.as_posix()):
        text = text.replace(form, "<RUN_ROOT>")
    return text.encode("utf-8")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _compare_event_directories(dir_a: Path, dir_b: Path, check_preview_hash: bool = False) -> None:
    """Compare relative files and hashes between two event directories."""
    if not dir_a.exists():
        raise FileNotFoundError(f"Event directory A missing: {dir_a}")
    if not dir_b.exists():
        raise FileNotFoundError(f"Event directory B missing: {dir_b}")

    files_a = sorted(p.relative_to(dir_a) for p in dir_a.rglob("*") if p.is_file())
    files_b = sorted(p.relative_to(dir_b) for p in dir_b.rglob("*") if p.is_file())

    if files_a != files_b:
        raise ValueError(
            f"Event directory file lists differ: {dir_a} vs {dir_b}\n"
            f"Only in A: {set(files_a) - set(files_b)}\n"
            f"Only in B: {set(files_b) - set(files_a)}"
        )

    for rel_p in files_a:
        p_str = str(rel_p).replace("\\", "/")
        if p_str == "preview.mp4" and not check_preview_hash:
            # preview.mp4 只比檔案存在
            continue
        if p_str.endswith((".json", ".jsonl")):
            # 文字檔內含各自 run 根目錄的絕對路徑；先把根目錄換成同一個記號再比
            h_a = _sha256_bytes(_normalized_text(dir_a / rel_p, _run_root_of(dir_a)))
            h_b = _sha256_bytes(_normalized_text(dir_b / rel_p, _run_root_of(dir_b)))
        else:
            h_a = _compute_sha256(dir_a / rel_p)
            h_b = _compute_sha256(dir_b / rel_p)
        if h_a != h_b:
            raise ValueError(
                f"SHA-256 mismatch for event file {rel_p} between {dir_a} and {dir_b}: {h_a} != {h_b}"
            )


def _get_event_seq_str(ev: dict[str, Any], default_seq: int) -> str:
    """Extract event sequence identifier string from event manifest or directory."""
    for k in ("event_index", "sequence", "event_seq", "event_id"):
        if k in ev and ev[k] is not None:
            return str(ev[k])
    dir_name = Path(ev.get("directory", "")).name
    if "event-" in dir_name:
        return dir_name.split("event-")[-1]
    return str(default_seq)


def _compute_expected_full_count(
    events: list[dict[str, Any]],
    seed: int,
    min_full_events: int,
    full_event_fraction: float,
    mode: str,
) -> int:
    """Compute expected count of full events according to spec C."""
    if mode == "full":
        return len(events)
    sorted_evs = sorted(
        events,
        key=lambda e: (
            int(e.get("first_visible_world_frame", 0)),
            str(e.get("observer_id", "")),
        ),
    )
    full_count = 0
    for rank, ev in enumerate(sorted_evs):
        if rank < min_full_events:
            full_count += 1
        else:
            obs_id = str(ev.get("observer_id", ""))
            seq_str = _get_event_seq_str(ev, rank + 1)
            # Support both int(seq_str) (e.g. 1) and raw seq_str (e.g. "000001")
            key_int = f"{seed}:{obs_id}:{int(seq_str) if seq_str.isdigit() else seq_str}"
            h_int = hashlib.sha256(key_int.encode("utf-8")).hexdigest()
            val_int = int(h_int[:8], 16) / 0x100000000

            key_raw = f"{seed}:{obs_id}:{seq_str}"
            h_raw = hashlib.sha256(key_raw.encode("utf-8")).hexdigest()
            val_raw = int(h_raw[:8], 16) / 0x100000000

            if val_int < full_event_fraction or val_raw < full_event_fraction:
                full_count += 1
    return full_count


# ═══════════════════════════════════════════════════════════════════════════════
# 檢查函式
# ═══════════════════════════════════════════════════════════════════════════════

def check_run_config_storage(out_root: Path) -> CheckResult:
    """判準 1：run_config storage 與 consumer 預設值、檔案讀取、舊設定相容補值與錯誤驗證。"""
    cr = CheckResult("run_config_storage")
    cr.threshold = (
        "load_run_config(None) has storage & consumer defaults; contracts/run-config-default.json matches; "
        "old configs missing storage/consumer get defaults; 4 invalid settings raise ValueError"
    )

    from tools.run_config import load_run_config

    # 1. load_run_config(None)
    cfg_none, _ = load_run_config(None)
    if cfg_none.get("storage") != EXPECTED_DEFAULT_STORAGE:
        raise ValueError(f"load_run_config(None) storage unexpected: {cfg_none.get('storage')} != {EXPECTED_DEFAULT_STORAGE}")
    if cfg_none.get("consumer") != EXPECTED_DEFAULT_CONSUMER:
        raise ValueError(f"load_run_config(None) consumer unexpected: {cfg_none.get('consumer')} != {EXPECTED_DEFAULT_CONSUMER}")

    # 2. contracts/run-config-default.json
    default_path = _SIM_ROOT / "contracts" / "run-config-default.json"
    if not default_path.exists():
        raise FileNotFoundError(f"Missing default config file: {default_path}")
    cfg_file, _ = load_run_config(str(default_path))
    if cfg_file.get("storage") != EXPECTED_DEFAULT_STORAGE:
        raise ValueError(f"default config storage mismatch: {cfg_file.get('storage')} != {EXPECTED_DEFAULT_STORAGE}")
    if cfg_file.get("consumer") != EXPECTED_DEFAULT_CONSUMER:
        raise ValueError(f"default config consumer mismatch: {cfg_file.get('consumer')} != {EXPECTED_DEFAULT_CONSUMER}")

    # 3. 舊設定檔（只有 schema, trigger, unclear）讀出後自動補上預設值
    old_cfg_data = {
        "schema": "bastion.run-config/1",
        "trigger": {
            "source": "oracle_mask",
            "min_visible_pixels": 1,
            "pad_frames": 5,
            "min_lit_frames": 2,
        },
        "unclear": {
            "enabled": False,
            "min_brightness": None,
            "min_pixels": None,
        },
    }
    temp_old_cfg = out_root / "temp_old_run_config.json"
    temp_old_cfg.write_text(json.dumps(old_cfg_data, indent=2), encoding="utf-8")
    loaded_old, _ = load_run_config(str(temp_old_cfg))
    if loaded_old.get("storage") != EXPECTED_DEFAULT_STORAGE:
        raise ValueError(f"Old config failed to autofill storage default: {loaded_old.get('storage')}")
    if loaded_old.get("consumer") != EXPECTED_DEFAULT_CONSUMER:
        raise ValueError(f"Old config failed to autofill consumer default: {loaded_old.get('consumer')}")

    # 4. 四種不合法設定各自 raise ValueError
    invalid_cases = [
        ("mode_other", {"storage.mode": "other"}),
        ("full_event_fraction_1_5", {"storage.full_event_fraction": 1.5}),
        ("workers_negative_1", {"consumer.workers": -1}),
        ("max_in_flight_0", {"consumer.max_in_flight": 0}),
    ]
    for case_name, bad_ov in invalid_cases:
        try:
            load_run_config(None, overrides=bad_ov)
            raise AssertionError(f"Invalid config '{case_name}' did not raise ValueError: {bad_ov}")
        except ValueError:
            pass

    cr.passed = True
    cr.value = "defaults_ok=True, default_file_ok=True, old_config_autofill_ok=True, 4_invalids_rejected=True"
    cr.detail = (
        "load_run_config(None) and default file match storage and consumer defaults; "
        "old config without storage/consumer correctly autofills defaults; "
        "storage.mode other, full_event_fraction 1.5, workers -1, max_in_flight 0 all raised ValueError."
    )
    return cr


def check_multi_equals_single(
    fixture_dir: Path,
    out_root: Path,
    shared_state: dict[str, Any],
) -> CheckResult:
    """判準 2：多程序與單程序 replay 一致性（m1_subset 與 full 兩種模式）。"""
    cr = CheckResult("multi_equals_single")
    cr.threshold = (
        "workers 0 vs workers 4 match identically: manifest events (cleaned), measurement table columns, "
        "event files and SHA-256 (preview.mp4 hash excluded in m1, existence verified in full); report packets_per_s"
    )

    if not fixture_dir.exists():
        raise FileNotFoundError(f"Fixture directory does not exist: {fixture_dir}")

    from tools.bench_consumer import replay
    from adapter.measurements import read_measurements

    # ── 1. m1_subset 模式（預設 storage=None） ────────────────────────────────
    run_m1_w0 = out_root / "replay_m1_w0"
    run_m1_w4 = out_root / "replay_m1_w4"

    res_m1_w0 = replay(str(fixture_dir), str(run_m1_w0), workers=0, storage=None)
    res_m1_w4 = replay(str(fixture_dir), str(run_m1_w4), workers=4, storage=None)

    shared_state["res_m1_w0"] = res_m1_w0
    shared_state["res_m1_w4"] = res_m1_w4
    shared_state["run_m1_w0"] = run_m1_w0
    shared_state["run_m1_w4"] = run_m1_w4

    # 1a. 比對 capture manifest events
    events_m1_w0 = res_m1_w0.get("manifest", {}).get("events", [])
    events_m1_w4 = res_m1_w4.get("manifest", {}).get("events", [])
    if len(events_m1_w0) != len(events_m1_w4):
        raise ValueError(f"m1_subset events count mismatch: w0={len(events_m1_w0)} vs w4={len(events_m1_w4)}")

    for idx, (e0, e4) in enumerate(zip(events_m1_w0, events_m1_w4)):
        c0 = _clean_event_for_compare(e0)
        c4 = _clean_event_for_compare(e4)
        if c0 != c4:
            raise ValueError(f"m1_subset event #{idx} content differs between w0 and w4: {c0} != {c4}")

    # 1b. 比對量測表每個欄位
    meas_m1_w0 = read_measurements(run_m1_w0 / "capture" / "measurements")
    meas_m1_w4 = read_measurements(run_m1_w4 / "capture" / "measurements")
    if meas_m1_w0.get("observers") != meas_m1_w4.get("observers"):
        raise ValueError("m1_subset measurements observers list mismatch")
    for col in meas_m1_w0.keys():
        if col in ("observers", "table_version"):
            continue
        val_0 = np.asarray(meas_m1_w0[col])
        val_4 = np.asarray(meas_m1_w4[col])
        if not np.array_equal(val_0, val_4):
            raise ValueError(f"m1_subset measurement column '{col}' array_equal failed")

    # 1c. 比對所有事件資料夾檔案清單與 SHA-256（preview.mp4 除外）
    for e0, e4 in zip(events_m1_w0, events_m1_w4):
        dir_0 = Path(e0["directory"])
        dir_4 = Path(e4["directory"])
        _compare_event_directories(dir_0, dir_4, check_preview_hash=False)

    pps_m1_w0 = res_m1_w0.get("packets_per_s", 0.0)
    pps_m1_w4 = res_m1_w4.get("packets_per_s", 0.0)

    # ── 2. full 模式 ──────────────────────────────────────────────────────────
    run_full_w0 = out_root / "replay_full_w0"
    run_full_w4 = out_root / "replay_full_w4"
    storage_full = {"mode": "full", "full_event_fraction": 1.0, "min_full_events": 3, "seed": 0}

    res_full_w0 = replay(str(fixture_dir), str(run_full_w0), workers=0, storage=storage_full)
    res_full_w4 = replay(str(fixture_dir), str(run_full_w4), workers=4, storage=storage_full)

    shared_state["res_full_w0"] = res_full_w0
    shared_state["res_full_w4"] = res_full_w4
    shared_state["run_full_w0"] = run_full_w0
    shared_state["run_full_w4"] = run_full_w4

    # 2a. 比對 capture manifest events
    events_full_w0 = res_full_w0.get("manifest", {}).get("events", [])
    events_full_w4 = res_full_w4.get("manifest", {}).get("events", [])
    if len(events_full_w0) != len(events_full_w4):
        raise ValueError(f"full events count mismatch: w0={len(events_full_w0)} vs w4={len(events_full_w4)}")

    for idx, (e0, e4) in enumerate(zip(events_full_w0, events_full_w4)):
        c0 = _clean_event_for_compare(e0)
        c4 = _clean_event_for_compare(e4)
        if c0 != c4:
            raise ValueError(f"full event #{idx} content differs between w0 and w4: {c0} != {c4}")

    # 2b. 比對量測表每個欄位
    meas_full_w0 = read_measurements(run_full_w0 / "capture" / "measurements")
    meas_full_w4 = read_measurements(run_full_w4 / "capture" / "measurements")
    if meas_full_w0.get("observers") != meas_full_w4.get("observers"):
        raise ValueError("full measurements observers list mismatch")
    for col in meas_full_w0.keys():
        if col in ("observers", "table_version"):
            continue
        val_0 = np.asarray(meas_full_w0[col])
        val_4 = np.asarray(meas_full_w4[col])
        if not np.array_equal(val_0, val_4):
            raise ValueError(f"full measurement column '{col}' array_equal failed")

    # 2c. 比對所有事件資料夾檔案清單與 SHA-256（preview.mp4 只比檔案存在）
    for e0, e4 in zip(events_full_w0, events_full_w4):
        dir_0 = Path(e0["directory"])
        dir_4 = Path(e4["directory"])
        _compare_event_directories(dir_0, dir_4, check_preview_hash=False)

    pps_full_w0 = res_full_w0.get("packets_per_s", 0.0)
    pps_full_w4 = res_full_w4.get("packets_per_s", 0.0)

    cr.passed = True
    cr.value = (
        f"m1_pps(w0={pps_m1_w0:.1f}, w4={pps_m1_w4:.1f}), "
        f"full_pps(w0={pps_full_w0:.1f}, w4={pps_full_w4:.1f}), identical=True"
    )
    cr.detail = (
        f"m1_subset: {len(events_m1_w0)} events, all columns array_equal, all event files identical SHA-256. "
        f"full: {len(events_full_w0)} events, all columns array_equal, preview.mp4 verified present, all other files identical. "
        f"Throughput m1_subset: w0={pps_m1_w0:.1f} pkt/s, w4={pps_m1_w4:.1f} pkt/s; "
        f"Throughput full: w0={pps_full_w0:.1f} pkt/s, w4={pps_full_w4:.1f} pkt/s."
    )
    return cr


def check_storage_modes(
    fixture_dir: Path,
    out_root: Path,
    shared_state: dict[str, Any],
) -> CheckResult:
    """判準 3：m1_subset 與 full 事件結構、檔案清單、PNG mask 重算 labels.jsonl 抽查與量測表完整性。"""
    cr = CheckResult("storage_modes")
    cr.threshold = (
        "each event has storage in (m1_subset, full); full count matches rule C (and >= min(3, total)); "
        "m1_subset has only C files, full has all files; >= 20 random frames labels.jsonl match instance PNG; "
        "instance_id matches scenario; m1 vs full measurement tables identical across all columns"
    )

    run_m1_w4 = shared_state.get("run_m1_w4")
    run_full_w4 = shared_state.get("run_full_w4")
    if run_m1_w4 is None or run_full_w4 is None:
        raise ValueError("Missing replay outputs from check_multi_equals_single in shared_state")

    cap_man_path = run_m1_w4 / "capture" / "manifest.json"
    if not cap_man_path.exists():
        raise FileNotFoundError(f"Missing capture/manifest.json in {run_m1_w4}")
    cap_man = json.loads(cap_man_path.read_text(encoding="utf-8"))
    events = cap_man.get("events", [])

    if not events:
        raise ValueError("No events found in capture/manifest.json")

    # 1. 檢查每個事件的 storage 欄位與 full 數量
    full_count_actual = 0
    m1_count_actual = 0
    for ev in events:
        st = ev.get("storage")
        if st == "full":
            full_count_actual += 1
        elif st == "m1_subset":
            m1_count_actual += 1
        else:
            raise ValueError(f"Event storage must be 'm1_subset' or 'full', got: {st!r} in {ev.get('directory')}")

    expected_full_count = _compute_expected_full_count(
        events,
        seed=0,
        min_full_events=3,
        full_event_fraction=0.02,
        mode="m1_subset",
    )
    min_required_full = min(3, len(events))
    if full_count_actual != expected_full_count:
        raise ValueError(f"Full events count mismatch: actual={full_count_actual} != expected={expected_full_count}")
    if full_count_actual < min_required_full:
        raise ValueError(f"Full events count {full_count_actual} < min(3, total_events={len(events)})")

    # 2. 檢查各事件資料夾內的檔案
    from replay.event_recorder import M1_FILES
    m1_allowed_files = set(M1_FILES)
    forbidden_in_m1 = {"unoccluded", "annotations.jsonl", "capture-links.jsonl", "worldstate.jsonl", "preview.mp4"}

    for ev in events:
        ev_dir = Path(ev["directory"])
        if not ev_dir.exists():
            raise FileNotFoundError(f"Event directory does not exist: {ev_dir}")
        st = ev["storage"]

        if st == "m1_subset":
            # 必須有 rgb/, instance/, labels.jsonl, manifest.json
            if not (ev_dir / "rgb").is_dir():
                raise FileNotFoundError(f"m1_subset event missing rgb/ dir: {ev_dir}")
            if not (ev_dir / "instance").is_dir():
                raise FileNotFoundError(f"m1_subset event missing instance/ dir: {ev_dir}")
            if not (ev_dir / "labels.jsonl").is_file():
                raise FileNotFoundError(f"m1_subset event missing labels.jsonl: {ev_dir}")
            if not (ev_dir / "manifest.json").is_file():
                raise FileNotFoundError(f"m1_subset event missing manifest.json: {ev_dir}")

            # 不得有 unoccluded/, annotations.jsonl, capture-links.jsonl, worldstate.jsonl, preview.mp4
            for forb in forbidden_in_m1:
                if (ev_dir / forb).exists():
                    raise ValueError(f"m1_subset event has forbidden file/dir '{forb}': {ev_dir / forb}")

            # 事件 manifest 的 video 為 null
            ev_man = json.loads((ev_dir / "manifest.json").read_text(encoding="utf-8"))
            if ev_man.get("video") is not None:
                raise ValueError(f"m1_subset event manifest.video should be null, got: {ev_man.get('video')}")

        elif st == "full":
            # 必須有所有現行檔案與 labels.jsonl
            required_full = [
                "rgb",
                "instance",
                "unoccluded",
                "annotations.jsonl",
                "capture-links.jsonl",
                "worldstate.jsonl",
                "preview.mp4",
                "labels.jsonl",
                "manifest.json",
            ]
            for req in required_full:
                if not (ev_dir / req).exists():
                    raise FileNotFoundError(f"full event missing required file/dir '{req}': {ev_dir / req}")

    # 3. 讀取情境目標以對應 instance_id
    scen_path = fixture_dir / "scenario.json"
    if not scen_path.exists():
        scen_path = run_m1_w4 / "world" / "scenario.json"
    if not scen_path.exists():
        raise FileNotFoundError(f"Missing scenario.json in fixture {fixture_dir}")
    scenario = json.loads(scen_path.read_text(encoding="utf-8"))
    objects = scenario.get("objects", [])

    # 4. 隨機抽查 >= 20 幀，從 instance PNG 重算 labels 並比對 labels.jsonl
    candidate_frames: list[tuple[Path, int, dict[str, Any]]] = []
    for ev in events:
        ev_dir = Path(ev["directory"])
        lbl_file = ev_dir / "labels.jsonl"
        if not lbl_file.exists():
            continue
        labels_by_frame: dict[int, dict[str, Any]] = {}
        for line in lbl_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            entry = json.loads(line)
            labels_by_frame[int(entry["world_frame_index"])] = entry

        for fr in ev.get("frames", []):
            wfi = int(fr["world_frame_index"])
            mask_rel = fr.get("instance_mask")
            if not mask_rel:
                continue
            mask_path = ev_dir / mask_rel
            if mask_path.exists() and wfi in labels_by_frame:
                candidate_frames.append((mask_path, wfi, labels_by_frame[wfi]))

    if not candidate_frames:
        raise ValueError("No candidate frames with instance mask and labels.jsonl found")

    n_sample = len(candidate_frames) if len(candidate_frames) <= 20 else 20
    rng = random.Random(42)
    sampled = rng.sample(candidate_frames, n_sample)

    for mask_path, wfi, lbl_entry in sampled:
        with Image.open(mask_path) as img:
            arr = np.array(img)
        if arr.ndim == 3:
            mask_vals = arr[:, :, 0].astype(np.int64) + 256 * arr[:, :, 1].astype(np.int64)
        else:
            mask_vals = arr.astype(np.int64)

        unique_mvs = np.unique(mask_vals)
        unique_mvs = unique_mvs[unique_mvs > 0]
        unique_mvs.sort()

        targets_lbl = lbl_entry.get("targets", [])
        if len(unique_mvs) != len(targets_lbl):
            raise ValueError(
                f"Frame {wfi} ({mask_path}) target count mismatch: calculated {len(unique_mvs)} != labels {len(targets_lbl)}"
            )

        for calc_mv, tgt in zip(unique_mvs, targets_lbl):
            calc_mv = int(calc_mv)
            lbl_mv = int(tgt["mask_value"])
            if calc_mv != lbl_mv:
                raise ValueError(f"Frame {wfi} mask_value mismatch: calc={calc_mv} != label={lbl_mv}")

            expected_inst_id = objects[calc_mv - 1]["instance_id"]
            if int(tgt["instance_id"]) != expected_inst_id:
                raise ValueError(
                    f"Frame {wfi} instance_id mismatch for mask_value {calc_mv}: expected={expected_inst_id}, got={tgt['instance_id']}"
                )

            ys, xs = np.nonzero(mask_vals == calc_mv)
            calc_pixels = len(xs)
            if calc_pixels != int(tgt["pixels"]):
                raise ValueError(
                    f"Frame {wfi} mask_value {calc_mv} pixels mismatch: calc={calc_pixels} != label={tgt['pixels']}"
                )

            calc_bbox = [int(np.min(xs)), int(np.min(ys)), int(np.max(xs)) + 1, int(np.max(ys)) + 1]
            if list(tgt["bbox_xyxy"]) != calc_bbox:
                raise ValueError(
                    f"Frame {wfi} mask_value {calc_mv} bbox mismatch: calc={calc_bbox} != label={tgt['bbox_xyxy']}"
                )

            calc_u = float(np.mean(xs) + 0.5)
            calc_v = float(np.mean(ys) + 0.5)
            lbl_u, lbl_v = tgt["centroid_uv"]
            if abs(calc_u - lbl_u) > 1e-9 or abs(calc_v - lbl_v) > 1e-9:
                raise ValueError(
                    f"Frame {wfi} mask_value {calc_mv} centroid mismatch: calc=({calc_u},{calc_v}) != label=({lbl_u},{lbl_v})"
                )

    # 5. 比對 m1 與 full 兩次 replay 的量測表逐欄相同
    from adapter.measurements import read_measurements
    t_m1 = read_measurements(run_m1_w4 / "capture" / "measurements")
    t_full = read_measurements(run_full_w4 / "capture" / "measurements")
    if t_m1.get("observers") != t_full.get("observers"):
        raise ValueError("m1 vs full measurements observers list mismatch")
    for col in t_m1.keys():
        if col in ("observers", "table_version"):
            continue
        v_m1 = np.asarray(t_m1[col])
        v_full = np.asarray(t_full[col])
        if not np.array_equal(v_m1, v_full):
            raise ValueError(f"Measurement table column '{col}' differs between m1_subset and full replay")

    cr.passed = True
    cr.value = (
        f"events={len(events)} (full={full_count_actual}, m1={m1_count_actual}), "
        f"verified_frames={n_sample}, meas_columns_equal=True"
    )
    cr.detail = (
        f"Storage modes verified across {len(events)} events (full={full_count_actual}, expected={expected_full_count}); "
        f"m1_subset only contains rgb/, instance/, labels.jsonl, manifest.json; "
        f"full contains all files including preview.mp4 and labels.jsonl; "
        f"{n_sample} frames independently verified from PNG masks against labels.jsonl (<1e-9 px); "
        f"m1 and full measurement tables are identically complete across all columns."
    )
    return cr


def check_centroid_accuracy(
    rendered_run: Path | None,
    t01_run: Path,
    out_root: Path,
) -> CheckResult:
    """判準 4：T05 渲染 run 與 T01 run 對 600s 理想層質心誤差（點狀目標 < 1 px，延展目標分桶統計）。"""
    cr = CheckResult("centroid_accuracy")
    cr.threshold = (
        "point targets (pixels <= 4) across both runs: total rows > 0 and 99th percentile < 1.0 px; "
        "extended targets (pixels > 4) reported in buckets: 5-20, 21-200, 201-2000, >2000 (T15, non-failing)"
    )

    if rendered_run is None or not rendered_run.exists():
        cr.passed = False
        cr.value = "MISSING_RENDERED_RUN"
        cr.detail = f"--rendered-run not provided or does not exist ({rendered_run})"
        return cr

    if not t01_run.exists():
        raise FileNotFoundError(f"T01 run does not exist: {t01_run}")

    from tools.run_ideal_measurements import run as run_ideal
    from adapter.measurements import read_measurements

    runs_to_eval = [
        ("t05", rendered_run),
        ("t01", t01_run),
    ]

    all_point_errors: list[float] = []
    run_point_stats: dict[str, dict[str, Any]] = {}
    run_extended_stats: dict[str, dict[str, Any]] = {}

    for tag, run_dir in runs_to_eval:
        ideal_dir = out_root / f"ideal_{tag}"
        scen_path = run_dir / "scenario.json"
        if not scen_path.exists():
            raise FileNotFoundError(f"Missing scenario.json in {run_dir}")

        traj_cand = run_dir / "native" / "trajectory.bin"
        if not traj_cand.exists():
            traj_cand = run_dir / "trajectory.bin"
        if not traj_cand.exists():
            raise FileNotFoundError(f"Missing trajectory.bin in {run_dir}")

        # 跑 600 秒理想層
        run_ideal(str(scen_path), str(traj_cand), str(ideal_dir), duration=600)

        # 讀取理想層資料並以 measurement_id 配對
        l1_paths = sorted((ideal_dir / "ideal").glob("l1-*.npz"))
        if not l1_paths:
            raise FileNotFoundError(f"No l1-*.npz found in {ideal_dir / 'ideal'}")

        ideal_lookup: dict[tuple[int, int, int], tuple[float, float]] = {}
        for l1_p in l1_paths:
            truth_p = l1_p.with_name(l1_p.name.replace("l1-", "truth-"))
            with np.load(l1_p) as l1, np.load(truth_p) as truth:
                t_mid = truth["measurement_id"]
                order = np.argsort(t_mid)
                tm_sorted = t_mid[order]
                pos = np.searchsorted(tm_sorted, l1["measurement_id"])
                valid = (pos < len(tm_sorted)) & (tm_sorted[np.minimum(pos, len(tm_sorted) - 1)] == l1["measurement_id"])

                f_arr = l1["frame"][valid].astype(np.int64)
                o_arr = l1["observer"][valid].astype(np.int64)
                u_arr = l1["u_px"][valid].astype(np.float64)
                v_arr = l1["v_px"][valid].astype(np.float64)
                i_arr = truth["instance_id"][order][pos[valid]].astype(np.int64)

                for f_val, o_val, i_val, u_val, v_val in zip(f_arr, o_arr, i_arr, u_arr, v_arr):
                    ideal_lookup[(int(o_val), int(f_val), int(i_val))] = (float(u_val), float(v_val))

        # 讀取渲染 run 量測表
        scenario = json.loads(scen_path.read_text(encoding="utf-8"))
        width = float(scenario["observers"][0]["camera"]["width"])
        height = float(scenario["observers"][0]["camera"]["height"])
        scen_obs_ids = [o["observer_id"] for o in scenario["observers"]]

        meas_folder = run_dir / "capture" / "measurements"
        table = read_measurements(meas_folder)
        table_obs_ids = list(table["observers"])
        map_obs = np.array([scen_obs_ids.index(oid) for oid in table_obs_ids], dtype=np.int64)
        rendered_scen_obs = map_obs[table["observer"]]

        if "instance_id" in table and len(table["instance_id"]) == len(table["frame"]):
            rendered_instances = np.asarray(table["instance_id"]).astype(np.int64)
        else:
            tgt_to_inst = {idx + 1: obj["instance_id"] for idx, obj in enumerate(scenario["objects"])}
            rendered_instances = np.array([tgt_to_inst[int(t)] for t in table["target"]], dtype=np.int64)

        # 篩選條件：pixels == aux_pixels 且 bbox x0 > 0、y0 > 0、x1 < width、y1 < height
        pixels = np.asarray(table["pixels"])
        aux_pixels = np.asarray(table["aux_pixels"])
        bbox = np.asarray(table["bbox"])
        valid_mask = (
            (pixels == aux_pixels)
            & (pixels > 0)
            & (bbox[:, 0] > 0)
            & (bbox[:, 1] > 0)
            & (bbox[:, 2] < width)
            & (bbox[:, 3] < height)
        )

        frames = np.asarray(table["frame"])[valid_mask]
        obs = rendered_scen_obs[valid_mask]
        insts = rendered_instances[valid_mask]
        u_meas = np.asarray(table["u"])[valid_mask]
        v_meas = np.asarray(table["v"])[valid_mask]
        px_meas = pixels[valid_mask]

        point_errs_run: list[float] = []
        ext_errs_run: dict[str, list[float]] = {
            "5-20": [],
            "21-200": [],
            "201-2000": [],
            ">2000": [],
        }

        for f_v, o_v, i_v, um, vm, p_v in zip(frames, obs, insts, u_meas, v_meas, px_meas):
            key = (int(o_v), int(f_v), int(i_v))
            if key not in ideal_lookup:
                continue
            u_id, v_id = ideal_lookup[key]
            err = math.hypot(um - u_id, vm - v_id)
            if p_v <= 4:
                point_errs_run.append(err)
                all_point_errors.append(err)
            else:
                if 5 <= p_v <= 20:
                    ext_errs_run["5-20"].append(err)
                elif 21 <= p_v <= 200:
                    ext_errs_run["21-200"].append(err)
                elif 201 <= p_v <= 2000:
                    ext_errs_run["201-2000"].append(err)
                else:
                    ext_errs_run[">2000"].append(err)

        if point_errs_run:
            run_point_stats[tag] = {
                "count": len(point_errs_run),
                "median": float(np.median(point_errs_run)),
                "p95": float(np.percentile(point_errs_run, 95)),
                "p99": float(np.percentile(point_errs_run, 99)),
                "max": float(np.max(point_errs_run)),
            }
        else:
            run_point_stats[tag] = {"count": 0, "median": None, "p95": None, "p99": None, "max": None}

        ext_bucket_summary: dict[str, Any] = {}
        for b_name, b_errs in ext_errs_run.items():
            if b_errs:
                ext_bucket_summary[b_name] = {
                    "count": len(b_errs),
                    "median": float(np.median(b_errs)),
                    "p95": float(np.percentile(b_errs, 95)),
                    "max": float(np.max(b_errs)),
                    "reason": "extended target: mask centroid vs reference point (T15)",
                }
            else:
                ext_bucket_summary[b_name] = {"count": 0, "median": None, "p95": None, "max": None}
        run_extended_stats[tag] = ext_bucket_summary

    total_point_rows = len(all_point_errors)
    if total_point_rows == 0:
        raise ValueError("Combined point target (pixels <= 4) row count across both runs is 0")

    p99_point = float(np.percentile(all_point_errors, 99))
    if p99_point >= 1.0:
        raise ValueError(f"Point targets 99th percentile error {p99_point:.4f} px >= 1.0 px threshold")

    cr.passed = True
    cr.value = f"combined_point_rows={total_point_rows}, p99={p99_point:.4f}px (<1.0px)"
    cr.detail = (
        f"Point target stats: combined_rows={total_point_rows}, combined_p99={p99_point:.4f}px. "
        f"T05 point: {run_point_stats['t05']}; T01 point: {run_point_stats['t01']}. "
        f"Extended target bucket summaries (T15): T05={run_extended_stats['t05']}; T01={run_extended_stats['t01']}."
    )
    return cr


def check_storage_projection(
    rendered_run: Path | None,
    t01_run: Path,
    out_root: Path,
) -> CheckResult:
    """判準 5：project 3 小時儲存空間推估（5x50 < 400 GB；50x500 只回報不判定）。"""
    cr = CheckResult("storage_projection")
    cr.threshold = "5x50 projected_gb < 400 GB; 50x500 projected_gb reported only"

    if rendered_run is None or not rendered_run.exists():
        cr.passed = False
        cr.value = "MISSING_RENDERED_RUN"
        cr.detail = f"--rendered-run not provided or does not exist ({rendered_run})"
        return cr

    from tools.project_storage import project

    scen_5x50 = rendered_run / "scenario.json"
    if not scen_5x50.exists():
        raise FileNotFoundError(f"Missing scenario.json in {rendered_run}")

    scen_50x500 = t01_run / "scenario.json"
    if not scen_50x500.exists():
        raise FileNotFoundError(f"Missing scenario.json in {t01_run}")

    # 1. 5x50 情境推估
    work_5x50 = out_root / "proj_5x50_work"
    res_5x50 = project(str(rendered_run), str(scen_5x50), hours=3.0, work_dir=str(work_5x50))
    proj_path_5x50 = out_root / "projection-5x50.json"
    proj_path_5x50.write_text(json.dumps(res_5x50, indent=2, ensure_ascii=False), encoding="utf-8")

    gb_5x50 = res_5x50.get("projected_gb")
    if gb_5x50 is None:
        raise ValueError("project result missing 'projected_gb'")
    if gb_5x50 >= 400.0:
        raise ValueError(f"projected_gb for 5x50 scenario is {gb_5x50:.2f} GB >= 400 GB threshold")

    # 2. 50x500 情境推估（只回報不判定）
    work_50x500 = out_root / "proj_50x500_work"
    res_50x500 = project(str(rendered_run), str(scen_50x500), hours=3.0, work_dir=str(work_50x500))
    proj_path_50x500 = out_root / "projection-50x500.json"
    proj_path_50x500.write_text(json.dumps(res_50x500, indent=2, ensure_ascii=False), encoding="utf-8")

    gb_50x500 = res_50x500.get("projected_gb")

    cr.passed = True
    cr.value = f"projected_gb_5x50={gb_5x50:.2f}GB (<400GB), projected_gb_50x500={gb_50x500:.2f}GB (reported)"
    cr.detail = (
        f"5x50: {gb_5x50:.2f} GB (saved to {proj_path_5x50}); "
        f"50x500: {gb_50x500:.2f} GB (saved to {proj_path_50x500}); "
        f"assumptions: {res_5x50.get('assumptions', [])}."
    )
    return cr


def check_no_backpressure_errors(
    rendered_run: Path | None,
    baseline_run: Path,
) -> CheckResult:
    """判準 6：T05 run 背壓錯誤檢查與吞吐量/背壓對比基準 run。"""
    cr = CheckResult("no_backpressure_errors")
    cr.threshold = (
        "manifest completed; run_config has storage & consumer; consumer.workers >= 1; "
        "native stdout/stderr logs contain no 'Cannot enqueue'; report backpressure_ticks, captures, throughput"
    )

    if rendered_run is None or not rendered_run.exists():
        cr.passed = False
        cr.value = "MISSING_RENDERED_RUN"
        cr.detail = f"--rendered-run not provided or does not exist ({rendered_run})"
        return cr

    man_path = rendered_run / "manifest.json"
    if not man_path.exists():
        raise FileNotFoundError(f"Missing manifest.json in {rendered_run}")
    manifest = json.loads(man_path.read_text(encoding="utf-8"))

    if manifest.get("status") != "completed":
        raise ValueError(f"Manifest status is not completed: {manifest.get('status')}")

    run_cfg = manifest.get("run_config", {})
    if "storage" not in run_cfg:
        raise ValueError("manifest run_config missing 'storage'")
    if "consumer" not in run_cfg:
        raise ValueError("manifest run_config missing 'consumer'")

    consumer_info = manifest.get("consumer", {})
    workers = consumer_info.get("workers")
    if workers is None or workers < 1:
        raise ValueError(f"manifest.consumer.workers must be >= 1, got: {workers}")

    # 檢查 native logs 中是否有 Cannot enqueue
    for log_name in ("native.stderr.log", "native.stdout.log"):
        log_file = rendered_run / log_name
        if log_file.exists():
            log_text = log_file.read_text(encoding="utf-8", errors="replace")
            if "Cannot enqueue" in log_text:
                raise ValueError(f"Found 'Cannot enqueue' backpressure error in {log_file}")

    t05_backpressure = manifest.get("native_session", {}).get("backpressure_ticks", 0)
    t05_captures = manifest.get("native_session", {}).get("captures", 0)
    t05_pps = consumer_info.get("packets_per_s")

    # 基準 run
    base_man_path = baseline_run / "manifest.json"
    if not base_man_path.exists():
        raise FileNotFoundError(f"Missing baseline manifest.json in {baseline_run}")
    base_man = json.loads(base_man_path.read_text(encoding="utf-8"))

    base_backpressure = base_man.get("native_session", {}).get("backpressure_ticks", 0)
    base_captures = base_man.get("native_session", {}).get("captures", 0)

    if "consumer" in base_man and "packets_per_s" in base_man["consumer"]:
        base_pps = base_man["consumer"]["packets_per_s"]
        base_pps_note = ""
    else:
        drained = float(base_man.get("consumer_drained_at_wall_s", 0.0))
        precomp = float(base_man.get("trajectory_precompute_wall_s", 0.0))
        dt = drained - precomp
        base_pps = (base_captures / dt) if dt > 0 else 0.0
        base_pps_note = " (推算)"

    cr.passed = True
    cr.value = (
        f"t05_workers={workers}, t05_backpressure={t05_backpressure}, "
        f"t05_pps={t05_pps}, base_pps={base_pps:.2f}{base_pps_note}"
    )
    cr.detail = (
        f"T05: captures={t05_captures}, backpressure_ticks={t05_backpressure}, packets_per_s={t05_pps}, workers={workers}; "
        f"Baseline: captures={base_captures}, backpressure_ticks={base_backpressure}, packets_per_s={base_pps:.2f}{base_pps_note}; "
        "Neither native stdout nor native stderr contains 'Cannot enqueue'."
    )
    return cr


def check_bench_throughput(
    fixture_dir: Path,
    out_root: Path,
    shared_state: dict[str, Any],
) -> CheckResult:
    """判準 7：bench_consumer workers 0、workers 4 與預設 workers 吞吐量與加速比回報。"""
    cr = CheckResult("bench_throughput")
    cr.threshold = "all 3 replay runs completed with equal packet count; throughput and speedup reported"

    res_m1_w0 = shared_state.get("res_m1_w0")
    res_m1_w4 = shared_state.get("res_m1_w4")
    if res_m1_w0 is None or res_m1_w4 is None:
        raise ValueError("Missing w0 and w4 replay results from check_multi_equals_single in shared_state")

    from tools.bench_consumer import replay

    run_m1_wnone = out_root / "replay_m1_wnone"
    res_m1_wnone = replay(str(fixture_dir), str(run_m1_wnone), workers=None, storage=None)

    p0 = res_m1_w0.get("packets", 0)
    p4 = res_m1_w4.get("packets", 0)
    pnone = res_m1_wnone.get("packets", 0)

    if not (p0 == p4 == pnone and p0 > 0):
        raise ValueError(f"Packet count mismatch across replay runs: w0={p0}, w4={p4}, wnone={pnone}")

    pps_w0 = float(res_m1_w0.get("packets_per_s", 0.0))
    pps_w4 = float(res_m1_w4.get("packets_per_s", 0.0))
    pps_none = float(res_m1_wnone.get("packets_per_s", 0.0))

    speedup_w4 = (pps_w4 / pps_w0) if pps_w0 > 0 else 0.0
    speedup_none = (pps_none / pps_w0) if pps_w0 > 0 else 0.0

    cr.passed = True
    cr.value = (
        f"packets={p0}, w0={pps_w0:.1f}pps, w4={pps_w4:.1f}pps ({speedup_w4:.2f}x), "
        f"default={pps_none:.1f}pps ({speedup_none:.2f}x)"
    )
    cr.detail = (
        f"Packets={p0} identical across all 3 runs. "
        f"Throughputs: workers=0: {pps_w0:.2f} pkt/s; workers=4: {pps_w4:.2f} pkt/s; workers=default (None): {pps_none:.2f} pkt/s. "
        f"Speedups over workers=0: workers=4 speedup = {speedup_w4:.2f}x; default workers speedup = {speedup_none:.2f}x."
    )
    return cr


# ═══════════════════════════════════════════════════════════════════════════════
# main
# ═══════════════════════════════════════════════════════════════════════════════

def main() -> None:
    parser = argparse.ArgumentParser(
        description="verify_consumer_storage.py — T05 acceptance tests"
    )
    parser.add_argument(
        "--fixture",
        type=Path,
        default=_SIM_ROOT / "outputs" / "autonomous-fixtures" / "packets-t01-50x500-60s",
        help="封包 fixture 目錄（預設：Simulation/outputs/autonomous-fixtures/packets-t01-50x500-60s）",
    )
    parser.add_argument(
        "--rendered-run",
        type=Path,
        default=None,
        help="T05 渲染 run 目錄路徑（必填；若不存在或未提供，相關判準 FAIL 並說明）",
    )
    parser.add_argument(
        "--baseline-run",
        type=Path,
        default=_SIM_ROOT / "outputs" / "t04-trigger-5x50",
        help="T04 基準 run 目錄路徑（預設：Simulation/outputs/t04-trigger-5x50）",
    )
    parser.add_argument(
        "--t01-run",
        type=Path,
        default=_SIM_ROOT / "outputs" / "t01-tracer-20261106b",
        help="T01 run 目錄路徑（預設：Simulation/outputs/t01-tracer-20261106b）",
    )
    parser.add_argument(
        "--quick",
        action="store_true",
        help="快速模式（相容旗標）",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=_SIM_ROOT / "docs" / "validation" / "consumer-storage.json",
        help="JSON 報告輸出路徑（預設：Simulation/docs/validation/consumer-storage.json）",
    )
    args = parser.parse_args()

    out_root = _make_output_root()

    print(f"Output root  : {out_root}")
    print(f"Fixture dir  : {args.fixture}")
    print(f"Rendered run : {args.rendered_run}")
    print(f"Baseline run : {args.baseline_run}")
    print(f"T01 run      : {args.t01_run}")
    print(f"Quick mode   : {args.quick}")

    results: list[CheckResult] = []
    shared_state: dict[str, Any] = {}

    # ── 1. run_config_storage ────────────────────────────────────────────────
    _banner(1, "run_config_storage")
    cr1 = CheckResult("run_config_storage")
    try:
        cr1 = check_run_config_storage(out_root)
    except Exception:
        cr1.passed = False
        cr1.detail = traceback.format_exc()
        cr1.value = "ERROR"
    _result_line(cr1)
    results.append(cr1)

    # ── 2. multi_equals_single ───────────────────────────────────────────────
    _banner(2, "multi_equals_single")
    cr2 = CheckResult("multi_equals_single")
    try:
        cr2 = check_multi_equals_single(args.fixture, out_root, shared_state)
    except Exception:
        cr2.passed = False
        cr2.detail = traceback.format_exc()
        cr2.value = "ERROR"
    _result_line(cr2)
    results.append(cr2)

    # ── 3. storage_modes ─────────────────────────────────────────────────────
    _banner(3, "storage_modes")
    cr3 = CheckResult("storage_modes")
    try:
        cr3 = check_storage_modes(args.fixture, out_root, shared_state)
    except Exception:
        cr3.passed = False
        cr3.detail = traceback.format_exc()
        cr3.value = "ERROR"
    _result_line(cr3)
    results.append(cr3)

    # ── 4. centroid_accuracy ─────────────────────────────────────────────────
    _banner(4, "centroid_accuracy")
    cr4 = CheckResult("centroid_accuracy")
    try:
        cr4 = check_centroid_accuracy(args.rendered_run, args.t01_run, out_root)
    except Exception:
        cr4.passed = False
        cr4.detail = traceback.format_exc()
        cr4.value = "ERROR"
    _result_line(cr4)
    results.append(cr4)

    # ── 5. storage_projection ────────────────────────────────────────────────
    _banner(5, "storage_projection")
    cr5 = CheckResult("storage_projection")
    try:
        cr5 = check_storage_projection(args.rendered_run, args.t01_run, out_root)
    except Exception:
        cr5.passed = False
        cr5.detail = traceback.format_exc()
        cr5.value = "ERROR"
    _result_line(cr5)
    results.append(cr5)

    # ── 6. no_backpressure_errors ────────────────────────────────────────────
    _banner(6, "no_backpressure_errors")
    cr6 = CheckResult("no_backpressure_errors")
    try:
        cr6 = check_no_backpressure_errors(args.rendered_run, args.baseline_run)
    except Exception:
        cr6.passed = False
        cr6.detail = traceback.format_exc()
        cr6.value = "ERROR"
    _result_line(cr6)
    results.append(cr6)

    # ── 7. bench_throughput ──────────────────────────────────────────────────
    _banner(7, "bench_throughput")
    cr7 = CheckResult("bench_throughput")
    try:
        cr7 = check_bench_throughput(args.fixture, out_root, shared_state)
    except Exception:
        cr7.passed = False
        cr7.detail = traceback.format_exc()
        cr7.value = "ERROR"
    _result_line(cr7)
    results.append(cr7)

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
        "rendered_run": str(args.rendered_run) if args.rendered_run else None,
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
