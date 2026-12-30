"""THROW-AWAY prototype: every run of the long lookback, unattended, for the lab PC. Run it again to continue.

    python -B Simulation/prototypes/long-lookback/lab.py                          (from the root of a clone, on Windows)
    ... lab.py --world <world.npz> --hours 2 --cameras 1 --out <folder>           (tiny test)
1. Without --world: build development world 1 (build_designed_world.py --seed 1), then world.py for 24 h.
2. 4 runs at a time, below-normal priority, 1 BLAS thread, each with its own time limit, in this order:
   first what decides the demo: this method, pairs up to 4 h (`pair4`), for 10, 20, 5 and 2 observers chosen by viewing geometry (cameras.py);
   then the drawn sets (1, 3, 2, 5 cameras), then PR 157 (`base`), `pair24` (not for 10 and 20) and `often4` (searches every 5 min).
   Each run keeps its end state in <name>.state.pkl (see run.py).
3. After every run: its result line goes to lab-reports/<run id>/results.md and is pushed to the branch lab/<run id> (--no-push: not). The clone's
   own branch and files are not touched. summary.txt at the end. A run whose result file exists is skipped; a cut run starts again.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import numpy as np

HERE = Path(__file__).resolve().parent
SIM = HERE.parents[1]
sys.path.insert(0, str(HERE))
import cameras  # noqa: E402
ROLLING = HERE.parent/'rolling-catalogue'
PERIODIC, OFTEN = ['--every', '2', '--late', '3'], ['--every', '0.083333', '--late', '0.083333']
FLAGS = subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == 'nt' else 0      # child processes inherit it


def run(args, log, hours=8.):
    """One child with its output in `log`; the exit code, or None after `hours`."""
    env = dict(os.environ, OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1')
    with open(log, 'w', encoding='utf-8') as f:
        try:
            return subprocess.run([sys.executable, '-u', '-B', *map(str, args)], stdout=f, stderr=subprocess.STDOUT, env=env, creationflags=FLAGS, timeout=hours*3600).returncode
        except subprocess.TimeoutExpired:
            return None


class Reports:
    """The result lines so far, committed and pushed without a checkout (a private index; the clone stays as it is)."""

    def __init__(self, out, push):
        marker = out/'run-id.txt'
        if not marker.exists():
            marker.write_text('long-lookback-' + time.strftime('%Y%m%d-%H%M'), encoding='utf-8')
        self.id, self.out, self.push, self.parent, self.lines, self.lock = marker.read_text(encoding='utf-8'), out, push, None, {}, threading.Lock()

    def git(self, *args, check=True):
        env = dict(os.environ, GIT_INDEX_FILE=str(self.out/'report-index'), GIT_TERMINAL_PROMPT='0')
        r = subprocess.run(['git', '-C', str(SIM.parent), '-c', 'user.name=BASTION Lab', '-c', 'user.email=lab@bastion.invalid', *args], capture_output=True, text=True, env=env, timeout=120)
        if check and r.returncode:
            raise RuntimeError(f'git {args[0]}: {r.stderr.strip()[-300:]}')
        return r.stdout.strip() if r.returncode == 0 else None

    def add(self, job, line):
        with self.lock:
            self.lines[job] = line; report = self.out/'results.md'; report.write_text(f'# {self.id}\n\n' + ''.join(f'- {x}\n' for x in self.lines.values()), encoding='utf-8')
            try:
                if self.parent is None:                                  # a second start of the same run goes on from what was pushed
                    there = self.push and self.git('fetch', 'origin', f'lab/{self.id}', check=False) is not None
                    self.parent = self.git('rev-parse', 'FETCH_HEAD' if there else 'HEAD')
                self.git('read-tree', self.parent); blob = self.git('hash-object', '-w', str(report))
                self.git('update-index', '--add', '--cacheinfo', f'100644,{blob},lab-reports/{self.id}/results.md')
                self.parent = self.git('commit-tree', self.git('write-tree'), '-p', self.parent, '-m', f'lab: {self.id}, {len(self.lines)} results')
                if self.push:
                    self.git('push', 'origin', f'{self.parent}:refs/heads/lab/{self.id}')
            except Exception as error:                                     # a failed report never stops the runs
                print('report not pushed:', error, flush=True)


def world(out):
    npz = out/'world.npz'
    if not npz.exists():
        folder = out/time.strftime('world-1-%Y%m%d-%H%M%S'); done = out/'world-1.txt'
        if done.exists():
            folder = Path(done.read_text(encoding='utf-8'))
        else:
            print('building development world 1 ->', folder, flush=True)
            if run([SIM/'tools/build_designed_world.py', '--seed', '1', '--output', folder, '--workers', '3'], out/'build.log'):
                raise SystemExit(f'world build failed, see {out/"build.log"}')
            done.write_text(str(folder), encoding='utf-8')
        print('24 h of sightings', flush=True); part = out/'world-part.npz'
        if run([ROLLING/'world.py', folder, '24', part], out/'world.log') != 0:
            raise SystemExit(f'world.py failed, see {out/"world.log"}')
        part.replace(npz)
    return npz


def main():
    q = argparse.ArgumentParser(); q.add_argument('--world', type=Path); q.add_argument('--out', type=Path, default=SIM/'outputs/lookback-lab'); q.add_argument('--hours', default='24'); q.add_argument('--cameras', type=int, nargs='*', default=[1, 3, 2, 5]); q.add_argument('--jobs', type=int, default=4); q.add_argument('--geometry', type=int, nargs='*', default=[10, 20, 5, 2]); q.add_argument('--no-push', action='store_true')
    a = q.parse_args(); out = a.out.resolve(); out.mkdir(parents=True, exist_ok=True); jobs_at_once = min(a.jobs, 4); npz = a.world.resolve() if a.world else world(out)
    common = ['--hours', a.hours, '--workers', '1']
    variants = {   # name: (script, options); cheap ones first, the 24 h pair search last
        'base': (HERE/'run.py', lambda n: ['--plain', '--pool', '12' if n < 3 else '6', *PERIODIC]),   # PR 157's own settings (2 cameras: as for 1)
        'pair4': (HERE/'run.py', lambda n: ['--pool', '24', *PERIODIC]),
        'often4': (HERE/'run.py', lambda n: ['--pool', '24', *OFTEN]),
        'pair24': (HERE/'run.py', lambda n: ['--pool', '24', '--pair', '24', *PERIODIC])}
    with np.load(npz) as f:
        z = {k: f[k] for k in ('t', 'camera', 'who', 'cameras')}
    groups = {f'geometry-{n}': cameras.chosen(z, n) for n in a.geometry}; print('observers chosen by viewing geometry', groups, flush=True)
    jobs = [('pair4', n) for n in [*groups, *a.cameras]] + [(v, n) for v in ('base', 'pair24', 'often4') for n in [*a.cameras, *groups] if not (v == 'pair24' and n in ('geometry-10', 'geometry-20'))]
    limit = {'geometry-20': 4., 'geometry-10': 4., 'geometry-5': 3., 'geometry-2': 2.}; reports = Reports(out, not a.no_push)

    def place(v, n):
        folder, count = (out/v/n, len(groups[n])) if isinstance(n, str) else (out/v, n)
        return folder, count, folder/f'cameras-{count}-draw-0-seed-42.json', folder/f'{count}.log'

    def line(v, n):
        _, _, result, log = place(v, n); text = log.read_text(encoding='utf-8').splitlines() if log.exists() else []
        if not result.exists():
            rows = [x for x in text if x.startswith('hour ')]
            return f'{v} {n} cameras: NOT FINISHED. last: {rows[-1] if rows else "-"}'
        r = json.loads(result.read_text(encoding='utf-8')); h = r['hourly'][-1] if r['hourly'] else {}; peak = [x.split()[-1] for x in text if x.startswith('peak MB')]
        return f'{v} {n} cameras {r["chosen"]}: passes {len(r["passes"])} of {len({p[2] for p in r["passes"]})} objects; eligible {h.get("eligible")}, found {h.get("found")}, good {h.get("good_A")} / {h.get("good_B")}, mixed {h.get("mixed")}, wrong updates {r["log"]["wrong"]}, run {r["run_s"]:.0f} s, peak MB {peak[0] if peak else "not measured"}'

    def one(job):
        v, n = job; script, options = variants[v]; folder, count, result, log = place(v, n); folder.mkdir(parents=True, exist_ok=True)
        if not (result.exists() and result.with_suffix('.state.pkl').exists() and json.loads(result.read_text(encoding='utf-8'))['options']['hours'] == float(a.hours)):
            clock = time.time(); print(f'start {v} {n}', flush=True); extra = ['--observers', ','.join(map(str, groups[n]))] if isinstance(n, str) else []
            hours = 4. if v == 'pair24' else limit.get(n, 3.)
            code = run([script, npz, count, folder, *options(count), *extra, *common], log, hours)
            print(f'end {v} {n}: exit {code} (None: cut after {hours:g} h), {time.time() - clock:.0f} s', flush=True)
        reports.add(job, line(v, n))

    with ThreadPoolExecutor(jobs_at_once) as pool:
        list(pool.map(one, jobs))
    lines = [f'world {npz.name}, {a.hours} h. eligible: seen 3+ times; good: within 100 m (A / B)'] + [line(v, n) for v, n in jobs]
    results = [place(v, n)[2] for v, n in jobs]
    run([HERE/'causes.py', *[p for p in results if p.exists()]], out/'causes.log')
    lines += ['', 'causes of misses (causes.py):'] + [x.split(' {')[0] + ' {' + x.split(' {')[1] for x in (out/'causes.log').read_text(encoding='utf-8').splitlines() if ' {' in x]
    (out/'summary.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8'); print('\n'.join(lines))


if __name__ == '__main__':
    main()
