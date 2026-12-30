"""Acceptance tests for T17 storage slim and hygiene interfaces (verify_storage_slim.py).

判準：
1. link_tree:
   在 Simulation/.cache 下建立來源樹（含子資料夾、3 個檔案、其中一個 1 MB 隨機）。
   link_or_copy 回傳 'link' 且 os.path.samefile 為真、內容相同；
   patch os.link 丟 OSError 時回傳 'copy'、內容相同、samefile 為假。
   link_tree 的相對檔案清單與每檔 SHA-256 和來源相同，回傳計數總和 = 檔案數；dst_dir 已存在時丟例外。
2. in_place_write_guard:
   用情境 Simulation/outputs/t01-tracer-20261106b/scenario.json（不存在則標記為 SKIP 並說明，不計 FAIL）。
   在暫存 output/ 下放 64 KB 隨機 decoy 檔 X，以 os.link 讓 output/trajectory.bin 成為 X 的硬連結；
   呼叫 build(scenario, output, duration=4)。
   判準：X 的 SHA-256 不變、output/trajectory.bin 存在且與 X 不是同一檔案、output 下無殘留 .tmp。
3. retire:
   暫存目錄造 outputs/，內含 alpha、beta、gamma 各版本及 non-verify 資料夾（gamma 舊版含 run.lock）。
   (a) apply=False: outputs 與 trash 完全沒變。
   (b) apply=True: 各組只剩最新一份，含 run.lock 者跳過並記錄於 skipped_locked，非 verify 目錄不動；
       搬移前後 outputs+trash 檔案總數與總位元組相同；清單.md 存在且條目數與 moved 數量一致（共 4 項）。
   (c) 再次 apply: moved 為空，清單.md 無新增項目行。
   (d) 目的地衝突: trash/Simulation/outputs/ 預先存在同名資料夾時丟例外，且 outputs 完全沒變。
4. png_compression:
   用固定 seed 亂數合成 64x48 封包（BGRA 隨機、主 mask 含 2 個目標、輔助 mask 另加 1 個目標，n_targets=3）。
   分別以 compress_level=1 與 6 呼叫 process_packet。
   判準：三張 PNG（rgb, mask, aux）解碼後像素逐一相同；回傳 rows 相同；等級 6 總位元組 <= 等級 1。
5. save_npz:
   呼叫 _save_npz 寫入 float64、int32、uint16、bool 各一個陣列；
   zipfile 檢查每個成員 compress_type == zipfile.ZIP_DEFLATED；
   np.load 讀回數值與 dtype 完全相同。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import struct
import sys
import tempfile
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch
import zipfile

import numpy as np
from PIL import Image

# ── sys.path：讓 blocks.*, tools.*, adapter.*, contracts.* 等都找得到 ─────────────
_SIM_ROOT = Path(__file__).resolve().parents[1]
if str(_SIM_ROOT) not in sys.path:
    sys.path.insert(0, str(_SIM_ROOT))

_TOTAL_CHECKS = 5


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


def _compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _make_cache_root() -> Path:
    ts = datetime.now().strftime("%Y%m%dT%H%M%S")
    cache_base = _SIM_ROOT / ".cache"
    cache_base.mkdir(parents=True, exist_ok=True)
    out_root = cache_base / f"verify-storage-slim-{ts}"
    out_root.mkdir(parents=True, exist_ok=True)
    return out_root


def _snapshot_dir(root: Path) -> dict[str, int]:
    """回傳相對路徑 -> 檔案大小的對應表。若目錄不存在回傳空 dict。"""
    if not root.exists():
        return {}
    out: dict[str, int] = {}
    for p in root.rglob("*"):
        if p.is_file():
            out[str(p.relative_to(root)).replace("\\", "/")] = p.stat().st_size
    return out


# ═══════════════════════════════════════════════════════════════════════════════
# 檢查函式
# ═══════════════════════════════════════════════════════════════════════════════

def check_link_tree(out_root: Path) -> CheckResult:
    """判準 1：link_or_copy / link_tree 正常連結、退路複製、樹狀比對與已存在例外。"""
    cr = CheckResult("link_tree")
    cr.threshold = (
        "link_or_copy returns 'link' and samefile=True; with OSError returns 'copy' and samefile=False; "
        "link_tree mirrors relative structure and sha256, sum=files, raises if dst_dir exists"
    )

    from adapter.fsutil import link_or_copy, link_tree

    work_dir = Path(tempfile.mkdtemp(dir=out_root, prefix="check1_"))

    # 1. 建立來源樹：含子資料夾、3 個檔案，其中一個 1 MB 隨機
    src_dir = work_dir / "src_tree"
    sub_dir = src_dir / "sub"
    sub2_dir = sub_dir / "nested"
    sub2_dir.mkdir(parents=True, exist_ok=True)

    file1 = src_dir / "file1.txt"
    file1.write_text("sample text content 1", encoding="utf-8")

    file2 = sub_dir / "random_1mb.bin"
    rng = np.random.default_rng(12345)
    file2.write_bytes(rng.bytes(1024 * 1024))

    file3 = sub2_dir / "file3.txt"
    file3.write_text("nested text file 3", encoding="utf-8")

    src_files = [file1, file2, file3]
    total_files = len(src_files)

    # 2. link_or_copy 測試（同磁碟正常 link）
    dst_link = work_dir / "test_link.bin"
    res_link = link_or_copy(file2, dst_link)
    if res_link != "link":
        raise ValueError(f"link_or_copy expected 'link', got {res_link!r}")
    if not dst_link.exists():
        raise FileNotFoundError(f"Destination {dst_link} does not exist")
    if not os.path.samefile(file2, dst_link):
        raise AssertionError("os.path.samefile is False for linked file")
    if dst_link.read_bytes() != file2.read_bytes():
        raise AssertionError("Linked file content mismatch")

    # 3. link_or_copy 退路測試（mock os.link 丟 OSError）
    dst_copy = work_dir / "test_copy.bin"
    with patch("adapter.fsutil.os.link", side_effect=OSError("cross-device")):
        res_copy = link_or_copy(file2, dst_copy)
    if res_copy != "copy":
        raise ValueError(f"link_or_copy fallback expected 'copy', got {res_copy!r}")
    if not dst_copy.exists():
        raise FileNotFoundError(f"Destination {dst_copy} does not exist")
    if os.path.samefile(file2, dst_copy):
        raise AssertionError("os.path.samefile is True for copied file (should be False)")
    if dst_copy.read_bytes() != file2.read_bytes():
        raise AssertionError("Copied file content mismatch")

    # 4. link_tree 測試
    dst_tree = work_dir / "dst_tree"
    stats = link_tree(src_dir, dst_tree)
    if not isinstance(stats, dict):
        raise TypeError(f"link_tree expected dict, got {type(stats)}")

    link_count = stats.get("link", 0)
    copy_count = stats.get("copy", 0)
    if link_count + copy_count != total_files:
        raise ValueError(
            f"link_tree stats sum {link_count + copy_count} != total files {total_files} (stats={stats})"
        )

    # 比對相對檔案清單與 SHA-256
    src_rel_map = {p.relative_to(src_dir): _compute_sha256(p) for p in src_dir.rglob("*") if p.is_file()}
    dst_rel_map = {p.relative_to(dst_tree): _compute_sha256(p) for p in dst_tree.rglob("*") if p.is_file()}
    if set(src_rel_map.keys()) != set(dst_rel_map.keys()):
        raise AssertionError(f"Relative file list mismatch: {set(src_rel_map.keys())} != {set(dst_rel_map.keys())}")
    for rel_path, src_sha in src_rel_map.items():
        dst_sha = dst_rel_map[rel_path]
        if src_sha != dst_sha:
            raise AssertionError(f"SHA-256 mismatch for {rel_path}: {src_sha} != {dst_sha}")

    # dst_dir 已存在時要丟例外
    raised_on_existing = False
    try:
        link_tree(src_dir, dst_tree)
    except Exception:
        raised_on_existing = True
    if not raised_on_existing:
        raise AssertionError("link_tree did not raise exception when dst_dir already exists")

    cr.passed = True
    cr.value = f"link={link_count}, copy={copy_count}, files={total_files}, samefile_ok, sha_ok, exists_raise_ok"
    return cr


def check_in_place_write_guard(out_root: Path) -> CheckResult:
    """判準 2：原地寫入防護（trajectory.build 原子更名保護硬連結來源）。"""
    cr = CheckResult("in_place_write_guard")
    cr.threshold = (
        "SKIP if scenario not found; otherwise decoy SHA-256 unchanged, "
        "output/trajectory.bin exists and not samefile as decoy, no leftover .tmp in output"
    )

    scenario_path = _SIM_ROOT / "outputs" / "t01-tracer-20261106b" / "scenario.json"
    if not scenario_path.exists():
        cr.passed = True
        cr.value = "SKIPPED"
        cr.detail = f"SKIP: scenario file not found at {scenario_path}"
        return cr

    from adapter.trajectory import build

    work_dir = Path(tempfile.mkdtemp(dir=out_root, prefix="check2_"))
    output_dir = work_dir / "output"
    output_dir.mkdir(parents=True, exist_ok=True)

    # 在暫存的 output/ 下放一個 decoy 檔 X（隨機 64 KB）
    decoy_file = output_dir / "decoy_X.bin"
    rng = np.random.default_rng(9999)
    decoy_bytes = rng.bytes(64 * 1024)
    decoy_file.write_bytes(decoy_bytes)
    decoy_sha_before = hashlib.sha256(decoy_bytes).hexdigest()

    # 用 os.link 讓 output/trajectory.bin 成為 X 的硬連結
    traj_path = output_dir / "trajectory.bin"
    os.link(decoy_file, traj_path)

    if not os.path.samefile(decoy_file, traj_path):
        raise AssertionError("Setup failed: decoy and trajectory.bin are not hard-linked before build")

    # 呼叫 build(scenario, output, duration=4)
    build(scenario_path, output_dir, duration=4, step=2)

    # 判準檢查：
    # 1. X 的 SHA-256 不變
    decoy_sha_after = _compute_sha256(decoy_file)
    if decoy_sha_before != decoy_sha_after:
        raise AssertionError(f"Decoy file SHA-256 changed! Before: {decoy_sha_before}, After: {decoy_sha_after}")

    # 2. output/trajectory.bin 存在且與 X 不是同一檔
    if not traj_path.exists():
        raise FileNotFoundError(f"{traj_path} does not exist after build")
    if os.path.samefile(decoy_file, traj_path):
        raise AssertionError("trajectory.bin is still the same file (same inode) as decoy; in-place overwrite occurred!")

    # 3. output 下沒有殘留 .tmp
    tmp_files = [p for p in output_dir.rglob("*.tmp")]
    if tmp_files:
        raise AssertionError(f"Found leftover .tmp files in output directory: {tmp_files}")

    cr.passed = True
    cr.value = f"decoy_sha_intact={decoy_sha_before[:8]}..., samefile=False, tmp_count=0"
    return cr


def _populate_mock_folder(folder: Path, count: int = 2) -> None:
    """在指定目錄建立 2-3 個小檔案（含子資料夾）。"""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "file_a.txt").write_text(f"content of {folder.name} file a", encoding="utf-8")
    sub = folder / "sub"
    sub.mkdir(parents=True, exist_ok=True)
    (sub / "file_b.txt").write_text(f"content of {folder.name} file b", encoding="utf-8")
    if count >= 3:
        (sub / "file_c.bin").write_bytes(b"\x00\x01\x02\x03\x04")


def _setup_retire_environment(work_dir: Path) -> tuple[Path, Path]:
    outputs_dir = work_dir / "outputs"
    trash_dir = work_dir / "trash"
    outputs_dir.mkdir(parents=True, exist_ok=True)
    trash_dir.mkdir(parents=True, exist_ok=True)

    # alpha: 3 份（2 舊 1 新）
    _populate_mock_folder(outputs_dir / "verify-alpha-20261115T010101", 2)
    _populate_mock_folder(outputs_dir / "verify-alpha-20261115T020202", 3)
    _populate_mock_folder(outputs_dir / "verify-alpha-20261116T030303", 2)

    # beta: 2 份（1 舊 1 新）
    _populate_mock_folder(outputs_dir / "verify-beta-20261115-040405", 2)
    _populate_mock_folder(outputs_dir / "verify-beta-20261116-004714", 3)

    # gamma: 3 份（050505 舊、060606 舊但含 run.lock、070707 最新）
    # 預期搬移 4 份：alpha 2 + beta 1 + gamma 050505；含 lock 的 060606 跳過。
    _populate_mock_folder(outputs_dir / "verify-gamma-20261115T050505", 2)
    gamma_locked = outputs_dir / "verify-gamma-20261115T060606"
    _populate_mock_folder(gamma_locked, 2)
    (gamma_locked / "run.lock").write_text("locked", encoding="utf-8")

    _populate_mock_folder(outputs_dir / "verify-gamma-20261116T070707", 2)

    # non-verify 目錄
    _populate_mock_folder(outputs_dir / "t04-trigger-5x50", 3)
    _populate_mock_folder(outputs_dir / "_records", 2)

    return outputs_dir, trash_dir


def check_retire(out_root: Path) -> CheckResult:
    """判準 3：output_hygiene.retire 之 dry-run、搬移、幂等性與目的地衝突防護。"""
    cr = CheckResult("retire")
    cr.threshold = (
        "apply=False leaves dirs unchanged; apply=True keeps latest and skips locked, moves exactly 4, "
        "total files/bytes preserved, 清單.md matches moved and ends with '共 4 項。'; "
        "re-apply moves nothing; pre-existing trash dir raises exception with zero modifications"
    )

    from tools.output_hygiene import retire

    work_dir = Path(tempfile.mkdtemp(dir=out_root, prefix="check3_"))
    outputs_dir, trash_dir = _setup_retire_environment(work_dir)

    # ── (a) apply=False ───────────────────────────────────────────────────────
    outputs_snap_0 = _snapshot_dir(outputs_dir)
    trash_snap_0 = _snapshot_dir(trash_dir)

    res_a = retire(outputs_dir, trash_dir, keep=1, apply=False)

    outputs_snap_a = _snapshot_dir(outputs_dir)
    trash_snap_a = _snapshot_dir(trash_dir)
    if outputs_snap_a != outputs_snap_0:
        raise AssertionError("outputs directory modified when apply=False")
    if trash_snap_a != trash_snap_0:
        raise AssertionError("trash directory modified when apply=False")

    # ── (b) apply=True ────────────────────────────────────────────────────────
    total_files_before = len(outputs_snap_0) + len(trash_snap_0)
    total_bytes_before = sum(outputs_snap_0.values()) + sum(trash_snap_0.values())

    res_b = retire(outputs_dir, trash_dir, keep=1, apply=True)

    moved = res_b.get("moved", [])
    skipped_locked = res_b.get("skipped_locked", [])
    kept = res_b.get("kept", [])

    if len(moved) != 4:
        raise AssertionError(f"Expected 4 moved directories, got {len(moved)}: {moved}")
    if "verify-gamma-20261115T060606" not in skipped_locked:
        raise AssertionError(f"verify-gamma-20261115T060606 not in skipped_locked: {skipped_locked}")

    # 檢查 outputs 目錄中保留與移出情況
    if not (outputs_dir / "verify-alpha-20261116T030303").exists():
        raise AssertionError("Latest alpha verify-alpha-20261116T030303 was removed")
    if (outputs_dir / "verify-alpha-20261115T010101").exists():
        raise AssertionError("Old alpha verify-alpha-20261115T010101 still in outputs")
    if (outputs_dir / "verify-alpha-20261115T020202").exists():
        raise AssertionError("Old alpha verify-alpha-20261115T020202 still in outputs")

    if not (outputs_dir / "verify-beta-20261116-004714").exists():
        raise AssertionError("Latest beta verify-beta-20261116-004714 was removed")
    if (outputs_dir / "verify-beta-20261115-040405").exists():
        raise AssertionError("Old beta verify-beta-20261115-040405 still in outputs")

    if not (outputs_dir / "verify-gamma-20261116T070707").exists():
        raise AssertionError("Latest gamma verify-gamma-20261116T070707 was removed")
    if not (outputs_dir / "verify-gamma-20261115T060606").exists():
        raise AssertionError("Locked gamma verify-gamma-20261115T060606 was moved despite run.lock")

    if not (outputs_dir / "t04-trigger-5x50").exists():
        raise AssertionError("t04-trigger-5x50 was moved")
    if not (outputs_dir / "_records").exists():
        raise AssertionError("_records was moved")

    # 檢查 trash/Simulation/outputs/<名稱>
    trash_sim_out = trash_dir / "Simulation" / "outputs"
    for m in moved:
        if not (trash_sim_out / m).exists():
            raise AssertionError(f"Moved directory {m} not found in {trash_sim_out}")

    # 檢查搬移前後 outputs+trash 的檔案總數與總位元組（排除 清單.md）
    outputs_files_b = [p for p in outputs_dir.rglob("*") if p.is_file()]
    trash_files_b = [p for p in trash_sim_out.rglob("*") if p.is_file()]
    total_files_after = len(outputs_files_b) + len(trash_files_b)
    total_bytes_after = sum(p.stat().st_size for p in outputs_files_b) + sum(p.stat().st_size for p in trash_files_b)

    if total_files_after != total_files_before:
        raise AssertionError(f"Total files changed: {total_files_after} != {total_files_before}")
    if total_bytes_after != total_bytes_before:
        raise AssertionError(f"Total bytes changed: {total_bytes_after} != {total_bytes_before}")

    # 檢查 清單.md
    manifest_md = trash_dir / "清單.md"
    if not manifest_md.exists():
        raise FileNotFoundError(f"Missing {manifest_md}")
    manifest_lines = [l.strip() for l in manifest_md.read_text(encoding="utf-8").splitlines() if l.strip()]
    item_lines = [l for l in manifest_lines if l.startswith("- ")]
    if len(item_lines) != len(moved):
        raise AssertionError(f"清單.md item lines count {len(item_lines)} != moved count {len(moved)}")
    if manifest_lines[-1] != "共 4 項。":
        raise AssertionError(f"清單.md last line is {manifest_lines[-1]!r}, expected '共 4 項。'")

    # ── (c) 再 apply 一次 ─────────────────────────────────────────────────────
    manifest_item_count_c0 = len(item_lines)
    res_c = retire(outputs_dir, trash_dir, keep=1, apply=True)
    if len(res_c.get("moved", [])) != 0:
        raise AssertionError(f"Second apply moved unexpected items: {res_c.get('moved')}")

    manifest_lines_c = [l.strip() for l in manifest_md.read_text(encoding="utf-8").splitlines() if l.strip()]
    item_lines_c = [l for l in manifest_lines_c if l.startswith("- ")]
    if len(item_lines_c) != manifest_item_count_c0:
        raise AssertionError("Second apply appended new items to 清單.md")

    # ── (d) 目的地衝突 ────────────────────────────────────────────────────────
    work_d = Path(tempfile.mkdtemp(dir=out_root, prefix="check3_d_"))
    outputs_d, trash_d = _setup_retire_environment(work_d)
    conflict_dir = trash_d / "Simulation" / "outputs" / "verify-alpha-20261115T010101"
    conflict_dir.mkdir(parents=True, exist_ok=True)
    (conflict_dir / "pre_existing.txt").write_text("conflict", encoding="utf-8")

    snap_d_before = _snapshot_dir(outputs_d)
    conflict_raised = False
    try:
        retire(outputs_d, trash_d, keep=1, apply=True)
    except Exception:
        conflict_raised = True

    if not conflict_raised:
        raise AssertionError("retire did not raise exception when destination folder already exists")
    snap_d_after = _snapshot_dir(outputs_d)
    if snap_d_after != snap_d_before:
        raise AssertionError("outputs_dir was partially modified despite destination conflict")

    cr.passed = True
    cr.value = f"moved={len(moved)}, locked_skipped=1, total_bytes_preserved=True, conflict_guard_ok"
    return cr


def check_png_compression(out_root: Path) -> CheckResult:
    """判準 4：PNG 壓縮等級 1 與 6 解碼像素相同、回傳列相同、等級 6 檔案不大於等級 1。"""
    cr = CheckResult("png_compression")
    cr.threshold = (
        "RGB/mask/aux decoded pixel arrays identical for levels 1 and 6; "
        "returned rows match; level 6 total bytes <= level 1"
    )

    from adapter.consumer_worker import process_packet

    width, height = 64, 48
    pixels = width * height
    n_targets = 3
    capture_index = 42

    rng = np.random.default_rng(20261116)
    bgra = rng.integers(0, 256, size=(pixels * 4,), dtype=np.uint8).tobytes()

    # 主 mask: 2 個目標（id 1、2 各一塊矩形）
    mask_2d = np.zeros((height, width), dtype="<u2")
    mask_2d[5:15, 10:25] = 1
    mask_2d[20:35, 30:50] = 2

    # 輔助 mask: 同主 mask 加一塊 id 3
    aux_2d = mask_2d.copy()
    aux_2d[35:45, 5:20] = 3

    meta = {
        "width": width,
        "height": height,
        "capture_index": capture_index,
    }
    meta_bytes = json.dumps(meta).encode("utf-8")
    meta_len = len(meta_bytes)

    # 封包格式: 4 byte 小端長度 + JSON meta + 像素資料 (BGRA 4B + mask 2B + aux 2B)
    packet_data = (
        struct.pack("<I", meta_len)
        + meta_bytes
        + bgra
        + mask_2d.tobytes()
        + aux_2d.tobytes()
    )

    work_dir = Path(tempfile.mkdtemp(dir=out_root, prefix="check4_"))
    packet_path = work_dir / "packet.bin"
    packet_path.write_bytes(packet_data)

    scratch1 = work_dir / "scratch1"
    scratch6 = work_dir / "scratch6"
    scratch1.mkdir(parents=True, exist_ok=True)
    scratch6.mkdir(parents=True, exist_ok=True)

    res1 = process_packet(packet_path, n_targets=n_targets, scratch_dir=scratch1, compress_level=1)
    res6 = process_packet(packet_path, n_targets=n_targets, scratch_dir=scratch6, compress_level=6)

    folder1 = scratch1 / f"{capture_index:09d}"
    folder6 = scratch6 / f"{capture_index:09d}"

    # 1. 三張 PNG 解碼像素逐一相同
    for name in ["rgb", "mask", "aux"]:
        f1 = folder1 / f"{name}.png"
        f6 = folder6 / f"{name}.png"
        if not f1.exists() or not f6.exists():
            raise FileNotFoundError(f"Missing {name}.png in output folders")

        with Image.open(f1) as img1, Image.open(f6) as img6:
            arr1 = np.asarray(img1)
            arr6 = np.asarray(img6)
            if not np.array_equal(arr1, arr6):
                raise AssertionError(f"Decoded pixels mismatch for {name}.png")

    # 2. 回傳的列相同（鍵名 'rows' 由 frame_rows 產生）
    rows1 = res1.get("rows")
    rows6 = res6.get("rows")
    if json.dumps(rows1, sort_keys=True, default=str) != json.dumps(rows6, sort_keys=True, default=str):  # NaN-safe (nan != nan)
        raise AssertionError(f"Returned rows mismatch: {rows1} != {rows6}")

    # 3. 等級 6 的三檔總位元組 <= 等級 1
    bytes1 = sum((folder1 / f"{n}.png").stat().st_size for n in ["rgb", "mask", "aux"])
    bytes6 = sum((folder6 / f"{n}.png").stat().st_size for n in ["rgb", "mask", "aux"])

    if bytes6 > bytes1:
        raise AssertionError(f"Compression level 6 total bytes ({bytes6}) > level 1 ({bytes1})")

    cr.passed = True
    cr.value = f"pixels_match=True, rows_match=True, bytes_lvl1={bytes1}, bytes_lvl6={bytes6}"
    return cr


def check_save_npz(out_root: Path) -> CheckResult:
    """判準 5：_save_npz 壓縮類型 ZIP_DEFLATED 與各型態陣列數值、dtype 完整讀回。"""
    cr = CheckResult("save_npz")
    cr.threshold = (
        "zipfile shows all members compress_type == ZIP_DEFLATED, "
        "np.load restores arrays with exact values and dtypes"
    )

    from tools.build_tracklets import _save_npz

    work_dir = Path(tempfile.mkdtemp(dir=out_root, prefix="check5_"))
    npz_path = work_dir / "test_saved.npz"

    arr_f64 = np.array([1.5, 2.75, -3.125], dtype=np.float64)
    arr_i32 = np.array([100, -200, 300], dtype=np.int32)
    arr_u16 = np.array([1, 65535, 42], dtype=np.uint16)
    arr_bool = np.array([True, False, True, True], dtype=bool)

    orig_arrays = {
        "arr_f64": arr_f64,
        "arr_i32": arr_i32,
        "arr_u16": arr_u16,
        "arr_bool": arr_bool,
    }

    _save_npz(npz_path, **orig_arrays)

    if not npz_path.exists():
        raise FileNotFoundError(f"{npz_path} was not created by _save_npz")

    # 1. zipfile 檢查每個成員 compress_type == zipfile.ZIP_DEFLATED
    with zipfile.ZipFile(npz_path, "r") as zf:
        infolist = zf.infolist()
        if not infolist:
            raise AssertionError(f"{npz_path} has no zip members")
        for info in infolist:
            if info.compress_type != zipfile.ZIP_DEFLATED:
                raise AssertionError(
                    f"Member {info.filename} compress_type={info.compress_type} != ZIP_DEFLATED({zipfile.ZIP_DEFLATED})"
                )

    # 2. np.load 讀回值與 dtype 相同
    with np.load(npz_path) as loaded:
        loaded_keys = set(loaded.files)
        if loaded_keys != set(orig_arrays.keys()):
            raise AssertionError(f"Loaded keys mismatch: {loaded_keys} != {set(orig_arrays.keys())}")
        for k, orig in orig_arrays.items():
            arr = loaded[k]
            if arr.dtype != orig.dtype:
                raise AssertionError(f"Dtype mismatch for {k}: {arr.dtype} != {orig.dtype}")
            if not np.array_equal(arr, orig):
                raise AssertionError(f"Value mismatch for {k}: {arr} != {orig}")

    cr.passed = True
    cr.value = "all ZIP_DEFLATED, values and dtypes match"
    return cr


# ═══════════════════════════════════════════════════════════════════════════════
# main
# ═══════════════════════════════════════════════════════════════════════════════

def main() -> None:
    parser = argparse.ArgumentParser(
        description="verify_storage_slim.py — T17 storage slim and hygiene acceptance tests"
    )
    parser.add_argument(
        "--quick",
        action="store_true",
        help="快速模式（相容旗標）",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=_SIM_ROOT / "docs" / "validation" / "storage-slim.json",
        help="JSON 報告輸出路徑",
    )
    args = parser.parse_args()

    out_root = _make_cache_root()

    checks = [
        (1, "link_tree", lambda: check_link_tree(out_root)),
        (2, "in_place_write_guard", lambda: check_in_place_write_guard(out_root)),
        (3, "retire", lambda: check_retire(out_root)),
        (4, "png_compression", lambda: check_png_compression(out_root)),
        (5, "save_npz", lambda: check_save_npz(out_root)),
    ]

    results: list[CheckResult] = []
    for idx, name, func in checks:
        _banner(idx, name)
        cr = CheckResult(name)
        try:
            cr = func()
        except Exception as exc:
            cr.passed = False
            cr.value = f"ERROR: {type(exc).__name__}: {exc}"
            tb_lines = traceback.format_exc().strip().splitlines()
            last_lines = "\n".join(tb_lines[-6:]) if len(tb_lines) >= 6 else "\n".join(tb_lines)
            cr.detail = f"Exception traceback (last lines):\n{last_lines}"
            print(f"  [ERROR] {type(exc).__name__}: {exc}")
            print(f"  {cr.detail}")
        _result_line(cr)
        results.append(cr)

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

    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    print(f"\n{'='*60}")
    print(f"結果：{status.upper()}  ({sum(r.passed for r in results)}/{len(results)} 通過)")
    if args.report:
        print(f"報告：{args.report}")
    print(f"暫存：{out_root}")

    if not all_passed:
        sys.exit(1)


if __name__ == "__main__":
    main()
