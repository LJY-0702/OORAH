"""
pick_records.py
---------------
為每個「版本家族」挑選最清楚的原始輸出片段（最多 3 個，來自不同事件），
把整個片段資料夾移動到 <dest>/<家族>/。只移動，絕對不刪除任何檔案。
建議先用 --dry-run 確認。

用法：
    python pick_records.py \\
        --outputs Simulation/outputs \\
        --runs runs_to_move.txt \\
        --dest _records_pick \\
        [--dry-run]
"""

from __future__ import annotations

import argparse
import csv
import os
import shutil
from pathlib import Path
from typing import NamedTuple

import numpy as np
from PIL import Image

# ---------------------------------------------------------------------------
# 版本家族對應表（先符合的規則優先）
# ---------------------------------------------------------------------------
FAMILY_RULES: list[tuple[str, str]] = [
    ("population-five-day-autonomous-v5", "autonomous-v5"),
    ("autonomous-v5",                     "autonomous-v5"),
    ("autonomous-v4",                     "autonomous-v4"),
    ("autonomous-",                       "autonomous-v3"),
    ("population-fixedcube",              "fixedcube"),
    ("population-",                       "population-sync"),
    ("streaming-",                        "streaming"),
    ("stargaze-",                         "constellation-batch"),
    ("constellation-",                    "constellation-batch"),
    ("gmat-",                             "constellation-batch"),
    ("p3-",                               "p3"),
    ("p2-",                               "p2"),
    ("image-detector",                    "image-detector"),
    ("native-",                           "native-mask"),
    ("mask16-",                           "native-mask"),
]


def get_family(run_name: str) -> str:
    """依 run 名稱前綴判斷所屬版本家族。"""
    for prefix, family in FAMILY_RULES:
        if run_name.startswith(prefix):
            return family
    return "misc"


# ---------------------------------------------------------------------------
# 影像品質計算
# ---------------------------------------------------------------------------

def decode_mask_uint16(img_arr: np.ndarray) -> np.ndarray:
    """
    將 PIL 以 RGB 模式讀入的 uint16 mask 解碼。
    值 = R + 256 * G；0 為背景。
    img_arr shape: (H, W, 3)，dtype uint8（PIL RGB 拆出的 R、G 通道）
    """
    r = img_arr[:, :, 0].astype(np.uint32)
    g = img_arr[:, :, 1].astype(np.uint32)
    return (r + 256 * g).astype(np.uint32)


def score_frame(rgb_path: Path, mask_path: Path) -> tuple[int, float] | None:
    """
    計算單幀分數。
    回傳 (mask 非零像素數, mask 範圍內 RGB 平均亮度)；
    若 mask 全為 0 則回傳 None。
    """
    try:
        rgb_img = Image.open(rgb_path).convert("RGB")
        mask_img = Image.open(mask_path).convert("RGB")
    except Exception:
        return None

    rgb_arr = np.array(rgb_img, dtype=np.float32)        # (H, W, 3)
    mask_arr = np.array(mask_img, dtype=np.uint8)        # (H, W, 3)

    decoded = decode_mask_uint16(mask_arr)               # (H, W)
    nonzero_mask = decoded > 0
    n_pixels = int(nonzero_mask.sum())

    if n_pixels == 0:
        return None

    brightness = float(rgb_arr[nonzero_mask].mean())
    return (n_pixels, brightness)


# ---------------------------------------------------------------------------
# 候選幀收集（每 5 幀抽 1 幀）
# ---------------------------------------------------------------------------

class Candidate(NamedTuple):
    score: tuple[int, float]      # (mask_pixels, mean_brightness)
    rgb_path: Path
    mask_path: Path
    run: str
    event_key: str                # run + event/frames 資料夾，作為多樣性 key


