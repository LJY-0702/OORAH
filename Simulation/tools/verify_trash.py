"""Self-contained verification suite for Simulation/tools/trash.py.

Creates a temporary git repo and linked worktree via tempfile (never touches the
real BASTION workspace), exercises put/list/restore/purge, the inventory and
every rejection rule via subprocess, and cleans up on exit.
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
import contextlib
from datetime import datetime, timedelta, timezone
import hashlib
import io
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
sys.path.insert(0, os.path.dirname(TRASH_PY))
import trash  # noqa: E402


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


def _call_trash(cwd: str, args: list[str]) -> subprocess.CompletedProcess[str]:
    """Like _run_trash without starting Python again, which costs most of the time. Changes the folder of this process."""
    out, err, old = io.StringIO(), io.StringIO(), os.getcwd()
    os.chdir(cwd)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = trash.main(args)
    finally:
        os.chdir(old)
    return subprocess.CompletedProcess(args, code, out.getvalue(), err.getvalue())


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


def _write(root: str, rel: str, content: bytes | str = b"x") -> str:
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(content.encode("utf-8") if isinstance(content, str) else content)
    return path


def _snapshot(root: str) -> dict[str, tuple]:
    """Every file and folder, .git included: name, size, time of the last change and content."""
    found = {}
    for cur, dirs, files in os.walk(root):
        found.update({os.path.join(cur, d): () for d in dirs})
        for name in files:
            path = os.path.join(cur, name)
            st = os.stat(path)
            with open(path, "rb") as fh:
                found[path] = (st.st_size, st.st_mtime_ns, hashlib.sha256(fh.read()).hexdigest())
    return found


def _new_repo(root: str, name: str) -> str:
    repo = os.path.join(root, name)
    os.makedirs(repo)
    _run_git(repo, ["-c", "init.defaultBranch=main", "init"])
    _run_git(repo, ["config", "user.name", "VerifyBot"])
    _run_git(repo, ["config", "user.email", "verify@example.com"])
    _write(repo, ".gitignore", "outputs/\ndist/\n_待刪除/\n")
    return repo


def _commit(repo: str, message: str) -> None:
    _run_git(repo, ["add", "-A"])
    _run_git(repo, ["commit", "-m", message])


def _link(target: str, path: str) -> bool:
    """A link to a file or folder; False where this computer does not allow it (file links on Windows need a special right)."""
    if os.name == "nt" and os.path.isdir(target):
        return subprocess.run(["cmd", "/c", "mklink", "/J", path, target], capture_output=True).returncode == 0
    try:
        os.symlink(target, path, target_is_directory=os.path.isdir(target))
        return True
    except OSError:
        return False


def check_kept_links(root: str) -> str:
    """--kept must be material that stays: no link to something that is moved, and not only links or empty files."""
    repo = _new_repo(root, "kept_repo")
    _commit(repo, "init")
    records = os.path.join(repo, "Simulation", "outputs", "_records")
    picture = _write(repo, "Simulation/outputs/run-1/image.png")
    run = os.path.dirname(picture)
    _write(repo, "Simulation/outputs/_records/real/best.png")
    _write(repo, "Simulation/outputs/_records/zero/best.png", b"")
    os.makedirs(os.path.join(records, "holder"))
    made = [name for name, target in (("sample", run), ("holder/inside", run), ("sample.png", picture), ("elsewhere", os.path.join(records, "real")))
            if _link(target, os.path.join(records, *name.split("/")))]
    cases = [x for x in made if x != "holder/inside"] + ["zero"] + ["sample/image.png"] * ("sample" in made) + ["holder"] * ("holder/inside" in made)
    for kept in cases:
        for mode in ([], ["--dry-run"]):
            r = _call_trash(repo, ["put", run, "--reason", "links", "--kept", kept, *mode])
            assert r.returncode == 2 and "--kept" in r.stderr and os.path.isfile(picture), (kept, mode, r.returncode, r.stderr)
    r = _call_trash(repo, ["put", run, "--reason", "links", "--kept", "real"])
    assert r.returncode == 0, r.stderr
    return f"拒絕 {len(cases)} 種：{', '.join(cases)}；真的檔案可用" + ("" if len(made) == 4 else f"；這台電腦只能建立這些連結：{made}")


def check_media(root: str) -> str:
    """put with pictures or videos needs --kept or --no-record; batches from before that rule still work."""
    repo = _new_repo(root, "media_repo")
    _commit(repo, "init")
    batches = os.path.join(repo, "_待刪除", "batches")
    record = _write(repo, "Simulation/outputs/_records/27_new/best.png")
    os.makedirs(os.path.join(repo, "Simulation", "outputs", "_records", "28_empty"))
    before = _snapshot(os.path.join(repo, "Simulation", "outputs", "_records"))
    run = os.path.dirname(_write(repo, "Simulation/outputs/run-1/data.json"))
    _write(repo, "Simulation/outputs/run-1/deep/er/000001.PNG")
    plain, film, own = _write(repo, "Simulation/outputs/run.log"), _write(repo, "Simulation/outputs/clip.mp4"), _write(repo, "Simulation/outputs/other.png")

    for args, why in (
        ([run], "--kept"), ([film], "--kept"), ([plain, run], "000001.PNG"), ([run, "--dry-run"], "--kept"), ([run, "--no-record", " "], "理由"),
        ([run, "--kept", "missing"], "已經存在"), ([run, "--kept", own], "已經存在"), ([run, "--kept", os.path.dirname(os.path.dirname(record))], "已經存在"), ([run, "--kept", "28_empty"], "空的"),
    ):
        r = _call_trash(repo, ["put", *args, "--reason", "media"])
        assert r.returncode == 2 and why in r.stderr, (args, r.returncode, r.stderr)
    assert os.path.isdir(run) and os.path.isfile(film) and os.path.isfile(plain) and not os.path.exists(batches), "拒絕後仍有搬動"

    for args, field, value in (
        ([run, "--kept", "27_new", "--kept", record], "kept", ["Simulation/outputs/_records/27_new", "Simulation/outputs/_records/27_new/best.png"]),
        ([film, "--no-record", "重複的影片"], "no_record", "重複的影片"), ([plain], "kept", None),
    ):
        r = _call_trash(repo, ["put", *args, "--reason", f"ok-{os.path.basename(args[0])}"])
        assert r.returncode == 0, (args, r.stderr)
        assert _find_single_batch(batches, f"ok-{os.path.basename(args[0])}")[1].get(field) == value, args
    assert _snapshot(os.path.join(repo, "Simulation", "outputs", "_records")) == before, "_records 被改動"

    # A batch written before this rule: pictures inside, none of the new fields.
    folder, data = _find_single_batch(batches, "ok-run-1")
    del data["kept"]
    data.update(kind="rebuildable", created_utc=(datetime.now(timezone.utc) - timedelta(days=20)).isoformat())
    _write(folder, "batch.json", json.dumps(data))
    r = _call_trash(repo, ["purge"])
    assert r.returncode == 0 and data["id"] in r.stdout, (r.stdout, r.stderr)
    r = _call_trash(repo, ["restore", data["id"]])
    assert r.returncode == 0 and os.path.isfile(os.path.join(run, "deep", "er", "000001.PNG")), r.stderr
    return "沒註明就拒絕且不搬動，--kept／--no-record 寫入批次，舊批次可還原與清理，_records 不變"


def check_inventory(root: str) -> str:
    """The inventory marks what is still needed, counts hard links once and changes nothing, not even the git index."""
    repo = _new_repo(root, "inventory_repo")
    out = "Simulation/outputs"
    _write(repo, "Simulation/tools/split.json", json.dumps(dict(run="t08-scoring", other="multi-7/alone_b", skip=["bench-old-*"], word="reports")))
    _write(repo, "docs.md", "看 t08-scoring。目錄 outputs/release 要留；reports 是普通字；near-name-2 不同名；中文 名稱 要留\n")
    _write(repo, "keep.json", json.dumps(dict(run="committed-run")))
    _commit(repo, "init")
    for name in ("dirty-run", "loose-run", "committed-run", "t08-scoring", "multi-7", "bench-old-3", "release", "reports", "near-name", "中文 名稱", "lonely", "_records"):
        _write(repo, f"{out}/{name}/data.bin", b"1" * 3_000_000)
    first = _write(repo, f"{out}/linked-a/data.bin", b"2" * 5_000_000)
    os.makedirs(os.path.join(repo, *out.split("/"), "linked-b"))
    os.link(first, os.path.join(repo, *out.split("/"), "linked-b", "data.bin"))
    _write(repo, "Simulation/dist/runtime-x/app.bin")

    for name in ("done", "open", "fresh"):
        tree = os.path.join(root, f"tree-{name}")
        _run_git(repo, ["worktree", "add", tree, "-b", f"work/{name}"])
        if name != "fresh":
            _write(tree, f"{name}.md", "near-name is still needed" if name == "open" else name)
            _commit(tree, name)
    _run_git(repo, ["merge", "--no-ff", "-m", "merge", "work/done"])
    _write(os.path.join(root, "tree-done"), f"{out}/left-behind/data.bin")
    # Not committed: an edit in another worktree, a new file there, and an edit here that no longer names what the others still do.
    _write(os.path.join(root, "tree-fresh"), "Simulation/tools/split.json", json.dumps(dict(run="dirty-run")))
    _write(os.path.join(root, "tree-done"), "new.json", json.dumps(dict(run="loose-run")))
    _write(repo, "keep.json", "{}")

    for kind in ("unique", "rebuildable", "new"):
        path = _write(repo, f"{kind}.bin")
        assert _call_trash(repo, ["put", path, "--reason", kind, "--kind", "rebuildable" if kind == "new" else kind]).returncode == 0
        folder, data = _find_single_batch(os.path.join(repo, "_待刪除", "batches"), kind)
        if kind != "new":
            data["created_utc"] = (datetime.now(timezone.utc) - timedelta(days=15)).isoformat()
            _write(folder, "batch.json", json.dumps(data))
    _write(repo, "_待刪除/batches/20200101T000000-broken/batch.json", "{bad")

    before = _snapshot(root)
    r = _call_trash(repo, ["inventory", "--min-mb", "0"])
    assert r.returncode == 0, r.stderr
    after = _snapshot(root)
    assert after == before, f"盤點改動了 {[p for p in before.keys() | after.keys() if before.get(p) != after.get(p)][:5]}"

    lines = r.stdout.splitlines()
    line = lambda text: next(x for x in lines if text in x)  # noqa: E731
    for name, ref in (("t08-scoring", "split.json 等 2 個檔"), ("multi-7", "split.json"), ("bench-old-3", "split.json"), ("release", "docs.md"), ("reports", "split.json"),
                      ("中文 名稱", "docs.md"), ("near-name", "open.md"),
                      ("dirty-run", "split.json"), ("loose-run", "new.json"), ("committed-run", "keep.json")):  # open.md exists only on a branch that is not merged
        assert f"  {name}  被引用：" in line(f"  {name}") and ref in line(f"  {name}"), (name, line(f"  {name}"))
    assert "被引用" not in line("  lonely") and "不可搬動" in line("  _records")
    assert "5.00" not in r.stdout and all(line(f"  linked-{x}").split()[:2] == ["0.01", "0.00"] for x in "ab"), r.stdout
    total = float(line("合計 ").split()[1])
    assert total == 0.04, f"硬連結沒有只算一次：{total}"  # 12 x 3 MB + 5 MB = 0.041 GB, 0.046 when counted twice
    assert "分支已合併" in line("work/done") and "分支還沒合併" in line("work/open") and "沒有自己的 commit" in line("work/fresh")
    assert "left-behind" in r.stdout and "runtime-x" in r.stdout and "硬碟剩餘" in r.stdout
    assert "unique，15 天，已滿 14 天：只能由使用者永久刪除" in r.stdout and "rebuildable，15 天，已滿 14 天：可用 purge" in r.stdout and "rebuildable，0 天" in r.stdout and "讀不懂" in line("-broken")
    return "引用（資料檔、萬用字元、未合併分支、各 worktree 未提交的修改與新檔、中文名）、硬連結、worktree、14 天都標示正確；所有檔案與 .git 前後相同"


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

    # These use repositories of their own, so they run next to the sequence below (at most three processes).
    pool = ProcessPoolExecutor(2)
    side = {}
    for check in (check_media, check_kept_links, check_inventory):
        folder = os.path.join(temp_root, check.__name__)
        os.makedirs(folder)
        side[check.__name__[6:]] = pool.submit(check, folder)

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

        def run_rejection_case(case_name: str, bad_paths: list[str], cwd: str | None = None) -> None:
            """With cwd as a real command, otherwise in this process."""
            try:
                r = (_run_trash if cwd else _call_trash)(cwd or main_repo, ["put", good_keep, *bad_paths, "--reason", f"reject-{case_name}"])
                code, err = r.returncode, r.stderr
                assert code == 2, f"預期回傳 2，實際 {code}, stderr={err!r}"
                assert err.strip(), "stderr 應有錯誤訊息"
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
        run_rejection_case("worktree_root", [main_repo], cwd=main_repo)

        # 3d. Ancestor of worktree root
        run_rejection_case("worktree_ancestor", [temp_root], cwd=main_repo)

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

        for name, job in side.items():
            try:
                record(name, True, job.result())
            except Exception as exc:
                record(name, False, f"{type(exc).__name__}: {exc}")

    finally:
        pool.shutdown()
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
    if elapsed > 30.0:  # catches a hang; 10 s failed on a busy PC with nothing wrong
        record("runtime_under_30s", False, f"耗時 {elapsed:.2f}s 超過 30s")

    passed = sum(1 for _, ok, _ in results if ok)
    total = len(results)
    print(f"{passed}/{total} passed")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
