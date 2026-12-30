"""Self-contained verification suite for Simulation/tools/trash.py.

Creates a temporary git repo and linked worktree via tempfile (never touches the
real BASTION workspace), exercises put/list/restore/purge and every rejection
rule via subprocess, and cleans up on exit.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time


TRASH_PY = os.path.abspath(os.path.join(os.path.dirname(__file__), "trash.py"))
BASTION_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def _configure_stdio() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def _handle_remove_readonly(func, path: str, exc: BaseException) -> None:
    if isinstance(exc, PermissionError):
        os.chmod(path, stat.S_IWRITE)
        func(path)
    else:
        raise exc


def _run_git(cwd: str, args: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
    res = subprocess.run(
        ["git", "-C", cwd, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if check and res.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed ({res.returncode}): {res.stderr.strip()}")
    return res


def _run_trash(cwd: str, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", TRASH_PY, *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _find_single_batch(trash_batches_dir: str, reason_substr: str) -> tuple[str, dict]:
    for name in sorted(os.listdir(trash_batches_dir)):
        bdir = os.path.join(trash_batches_dir, name)
        bjson = os.path.join(bdir, "batch.json")
        if os.path.isfile(bjson):
            with open(bjson, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if reason_substr in data.get("reason", ""):
                return bdir, data
    raise AssertionError(f"找不到 reason 含 {reason_substr!r} 的批次")


def main() -> int:
    _configure_stdio()
    start_t = time.monotonic()
    results: list[tuple[str, bool, str]] = []

    def record(name: str, ok: bool, detail: str) -> None:
        results.append((name, ok, detail))
        tag = "PASS" if ok else "FAIL"
        print(f"{tag}: {name} - {detail}")

    temp_root = tempfile.mkdtemp(prefix="verify_trash_")
    # Ensure temp_root is never inside real BASTION
    assert not os.path.commonpath([os.path.abspath(temp_root), BASTION_ROOT]) == BASTION_ROOT

    main_repo = os.path.join(temp_root, "main_repo")
    wt_repo = os.path.join(temp_root, "wt_repo")
    outside_dir = os.path.join(temp_root, "outside")
    os.makedirs(main_repo)
    os.makedirs(outside_dir)

    try:
        # Setup real git repo + 1 commit + linked worktree
        _run_git(main_repo, ["-c", "init.defaultBranch=main", "init"])
        readme = os.path.join(main_repo, "README.md")
        with open(readme, "w", encoding="utf-8") as fh:
            fh.write("temp repo\n")
        _run_git(main_repo, ["add", "README.md"])
        _run_git(
            main_repo,
            ["-c", "user.name=VerifyBot", "-c", "user.email=verify@example.com", "commit", "-m", "init"],
        )
        _run_git(main_repo, ["worktree", "add", wt_repo, "-b", "wt-branch"])

        batches_dir = os.path.join(main_repo, "_待刪除", "batches")

        # 1. Put + List + Restore roundtrip (Chinese filename + spaces + raw bytes)
        try:
            zh_dir = os.path.join(main_repo, "測試 資料夾")
            os.makedirs(zh_dir, exist_ok=True)
            zh_file = os.path.join(zh_dir, "中文 檔案 名稱.bin")
            payload = b"\x00\xff\x80BASTION \xe6\xb8\xac\xe8\xa9\xa6 data\r\n"
            with open(zh_file, "wb") as fh:
                fh.write(payload)

            r_put = _run_trash(main_repo, ["put", zh_file, "--reason", "roundtrip測試"])
            assert r_put.returncode == 0, r_put.stderr
            assert not os.path.lexists(zh_file), "原檔未被搬走"

            bdir, bdata = _find_single_batch(batches_dir, "roundtrip測試")
            assert bdata["kind"] == "unique"
            assert len(bdata["items"]) == 1
            item = bdata["items"][0]
            assert item["original"] == os.path.abspath(zh_file)
            assert "/" in item["stored"] and "\\" not in item["stored"]
            assert item["stored"].startswith("files/")
            assert item["type"] == "file"

            r_list = _run_trash(main_repo, ["list"])
            assert r_list.returncode == 0, r_list.stderr
            lines = [ln for ln in r_list.stdout.splitlines() if ln.strip()]
            assert bdata["id"] in r_list.stdout
            assert lines[-1].startswith("總計:"), lines[-1]

            r_res = _run_trash(main_repo, ["restore", bdata["id"]])
            assert r_res.returncode == 0, r_res.stderr
            with open(zh_file, "rb") as fh:
                restored_bytes = fh.read()
            assert restored_bytes == payload, "還原內容位元組不符"
            with open(os.path.join(bdir, "batch.json"), "r", encoding="utf-8") as fh:
                bdata_after = json.load(fh)
            assert "restored_utc" in bdata_after and bdata_after["restored_utc"]
            record("put_list_restore_roundtrip", True, "中文檔名與空格還原位元組一致並記錄 restored_utc")
        except Exception as exc:
            record("put_list_restore_roundtrip", False, str(exc))

        # 2. Worktree file goes into main repo's _待刪除
        try:
            wt_sub = os.path.join(wt_repo, "wt_sub")
            os.makedirs(wt_sub, exist_ok=True)
            wt_file = os.path.join(wt_sub, "from_wt.txt")
            with open(wt_file, "wb") as fh:
                fh.write(b"worktree content")

            r_wt = _run_trash(main_repo, ["put", wt_file, "--reason", "worktree測試"])
            assert r_wt.returncode == 0, r_wt.stderr
            assert not os.path.lexists(wt_file)
            assert not os.path.exists(os.path.join(wt_repo, "_待刪除")), "不應在 worktree 建待刪除區"
            bdir_wt, bdata_wt = _find_single_batch(batches_dir, "worktree測試")
            stored_file = os.path.join(bdir_wt, *bdata_wt["items"][0]["stored"].split("/"))
            assert os.path.isfile(stored_file)
            assert bdata_wt["items"][0]["stored"] == "files/wt_sub/from_wt.txt"

            r_wt_res = _run_trash(wt_repo, ["restore", bdata_wt["id"]])
            assert r_wt_res.returncode == 0, r_wt_res.stderr
            assert os.path.isfile(wt_file)
            record("worktree_to_main_trash", True, "worktree 檔案進入主 repo _待刪除且可還原")
        except Exception as exc:
            record("worktree_to_main_trash", False, str(exc))

        # Prepare valid file paired with every rejection case
        good_keep = os.path.join(main_repo, "good_keep.txt")
        with open(good_keep, "w", encoding="utf-8") as fh:
            fh.write("must remain untouched")

        def run_rejection_case(case_name: str, bad_paths: list[str], cwd: str = main_repo) -> None:
            try:
                r = _run_trash(cwd, ["put", good_keep, *bad_paths, "--reason", f"reject-{case_name}"])
                assert r.returncode == 2, f"預期回傳 2，實際 {r.returncode}, stdout={r.stdout!r}, stderr={r.stderr!r}"
                assert r.stderr.strip(), "stderr 應有錯誤訊息"
                assert os.path.isfile(good_keep), "同批合格檔案被搬走了"
                record(f"reject_{case_name}", True, "正確拒絕且未搬走同批合格檔案")
            except Exception as exc:
                record(f"reject_{case_name}", False, str(exc))

        # 3a. Nonexistent
        run_rejection_case("nonexistent", [os.path.join(main_repo, "does_not_exist.txt")])

        # 3b. Outside git worktree
        ext_file = os.path.join(outside_dir, "external.txt")
        with open(ext_file, "w", encoding="utf-8") as fh:
            fh.write("outside")
        run_rejection_case("outside_worktree", [ext_file])

        # 3c. Worktree root itself
        run_rejection_case("worktree_root", [main_repo])

        # 3d. Ancestor of worktree root
        run_rejection_case("worktree_ancestor", [temp_root])

        # 3e. Inside .git
        run_rejection_case("inside_dot_git", [os.path.join(main_repo, ".git", "HEAD")])

        # 3f. Directory containing .git
        nested_git_dir = os.path.join(main_repo, "nested_repo_dir")
        os.makedirs(os.path.join(nested_git_dir, "sub", ".git"), exist_ok=True)
        with open(os.path.join(nested_git_dir, "sub", ".git", "config"), "w", encoding="utf-8") as fh:
            fh.write("[core]\n")
        run_rejection_case("contains_dot_git", [nested_git_dir])

        # 3g. Inside _待刪除 and _待刪除 itself
        trash_dummy = os.path.join(main_repo, "_待刪除", "dummy.txt")
        with open(trash_dummy, "w", encoding="utf-8") as fh:
            fh.write("in trash")
        run_rejection_case("inside_trash", [trash_dummy])
        run_rejection_case("is_trash_dir", [os.path.join(main_repo, "_待刪除")])

        # 3h. Symlink or junction (Windows: cmd /c mklink /J; non-Windows: os.symlink)
        link_target = os.path.join(main_repo, "real_target_dir")
        os.makedirs(link_target, exist_ok=True)
        with open(os.path.join(link_target, "inner.txt"), "w", encoding="utf-8") as fh:
            fh.write("keep me")
        link_path = os.path.join(main_repo, "link_or_junction")
        link_created = False
        link_err = ""
        if os.name == "nt":
            mk = subprocess.run(
                ["cmd", "/c", "mklink", "/J", link_path, link_target],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if mk.returncode == 0:
                link_created = True
            else:
                link_err = (mk.stderr or mk.stdout).strip()
        else:
            try:
                os.symlink(link_target, link_path, target_is_directory=True)
                link_created = True
            except OSError as exc:
                link_err = str(exc)

        if not link_created and os.name == "nt":
            # Agent sandboxes on Windows may not create junctions; CI (Linux) always runs this case.
            print(f"SKIP: reject_symlink_or_junction - 無法建立 junction，未測試: {link_err}")
        elif not link_created:
            record("reject_symlink_or_junction", False, f"建立連結失敗: {link_err}")
        else:
            run_rejection_case("symlink_or_junction", [link_path])

        # 3i. Directory containing run.lock at nested level
        lock_dir = os.path.join(main_repo, "active_run")
        os.makedirs(os.path.join(lock_dir, "deep", "sub"), exist_ok=True)
        with open(os.path.join(lock_dir, "deep", "sub", "run.lock"), "w", encoding="utf-8") as fh:
            fh.write("12345")
        run_rejection_case("contains_run_lock", [lock_dir])

        # 3j. Inside or containing Simulation/outputs/_records
        rec_dir = os.path.join(main_repo, "Simulation", "outputs", "_records")
        os.makedirs(rec_dir, exist_ok=True)
        rec_file = os.path.join(rec_dir, "sample.txt")
        with open(rec_file, "w", encoding="utf-8") as fh:
            fh.write("record")
        run_rejection_case("inside_records", [rec_file])
        run_rejection_case("contains_records", [os.path.join(main_repo, "Simulation", "outputs")])

        # 3k. Mutually containing and duplicate paths in argument list
        parent_d = os.path.join(main_repo, "pair_dir")
        os.makedirs(parent_d, exist_ok=True)
        child_f = os.path.join(parent_d, "child.txt")
        with open(child_f, "w", encoding="utf-8") as fh:
            fh.write("child")
        run_rejection_case("mutually_containing", [parent_d, child_f])
        run_rejection_case("duplicate_paths", [child_f, child_f])

        # 4. Restore refuses & does not overwrite when original destination exists
        try:
            conflict_file = os.path.join(main_repo, "conflict.txt")
            with open(conflict_file, "wb") as fh:
                fh.write(b"v1_trashed")
            r_cput = _run_trash(main_repo, ["put", conflict_file, "--reason", "conflict測試"])
            assert r_cput.returncode == 0, r_cput.stderr
            bdir_c, bdata_c = _find_single_batch(batches_dir, "conflict測試")

            with open(conflict_file, "wb") as fh:
                fh.write(b"v2_existing_blocker")
            r_cres = _run_trash(main_repo, ["restore", bdata_c["id"]])
            assert r_cres.returncode == 2, f"預期回傳 2，實際 {r_cres.returncode}"
            with open(conflict_file, "rb") as fh:
                assert fh.read() == b"v2_existing_blocker", "原檔案被覆蓋了"
            with open(os.path.join(bdir_c, "batch.json"), "r", encoding="utf-8") as fh:
                assert "restored_utc" not in json.load(fh)
            record("restore_conflict_no_overwrite", True, "原位置有檔案時拒絕還原且不覆蓋")
        except Exception as exc:
            record("restore_conflict_no_overwrite", False, str(exc))

        # 5. Purge tests
        try:
            # Create unique (20d old), rebuildable-recent (now), rebuildable-old (15d old + readonly file)
            f_uniq = os.path.join(main_repo, "p_unique.txt")
            f_rec = os.path.join(main_repo, "p_recent.txt")
            d_old = os.path.join(main_repo, "p_old_dir")
            os.makedirs(d_old, exist_ok=True)
            f_ro = os.path.join(d_old, "readonly.txt")
            with open(f_uniq, "w", encoding="utf-8") as fh:
                fh.write("u")
            with open(f_rec, "w", encoding="utf-8") as fh:
                fh.write("r")
            with open(f_ro, "w", encoding="utf-8") as fh:
                fh.write("ro")
            os.chmod(f_ro, stat.S_IREAD)

            assert _run_trash(main_repo, ["put", f_uniq, "--kind", "unique", "--reason", "purge_uniq"]).returncode == 0
            assert _run_trash(main_repo, ["put", f_rec, "--kind", "rebuildable", "--reason", "purge_recent"]).returncode == 0
            assert _run_trash(main_repo, ["put", d_old, "--kind", "rebuildable", "--reason", "purge_old15"]).returncode == 0

            bdir_u, bdata_u = _find_single_batch(batches_dir, "purge_uniq")
            bdir_r, bdata_r = _find_single_batch(batches_dir, "purge_recent")
            bdir_o, bdata_o = _find_single_batch(batches_dir, "purge_old15")

            now_utc = datetime.now(timezone.utc)
            bdata_u["created_utc"] = (now_utc - timedelta(days=20)).isoformat()
            with open(os.path.join(bdir_u, "batch.json"), "w", encoding="utf-8") as fh:
                json.dump(bdata_u, fh, ensure_ascii=False, indent=2)

            bdata_o["created_utc"] = (now_utc - timedelta(days=15)).isoformat()
            with open(os.path.join(bdir_o, "batch.json"), "w", encoding="utf-8") as fh:
                json.dump(bdata_o, fh, ensure_ascii=False, indent=2)

            # Corrupt batch dir should warn and be skipped
            corrupt_dir = os.path.join(batches_dir, "20200101T000000-deadbe")
            os.makedirs(corrupt_dir, exist_ok=True)
            with open(os.path.join(corrupt_dir, "batch.json"), "w", encoding="utf-8") as fh:
                fh.write("{bad json")

            # 5a. --days 1 rejected
            r_d1 = _run_trash(main_repo, ["purge", "--days", "1"])
            assert r_d1.returncode == 2, f"--days 1 應拒絕，實際 {r_d1.returncode}"
            record("purge_reject_days_lt_14", True, "拒絕 --days 1")

            # 5b. purge without --apply does not delete
            r_dry = _run_trash(main_repo, ["purge"])
            assert r_dry.returncode == 0, r_dry.stderr
            assert "unique 批次請使用者自行刪除" in r_dry.stdout
            assert os.path.isdir(bdir_o), "沒有 --apply 不應刪除"
            record("purge_preview_only", True, "無 --apply 只列出不刪除並提示 unique")

            # 5c. purge --apply deletes 15d rebuildable (even with readonly), keeps unique & <14d
            r_app = _run_trash(main_repo, ["purge", "--apply"])
            assert r_app.returncode == 0, r_app.stderr
            assert "unique 批次請使用者自行刪除" in r_app.stdout
            assert not os.path.exists(bdir_o), "15 天前 rebuildable 應被刪除"
            assert os.path.isdir(bdir_u), "unique 批次不應被刪除"
            assert os.path.isdir(bdir_r), "14 天內 rebuildable 不應被刪除"
            purged_log = os.path.join(main_repo, "_待刪除", "purged.jsonl")
            assert os.path.isfile(purged_log), "缺少 purged.jsonl"
            with open(purged_log, "r", encoding="utf-8") as fh:
                log_rows = [json.loads(line) for line in fh if line.strip()]
            assert any(row.get("id") == bdata_o["id"] and row.get("reason") == "purge_old15" for row in log_rows)
            record("purge_apply_rules", True, "只刪 15 天前 rebuildable(含唯讀檔)並寫入 purged.jsonl，保留 unique 與 14 天內")
        except Exception as exc:
            record("purge_suite", False, str(exc))

    finally:
        # Clean up worktree first, then remove temp_root
        cleanup_ok = True
        cleanup_msg = "暫存資料夾已清除"
        try:
            if os.path.isdir(wt_repo):
                _run_git(main_repo, ["worktree", "remove", "--force", wt_repo], check=False)
            if os.path.exists(temp_root):
                shutil.rmtree(temp_root, onexc=_handle_remove_readonly)
            if os.path.exists(temp_root):
                cleanup_ok = False
                cleanup_msg = f"暫存資料夾仍存在: {temp_root}"
        except Exception as exc:
            cleanup_ok = False
            cleanup_msg = f"清除失敗: {exc}"
        record("temp_cleanup", cleanup_ok, cleanup_msg)

    elapsed = time.monotonic() - start_t
    if elapsed > 10.0:
        record("runtime_under_10s", False, f"耗時 {elapsed:.2f}s 超過 10s")

    passed = sum(1 for _, ok, _ in results if ok)
    total = len(results)
    print(f"{passed}/{total} passed")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