def collect_candidates_event_style(
    run_dir: Path,
    run_name: str,
    stride: int = 5,
) -> list[Candidate]:
    """
    格式一：<run>/<event>/rgb/NNNNNN.png + <event>/instance/NNNNNN.png
    """
    candidates: list[Candidate] = []

    for event_dir in sorted(run_dir.iterdir()):
        if not event_dir.is_dir():
            continue
        rgb_dir = event_dir / "rgb"
        inst_dir = event_dir / "instance"
        if not rgb_dir.is_dir() or not inst_dir.is_dir():
            continue

        rgb_files = sorted(rgb_dir.glob("*.png"))
        for i, rgb_path in enumerate(rgb_files):
            if i % stride != 0:
                continue
            mask_path = inst_dir / rgb_path.name
            if not mask_path.exists():
                continue
            result = score_frame(rgb_path, mask_path)
            if result is None:
                continue
            event_key = f"{run_name}/{event_dir.name}"
            candidates.append(Candidate(
                score=result,
                rgb_path=rgb_path,
                mask_path=mask_path,
                run=run_name,
                event_key=event_key,
            ))

    return candidates


def collect_candidates_frames_style(
    run_dir: Path,
    run_name: str,
    stride: int = 5,
) -> list[Candidate]:
    """
    格式二：<run>/frames/NNNNNN/rgb_*.png + 同資料夾 instance_*.png
    """
    candidates: list[Candidate] = []

    frames_root = run_dir / "frames"
    if not frames_root.is_dir():
        return candidates

    frame_dirs = sorted(frames_root.iterdir())
    for i, frame_dir in enumerate(frame_dirs):
        if not frame_dir.is_dir():
            continue
        if i % stride != 0:
            continue

        rgb_files = sorted(frame_dir.glob("rgb_*.png"))
        for rgb_path in rgb_files:
            # 對應的 instance 檔名：rgb_XXXX.png → instance_XXXX.png
            inst_name = rgb_path.name.replace("rgb_", "instance_", 1)
            mask_path = frame_dir / inst_name
            if not mask_path.exists():
                continue
            result = score_frame(rgb_path, mask_path)
            if result is None:
                continue
            event_key = f"{run_name}/frames/{frame_dir.name}"
            candidates.append(Candidate(
                score=result,
                rgb_path=rgb_path,
                mask_path=mask_path,
                run=run_name,
                event_key=event_key,
            ))

    return candidates


def collect_candidates(run_dir: Path, run_name: str, stride: int = 5) -> list[Candidate]:
    """遞迴找片段：含 rgb/+instance/ 的事件資料夾，或含 frames/ 的觀測者資料夾。
    event_key 為片段資料夾相對 run 的路徑。"""
    cands: list[Candidate] = []
    for rgb_dir in run_dir.rglob("rgb"):
        seg = rgb_dir.parent
        if rgb_dir.is_dir() and (seg / "instance").is_dir():
            for c in collect_candidates_event_style(seg.parent, run_name, stride):
                if Path(c.rgb_path).parent.parent == seg:
                    cands.append(c._replace(event_key=str(seg.relative_to(run_dir))))
    for frames in run_dir.rglob("frames"):
        if frames.is_dir():
            seg = frames.parent
            for c in collect_candidates_frames_style(seg, run_name, stride):
                cands.append(c._replace(event_key=str(seg.relative_to(run_dir))))
    return cands


# ---------------------------------------------------------------------------
# 每個家族挑選最多 3 張（來自不同 run 或不同事件）
# ---------------------------------------------------------------------------

def pick_top_diverse(candidates: list[Candidate], top_k: int = 3) -> list[Candidate]:
    """
    從候選清單中挑出最多 top_k 張，要求來自不同 event_key。
    排序依 (mask_pixels, mean_brightness) 降序。
    """
    sorted_cands = sorted(candidates, key=lambda c: c.score, reverse=True)
    seen_keys: set[str] = set()
    picked: list[Candidate] = []
    for cand in sorted_cands:
        if cand.event_key in seen_keys:
            continue
        seen_keys.add(cand.event_key)
        picked.append(cand)
        if len(picked) >= top_k:
            break
    return picked


# ---------------------------------------------------------------------------
# 輸出路徑產生
# ---------------------------------------------------------------------------

