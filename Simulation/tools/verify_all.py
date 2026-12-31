"""
用途：統一執行所有 verify_*.py 驗證腳本的入口。

用法：
    py -B Simulation/tools/verify_all.py --tier pure|gmat|all [--only name1,name2 | --scans-repository] [--report <json>]

選項：
    --tier pure     只跑 tier=pure 的腳本
    --tier gmat     跑 tier=pure 與 tier=gmat 的腳本
    --tier all      跑全部腳本（pure + gmat + unreal）
    --only n1,n2    只跑指定名稱（逗號分隔），不受 tier 限制
    --scans-repository  只跑會掃描整個 repo 的檢查（送審前、併入最新的 main 之後跑）
    --report <json> 完成後將結果寫入指定 JSON 檔案

回傳碼：全過回 0，任何一支失敗回 1。
"""

import argparse
import json
import subprocess
import sys
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(errors="replace")
import tempfile
import time
from pathlib import Path

# ---------------------------------------------------------------------------
# 腳本登錄表
# ---------------------------------------------------------------------------
# tier 只能是 pure、gmat、unreal
# args 中可用 {tmp} 代表執行時的暫存資料夾路徑
REGISTRY: list[dict] = [
    # ---- pure ----
    dict(name="bench_inputs",          tier="pure",   args=[],                              note="V2-02; synthetic files only"),
    dict(name="benchmark_search",      tier="pure",   args=["--report", "{tmp}/benchmark-search.json"], note="T26; narrowed benchmark against the full scan on made-up curves, hardware records; nothing is measured"),
    dict(name="capture_scratch",       tier="pure",   args=[],                              note=""),
    dict(name="conjunction",           tier="pure",   args=[],                              note="T23; small TCA/covariance/Pc cases, analytic and fixed-seed Monte Carlo; no external inputs"),
    dict(name="designed_world",        tier="pure",   args=[],                              note="V2-08; tiny two-body world, no GMAT; --world DIR checks a real one"),
    dict(name="earthshine",            tier="pure",   args=[],                              note="V2-19; reflected Earth light against an independent sum; off = bit for bit as before; synthetic only"),
    dict(name="event_boundaries",      tier="pure",   args=[],                              note=""),
    dict(name="image_chain",           tier="pure",   args=[],                              note="V2-05; images to scored catalogue on a small synthetic world, no Unreal"),
    dict(name="ideal_measurements",    tier="pure",   args=[],                              note=""),
    dict(name="image_geometry_synthetic", tier="pure", args=[],                            note="V2-16; made-up runs with deliberate mistakes; real runs: verify_image_geometry.py --run DIR"),
    dict(name="lab_failures",          tier="pure",   args=["--report", "{tmp}/lab-failures.json"], note="T25; menu and git checks need Windows PowerShell 5.1 and are skipped elsewhere"),
    dict(name="lab_jobs",              tier="pure",   args=[],                              note="lab job list and its runner with made-up jobs; the menu part needs Windows PowerShell 5.1"),
    dict(name="lab_install",           tier="pure",   args=[],                              note=""),
    dict(name="live_world_map",        tier="pure",   args=[],                              note=""),
    dict(name="od_chain",              tier="pure",   args=[],                              note="V2-03; M2-M5 and scoring on a small synthetic world"),
    dict(name="m2_rates",              tier="pure",   args=[],                              note="V2-05; linking at 1, 10, 30 Hz and 4, 17, 30 deg fields, about 1 min"),
    dict(name="od_native",             tier="pure",   args=[],                              note="V2-06; C++ core against the Python reference; needs CMake and a C++ compiler, synthetic only"),
    dict(name="mixed_cameras",         tier="pure",   args=[],                              note="V2-15; cameras of different kinds and image rates in one network; synthetic only, about 30 s"),
    dict(name="observation_study",     tier="pure",   args=[],                              note="issue #62; study of observing conditions on a small synthetic world, about 1 min"),
    dict(name="m1_detector",           tier="pure",   args=[],                              note="V2-04; synthetic images only"),
    dict(name="m1_native",             tier="pure",   args=[],                              note="V2-06; M1 in C++ against star_removal.by_both(), synthetic images, about 20 s; needs CMake and a C++ compiler"),
    dict(name="mutual_prototype",      tier="pure",   args=["--report", "{tmp}/mutual-prototype.json"], note="steps 01-05 only; tiny straight-line mutual sightings; HTML parity if Node already exists; no production imports"),
    dict(name="p3_math",               tier="pure",   args=[],                              note=""),
    dict(name="point_source",          tier="pure",   args=[],                              note="V2-13; prototype camera model, synthetic images only"),
    dict(name="sensor_imaging",        tier="pure",   args=[],                              note="V2-13; production sensor mode on a synthetic world, no Unreal"),
    dict(name="progress_output",       tier="pure",   args=["--report", "{tmp}/progress-output.json"], note="T27; one progress line, red only for failures; real consoles: PowerShell 5.1 on Windows, pwsh where installed"),
    dict(name="spool_lock",            tier="pure",   args=[],                              note=""),
    dict(name="star_removal",          tier="pure",   args=[],                              note="V2-17, V2-14; stars removed by catalogue, earlier images or both, two cameras; synthetic only, about 25 s"),
    dict(name="star_tracker",          tier="pure",   args=[],                              note="V2-08; camera profiles, detection limit, brightness limit and camera mounting; synthetic only"),
    dict(name="streaks",               tier="pure",   args=[],                              note="V2-18; streak formulas, frame stack, trails and page data; synthetic only"),
    dict(name="small_chain",           tier="pure",   args=[],                              note="#34, #39; one command from images to the stage page, and the rehearsal, on a small synthetic world"),
    dict(name="stage",                 tier="pure",   args=[],                              note="V2-09; stage demo on a small synthetic world: phone link, faults, backup, page, clean stop"),
    dict(name="phone_session",         tier="pure",   args=[],                              note="V2-07; the one command of the phone test against a made-up phone; seconds"),
    dict(name="t01_tracer",            tier="pure",   args=[],                              note=""),
    dict(name="trash",                 tier="pure",   args=[],                              note="safe-delete tool; uses its own temporary git repo"),
    dict(name="merge_pr",              tier="pure",   args=[],                              note="merge gate against a made-up GitHub, with a replay of #79; no network"),
    dict(name="lab_checks",            tier="pure",   args=[],                              note="the stand-in for GitHub CI on the lab PC; temporary git repositories, made-up GitHub"),
    dict(name="quota",                 tier="pure",   args=[],                              note="quota.py on saved answers of claude -p /usage; never calls claude"),
    # ---- gmat：需要本機 .setup-cache（GMAT、星表、DE440s 等），CI 不跑 ----
    dict(name="solar_system",          tier="gmat",   args=["--report", "{tmp}/solar-system.json"], note="needs astropy and jplephem"),
    dict(name="gmat",                  tier="gmat",   args=["--report", "{tmp}/gmat.json"], note=""),
    dict(name="population_scheduler",  tier="gmat",   args=[],                              note=""),
    dict(name="astrometry",            tier="gmat",   args=[],                              note=""),
    dict(name="fixed_star_cache",      tier="gmat",   args=[],                              note=""),
    dict(name="truth_columns",         tier="gmat",   args=["--report", "{tmp}/truth-columns.json"], note="T12; needs Simulation/outputs/t01-tracer-20261106b"),
    dict(name="tracklets_errors",      tier="gmat",   args=["--report", "{tmp}/tracklets-errors.json"], note="T13; needs Simulation/outputs/t01-tracer-20261106b"),
    dict(name="trigger_events",        tier="gmat",   args=["--rendered-run", "Simulation/outputs/t04-trigger-5x50", "--report", "{tmp}/trigger-events.json"], note="T04; needs Simulation/outputs/t04-trigger-5x50 (Unreal run, see 03) and t01-tracer-20261106b"),
    dict(name="consumer_storage",      tier="gmat",   args=["--rendered-run", "Simulation/outputs/t05-consumer-5x50", "--report", "{tmp}/consumer-storage.json"], note="T05; needs outputs/autonomous-fixtures/packets-t01-50x500-60s, outputs/t05-consumer-5x50 (Unreal runs, see 03) and t01-tracer-20261106b"),
    dict(name="special_unreal",        tier="gmat",   args=["--rendered-run", "Simulation/outputs/t08-special-unreal2", "--report", "{tmp}/special-unreal.json"], note="T08; needs outputs/t08-special-unreal2 (Unreal run of v1-special-orbits, see 03)"),
    dict(name="camera_profiles",       tier="gmat",   args=["--report", "{tmp}/camera-profiles.json"], note="T11"),
    dict(name="orbit_generator",       tier="gmat",   args=["--quick", "--report", "{tmp}/orbit-generator.json"], note="T03; full run without --quick takes longer and adds 50x30000"),
    dict(name="storage_slim",          tier="gmat",   args=["--report", "{tmp}/storage-slim.json"], note="T17; item 2 needs Simulation/outputs/t01-tracer-20261106b"),
    dict(name="od_prototype",          tier="gmat",   args=[],                              note="V2-03; production M2-M5 against the prototype, about 7 min the first time, then 4; needs bench_inputs.py, no GMAT"),
    dict(name="m1_images",             tier="gmat",   args=["--report", "{tmp}/m1-images.json"], note="V2-04; development images of tools/m1_image_split.json in Simulation/outputs"),
    dict(name="image_worlds",          tier="gmat",   args=[],                              note="V2-05; image chain on Simulation/outputs/designed-world-1, reduced, 5 to 10 min; no GMAT, no Unreal"),
    dict(name="stage_rehearsal",       tier="gmat",   args=[],                              note="V2-09; run_stage.py on Simulation/outputs/designed-world-1, five runs, about 9 min; no GMAT"),
    # ---- unreal ----
    dict(name="native_occlusion",      tier="unreal", args=["--name", "verify-native-occlusion-{stamp}"], note="writes Simulation/outputs/<name>"),
    dict(name="native_star_cube",      tier="unreal", args=["--name", "verify-native-star-cube-{stamp}"], note="writes Simulation/outputs/<name>"),
    dict(name="star_projection",       tier="unreal", args=[],                              note=""),
    dict(name="resume",                tier="unreal", args=["--report", "{tmp}/resume.json"], note="T06; two 120 s runs of the T01 50x500 scenario (one killed at 60 s and resumed), about 15 min"),
    dict(name="bug_report",            tier="unreal", args=["--report", "{tmp}/bug-report.json"], note="T14; fault-injected short runs (consumer, native, vanish via the PowerShell launcher, multi-world) and reproduction"),
    dict(name="benchmark",             tier="unreal", args=["--report", "{tmp}/benchmark.json"], note="T02; local reduced benchmark (~2 min); the full repeatability run is --full on the lab PC"),
    dict(name="multi_world",           tier="unreal", args=["--report", "{tmp}/multi-world.json"], note="T07; local 30 s runs (~4 min); --full (120 s) on the lab PC"),
]
# Not registered: helpers that need an existing run as input (runtime_pixels, p3_render,
# streaming_events, rgb_lighting_preview, persistent_world, physical_render, ...), and
# editor-only scripts that import `unreal` (foundation_asset, windows_editor).

