"""Run independent world processes with explicit, bounded world concurrency (T07)."""
from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapter.live_world import atomic_json


def kill_process_tree(proc: subprocess.Popen) -> None:
    """Terminate process and all its children."""
    if proc.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            proc.kill()
        proc.wait(timeout=2)
    except Exception:
        pass


def make_child_env(world_name: str) -> dict[str, str]:
    """Copy os.environ. Without BASTION_FAULT_WORLDS a global BASTION_FAULT applies to every world (T14);
    with BASTION_FAULT_WORLDS only the named worlds get BASTION_FAULT (T07)."""
    child_env = os.environ.copy()

    fault_worlds_str = os.environ.get("BASTION_FAULT_WORLDS", "")
    if fault_worlds_str:
        child_env.pop("BASTION_FAULT", None)
        for entry in fault_worlds_str.split(","):
            entry = entry.strip()
            if not entry:
                continue
            if ":" in entry:
                w_id, fault = entry.split(":", 1)
                if w_id.strip() == world_name:
                    child_env["BASTION_FAULT"] = fault.strip()
                    break
    return child_env


def resolve_benchmark_parallel_worlds(benchmark_arg: Path | None) -> tuple[int, Path | None]:
    """Resolve recommended parallel_worlds from benchmark.

    Returns (parallel_worlds_int, benchmark_path_or_None).
    """
    bench_file: Path | None = None
    if benchmark_arg is not None:
        p = benchmark_arg.resolve()
        if p.is_file():
            bench_file = p
        else:
            raise FileNotFoundError(f"Specified benchmark file not found: {p}")
    else:
        outputs_dir = ROOT / "outputs"
        candidates: list[Path] = []
        if outputs_dir.is_dir():
            candidates.extend(outputs_dir.glob("bench*/benchmark.json"))
            candidates.extend(outputs_dir.glob("*/bench*/benchmark.json"))
            candidates.extend(outputs_dir.glob("bench*/*/benchmark.json"))
        valid = [c for c in set(candidates) if c.is_file()]
        if valid:
            bench_file = max(valid, key=lambda c: c.stat().st_mtime)

    if bench_file is not None:
        try:
            data = json.loads(bench_file.read_text(encoding="utf-8"))
            rec = data.get("recommendations", {})
            pw = rec.get("parallel_worlds")
            if isinstance(pw, int) and pw > 0:
                return pw, bench_file
            if isinstance(pw, str) and pw.isdigit() and int(pw) > 0:
                return int(pw), bench_file
        except Exception as e:
            print(f"Warning: failed reading benchmark file {bench_file}: {e}", file=sys.stderr)
        return 1, bench_file

    return 1, None


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--scenario', type=Path, action='append', default=None)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--days', type=float, default=5)
    p.add_argument('--duration', type=float, default=None)
    p.add_argument('--config', type=Path, default=None)
    p.add_argument('--runtime', type=Path, default=None)
    p.add_argument('--bug-report-dir', type=Path, default=ROOT.parent / 'lab-reports')
    p.add_argument('--parallel-worlds', default=None, help='Concurrency limit: positive integer or "auto"')
    p.add_argument('--benchmark', type=Path, default=None)
    p.add_argument('--resume', action='store_true', default=False)
    p.add_argument('--allow-dirty', action='store_true', default=False)
    a = p.parse_args()

    is_resume = a.resume
    root = a.output.resolve()

    old_manifest: dict = {}
    if is_resume:
        if not root.is_dir():
            p.error(f'--resume directory does not exist: {root}')
        manifest_file = root / 'manifest.json'
        if not manifest_file.is_file():
            p.error(f'--resume manifest.json does not exist: {manifest_file}')
        old_manifest = json.loads(manifest_file.read_text(encoding='utf-8'))
    else:
        if not a.scenario:
            p.error('--scenario is required when not resuming')
        root.mkdir(parents=True, exist_ok=True)

    raw_pw = a.parallel_worlds
    if is_resume and raw_pw is None:
        parallel_worlds = int(old_manifest.get('parallel_worlds', 1))
        parallel_worlds_source = str(old_manifest.get('parallel_worlds_source', 'cli'))
        bench_val = old_manifest.get('benchmark', old_manifest.get('benchmark_path'))
        benchmark_path = str(bench_val) if bench_val else None
    elif raw_pw is not None and str(raw_pw).strip().lower() == 'auto':
        parallel_worlds_source = 'benchmark'
        parallel_worlds, bench_file = resolve_benchmark_parallel_worlds(a.benchmark)
        benchmark_path = str(bench_file.resolve()) if bench_file else None
    elif raw_pw is not None:
        try:
            val = int(str(raw_pw).strip())
            if val <= 0:
                raise ValueError()
        except ValueError:
            p.error(f'--parallel-worlds must be a positive integer or "auto", got: {raw_pw!r}')
        parallel_worlds = val
        parallel_worlds_source = 'cli'
        benchmark_path = str(a.benchmark.resolve()) if a.benchmark else None
    else:
        parallel_worlds = 1
        parallel_worlds_source = 'cli'
        benchmark_path = str(a.benchmark.resolve()) if a.benchmark else None

    worlds_data: list[dict] = []
    queue: list[dict] = []

    if is_resume:
        old_worlds = old_manifest.get('worlds', [])
        if not old_worlds:
            p.error(f'No worlds found in previous manifest: {manifest_file}')
        for w in old_worlds:
            item = dict(w)
            w_name = item.get('world')
            if isinstance(w_name, int):
                w_name = f'world-{w_name:02d}'
                item['world'] = w_name
            if item.get('status') == 'completed':
                item['resumed'] = False
                worlds_data.append(item)
            else:
                item['status'] = 'pending'
                item['exit_code'] = None
                item['wall_s'] = None
                item['resumed'] = False
                worlds_data.append(item)
                queue.append(item)
    else:
        for idx, scenario_path in enumerate(a.scenario, 1):
            w_name = f'world-{idx:02d}'
            dest = root / w_name
            item = {
                'world': w_name,
                'scenario': str(scenario_path.resolve()),
                'output': str(dest.resolve()),
                'status': 'pending',
                'exit_code': None,
                'wall_s': None,
                'resumed': False,
            }
            worlds_data.append(item)
            queue.append(item)

    args_record = {
        'argv': [sys.executable, *sys.argv],
        'scenario': [str(s.resolve()) for s in a.scenario] if a.scenario else [],
        'output': str(root),
        'days': a.days,
        'duration': a.duration,
        'config': str(a.config.resolve()) if a.config else None,
        'runtime': str(a.runtime.resolve()) if a.runtime else None,
        'bug_report_dir': str(a.bug_report_dir.resolve()) if a.bug_report_dir else None,
        'parallel_worlds': a.parallel_worlds,
        'benchmark': str(a.benchmark.resolve()) if a.benchmark else None,
        'resume': a.resume,
        'allow_dirty': a.allow_dirty,
    }

    started = time.monotonic()
    active: dict[str, tuple[subprocess.Popen, Any, Any, float, dict]] = {}

    def publish(status: str) -> None:
        manifest_payload = dict(
            status=status,
            parallel_worlds=parallel_worlds,
            parallel_worlds_source=parallel_worlds_source,
            benchmark=benchmark_path,
            benchmark_path=benchmark_path,
            pending=len(queue),
            running=[
                dict(world=name, pid=job[0].pid, output=str(job[4]['output']))
                for name, job in active.items()
            ],
            worlds=copy.deepcopy(worlds_data),
            results=[
                dict(world=w['world'], exit_code=w['exit_code'], output=w['output'])
                for w in worlds_data
                if w['status'] in ('completed', 'failed')
            ],
            wall_s=time.monotonic() - started,
            args=args_record,
            resource_note='Separate GMAT and Unreal processes; shared GPU/IO means no promised multiplicative speedup',
        )
        atomic_json(root / 'manifest.json', manifest_payload)

    total_count = len(worlds_data)

    def print_progress(world_id: str, event: str, status_note: str = '') -> None:
        done = sum(1 for w in worlds_data if w['status'] in ('completed', 'failed'))
        pct = (done / total_count * 100) if total_count > 0 else 100.0
        suffix = f' [{status_note}]' if status_note else ''
        print(f'[{world_id}] {event}{suffix} ({done}/{total_count} {pct:.0f}%)', flush=True)

    runner_py = (ROOT / 'tools' / 'run_autonomous_world.py').resolve()
    bug_report_root = a.bug_report_dir.resolve() if a.bug_report_dir else (ROOT.parent / 'lab-reports')

    publish('running')

    try:
        while queue or active:
            while queue and len(active) < parallel_worlds:
                item = queue.pop(0)
                world_name = item['world']
                destination = Path(item['output'])
                stdout_path = root / f'{world_name}.stdout.log'
                stderr_path = root / f'{world_name}.stderr.log'
                stdout = stdout_path.open('wb')
                stderr = stderr_path.open('wb')

                if is_resume:
                    sub_cmd = [
                        sys.executable,
                        str(runner_py),
                        '--resume', str(destination),
                        '--allow-dirty',
                        '--bug-report-dir', str(bug_report_root),
                    ]
                    if a.runtime is not None:
                        sub_cmd += ['--runtime', str(a.runtime.resolve())]
                else:
                    sub_cmd = [
                        sys.executable,
                        str(runner_py),
                        '--scenario', str(Path(item['scenario']).resolve()),
                        '--output', str(destination),
                        '--allow-dirty',
                        '--bug-report-dir', str(bug_report_root),
                    ]
                    if a.duration is not None:
                        sub_cmd += ['--duration', str(a.duration)]
                    else:
                        sub_cmd += ['--days', str(a.days)]
                    if a.config is not None:
                        sub_cmd += ['--config', str(a.config.resolve())]
                    if a.runtime is not None:
                        sub_cmd += ['--runtime', str(a.runtime.resolve())]

                child_env = make_child_env(world_name)
                creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

                proc = subprocess.Popen(
                    sub_cmd,
                    stdout=stdout,
                    stderr=stderr,
                    env=child_env,
                    creationflags=creationflags,
                )
                item['status'] = 'running'
                active[world_name] = (proc, stdout, stderr, time.monotonic(), item)
                print_progress(world_name, 'started')
                publish('running')

            for world_name, (proc, stdout, stderr, w_started, item) in list(active.items()):
                if proc.poll() is not None:
                    proc.wait()
                    stdout.close()
                    stderr.close()
                    exit_code = proc.returncode
                    wall_s = time.monotonic() - w_started

                    child_manifest_file = Path(item['output']) / 'manifest.json'
                    child_status = None
                    if child_manifest_file.is_file():
                        try:
                            cdata = json.loads(child_manifest_file.read_text(encoding='utf-8'))
                            child_status = cdata.get('status')
                        except Exception:
                            pass

                    if exit_code == 0 and child_status == 'completed':
                        st = 'completed'
                    else:
                        st = 'failed'

                    item['status'] = st
                    item['exit_code'] = exit_code
                    item['wall_s'] = wall_s
                    item['resumed'] = True if is_resume else False

                    del active[world_name]
                    print_progress(world_name, 'finished', st)

                    if st == 'failed':
                        bug_file = bug_report_root / world_name / 'BUG.md'
                        if not bug_file.is_file():
                            try:
                                from tools.write_bug_report import write_report
                                write_report(Path(item['output']), out_root=bug_report_root)
                            except Exception as e:
                                print(f"Warning: failed to write bug report for {world_name}: {e}", file=sys.stderr)

                    publish('running')

            if active:
                time.sleep(0.2)

        any_failed = any(w['status'] != 'completed' for w in worlds_data)
        final_status = 'failed' if any_failed else 'completed'
        publish(final_status)
        if any_failed:
            sys.exit(1)
        else:
            sys.exit(0)

    except (Exception, KeyboardInterrupt):  # not SystemExit: sys.exit(0) after success must not be republished as failed
        for world_name, (proc, sout, serr, _, _) in list(active.items()):
            if proc.poll() is None:
                kill_process_tree(proc)
            try:
                sout.close()
            except Exception:
                pass
            try:
                serr.close()
            except Exception:
                pass
        publish('failed')
        raise


if __name__ == '__main__':
    main()