def make_dest_stem(run_name: str, rgb_path: Path, run_dir: Path) -> str:
    """
    將 run 名稱與相對路徑用 __ 串接，作為目的檔名主幹。
    例：run__event__rgb__000005
    """
    try:
        rel = rgb_path.relative_to(run_dir)
    except ValueError:
        rel = Path(rgb_path.name)

    parts = [run_name] + list(rel.with_suffix("").parts)
    return "__".join(parts)


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def process_all(
    outputs_dir: Path,
    runs: list[str],
    dest_dir: Path,
    dry_run: bool,
) -> None:
    """主要處理函式：依家族收集→挑選→複製→寫 CSV。"""

    total_runs = len(runs)
    # 按家族分組收集所有候選
    family_candidates: dict[str, list[Candidate]] = {}

    print(f"[pick_records] 開始處理，共 {total_runs} 個 run")

    for idx, run_name in enumerate(runs, 1):
        run_dir = outputs_dir / run_name
        pct = idx / total_runs * 100
        print(f"  [{pct:5.1f}%] 掃描 {run_name} ...", end=" ", flush=True)

        if not run_dir.is_dir():
            print("（找不到資料夾，略過）")
            continue

        family = get_family(run_name)
        cands = collect_candidates(run_dir, run_name)
        family_candidates.setdefault(family, []).extend(cands)
        print(f"候選 {len(cands)} 幀 → 家族 [{family}]")

    # 每個家族挑選
    print("\n[pick_records] 挑選各家族最佳影像 ...")

    csv_rows: list[dict] = []
    total_copied = 0

    for family, cands in sorted(family_candidates.items()):
        picked = pick_top_diverse(cands, top_k=3)
        print(f"  家族 [{family}]：挑選 {len(picked)}/{len(cands)} 幀")

        for cand in picked:
            run_dir = outputs_dir / cand.run
            seg = run_dir / cand.event_key
            seg_dest = dest_dir / family / "__".join([cand.run, *Path(cand.event_key).parts])

            csv_rows.append({
                "family": family,
                "run": cand.run,
                "rgb_source": f"{cand.event_key} (best frame {cand.rgb_path.name})",
                "mask_pixels": cand.score[0],
                "mean_brightness": f"{cand.score[1]:.4f}",
            })

            if dry_run:
                print(f"    [DRY-RUN] 會移動片段 {cand.run}/{cand.event_key} → {seg_dest}")
            else:
                # 只移動整個片段資料夾，不刪除任何東西
                seg_dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(seg), str(seg_dest))
                total_copied += 1

    # 寫 CSV
    csv_path = dest_dir / "records.csv"
    if dry_run:
        print(f"\n[DRY-RUN] 會寫出 CSV：{csv_path}")
        print(f"  共 {len(csv_rows)} 筆記錄")
    else:
        dest_dir.mkdir(parents=True, exist_ok=True)
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=["family", "run", "rgb_source", "mask_pixels", "mean_brightness"],
            )
            writer.writeheader()
            writer.writerows(csv_rows)
        print(f"\n[pick_records] 完成！複製 {total_copied} 個檔案，CSV → {csv_path}")


# ---------------------------------------------------------------------------
# 命令列入口
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="為每個版本家族挑選最清楚的影像（最多 3 張）並複製到目的資料夾。"
    )
    parser.add_argument("--outputs", required=True, type=Path,
                        help="Simulation/outputs 路徑")
    parser.add_argument("--runs", required=True, type=Path,
                        help="run 名稱清單檔（一行一個）")
    parser.add_argument("--dest", required=True, type=Path,
                        help="目的資料夾")
    parser.add_argument("--dry-run", action="store_true",
                        help="只印出結果，不複製任何檔案")
    args = parser.parse_args()

    if not args.outputs.is_dir():
        parser.error(f"--outputs 路徑不存在：{args.outputs}")
    if not args.runs.is_file():
        parser.error(f"--runs 清單檔不存在：{args.runs}")

    runs = [
        line.strip()
        for line in args.runs.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]

    if not runs:
        print("runs 清單為空，無事可做。")
        return

    process_all(
        outputs_dir=args.outputs,
        runs=runs,
        dest_dir=args.dest,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    main()