# Checks that read files they do not know by name, so a file added by another PR can break them.
# A new check of that kind belongs here. Values replace the registered args where only one part scans.
SCANS_REPOSITORY: dict[str, list[str]] = {
    "progress_output": ["--only", "one_function"],  # every tool
    "od_chain": [],       # od/*.py
    "stage": [],          # stage/*.py
    "image_chain": ["--only-programs"],  # every program the chain imports
    "earthshine": [],     # every scenario
    "star_tracker": [],   # every camera profile
    "lab_jobs": ["--only", "list"],  # programs and options the lab list names, and its table in 03
    "lab_install": [],    # every environment package
    "merge_pr": [],       # CI job names
    "lab_checks": [],     # CI workflow steps
}

# ---------------------------------------------------------------------------
# 常數
# ---------------------------------------------------------------------------
REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = Path(__file__).resolve().parent
TIMEOUT_S = 1800  # consumer_storage replays the packet fixture four times
STAMP = time.strftime("%Y%m%d-%H%M%S")

TIER_ORDER: dict[str, list[str]] = {
    "pure": ["pure"],
    "gmat": ["pure", "gmat"],
    "all":  ["pure", "gmat", "unreal"],
}

# ---------------------------------------------------------------------------
# 輔助函式
# ---------------------------------------------------------------------------

