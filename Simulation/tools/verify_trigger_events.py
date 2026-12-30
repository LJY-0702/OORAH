"""Acceptance tests for T04 trigger config and event consistency (verify_trigger_events.py).

判準：
1. run_config：預設檔讀出的 cfg 等於規格預設值；load_run_config(None) 也相同且 sha256 為 None；
   讀預設檔時 sha256 等於腳本自己算的檔案 SHA-256；overrides {trigger.pad_frames: 7, trigger.min_lit_frames: None}
   後 pad_frames 7、min_lit_frames 仍是 2；四種不合法設定（未知鍵、source 為 other、pad_frames -1、
   unclear enabled true 且兩個門檻 null）各自 raise ValueError；schema 檔三層都有 additionalProperties false。
2. unclear_filter：在暫存資料夾造假 run（capture/measurements 與 capture/manifest.json 的 3 個事件資料夾）：
   事件 1 最大 pixels 10、brightness 0.5；事件 2 最大 pixels 2、brightness 0.5；事件 3 最大 pixels 10、brightness 0.01。
   (a) enabled false → rejected 0、檔案全部原地不動；
   (b) 對另一份副本 enabled true、min_pixels 3、min_brightness 0.1 → 事件 2、3 被移到 _rejected/、事件 1 留下、
       manifest events 剩 1 筆、unclear_rejected 2 筆、移動前後檔案總數相同、量測表檔案 SHA-256 不變。
3. rendered_run_manifest：T04 渲染 run 的 manifest status completed；run_config 通過 load_run_config 檢查；
   unclear 關閉時 unclear_filter.rejected == 0 且沒有 _rejected/ 資料夾；per_camera_events == len(capture manifest events)；
   context_events == len(capture manifest context_events) > 0；每筆 context_event 的 directories 都存在；
   orbit_usable_filter.rejected_events 每筆都有 first_frame、last_frame。
4. context_events_independent：腳本自己從量測表重算每個 (觀測者, instance_id) 的事件（只用 numpy，不 import C），
   與 capture manifest 的 context_events 比對 observer、instance_id、first_visible_frame、last_visible_frame、
   visible_frames 完全相同（排序後比）。
5. compare_rendered_ideal：對 T04 渲染 run 跑 600 秒理想層，呼叫 compare（min_visible_pixels 與 merge_gap_frames 取自 run_config）；
   matched_events > 0；unclassified_frames == 0；unclassified_events == 0。回報各 counts 與 reasons。
   完整結果另存到 <暫存>/compare-t04.json。
6. t01_explanation（說明 401 對 175）：對 T01 run 跑 600 秒理想層並呼叫 compare；PASS 條件：compare 跑完、
   counts.per_camera_events + counts.orbit_filter_rejected == 401、ideal_events > 0、reasons 有內容。
   把 counts、reasons、每小時理想事件數（ideal_events * 6）寫進 value/detail；unclassified 只回報不判定。
   完整結果存 <暫存>/compare-t01.json。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

# ── sys.path：讓 tools.*, adapter.*, blocks.* 等都找得到 ──────────────────────────
_SIM_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_SIM_ROOT))

_TOTAL_CHECKS = 6

EXPECTED_DEFAULT_CONFIG = {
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
    "storage": {
        "mode": "m1_subset",
        "full_event_fraction": 0.02,
        "min_full_events": 3,
        "seed": 0,
        "png_compress_level": 6,
    },
    "consumer": {
        "workers": None,
        "max_in_flight": 32,
        "checkpoint_interval_s": 60,  # T06
    },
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
    p = _SIM_ROOT / "outputs" / f"verify-trigger-events-{ts}"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


# ═══════════════════════════════════════════════════════════════════════════════
# 檢查函式
# ═══════════════════════════════════════════════════════════════════════════════

def check_run_config() -> CheckResult:
    """判準 1：run_config 預設值、檔案讀取、SHA-256、overrides、錯誤驗證與 schema 檢查。"""
    cr = CheckResult("run_config")
    cr.threshold = (
        "default cfg matches spec; load_run_config(None) has sha256=None; default file sha256 matches; "
        "overrides work; 4 invalid configs raise ValueError; schema has additionalProperties: false in 3 layers"
    )

    from tools.run_config import load_run_config

    # 1. load_run_config(None)
    cfg_none, sha_none = load_run_config(None)
    if cfg_none != EXPECTED_DEFAULT_CONFIG:
        raise ValueError(f"load_run_config(None) returned unexpected cfg: {cfg_none} != {EXPECTED_DEFAULT_CONFIG}")
    if sha_none is not None:
        raise ValueError(f"load_run_config(None) sha256 should be None, got: {sha_none}")

    # 2. 預設檔讀取與 SHA-256
    default_path = _SIM_ROOT / "contracts" / "run-config-default.json"
    if not default_path.exists():
        raise FileNotFoundError(f"Missing default config file: {default_path}")
    expected_file_sha = _compute_sha256(default_path)
    cfg_file, sha_file = load_run_config(str(default_path))
    if cfg_file != EXPECTED_DEFAULT_CONFIG:
        raise ValueError(f"load_run_config({default_path}) returned unexpected cfg: {cfg_file} != {EXPECTED_DEFAULT_CONFIG}")
    if sha_file != expected_file_sha:
        raise ValueError(f"sha256 mismatch for default config: {sha_file} != {expected_file_sha}")

    # 3. overrides: trigger.pad_frames: 7, trigger.min_lit_frames: None
    ov = {"trigger.pad_frames": 7, "trigger.min_lit_frames": None}
    cfg_ov, _ = load_run_config(None, overrides=ov)
    if cfg_ov.get("trigger", {}).get("pad_frames") != 7:
        raise ValueError(f"override pad_frames failed: expected 7, got {cfg_ov.get('trigger', {}).get('pad_frames')}")
    if cfg_ov.get("trigger", {}).get("min_lit_frames") != 2:
        raise ValueError(f"override None min_lit_frames failed: expected 2, got {cfg_ov.get('trigger', {}).get('min_lit_frames')}")

    # 4. 四種不合法設定各自 raise ValueError
    invalid_cases = [
        ("unknown_key", {"trigger.unknown_field": 123}),
        ("source_not_oracle_mask", {"trigger.source": "other"}),
        ("pad_frames_negative", {"trigger.pad_frames": -1}),
        ("unclear_enabled_both_null", {"unclear.enabled": True, "unclear.min_brightness": None, "unclear.min_pixels": None}),
    ]
    for case_name, bad_ov in invalid_cases:
        try:
            load_run_config(None, overrides=bad_ov)
            raise AssertionError(f"Invalid config '{case_name}' did not raise ValueError: {bad_ov}")
        except ValueError:
            pass

    # 5. schema 檔三層都有 additionalProperties false
    schema_path = _SIM_ROOT / "contracts" / "schemas" / "run-config-1.schema.json"
    if not schema_path.exists():
        raise FileNotFoundError(f"Missing schema file: {schema_path}")
    schema_doc = json.loads(schema_path.read_text(encoding="utf-8"))
    if schema_doc.get("additionalProperties") is not False:
        raise ValueError("Schema root additionalProperties is not false")
    trigger_schema = schema_doc.get("properties", {}).get("trigger", {})
    if trigger_schema.get("additionalProperties") is not False:
        raise ValueError("Schema trigger property additionalProperties is not false")
    unclear_schema = schema_doc.get("properties", {}).get("unclear", {})
    if unclear_schema.get("additionalProperties") is not False:
        raise ValueError("Schema unclear property additionalProperties is not false")

    cr.passed = True
    cr.value = "default_ok=True, overrides_ok=True, 4_invalids_rejected=True, schema_additional_props_false=True"
    cr.detail = (
        "load_run_config defaults match spec; SHA-256 matches; overrides applied correctly; "
        "unknown key, non-oracle source, negative pad_frames, and unclear with null thresholds all raised ValueError; "
        "schema verifies additionalProperties: false across all 3 layers."
    )
    return cr


def check_unclear_filter(out_root: Path) -> CheckResult:
    """判準 2：unclear_filter 在假 run 上的剔除與移動行為。"""
    cr = CheckResult("unclear_filter")
    cr.threshold = (
        "apply_unclear: enabled=False keeps all 3 events untouched; "
        "enabled=True with min_pixels=3, min_brightness=0.1 moves events 2 & 3 to _rejected/, "
        "keeps event 1, manifest events count=1, unclear_rejected=2, total files unchanged, "
        "measurements SHA-256 unchanged"
    )

    from tools.unclear_filter import apply as apply_unclear

    fake_base = out_root / "fake_run_base"
    meas_dir = fake_base / "capture" / "measurements"
    meas_dir.mkdir(parents=True, exist_ok=True)

    # 1. 建立假量測表 index.json 與 measurements-000001.npz
    index_data = {
        "observers": ["cam_a", "cam_b"],
        "chunks": 1,
        "table_version": 1,
    }
    (meas_dir / "index.json").write_text(json.dumps(index_data, indent=2), encoding="utf-8")

    # 列分佈：
    # 事件 1 (cam_a, frames 10..12): 最大 pixels 10, 最大 brightness 0.5
    # 事件 2 (cam_a, frames 20..22): 最大 pixels 2, 最大 brightness 0.5
    # 事件 3 (cam_b, frames 30..32): 最大 pixels 10, 最大 brightness 0.01
    observer_col = np.array([0, 0, 0, 0, 0, 0, 1, 1, 1], dtype=np.int32)
    frame_col = np.array([10, 11, 12, 20, 21, 22, 30, 31, 32], dtype=np.int64)
    pixels_col = np.array([10, 5, 2, 2, 1, 1, 10, 8, 4], dtype=np.int32)
    brightness_col = np.array([0.5, 0.3, 0.1, 0.5, 0.4, 0.2, 0.01, 0.005, 0.001], dtype=np.float64)

    np.savez_compressed(
        meas_dir / "measurements-000001.npz",
        observer=observer_col,
        frame=frame_col,
        pixels=pixels_col,
        brightness=brightness_col,
    )

    # 建立 3 個事件資料夾並各自放置一個小檔
    for ev_id in ("event_1", "event_2", "event_3"):
        ev_dir = fake_base / "capture" / "events" / ev_id
        ev_dir.mkdir(parents=True, exist_ok=True)
        (ev_dir / "data.bin").write_bytes(f"dummy content for {ev_id}".encode("utf-8"))

    # ── (a) enabled false ────────────────────────────────────────────────────
    fake_run_a = out_root / "fake_run_a"
    shutil.copytree(fake_base, fake_run_a)
    events_manifest_a = [
        {
            "observer_id": "cam_a",
            "directory": str((fake_run_a / "capture" / "events" / "event_1").resolve()),
            "first_visible_world_frame": 10,
            "last_visible_world_frame": 12,
        },
        {
            "observer_id": "cam_a",
            "directory": str((fake_run_a / "capture" / "events" / "event_2").resolve()),
            "first_visible_world_frame": 20,
            "last_visible_world_frame": 22,
        },
        {
            "observer_id": "cam_b",
            "directory": str((fake_run_a / "capture" / "events" / "event_3").resolve()),
            "first_visible_world_frame": 30,
            "last_visible_world_frame": 32,
        },
    ]
    (fake_run_a / "capture" / "manifest.json").write_text(
        json.dumps({"status": "completed", "events": events_manifest_a}, indent=2), encoding="utf-8"
    )

    files_a_before = sorted(p.relative_to(fake_run_a) for p in fake_run_a.rglob("*") if p.is_file())
    res_a = apply_unclear(str(fake_run_a), {"enabled": False, "min_brightness": None, "min_pixels": None})
    if res_a.get("rejected") != 0:
        raise ValueError(f"enabled=False rejected count should be 0, got {res_a.get('rejected')}")
    if res_a.get("kept") != 3:
        raise ValueError(f"enabled=False kept count should be 3, got {res_a.get('kept')}")
    if len(res_a.get("moved", [])) != 0:
        raise ValueError(f"enabled=False moved list should be empty, got {res_a.get('moved')}")
    files_a_after = sorted(p.relative_to(fake_run_a) for p in fake_run_a.rglob("*") if p.is_file())
    if files_a_before != files_a_after:
        raise ValueError("enabled=False modified files under run_dir")

    # ── (b) enabled true, min_pixels 3, min_brightness 0.1 ───────────────────
    fake_run_b = out_root / "fake_run_b"
    shutil.copytree(fake_base, fake_run_b)
    events_manifest_b = [
        {
            "observer_id": "cam_a",
            "directory": str((fake_run_b / "capture" / "events" / "event_1").resolve()),
            "first_visible_world_frame": 10,
            "last_visible_world_frame": 12,
        },
        {
            "observer_id": "cam_a",
            "directory": str((fake_run_b / "capture" / "events" / "event_2").resolve()),
            "first_visible_world_frame": 20,
            "last_visible_world_frame": 22,
        },
        {
            "observer_id": "cam_b",
            "directory": str((fake_run_b / "capture" / "events" / "event_3").resolve()),
            "first_visible_world_frame": 30,
            "last_visible_world_frame": 32,
        },
    ]
    (fake_run_b / "capture" / "manifest.json").write_text(
        json.dumps({"status": "completed", "events": events_manifest_b}, indent=2), encoding="utf-8"
    )

    files_b_before = sorted(p.relative_to(fake_run_b) for p in fake_run_b.rglob("*") if p.is_file())
    meas_b_dir = fake_run_b / "capture" / "measurements"
    meas_hashes_before = {p.name: _compute_sha256(p) for p in meas_b_dir.iterdir() if p.is_file()}

    res_b = apply_unclear(str(fake_run_b), {"enabled": True, "min_pixels": 3, "min_brightness": 0.1})
    if res_b.get("rejected") != 2:
        raise ValueError(f"enabled=True rejected count expected 2, got {res_b.get('rejected')}")
    if res_b.get("kept") != 1:
        raise ValueError(f"enabled=True kept count expected 1, got {res_b.get('kept')}")
    if len(res_b.get("moved", [])) != 2:
        raise ValueError(f"enabled=True moved count expected 2, got {len(res_b.get('moved', []))}")

    # 檢查事件目錄移動
    if not (fake_run_b / "capture" / "events" / "event_1").exists():
        raise FileNotFoundError("event_1 should still be in capture/events/")
    if (fake_run_b / "capture" / "events" / "event_2").exists():
        raise ValueError("event_2 should have been moved from capture/events/")
    if (fake_run_b / "capture" / "events" / "event_3").exists():
        raise ValueError("event_3 should have been moved from capture/events/")
    if not (fake_run_b / "_rejected" / "events" / "event_2").exists():
        raise FileNotFoundError("event_2 missing in _rejected/events/")
    if not (fake_run_b / "_rejected" / "events" / "event_3").exists():
        raise FileNotFoundError("event_3 missing in _rejected/events/")

    # 檢查 manifest 更新
    man_b = json.loads((fake_run_b / "capture" / "manifest.json").read_text(encoding="utf-8"))
    if len(man_b.get("events", [])) != 1:
        raise ValueError(f"capture manifest events expected 1, got {len(man_b.get('events', []))}")
    if len(man_b.get("unclear_rejected", [])) != 2:
        raise ValueError(f"capture manifest unclear_rejected expected 2, got {len(man_b.get('unclear_rejected', []))}")

    # 檢查移動前後檔案總數相同
    files_b_after = sorted(p.relative_to(fake_run_b) for p in fake_run_b.rglob("*") if p.is_file())
    if len(files_b_before) != len(files_b_after):
        raise ValueError(f"Total file count changed: before={len(files_b_before)}, after={len(files_b_after)}")

    # 檢查量測表檔案 SHA-256 不變
    meas_hashes_after = {p.name: _compute_sha256(p) for p in meas_b_dir.iterdir() if p.is_file()}
    if meas_hashes_before != meas_hashes_after:
        raise ValueError(f"Measurements files SHA-256 changed: before={meas_hashes_before}, after={meas_hashes_after}")

    cr.passed = True
    cr.value = "enabled_false_untouched=True, enabled_true_rejected=2, files_count_preserved=True, meas_hashes_preserved=True"
    cr.detail = (
        "unclear_filter disabled leaves all 3 events untouched; enabled moves events 2 & 3 to _rejected/, "
        "retains event 1, updates manifest correctly, maintains identical total file count, and preserves measurement hashes."
    )
    return cr


def check_rendered_run_manifest(rendered_run: Path | None, out_root: Path) -> CheckResult:
    """判準 3：T04 渲染 run manifest 與 capture manifest 完整性檢查。"""
    cr = CheckResult("rendered_run_manifest")
    cr.threshold = (
        "manifest status completed; run_config valid via load_run_config; unclear off -> rejected=0 and no _rejected/; "
        "per_camera_events == len(events); context_events == len(context_events) > 0; all directories exist; "
        "orbit_usable_filter.rejected_events have first_frame and last_frame"
    )
    if rendered_run is None or not rendered_run.exists():
        cr.passed = False
        cr.value = "MISSING_RENDERED_RUN"
        cr.detail = f"--rendered-run not provided or does not exist ({rendered_run})"
        return cr

    from tools.run_config import load_run_config

    man_path = rendered_run / "manifest.json"
    if not man_path.exists():
        raise FileNotFoundError(f"Missing manifest.json in {rendered_run}")
    manifest = json.loads(man_path.read_text(encoding="utf-8"))

    if manifest.get("status") != "completed":
        raise ValueError(f"Manifest status is not completed: {manifest.get('status')}")

    # 驗證 run_config
    run_cfg = manifest.get("run_config")
    if not run_cfg:
        raise ValueError("manifest.json missing 'run_config'")
    # 生效設定要能通過 load_run_config（舊 run 缺少的段落由 load_run_config 補預設值，所以只比 run 裡有的段落）
    temp_cfg_path = out_root / "temp_t04_run_config.json"
    temp_cfg_path.write_text(json.dumps(run_cfg, indent=2), encoding="utf-8")
    loaded_cfg, _ = load_run_config(str(temp_cfg_path))
    def _recorded_part(full: Any, recorded: Any) -> Any:
        """只取 run 當時記錄的鍵（之後的票加的新鍵由 load_run_config 補預設值，不算不同）。"""
        if isinstance(full, dict) and isinstance(recorded, dict):
            return {k: _recorded_part(full.get(k), v) for k, v in recorded.items()}
        return full

    if _recorded_part(loaded_cfg, run_cfg) != run_cfg:
        raise ValueError(f"load_run_config result differs from manifest run_config: {loaded_cfg} != {run_cfg}")
    # run_config_sha256 是原設定檔位元組的 SHA-256（重新序列化的暫存檔位元組不同，不能拿來比）
    expected_sha = manifest.get("run_config_sha256")
    # 用 run 內的位元組副本 run-config.json 比（原設定檔之後可能被改過）
    cfg_path_str = manifest.get("run_config_copy")
    if cfg_path_str:
        cfg_path = rendered_run / cfg_path_str
        file_sha = _compute_sha256(cfg_path)
        if file_sha != expected_sha:
            raise ValueError(f"run_config_sha256 mismatch: manifest={expected_sha}, file {cfg_path}={file_sha}")
        file_cfg, _ = load_run_config(str(cfg_path))
        if _recorded_part(file_cfg, run_cfg) != run_cfg:
            raise ValueError("run_config differs from the config file it was loaded from")
    elif expected_sha is not None:
        raise ValueError("run_config_sha256 set but run_config_copy missing")

    # 驗證 unclear 設定
    unclear_cfg = run_cfg.get("unclear", {})
    if not unclear_cfg.get("enabled", False):
        unclear_res = manifest.get("unclear_filter", {})
        if unclear_res.get("rejected", 0) != 0:
            raise ValueError(f"unclear is disabled but unclear_filter.rejected = {unclear_res.get('rejected')}")
        if (rendered_run / "_rejected").exists():
            raise ValueError("unclear is disabled but _rejected/ directory exists")

    # 驗證 capture manifest
    cap_man_path = rendered_run / "capture" / "manifest.json"
    if not cap_man_path.exists():
        raise FileNotFoundError(f"Missing capture/manifest.json in {rendered_run}")
    cap_man = json.loads(cap_man_path.read_text(encoding="utf-8"))

    cap_events = cap_man.get("events", [])
    per_camera_events = manifest.get("per_camera_events")
    if per_camera_events != len(cap_events):
        raise ValueError(f"per_camera_events mismatch: manifest={per_camera_events}, capture events={len(cap_events)}")

    context_events = cap_man.get("context_events", [])
    manifest_context_events = manifest.get("context_events")
    if manifest_context_events != len(context_events):
        raise ValueError(f"context_events mismatch: manifest={manifest_context_events}, capture context_events={len(context_events)}")
    if len(context_events) <= 0:
        raise ValueError(f"context_events count must be > 0, got {len(context_events)}")

    # 檢查所有 context_event directories 都存在
    missing_dirs: list[str] = []
    for ce in context_events:
        for d in ce.get("directories", []):
            if not (rendered_run / d).exists():
                missing_dirs.append(d)
                if len(missing_dirs) >= 5:
                    break
        if len(missing_dirs) >= 5:
            break
    if missing_dirs:
        raise FileNotFoundError(f"Context event directories not found under run_dir: {missing_dirs}")

    # 檢查 orbit_usable_filter rejected_events 每筆都有 first_frame 與 last_frame
    orbit_filter = cap_man.get("orbit_usable_filter", {})
    rejected_events = orbit_filter.get("rejected_events", [])
    for idx, re in enumerate(rejected_events):
        if "first_frame" not in re or "last_frame" not in re:
            raise ValueError(f"rejected_events[{idx}] missing first_frame or last_frame: {re}")

    cr.passed = True
    cr.value = (
        f"status=completed, per_cam_events={per_camera_events}, context_events={len(context_events)}, "
        f"rejected_events_checked={len(rejected_events)}"
    )
    cr.detail = (
        f"T04 run manifest is completed; run_config verified against load_run_config; "
        f"unclear off verified; per_camera_events and context_events match capture manifest; "
        f"all {len(context_events)} context_events directories exist; "
        f"all {len(rejected_events)} rejected_events have first_frame and last_frame."
    )
    return cr


def check_context_events_independent(rendered_run: Path | None) -> CheckResult:
    """判準 4：從量測表獨立重算 context_events 並與 capture manifest 逐一比對。"""
    cr = CheckResult("context_events_independent")
    cr.threshold = (
        "independent calculation from measurements table (numpy only) matches capture manifest context_events "
        "identically: observer, instance_id, first_visible_frame, last_visible_frame, visible_frames"
    )
    if rendered_run is None or not rendered_run.exists():
        cr.passed = False
        cr.value = "MISSING_RENDERED_RUN"
        cr.detail = f"--rendered-run not provided or does not exist ({rendered_run})"
        return cr

    man_path = rendered_run / "manifest.json"
    manifest = json.loads(man_path.read_text(encoding="utf-8"))
    run_cfg = manifest.get("run_config", {})
    trigger_cfg = run_cfg.get("trigger", {})
    min_visible_pixels = int(trigger_cfg.get("min_visible_pixels", 1))
    pad_frames = int(trigger_cfg.get("pad_frames", 5))
    merge_gap_frames = 2 * pad_frames

    scen_path = rendered_run / "scenario.json"
    scenario = json.loads(scen_path.read_text(encoding="utf-8"))
    scenario_observers = scenario.get("observers", [])
    obs_id_to_scen_idx = {obs["observer_id"]: idx for idx, obs in enumerate(scenario_observers)}
    objects = scenario.get("objects", [])

    from adapter.measurements import read_measurements
    meas_dir = rendered_run / "capture" / "measurements"
    table = read_measurements(meas_dir)

    pixels = np.asarray(table["pixels"])
    valid_mask = pixels >= min_visible_pixels

    if not np.any(valid_mask):
        calc_events: list[dict[str, Any]] = []
    else:
        table_observers = table["observers"]
        table_obs_indices = np.asarray(table["observer"])[valid_mask]
        frames = np.asarray(table["frame"])[valid_mask]
        targets = np.asarray(table["target"])[valid_mask]

        if "instance_id" in table and len(table["instance_id"]) == len(pixels):
            inst_ids = np.asarray(table["instance_id"])[valid_mask].astype(np.int64)
        else:
            tgt_to_inst = {idx + 1: obj["instance_id"] for idx, obj in enumerate(objects)}
            inst_ids = np.array([tgt_to_inst[int(t)] for t in targets], dtype=np.int64)

        meas_to_scen = np.array([obs_id_to_scen_idx[name] for name in table_observers], dtype=np.int64)
        scen_obs_indices = meas_to_scen[table_obs_indices]

        # 排序依 (observer, instance_id, frame)
        order = np.lexsort((frames, inst_ids, scen_obs_indices))
        f_sorted = frames[order]
        inst_sorted = inst_ids[order]
        obs_sorted = scen_obs_indices[order]

        new_pair = np.r_[True, (obs_sorted[1:] != obs_sorted[:-1]) | (inst_sorted[1:] != inst_sorted[:-1])]
        gap = np.r_[True, (f_sorted[1:] - f_sorted[:-1]) > merge_gap_frames]
        split_points = np.flatnonzero(new_pair | gap)
        starts = split_points
        ends = np.r_[split_points[1:], len(f_sorted)]

        calc_events = []
        for s, e in zip(starts, ends):
            calc_events.append({
                "observer": int(obs_sorted[s]),
                "instance_id": int(inst_sorted[s]),
                "first_visible_frame": int(f_sorted[s]),
                "last_visible_frame": int(f_sorted[e - 1]),
                "visible_frames": int(e - s),
            })

    cap_man_path = rendered_run / "capture" / "manifest.json"
    cap_man = json.loads(cap_man_path.read_text(encoding="utf-8"))
    manifest_events = cap_man.get("context_events", [])

    def _event_sort_key(e: dict[str, Any]) -> tuple[int, int, int, int]:
        return (
            int(e["observer"]),
            int(e["instance_id"]),
            int(e["first_visible_frame"]),
            int(e["last_visible_frame"]),
        )

    calc_sorted = sorted(calc_events, key=_event_sort_key)
    manifest_sorted = sorted(manifest_events, key=_event_sort_key)

    if len(calc_sorted) != len(manifest_sorted):
        raise ValueError(
            f"Event count mismatch: independently calculated {len(calc_sorted)} != manifest {len(manifest_sorted)}"
        )

    mismatches: list[str] = []
    for idx, (ce, me) in enumerate(zip(calc_sorted, manifest_sorted)):
        for field in ("observer", "instance_id", "first_visible_frame", "last_visible_frame", "visible_frames"):
            if int(ce[field]) != int(me[field]):
                mismatches.append(
                    f"Event #{idx} field '{field}' mismatch: calc={ce[field]} vs manifest={me[field]} "
                    f"(obs={ce['observer']}, inst={ce['instance_id']}, frames=[{ce['first_visible_frame']},{ce['last_visible_frame']}])"
                )
                if len(mismatches) >= 10:
                    break
        if len(mismatches) >= 10:
            break

    if mismatches:
        raise ValueError("; ".join(mismatches))

    cr.passed = True
    cr.value = f"calculated_events={len(calc_sorted)}, manifest_events={len(manifest_sorted)}, matched_identically=True"
    cr.detail = (
        f"All {len(calc_sorted)} context events independently recalculated from measurements table match "
        "capture manifest context_events identically across observer, instance_id, first_visible_frame, "
        "last_visible_frame, and visible_frames."
    )
    return cr


def check_compare_rendered_ideal(rendered_run: Path | None, out_root: Path) -> CheckResult:
    """判準 5：對 T04 渲染 run 跑 600s 理想層並執行 compare 比對。"""
    cr = CheckResult("compare_rendered_ideal")
    cr.threshold = "matched_events > 0, unclassified_frames == 0, unclassified_events == 0"
    if rendered_run is None or not rendered_run.exists():
        cr.passed = False
        cr.value = "MISSING_RENDERED_RUN"
        cr.detail = f"--rendered-run not provided or does not exist ({rendered_run})"
        return cr

    man_path = rendered_run / "manifest.json"
    manifest = json.loads(man_path.read_text(encoding="utf-8"))
    run_cfg = manifest.get("run_config", {})
    trigger_cfg = run_cfg.get("trigger", {})
    min_visible_pixels = int(trigger_cfg.get("min_visible_pixels", 1))
    pad_frames = int(trigger_cfg.get("pad_frames", 5))
    merge_gap_frames = 2 * pad_frames

    ideal_dir = out_root / "ideal_t04"
    from tools.run_ideal_measurements import run as run_ideal
    run_ideal(
        str(rendered_run / "scenario.json"),
        str(rendered_run / "native" / "trajectory.bin"),
        str(ideal_dir),
        duration=600,
    )

    from tools.compare_events import compare
    cmp_res = compare(
        str(rendered_run),
        str(ideal_dir),
        min_visible_pixels=min_visible_pixels,
        merge_gap_frames=merge_gap_frames,
    )

    save_path = out_root / "compare-t04.json"
    save_path.write_text(json.dumps(cmp_res, indent=2, ensure_ascii=False), encoding="utf-8")

    counts = cmp_res.get("counts", {})
    matched_events = counts.get("matched_events", 0)
    unclass_frames = cmp_res.get("unclassified_frames", -1)
    unclass_events = cmp_res.get("unclassified_events", -1)
    reasons = cmp_res.get("reasons", {})

    if matched_events <= 0:
        raise ValueError(f"matched_events must be > 0, got {matched_events}")
    if unclass_frames != 0:
        raise ValueError(f"unclassified_frames must be 0, got {unclass_frames}")
    if unclass_events != 0:
        raise ValueError(f"unclassified_events must be 0, got {unclass_events}")

    cr.passed = True
    cr.value = f"matched={matched_events}, unclassified_frames={unclass_frames}, unclassified_events={unclass_events}"
    cr.detail = f"counts={counts}, reasons={reasons}, full_result_saved={save_path}"
    return cr


def check_t01_explanation(out_root: Path) -> CheckResult:
    """判準 6：對 T01 渲染 run 跑 600s 理想層並驗證 401 原始相機事件與原因解析。"""
    cr = CheckResult("t01_explanation")
    cr.threshold = (
        "compare completed without error; per_camera_events + orbit_filter_rejected == 401; "
        "ideal_events > 0; reasons is non-empty; unclassified reported only"
    )

    t01_run = _SIM_ROOT / "outputs" / "t01-tracer-20261106b"
    if not t01_run.exists():
        raise FileNotFoundError(f"T01 run not found: {t01_run}")

    ideal_t01 = out_root / "ideal_t01"
    from tools.run_ideal_measurements import run as run_ideal
    run_ideal(
        str(t01_run / "scenario.json"),
        str(t01_run / "native" / "trajectory.bin"),
        str(ideal_t01),
        duration=600,
    )

    from tools.compare_events import compare
    cmp_t01 = compare(str(t01_run), str(ideal_t01), min_visible_pixels=1, merge_gap_frames=10)

    save_path = out_root / "compare-t01.json"
    save_path.write_text(json.dumps(cmp_t01, indent=2, ensure_ascii=False), encoding="utf-8")

    counts = cmp_t01.get("counts", {})
    per_cam = counts.get("per_camera_events", 0)
    orbit_rej = counts.get("orbit_filter_rejected", 0)
    ideal_events = counts.get("ideal_events", 0)
    total_camera_events = per_cam + orbit_rej

    reasons = cmp_t01.get("reasons", {})
    unclass_frames = cmp_t01.get("unclassified_frames", 0)
    ideal_events_per_hour = ideal_events * 6

    if total_camera_events != 401:
        raise ValueError(
            f"per_camera_events ({per_cam}) + orbit_filter_rejected ({orbit_rej}) = {total_camera_events} != 401"
        )
    if ideal_events <= 0:
        raise ValueError(f"ideal_events must be > 0, got {ideal_events}")
    if not reasons:
        raise ValueError("reasons dict must not be empty")

    cr.passed = True
    cr.value = (
        f"per_cam+orbit_rej={total_camera_events} (==401), ideal_events={ideal_events}, "
        f"ideal_events_per_hour={ideal_events_per_hour}, reasons_types={len(reasons)}"
    )
    cr.detail = (
        f"counts={counts}, reasons={reasons}, ideal_events_per_hour={ideal_events_per_hour}, "
        f"unclassified_frames={unclass_frames} (reported only), full_result_saved={save_path}"
    )
    return cr


# ═══════════════════════════════════════════════════════════════════════════════
# main
# ═══════════════════════════════════════════════════════════════════════════════

def main() -> None:
    parser = argparse.ArgumentParser(
        description="verify_trigger_events.py — T04 acceptance tests"
    )
    parser.add_argument(
        "--rendered-run",
        type=Path,
        default=None,
        help="T04 渲染 run 目錄路徑（必填；若不存在或未提供，相關判準 FAIL 並說明）",
    )
    parser.add_argument(
        "--quick",
        action="store_true",
        help="快速模式（相容旗標）",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=_SIM_ROOT / "docs" / "validation" / "trigger-events.json",
        help="JSON 報告輸出路徑（預設：Simulation/docs/validation/trigger-events.json）",
    )
    args = parser.parse_args()

    out_root = _make_output_root()

    print(f"Output root  : {out_root}")
    print(f"Rendered run : {args.rendered_run}")
    print(f"Quick mode   : {args.quick}")

    results: list[CheckResult] = []

    # ── 1. run_config ────────────────────────────────────────────────────────
    _banner(1, "run_config")
    cr1 = CheckResult("run_config")
    try:
        cr1 = check_run_config()
    except Exception:
        cr1.passed = False
        cr1.detail = traceback.format_exc()
        cr1.value = "ERROR"
    _result_line(cr1)
    results.append(cr1)

    # ── 2. unclear_filter ────────────────────────────────────────────────────
    _banner(2, "unclear_filter")
    cr2 = CheckResult("unclear_filter")
    try:
        cr2 = check_unclear_filter(out_root)
    except Exception:
        cr2.passed = False
        cr2.detail = traceback.format_exc()
        cr2.value = "ERROR"
    _result_line(cr2)
    results.append(cr2)

    # ── 3. rendered_run_manifest ─────────────────────────────────────────────
    _banner(3, "rendered_run_manifest")
    cr3 = CheckResult("rendered_run_manifest")
    try:
        cr3 = check_rendered_run_manifest(args.rendered_run, out_root)
    except Exception:
        cr3.passed = False
        cr3.detail = traceback.format_exc()
        cr3.value = "ERROR"
    _result_line(cr3)
    results.append(cr3)

    # ── 4. context_events_independent ────────────────────────────────────────
    _banner(4, "context_events_independent")
    cr4 = CheckResult("context_events_independent")
    try:
        cr4 = check_context_events_independent(args.rendered_run)
    except Exception:
        cr4.passed = False
        cr4.detail = traceback.format_exc()
        cr4.value = "ERROR"
    _result_line(cr4)
    results.append(cr4)

    # ── 5. compare_rendered_ideal ────────────────────────────────────────────
    _banner(5, "compare_rendered_ideal")
    cr5 = CheckResult("compare_rendered_ideal")
    try:
        cr5 = check_compare_rendered_ideal(args.rendered_run, out_root)
    except Exception:
        cr5.passed = False
        cr5.detail = traceback.format_exc()
        cr5.value = "ERROR"
    _result_line(cr5)
    results.append(cr5)

    # ── 6. t01_explanation ───────────────────────────────────────────────────
    _banner(6, "t01_explanation")
    cr6 = CheckResult("t01_explanation")
    try:
        cr6 = check_t01_explanation(out_root)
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
