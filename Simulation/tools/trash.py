"""Safe trash utility for BASTION.

Moves files or directories into `<main_repo_root>/_待刪除/batches/<id>/` instead
of deleting them directly, supports listing, restoring, and purging old
rebuildable batches. Uses only the Python 3.13 standard library.

`inventory` only reads: sizes, last change, and hints about what is still needed
(rules: 06 section 5). A hint is not a decision. An output without the mark
"被引用" can still be needed, for example when its name is put together in code,
or only named in a file that is not in any worktree.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import fnmatch
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
from typing import Any

MEDIA = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".exr", ".hdr", ".fits", ".svg",
    ".mp4", ".mov", ".avi", ".mkv", ".webm",
}
AREAS = ("Simulation/outputs", "Simulation/dist", "Simulation/BastionSim")
LOW_DISK_GB = 100  # 06 section 3: tidy up before starting work below this
PURGE_DAYS = 14


class TrashError(Exception):
    """Expected operational or validation failure reported to stderr with exit 2."""


@dataclass(frozen=True)
class PutTarget:
    original: str
    stored: str
    item_type: str
    worktree_root: str
    main_repo_root: str


def _configure_stdio() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def _is_link_or_junction(path: str) -> bool:
    return os.path.islink(path) or os.path.isjunction(path)


def _norm_cmp(path: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def _is_same_or_under(path: str, parent: str) -> bool:
    p = _norm_cmp(path)
    base = _norm_cmp(parent)
    try:
        return os.path.commonpath([p, base]) == base
    except ValueError:
        return False


def _is_strictly_under(path: str, parent: str) -> bool:
    return _norm_cmp(path) != _norm_cmp(parent) and _is_same_or_under(path, parent)


def _split_parts(path: str) -> list[str]:
    parts: list[str] = []
    cur = os.path.abspath(path)
    while True:
        head, tail = os.path.split(cur)
        if tail:
            parts.append(tail)
        if head == cur:
            if head:
                parts.append(head)
            break
        cur = head
    parts.reverse()
    return parts


def _run_git(cwd: str, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", cwd, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _query_worktree_for_dir(query_dir: str) -> tuple[str, str] | None:
    res = _run_git(query_dir, ["rev-parse", "--is-inside-work-tree"])
    if res.returncode != 0 or res.stdout.strip().lower() != "true":
        return None
    res2 = _run_git(
        query_dir,
        ["rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir"],
    )
    if res2.returncode != 0:
        return None
    lines = [line.strip() for line in res2.stdout.splitlines() if line.strip()]
    if len(lines) < 2:
        return None
    wt_root = os.path.abspath(lines[0])
    git_common_dir = os.path.abspath(lines[1])
    main_repo_root = os.path.dirname(git_common_dir)
    return wt_root, main_repo_root


def _query_main_repo_from_cwd() -> str:
    res = _run_git(
        os.getcwd(),
        ["rev-parse", "--path-format=absolute", "--git-common-dir"],
    )
    if res.returncode != 0 or not res.stdout.strip():
        raise TrashError("目前工作目錄不在 git repository 內")
    git_common_dir = os.path.abspath(res.stdout.strip())
    return os.path.dirname(git_common_dir)


def _check_intermediate_links(wt_root: str, target_abspath: str) -> None:
    rel = os.path.relpath(target_abspath, wt_root)
    parts = [p for p in rel.split(os.sep) if p and p != "."]
    cur = wt_root
    for part in parts[:-1]:
        cur = os.path.join(cur, part)
        if _is_link_or_junction(cur):
            raise TrashError(f"路徑經過 symlink 或 junction: {target_abspath}")


def _is_media(name: str) -> bool:
    return os.path.splitext(name)[1].lower() in MEDIA


def _scan_dir_safety(root_dir: str) -> str | None:
    """Refuse what must not move; return the first picture or video found."""
    media = None
    stack = [root_dir]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    name_norm = os.path.normcase(entry.name)
                    if name_norm == ".git":
                        raise TrashError(f"資料夾內包含 .git: {entry.path}")
                    if name_norm == "run.lock" and entry.is_file(follow_symlinks=False):
                        raise TrashError(f"資料夾內含有 run.lock (仍在執行): {entry.path}")
                    if (
                        not entry.is_symlink()
                        and not os.path.isjunction(entry.path)
                        and entry.is_dir(follow_symlinks=False)
                    ):
                        stack.append(entry.path)
                    elif media is None and _is_media(entry.name):
                        media = entry.path
        except OSError as exc:
            raise TrashError(f"掃描資料夾失敗: {cur}: {exc}") from exc
    return media


def _check_kept(raw_paths: list[str], main_repo_root: str, moved: list[str]) -> list[str]:
    """Report material must already be in _records of the main checkout (a worktree disappears with its session).

    It must be the files themselves: a link would point to nothing once the original is moved or purged."""
    records = os.path.join(main_repo_root, "Simulation", "outputs", "_records")
    kept = []
    for raw in raw_paths:
        path = next((p for p in (os.path.abspath(raw), os.path.join(records, raw)) if _is_strictly_under(p, records) and os.path.exists(p)), None)
        if path is None:
            raise TrashError(f"--kept 必須是 {records} 裡已經存在的項目: {raw}")
        real = os.path.realpath(path)
        if _norm_cmp(real) != _norm_cmp(os.path.join(os.path.realpath(records), os.path.relpath(path, records))):
            raise TrashError(f"--kept 不可以是連結，或經過連結: {path}")
        if any(_is_same_or_under(real, os.path.realpath(m)) for m in moved):
            raise TrashError(f"--kept 指到這次要搬走的項目: {path}")
        inside = [os.path.join(cur, n) for cur, dirs, files in os.walk(path) for n in dirs + files] if os.path.isdir(path) else [path]
        link = next((p for p in inside if _is_link_or_junction(p)), None)
        if link:
            raise TrashError(f"--kept 的資料夾裡有連結，要換成真的檔案: {link}")
        if not any(os.path.isfile(p) and os.path.getsize(p) for p in inside):
            raise TrashError(f"--kept 是空的: {path}")
        kept.append(os.path.relpath(path, main_repo_root).replace("\\", "/"))
    return kept


def _validate_put_targets(raw_paths: list[str], reason: str, has_record_note: bool) -> list[PutTarget]:
    if not reason or not reason.strip():
        raise TrashError("--reason 不可為空")

    cwd_wt_info = _query_worktree_for_dir(os.getcwd())
    abspaths = [os.path.abspath(p) for p in raw_paths]
    targets: list[PutTarget] = []

    for abspath in abspaths:
        if _is_link_or_junction(abspath):
            raise TrashError(f"拒絕搬移 symlink 或 junction: {abspath}")
        if not os.path.lexists(abspath):
            raise TrashError(f"路徑不存在: {abspath}")
        if any(os.path.normcase(part) == ".git" for part in _split_parts(abspath)):
            raise TrashError(f"不可搬移 .git 或其內部項目: {abspath}")

        if cwd_wt_info is not None:
            cwd_wt_root, cwd_main_root = cwd_wt_info
            if _is_same_or_under(cwd_wt_root, abspath):
                raise TrashError(f"不可搬移 worktree 根目錄或其上層: {abspath}")
            if _is_same_or_under(cwd_main_root, abspath):
                raise TrashError(f"不可搬移主 repo 根目錄或其上層: {abspath}")

        is_dir = os.path.isdir(abspath)
        query_dir = abspath if is_dir else os.path.dirname(abspath)
        wt_info = _query_worktree_for_dir(query_dir)
        if wt_info is None:
            raise TrashError(f"路徑不在 git worktree 內: {abspath}")

        wt_root, main_repo_root = wt_info
        if _is_same_or_under(wt_root, abspath):
            raise TrashError(f"不可搬移 worktree 根目錄或其上層: {abspath}")
        if _is_same_or_under(main_repo_root, abspath):
            raise TrashError(f"不可搬移主 repo 根目錄或其上層: {abspath}")

        _check_intermediate_links(wt_root, abspath)

        trash_dir = os.path.join(main_repo_root, "_待刪除")
        if _is_same_or_under(abspath, trash_dir) or _is_same_or_under(trash_dir, abspath):
            raise TrashError(f"不可搬移 _待刪除 或其內部/上層目錄: {abspath}")

        records_dirs = (
            os.path.join(wt_root, "Simulation", "outputs", "_records"),
            os.path.join(main_repo_root, "Simulation", "outputs", "_records"),
        )
        for rec_dir in records_dirs:
            if _is_same_or_under(abspath, rec_dir) or _is_same_or_under(rec_dir, abspath):
                raise TrashError(
                    f"不可搬移 Simulation/outputs/_records 或其內部/上層目錄: {abspath}"
                )

        if not is_dir and os.path.normcase(os.path.basename(abspath)) == "run.lock":
            raise TrashError(f"不可搬移 run.lock (仍在執行): {abspath}")
        media = _scan_dir_safety(abspath) if is_dir else abspath if _is_media(abspath) else None
        if media and not has_record_note:
            raise TrashError(
                f"含圖片或影片（{media}）：先把可用在報告的片段放進 _records，再加 --kept <_records 裡的路徑>；"
                '不需要留就加 --no-record "理由"'
            )

        rel = os.path.relpath(abspath, wt_root)
        stored = "files/" + rel.replace("\\", "/")
        item_type = "dir" if is_dir else "file"
        targets.append(
            PutTarget(
                original=abspath,
                stored=stored,
                item_type=item_type,
                worktree_root=wt_root,
                main_repo_root=main_repo_root,
            )
        )

    main_roots = {_norm_cmp(t.main_repo_root) for t in targets}
    if len(main_roots) != 1:
        raise TrashError("單次 put 的所有路徑必須屬於同一個主 repository")

    for i in range(len(targets)):
        for j in range(i + 1, len(targets)):
            pi = targets[i].original
            pj = targets[j].original
            if _norm_cmp(pi) == _norm_cmp(pj):
                raise TrashError(f"清單內有重複路徑: {pi}")
            if _is_same_or_under(pi, pj) or _is_same_or_under(pj, pi):
                raise TrashError(f"清單內路徑互相包含: {pi} 與 {pj}")
            if os.path.normcase(targets[i].stored) == os.path.normcase(targets[j].stored):
                raise TrashError(f"批次內目的路徑衝突: {targets[i].stored}")

    return targets


def _atomic_write_json(path: str, data: dict[str, Any]) -> None:
    tmp_path = f"{path}.tmp.{os.getpid()}"
    try:
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if os.path.lexists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


def _cmd_put(args: argparse.Namespace) -> int:
    if args.no_record is not None and not args.no_record.strip():
        raise TrashError("--no-record 要寫理由")
    targets = _validate_put_targets(args.paths, args.reason, bool(args.kept or args.no_record))
    main_repo_root = targets[0].main_repo_root
    kept = _check_kept(args.kept or [], main_repo_root, [t.original for t in targets])
    trash_dir = os.path.join(main_repo_root, "_待刪除")
    batches_dir = os.path.join(trash_dir, "batches")

    now = datetime.now(timezone.utc)
    ts_prefix = now.strftime("%Y%m%dT%H%M%S")

    if args.dry_run:
        print(f"[dry-run] 預計建立批次 ({args.kind}) 於 {batches_dir}，原因: {args.reason}")
        for t in targets:
            print(f"  {t.original} -> {t.stored} ({t.item_type})")
        return 0

    os.makedirs(batches_dir, exist_ok=True)
    while True:
        batch_id = f"{ts_prefix}-{secrets.token_hex(3)}"
        batch_dir = os.path.join(batches_dir, batch_id)
        if not os.path.lexists(batch_dir):
            break

    os.makedirs(batch_dir, exist_ok=False)
    batch_json_path = os.path.join(batch_dir, "batch.json")
    batch_data: dict[str, Any] = {
        "id": batch_id,
        "created_utc": now.isoformat(),
        "reason": args.reason,
        "kind": args.kind,
        "items": [
            {
                "original": t.original,
                "stored": t.stored,
                "type": t.item_type,
            }
            for t in targets
        ],
    }
    if kept:
        batch_data["kept"] = kept
    if args.no_record:
        batch_data["no_record"] = args.no_record
    _atomic_write_json(batch_json_path, batch_data)

    for t in targets:
        dst = os.path.join(batch_dir, *t.stored.split("/"))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        try:
            os.rename(t.original, dst)
        except OSError as exc:
            raise TrashError(
                f"搬移失敗（不可退回複製刪除；批次紀錄位於 {batch_json_path}）: "
                f"{t.original} -> {dst}: {exc}"
            ) from exc

    print(f"已移入待刪除區: {batch_id} ({args.kind}, {len(targets)} 項)")
    return 0


def _dir_size_bytes(path: str) -> int:
    if not os.path.isdir(path) or _is_link_or_junction(path):
        return 0
    total = 0
    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    if entry.is_symlink() or os.path.isjunction(entry.path):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                    elif entry.is_file(follow_symlinks=False):
                        total += entry.stat(follow_symlinks=False).st_size
        except OSError:
            pass
    return total


def _load_batch_json(batch_dir: str) -> dict[str, Any]:
    json_path = os.path.join(batch_dir, "batch.json")
    with open(json_path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError("batch.json 必須為 JSON 物件")
    for req in ("id", "created_utc", "reason", "kind", "items"):
        if req not in data:
            raise ValueError(f"batch.json 缺少欄位: {req}")
    if not isinstance(data["items"], list):
        raise ValueError("batch.json items 必須為陣列")
    return data


def _parse_iso_utc(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _cmd_list(_args: argparse.Namespace) -> int:
    main_repo_root = _query_main_repo_from_cwd()
    batches_dir = os.path.join(main_repo_root, "_待刪除", "batches")
    if not os.path.isdir(batches_dir):
        print("總計: 0 批, 0 項, 0.00 MB")
        return 0

    total_batches = 0
    total_items = 0
    total_bytes = 0

    entries = sorted(os.scandir(batches_dir), key=lambda e: e.name)
    for entry in entries:
        if _is_link_or_junction(entry.path) or not entry.is_dir(follow_symlinks=False):
            print(f"警告: 略過非一般資料夾項目: {entry.path}", file=sys.stderr)
            continue
        try:
            data = _load_batch_json(entry.path)
        except Exception as exc:
            print(f"警告: 略過損壞或缺少 batch.json 的批次 {entry.name}: {exc}", file=sys.stderr)
            continue

        size_bytes = _dir_size_bytes(os.path.join(entry.path, "files"))
        size_mb = size_bytes / (1024 * 1024)
        item_count = len(data["items"])
        total_batches += 1
        total_items += item_count
        total_bytes += size_bytes

        status = f" [已還原: {data['restored_utc']}]" if data.get("restored_utc") else ""
        print(
            f"{data['id']} | {data['created_utc']}{status} | {data['kind']} | "
            f"{size_mb:.2f} MB | {item_count} 項 | {data['reason']}"
        )

    total_mb = total_bytes / (1024 * 1024)
    print(f"總計: {total_batches} 批, {total_items} 項, {total_mb:.2f} MB")
    return 0


def _cleanup_empty_dirs(root_dir: str) -> None:
    if not os.path.isdir(root_dir) or _is_link_or_junction(root_dir):
        return
    for cur, dirs, files in os.walk(root_dir, topdown=False, followlinks=False):
        if not dirs and not files:
            try:
                os.rmdir(cur)
            except OSError:
                pass
        else:
            try:
                if not os.listdir(cur):
                    os.rmdir(cur)
            except OSError:
                pass


def _cmd_restore(args: argparse.Namespace) -> int:
    batch_id = args.batch_id
    if (
        not batch_id
        or batch_id in (".", "..")
        or "/" in batch_id
        or "\\" in batch_id
    ):
        raise TrashError(f"無效的批次 ID: {batch_id}")

    main_repo_root = _query_main_repo_from_cwd()
    batches_dir = os.path.join(main_repo_root, "_待刪除", "batches")
    batch_dir = os.path.join(batches_dir, batch_id)

    if _is_link_or_junction(batch_dir) or not os.path.isdir(batch_dir):
        raise TrashError(f"找不到批次資料夾: {batch_id}")

    try:
        data = _load_batch_json(batch_dir)
    except Exception as exc:
        raise TrashError(f"讀取批次 {batch_id} 的 batch.json 失敗: {exc}") from exc

    if data.get("restored_utc"):
        raise TrashError(f"批次 {batch_id} 已於 {data['restored_utc']} 還原過")

    moves: list[tuple[str, str]] = []
    for item in data["items"]:
        if not isinstance(item, dict):
            raise TrashError(f"批次 {batch_id} 項目格式錯誤")
        original = item.get("original")
        stored = item.get("stored")
        if not isinstance(original, str) or not isinstance(stored, str):
            raise TrashError(f"批次 {batch_id} 項目缺少 original 或 stored")
        if not os.path.isabs(original):
            raise TrashError(f"original 並非絕對路徑: {original}")

        src = os.path.abspath(os.path.join(batch_dir, *stored.split("/")))
        if not _is_strictly_under(src, batch_dir):
            raise TrashError(f"stored 路徑不合法: {stored}")
        if not os.path.lexists(src):
            raise TrashError(f"待刪除區找不到來源檔案: {src}")
        if os.path.lexists(original):
            raise TrashError(f"原位置已存在項目，整批拒絕還原: {original}")
        moves.append((src, original))

    if args.dry_run:
        print(f"[dry-run] 預計還原批次 {batch_id} ({len(moves)} 項):")
        for src, dst in moves:
            print(f"  {src} -> {dst}")
        return 0

    for src, dst in moves:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        try:
            os.rename(src, dst)
        except OSError as exc:
            raise TrashError(
                f"還原搬移失敗（不可退回複製刪除）: {src} -> {dst}: {exc}"
            ) from exc

    _cleanup_empty_dirs(os.path.join(batch_dir, "files"))
    data["restored_utc"] = datetime.now(timezone.utc).isoformat()
    _atomic_write_json(os.path.join(batch_dir, "batch.json"), data)
    print(f"已還原批次: {batch_id} ({len(moves)} 項)")
    return 0


def _handle_remove_readonly(func: Any, path: str, exc: BaseException) -> None:
    if isinstance(exc, PermissionError):
        os.chmod(path, stat.S_IWRITE)
        func(path)
    else:
        raise exc


def _cmd_purge(args: argparse.Namespace) -> int:
    if args.days < 14:
        raise TrashError(f"--days 不得小於 14 (目前為 {args.days})")

    main_repo_root = _query_main_repo_from_cwd()
    trash_dir = os.path.join(main_repo_root, "_待刪除")
    batches_dir = os.path.join(trash_dir, "batches")
    if not os.path.isdir(batches_dir):
        print("沒有可清理的批次")
        return 0

    now_utc = datetime.now(timezone.utc)
    cutoff = timedelta(days=args.days)

    unique_batches: list[str] = []
    eligible: list[tuple[str, dict[str, Any]]] = []

    entries = sorted(os.scandir(batches_dir), key=lambda e: e.name)
    for entry in entries:
        if _is_link_or_junction(entry.path) or not entry.is_dir(follow_symlinks=False):
            print(f"警告: 略過異常批次項目（非一般資料夾或為連結）: {entry.path}", file=sys.stderr)
            continue
        try:
            data = _load_batch_json(entry.path)
            created_dt = _parse_iso_utc(str(data["created_utc"]))
        except Exception as exc:
            print(f"警告: 略過損壞或缺少 batch.json 的批次 {entry.name}: {exc}", file=sys.stderr)
            continue

        kind = data.get("kind")
        if kind == "unique":
            unique_batches.append(str(data["id"]))
            continue
        if kind != "rebuildable":
            print(f"警告: 略過未知種類 ({kind}) 的批次 {entry.name}", file=sys.stderr)
            continue

        if data.get("restored_utc"):
            continue

        if (now_utc - created_dt) > cutoff:
            eligible.append((entry.path, data))

    if unique_batches:
        print(f"unique 批次請使用者自行刪除 ({len(unique_batches)} 批): {', '.join(unique_batches)}")

    if not eligible:
        print(f"沒有建立超過 {args.days} 天且未還原的 rebuildable 批次")
        return 0

    if not args.apply:
        print(f"[預覽] 以下 {len(eligible)} 批 rebuildable 批次將被永久刪除:")
        for batch_path, data in eligible:
            print(f"  {data['id']} | {data['created_utc']} | {data['reason']} ({batch_path})")
        return 0

    purged_log_path = os.path.join(trash_dir, "purged.jsonl")
    for batch_path, data in eligible:
        abs_batch = os.path.abspath(batch_path)
        abs_batches = os.path.abspath(batches_dir)
        if (
            _is_link_or_junction(trash_dir)
            or _is_link_or_junction(batches_dir)
            or _is_link_or_junction(abs_batch)
            or _norm_cmp(os.path.dirname(abs_batch)) != _norm_cmp(abs_batches)
            or os.path.basename(os.path.dirname(abs_batch)) != "batches"
        ):
            raise TrashError(f"刪除前安全檢查失敗，拒絕永久刪除: {abs_batch}")

        shutil.rmtree(abs_batch, onexc=_handle_remove_readonly)

        record = {
            "id": data["id"],
            "purged_utc": datetime.now(timezone.utc).isoformat(),
            "created_utc": data["created_utc"],
            "reason": data["reason"],
        }
        with open(purged_log_path, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

        print(f"已永久刪除 rebuildable 批次: {data['id']}")

    return 0


def _git_read(cwd: str, *args: str) -> str:
    """Without optional locks git does not even refresh its index file."""
    res = _run_git(cwd, ["--no-optional-locks", *args])
    return res.stdout if res.returncode == 0 else ""


def _files(root: str, unreadable: list[str]) -> Any:
    """(path, os.stat) of every file. scandir alone gives no hard link data on Windows. Links and junctions are not followed."""
    stack = [root]
    while stack:
        cur = stack.pop()
        try:
            if not os.path.isdir(cur):
                yield cur, os.stat(cur, follow_symlinks=False)
                continue
            with os.scandir(cur) as it:
                for entry in it:
                    if entry.is_symlink() or entry.is_junction():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                    else:
                        yield entry.path, os.stat(entry.path, follow_symlinks=False)
        except OSError:
            unreadable.append(cur)


class _Sizes:
    """Sizes with every hard-linked file counted once, inside an item and in the total."""

    def __init__(self) -> None:
        self.seen: set[tuple[int, int]] = set()
        self.total = 0
        self.unreadable: list[str] = []

    def measure(self, path: str) -> tuple[int, int, float]:
        """(size, bytes that no other place shares, time of the last change)."""
        links: dict[tuple[int, int], list[int]] = {}
        newest = 0.0
        for _, st in _files(path, self.unreadable):
            links.setdefault((st.st_dev, st.st_ino), [0, st.st_nlink, st.st_size])[0] += 1
            newest = max(newest, st.st_mtime)
        for key, (_, _, size) in links.items():
            if key not in self.seen:
                self.seen.add(key)
                self.total += size
        return sum(v[2] for v in links.values()), sum(v[2] for v in links.values() if v[0] >= v[1]), newest


def _references(worktrees: list[str], names: set[str]) -> dict[str, list[str]]:
    """{output name: files that name it}, from the files git lists in every worktree, as they are on disk now:
    also edits that are not committed and new files that are not ignored. Unchanged files with the same content are read once.
    Pictures, binary files and files over 8 MB are not read.

    A plain word such as "reports" counts only as a path or in quotes, or half the repository would refer to it."""
    found: dict[str, list[str]] = {n: [] for n in names}
    plain = {n for n in names if n.isalpha() and n.isascii()}
    odd = {n for n in names if not re.fullmatch(r"[A-Za-z0-9_.-]+", n)}
    done: set[str] = set()
    for tree in worktrees:
        listed = []
        edited = set(_git_read(tree, "ls-files", "-m", "-z").split("\0"))
        for line in _git_read(tree, "ls-files", "-s", "-z").split("\0"):
            if line:
                info, path = line.split("\t", 1)
                listed.append(("" if path in edited else info.split()[1], path))  # only for an unchanged file is the index its content
        listed += [("", p) for p in _git_read(tree, "ls-files", "--others", "--exclude-standard", "-z").split("\0") if p]
        for blob, path in listed:
            if blob and blob in done:
                continue
            full = os.path.join(tree, path)
            try:
                if _is_media(path) or os.path.getsize(full) > 8_000_000:
                    continue
                with open(full, "rb") as fh:
                    raw = fh.read()
            except OSError:
                continue
            done.add(blob)
            if b"\0" in raw[:8000]:
                continue
            text = raw.decode("utf-8", "replace")
            tokens = {t.strip(".") for t in re.findall(r"[A-Za-z0-9_.*-]+", text)}
            hits = (tokens & names) - plain
            hits |= {n for n in plain & tokens if re.search(rf"(outputs|dist|BastionSim)[/\\]+{n}\b|[\"']{n}[\"'/\\]", text)}
            hits |= {n for n in odd if n in text}
            for pattern in (t for t in tokens if len(t.split("*")[0]) >= 3 and "*" in t):
                hits |= set(fnmatch.filter(names, pattern))
            for name in hits:
                if path not in found[name]:
                    found[name].append(path)
    for paths in found.values():  # code and data first: these break when the output is gone
        paths.sort(key=lambda p: (p.endswith(".md") or p.startswith(".scratch/") or "/archive/" in p, p))
    return found


def _worktrees(main_repo_root: str) -> list[tuple[str, str, str]]:
    """(path, branch, note about main) of every worktree."""
    base = next((r for r in ("refs/remotes/origin/main", "refs/heads/main") if _git_read(main_repo_root, "rev-parse", "--verify", "-q", r)), None)
    own_main = set(_git_read(main_repo_root, "rev-list", "--first-parent", base).split()) if base else set()
    found = []
    for block in _git_read(main_repo_root, "worktree", "list", "--porcelain").split("\n\n"):
        facts = dict((line.split(" ", 1) + [""])[:2] for line in block.splitlines())
        if "worktree" not in facts:
            continue
        head = facts.get("HEAD", "")
        branch = facts.get("branch", "").removeprefix("refs/heads/") or "(沒有分支)"
        if branch == "main":
            note = ""
        elif head in own_main:
            note = "沒有自己的 commit"  # just started, or never used: not the same as merged
        elif base and _run_git(main_repo_root, ["--no-optional-locks", "merge-base", "--is-ancestor", head, base]).returncode == 0:
            note = "分支已合併"
        else:
            note = "分支還沒合併"
        found.append((os.path.abspath(facts["worktree"]), branch, note))
    return found


def _cmd_inventory(args: argparse.Namespace) -> int:
    """Reads only. Nothing here may write, move or delete."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    from adapter.provenance import progress

    started = datetime.now(timezone.utc)
    main_repo_root = _query_main_repo_from_cwd()
    sizes = _Sizes()
    day = lambda t: datetime.fromtimestamp(t).strftime("%Y-%m-%d") if t else "—"  # noqa: E731
    gb = lambda b: f"{b / 1e9:8.2f}"  # noqa: E731

    trees = _worktrees(main_repo_root)
    items = []  # (area, name, path)
    for tree, _, _ in trees:
        for area in AREAS if _norm_cmp(tree) == _norm_cmp(main_repo_root) else AREAS[:1]:
            folder = os.path.join(tree, *area.split("/"))
            if os.path.isdir(folder) and not _is_link_or_junction(folder):
                items += [(folder, e.name, e.path) for e in sorted(os.scandir(folder), key=lambda e: e.name) if not e.is_symlink() and not e.is_junction()]
    trash_dir = os.path.join(main_repo_root, "_待刪除")
    batches_dir = os.path.join(trash_dir, "batches")
    trash = [e.path for d in (trash_dir, batches_dir) if os.path.isdir(d) for e in sorted(os.scandir(d), key=lambda e: e.name) if e.path != batches_dir]
    steps = len(items) + len(trash) + len(trees) + 1
    refs = _references([t for t, _, _ in trees if os.path.isdir(t)], {n for _, n, _ in items if n != "_records"})
    tracked = {os.path.join(main_repo_root, *p.split("/")[:3]) for p in _git_read(main_repo_root, "ls-files", "-z", "--", *AREAS).split("\0") if p}
    progress("盤點", 1, steps)

    lines = []
    for i, (folder, name, path) in enumerate(items):
        size, own, newest = sizes.measure(path)
        notes = []
        if name == "_records":
            notes.append("報告素材，不可搬動")
        elif path in tracked:
            notes.append("在 git 裡")
        elif refs[name]:
            more = f" 等 {len(refs[name])} 個檔" if len(refs[name]) > 1 else ""
            notes.append(f"被引用：{refs[name][0]}{more}")
        lines.append((folder, size, f"{gb(size)} {gb(own)}  {day(newest)}  {name}  {'；'.join(notes)}".rstrip()))
        progress("盤點", 2 + i, steps, note=name)

    area = None
    print("單位 GB。「大小」中硬連結的檔案只算一次；「獨佔」是沒有和別處共用的部分，移走後最多只能省這些。")
    for folder, size, line in lines:
        if folder != area:
            area = folder
            print(f"\n== {folder}\n    大小     獨佔  最後修改")
        if size >= args.min_mb * 1e6:
            print(line)
    small = sum(size < args.min_mb * 1e6 for _, size, _ in lines)
    if small:
        print(f"（另有 {small} 項小於 {args.min_mb:g} MB 沒有列出，總計有算；--min-mb 0 全部列出）")

    print("\n== worktree（大小含它的輸出）")
    for i, (tree, branch, note) in enumerate(trees):
        if _norm_cmp(tree) != _norm_cmp(main_repo_root):
            if os.path.isdir(tree):
                size, _, newest = sizes.measure(tree)
                print(f"{gb(size)}  {day(newest)}  {tree}  {branch}  {note}")
            else:
                print(f"       —  {tree}  {branch}  資料夾不存在")
        progress("盤點", 2 + len(items) + i, steps, note=branch)

    print(f"\n== 待刪除區 {trash_dir}")
    for i, path in enumerate(trash):
        size, _, newest = sizes.measure(path)
        if os.path.dirname(path) == batches_dir:
            try:
                data = _load_batch_json(path)
                age = (started - _parse_iso_utc(str(data["created_utc"]))).days
                note = f"{data['kind']}，{age} 天"
                if data.get("restored_utc"):
                    note += "，已還原"
                elif age >= PURGE_DAYS:
                    note += "，已滿 14 天：" + ("可用 purge" if data["kind"] == "rebuildable" else "只能由使用者永久刪除")
            except Exception as exc:  # the inventory must show a damaged batch, not stop at it
                note = f"batch.json 讀不懂：{exc}"
        else:
            note = "不是批次，只能由使用者處理"
        print(f"{gb(size)}  {day(newest)}  {os.path.basename(path)}  {note}")
        progress("盤點", 2 + len(items) + len(trees) + i, steps, note=os.path.basename(path))

    free = shutil.disk_usage(main_repo_root).free / 1e9
    print(f"\n合計 {sizes.total / 1e9:.2f} GB（硬連結只算一次）；硬碟剩餘 {free:.0f} GB" + (f"，低於 {LOW_DISK_GB} GB：先整理再開工" if free < LOW_DISK_GB else ""))
    if sizes.unreadable:
        print(f"警告：{len(sizes.unreadable)} 個位置讀不到，大小偏少，例如 {sizes.unreadable[0]}")
    print(f"只讀取，沒有搬移或刪除任何檔案。沒有標示「被引用」不代表可以丟。用時 {(datetime.now(timezone.utc) - started).total_seconds():.0f} 秒。")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="trash.py",
        description="BASTION 安全刪除工具（搬移至主 repo _待刪除 區）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_put = sub.add_parser("put", help="將檔案或資料夾移入待刪除區")
    p_put.add_argument("paths", nargs="+", help="要移入待刪除區的路徑")
    p_put.add_argument("--reason", required=True, help="刪除原因（必填）")
    p_put.add_argument(
        "--kind",
        choices=["unique", "rebuildable"],
        default="unique",
        help="資料類型（預設 unique）",
    )
    p_put.add_argument("--kept", action="append", metavar="PATH", help="已放進 _records 的報告素材；含圖片或影片時必填（可重複）")
    p_put.add_argument("--no-record", metavar="理由", help="含圖片或影片，但不需要留素材的理由")
    p_put.add_argument("--dry-run", action="store_true", help="只預覽不實際搬移")

    sub.add_parser("list", help="列出待刪除區批次")

    p_inv = sub.add_parser("inventory", help="唯讀盤點輸出、dist、worktree、待刪除區與硬碟空間")
    p_inv.add_argument("--min-mb", type=float, default=10, help="小於這個大小的輸出不逐項列出（預設 10）")

    p_restore = sub.add_parser("restore", help="還原指定批次")
    p_restore.add_argument("batch_id", help="批次 ID")
    p_restore.add_argument("--dry-run", action="store_true", help="只預覽不實際還原")

    p_purge = sub.add_parser("purge", help="永久刪除過期的 rebuildable 批次")
    p_purge.add_argument("--days", type=int, default=14, help="保留天數下限（必須 >= 14，預設 14）")
    p_purge.add_argument("--apply", action="store_true", help="實際執行永久刪除")

    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "put":
            return _cmd_put(args)
        if args.command == "list":
            return _cmd_list(args)
        if args.command == "inventory":
            return _cmd_inventory(args)
        if args.command == "restore":
            return _cmd_restore(args)
        if args.command == "purge":
            return _cmd_purge(args)
        raise TrashError(f"未知子命令: {args.command}")
    except TrashError as exc:
        print(f"錯誤: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