def _resolve_args(raw_args: list[str], tmp: str) -> list[str]:
    """將 args 中的 {tmp} 取代為暫存資料夾路徑，{stamp} 取代為本次執行的時間戳。"""
    return [a.replace("{tmp}", tmp).replace("{stamp}", STAMP) for a in raw_args]


def _tail(text: str, n: int = 40) -> str:
    """取最後 n 行。"""
    lines = text.splitlines()
    return "\n".join(lines[-n:])


def _run_one(entry: dict, tmp: str, index: int, total: int) -> dict:
    """執行單支驗證腳本，回傳結果 dict。"""
    name   = entry["name"]
    tier   = entry["tier"]
    script = TOOLS_DIR / f"verify_{name}.py"
    args   = _resolve_args(entry["args"], tmp)

    pct = int(index / total * 100)
    print(f"[{index}/{total} {pct:3d}%] {name} ({tier}) ...", flush=True)

    t0 = time.monotonic()
    timed_out = False
    try:
        result = subprocess.run(
            [sys.executable, "-B", str(script)] + args,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=TIMEOUT_S,
        )
        returncode = result.returncode
        combined   = result.stdout + result.stderr
    except subprocess.TimeoutExpired as exc:
        timed_out  = True
        returncode = -1
        parts = [exc.stdout or "", exc.stderr or ""]
        combined = "".join(p.decode("utf-8", "replace") if isinstance(p, bytes) else p for p in parts)

    elapsed = time.monotonic() - t0
    status  = "PASS" if (returncode == 0 and not timed_out) else "FAIL"

    label = f"TIMEOUT {elapsed:.1f}s" if timed_out else f"{status} {elapsed:.1f}s"
    print(f"  {label}", flush=True)

    if status == "FAIL":
        # a failed check can lie far above the last lines
        for line in [x for x in combined.splitlines() if x.lstrip().startswith("FAIL")][:20]:
            print(f"  >> {line[:2000]}")
        tail = _tail(combined, 40)
        if tail:
            print("  --- last 40 lines ---")
            print(tail)
            print("  --- end ---", flush=True)

    return dict(
        name=name,
        tier=tier,
        status=status,
        seconds=round(elapsed, 2),
        returncode=returncode,
    )


# ---------------------------------------------------------------------------
# 主程式
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(
        description="統一執行所有 verify_*.py 驗證腳本",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--tier",
        choices=["pure", "gmat", "all"],
        default="pure",
        help="要執行的 tier 範圍（pure ⊂ gmat ⊂ all）",
    )
    parser.add_argument(
        "--only",
        default="",
        help="逗號分隔的腳本名稱，只跑這些（不受 --tier 限制）",
    )
    parser.add_argument(
        "--scans-repository",
        action="store_true",
        help="只跑會掃描整個 repo 的檢查",
    )
    parser.add_argument(
        "--report",
        default="",
        metavar="JSON",
        help="將結果寫入指定 JSON 檔案",
    )
    args = parser.parse_args()

    if args.only and args.scans_repository:
        parser.error("--only 與 --scans-repository 只能選一個")

    # 決定要跑哪些 entry
    if args.scans_repository:
        queue = [dict(e, args=SCANS_REPOSITORY[e["name"]]) for e in REGISTRY if e["name"] in SCANS_REPOSITORY]
    elif args.only:
        only_names = [n.strip() for n in args.only.split(",") if n.strip()]
        name_to_entry = {e["name"]: e for e in REGISTRY}
        missing = [n for n in only_names if n not in name_to_entry]
        if missing:
            print(f"ERROR: 找不到這些名稱：{missing}", file=sys.stderr)
            return 1
        queue = [name_to_entry[n] for n in only_names]
    else:
        allowed_tiers = TIER_ORDER[args.tier]
        queue = [e for e in REGISTRY if e["tier"] in allowed_tiers]

    if not queue:
        print("沒有符合條件的腳本，結束。")
        return 0

    total = len(queue)
    results: list[dict] = []
    # Several scripts make temp folders under Simulation/outputs, which is gitignored
    # and therefore absent on a fresh checkout (CI).
    (REPO_ROOT / "Simulation" / "outputs").mkdir(exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        for i, entry in enumerate(queue, start=1):
            res = _run_one(entry, tmp, i, total)
            results.append(res)

    # 彙總
    passed = [r for r in results if r["status"] == "PASS"]
    failed = [r for r in results if r["status"] != "PASS"]

    print()
    print(f"{'=' * 50}")
    print(f"PASS ({len(passed)}): {', '.join(r['name'] for r in passed) or '—'}")
    print(f"FAIL ({len(failed)}): {', '.join(r['name'] for r in failed) or '—'}")
    print(f"{'=' * 50}")
    print(f"總計：{total} 支，PASS {len(passed)}，FAIL {len(failed)}")

    # 寫 JSON 報告
    if args.report:
        report = dict(
            tier="custom" if args.only or args.scans_repository else args.tier,
            results=results,
            passed=len(passed),
            failed=len(failed),
            python=sys.version,
        )
        report_path = Path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"報告已寫入：{report_path}")

    # 若這次跑的 tier 是 all，自動退役舊的 verify 輸出
    if args.tier == "all" and not args.only and not args.scans_repository:
        try:
            sim_root = REPO_ROOT / "Simulation"
            if str(sim_root) not in sys.path:
                sys.path.insert(0, str(sim_root))
            from tools.output_hygiene import retire

            res = retire(
                outputs_dir=sim_root / "outputs",
                trash_root=REPO_ROOT / "_待刪除",
                keep=1,
                apply=True,
            )
            print(f"已把 {len(res.get('moved', []))} 個舊的 verify 輸出移到 _待刪除")
        except Exception as exc:
            print(f"警告：verify 輸出退役失敗：{exc}", file=sys.stderr)

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
