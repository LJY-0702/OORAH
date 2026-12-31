"""Runs one job of the lab list (tools/lab/lab-jobs.json) by name, without questions: time limit, free-disk guard, BUG.md, results in lab-reports/.

    python -B Simulation/tools/run_lab_job.py --list
    python -B Simulation/tools/run_lab_job.py <job> [--dry-run] [--restart]

The order, the estimates and what to do with the results: 03 section 3. The lab menu does the same with -Job <job>, and -Send pushes lab-reports/.

Exit code: 0 passed (also when this program version had passed before), 1 failed, 2 not started, 124 stopped at its time limit, 125 stopped because the disk was getting full.
1, 124 and 125 leave a BUG.md. Running the same command again continues: finished steps are skipped, and a step whose program cannot continue starts
over with its old folder moved aside. After a change of the program version --restart is needed, also for a job that had passed; it moves the old folder aside
too. Nothing is deleted. The first job of the list must have passed with this very version; the other jobs a job builds on may be older, which is printed
and recorded. A job on sealed seeds also needs its committed release record (tools/release.py); all its attempts are listed in outputs/lab-jobs/<job>.runs.json,
outside its folder, come back as runs.json, and are on GitHub (branch lab/sealed-runs) before their first step: no push, no start. A runner that was killed leaves a job marked as running: the next job, or --collect, writes its BUG.md and brings it back.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapter.provenance import PROGRESS_END, PROGRESS_LINE, git_state, progress, read_progress, sha256_file  # noqa: E402
from stage.processes import Child  # noqa: E402
from tools import release  # noqa: E402
from tools.write_bug_report import write_step_report  # noqa: E402

JOBS = ROOT / 'tools/lab/lab-jobs.json'
SCHEMA = 'bastion.lab-jobs/1'
PASSED, FAILED, NOT_STARTED, TIMEOUT, DISK = 0, 1, 2, 124, 125
WATCH_S = 2.0           # how often the clock and the disk are looked at
RETURN_LIMIT_MB = 5     # of one returned file, unless the job has its own return_limit_mb; lab branches hold small files only
LOG_TAIL = 200


class NotStarted(Exception):
    """A condition of the job is not met; nothing was run."""


def read_jobs(path):
    book = json.loads(Path(path).read_text(encoding='utf-8'))
    if book.get('schema') != SCHEMA:
        raise NotStarted(f'{path} 不是 {SCHEMA}')
    return book


def free_gb(path):
    return shutil.disk_usage(path).free / 1e9


def workers():
    """Physical cores minus one, taking two threads per core (inference); Windows allows 61 processes in a pool."""
    return max(1, min(60, (os.cpu_count() or 2) // 2 - 1))


def write_json(path, value):
    part = path.with_suffix('.tmp'); part.write_text(json.dumps(value, ensure_ascii=False, indent=1) + '\n', encoding='utf-8', newline='\n'); part.replace(path)


def aside(folder):
    """Rename a folder of an earlier attempt; it stays on the disk."""
    n = 1
    while (other := folder.with_name(f'{folder.name}.previous-{n}')).exists():
        n += 1
    folder.rename(other)
    return other


class Lock:
    """One lab job at a time. The system lets go of it when this process ends, however it ends."""

    def __init__(self, path, tries=10):
        self.file = open(path, 'a+b')
        for left in reversed(range(tries)):     # --list may hold it for a moment
            try:
                if os.name == 'nt':
                    import msvcrt
                    self.file.seek(0); msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except OSError:
                if left:
                    time.sleep(.1)
        self.file.close()
        raise NotStarted('另一個實驗室工作還在執行，一次只跑一個')

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.file.close()


class Runner:
    def __init__(self, book, outputs, reports):
        self.book, self.outputs, self.reports = book, outputs, reports
        self.jobs = outputs / 'lab-jobs'; self.lock = self.jobs / 'one-at-a-time.lock'; self.holder = self.jobs / 'running-job.txt'; self.by_name = {j['name']: j for j in book['jobs']}

    def state(self, name):
        path = self.jobs / name / 'job.json'
        return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}

    def running(self):
        """The job that is being run now. The lock decides: a killed runner no longer holds it, whatever job.json says."""
        if not self.lock.is_file():
            return None
        try:
            with Lock(self.lock, tries=1):
                return None
        except NotStarted:
            return self.holder.read_text(encoding='utf-8') if self.holder.is_file() else None

    def runs(self, name):
        """Every run of a job on sealed seeds, also those whose folder was renamed: [{run, released_commit, seeds, choices, attempts, scores_seen, result}]."""
        path = self.jobs / f'{name}.runs.json'
        if not path.is_file():
            return []
        try:
            return json.loads(path.read_text(encoding='utf-8'))['runs']
        except (ValueError, KeyError, TypeError):
            raise NotStarted(f'{path} 讀不出來。它記錄先前的每一次執行，不可以略過；從 lab-reports 裡最新的 runs.json 還原') from None

    def all_runs(self, name):
        """Those of this folder and those on GitHub."""
        runs = self.runs(name)
        try:
            return release.merge_runs(release.pushed_runs(ROOT.parent, name)[0], runs)
        except OSError as error:
            raise NotStarted(f'讀不到 GitHub 上先前的執行紀錄（{release.RUNS_BRANCH}），所以不開始：{error}') from None

    def note(self, job, folder, state, attempt, runs):
        """The list of runs with this attempt. A run is named after the start of its first attempt."""
        rule = job['release']; name = (state.get('attempts') or [attempt])[0]['started_utc']; run = next((r for r in runs if r['run'] == name), None)
        if not run:
            record = release.read(ROOT / rule['record']); run = dict(run=name, released_commit=record.get('commit'), seeds=rule['seeds'], choices=record.get('choices', {}), attempts=[], scores_seen=False, result=None); runs = [*runs, run]
            print(f'{job["name"]}：第 {len(runs)} 次使用種子 {rule["seeds"]}，方法 {str(run["released_commit"])[:7]}', flush=True)
        kept = {k: attempt.get(k) for k in ('started_utc', 'exit_code', 'reason', 'wall_s')}
        run['attempts'] = [x for x in run['attempts'] if x['started_utc'] != kept['started_utc'] or x['exit_code'] is not None] + [kept]
        if state.get('attempts'):      # only then is the folder this run's: at a --restart the old one is moved aside after the announcement
            run['scores_seen'] |= any(folder.rglob('score.json')); path = folder / rule['result']
            if path.is_file():
                run['result'] = {k: v for k, v in json.loads(path.read_text(encoding='utf-8')).items() if k in ('met', 'ideal_met', 'passed')}
        return runs

    def keep(self, name, runs):
        write_json(self.jobs / f'{name}.runs.json', dict(schema='bastion.lab-runs/1', job=name, runs=runs))

    def announce(self, job, folder, state, started_utc):
        """The start of an attempt goes to GitHub before anything is changed or run."""
        runs = self.note(job, folder, state, dict(started_utc=started_utc), self.all_runs(job['name']))
        try:
            self.keep(job['name'], release.push_runs(ROOT.parent, job['name'], runs))
        except OSError as error:
            raise NotStarted(f'這次開始的紀錄推不上 GitHub（{release.RUNS_BRANCH}），所以不開始：{error}') from None

    def finish(self, job, folder, state):
        """The end of an attempt in both lists. Its start is on GitHub already, so a failure here is only told."""
        name = job['name']
        try:
            runs = self.note(job, folder, state, state['attempts'][-1], self.runs(name)); self.keep(name, runs); self.keep(name, release.push_runs(ROOT.parent, name, runs))
        except (NotStarted, OSError) as error:
            print(f'注意：{name} 這次的結果還沒有記到 {release.RUNS_BRANCH}，下次開始時會補上：{error}', flush=True)

    def status(self, name):
        """The record is read before the lock, and again after it: a job may start or end in between."""
        read = lambda: self.state(name).get('status', '還沒跑')  # noqa: E731
        if (status := read()) != 'running':
            return status
        if self.running() == name:
            return '執行中'
        return status if (status := read()) != 'running' else '中斷（執行程式被結束；再執行一次會續跑）'

    def collect(self):
        """Finish the record of every job whose runner was killed: BUG.md and files to bring back. Only while holding the lock: then no job runs or can start."""
        for name, job in self.by_name.items():
            state = self.state(name)
            if state.get('status') != 'running':
                continue
            folder = self.jobs / name; attempt = state['attempts'][-1]; log = folder / 'logs' / attempt['log']; why = '執行程式被結束（關機、當機或工作管理員），沒有留下結果'
            with open(log, 'a', encoding='utf-8', newline='\n') as f:
                f.write(f'lab job error: {why}\n')
            attempt.update(exit_code=None, reason=why); state['status'] = 'interrupted'
            print(f'{name}：{why}', flush=True); self.close(job, folder, log, state, FAILED)

    def close(self, job, folder, log, state, code):
        """The end of an attempt. BUG.md comes first: it must exist even if copying the other files fails."""
        write_json(folder / 'job.json', state)
        if job.get('release'):
            self.finish(job, folder, state)
        if code:
            print(f'BUG.md：{write_step_report(log, code, state["attempts"][-1].get("wall_s"), self.reports)}', flush=True)
        print(f'要帶回的檔案：{self.bring_back(job, folder, log, state)}', flush=True)

    def fill(self, text, name):
        """Replace the {names} of the list."""
        def value(key):
            if key == 'acceptance_run':
                path = self.outputs / 'lab-state.json'; run = json.loads(path.read_text(encoding='utf-8-sig')).get(key) if path.is_file() else None
                if not run or not Path(run).is_dir():
                    raise NotStarted('找不到 v1 驗收的輸出（outputs/lab-state.json 的 acceptance_run）')
                return run
            if key == 'release':
                return str(ROOT / self.by_name[name]['release']['record'])
            if key.startswith('choice_'):
                return release.read(ROOT / self.by_name[name]['release']['record'])['choices'][key.removeprefix('choice_')]
            return str(dict(sim=ROOT, outputs=self.outputs, jobs=self.jobs, job=self.jobs / name, workers=workers())[key])
        return re.sub(r'\{(\w+)\}', lambda m: value(m[1]), text)

    def commands(self, job):
        return [dict(s, args=[str(ROOT / s['args'][0]), *(self.fill(x, job['name']) for x in s['args'][1:])], output=self.fill(s['output'], job['name']) if 'output' in s else None) for s in job['steps']]

    def problems(self, job, version, restart=False):
        """Everything that keeps the job from starting, so one look is enough."""
        if job.get('wait') or job.get('hold'):      # a held job keeps its commands, a waiting one has none yet
            yield f'還不能跑，在等：{job.get("wait") or job["hold"]}'
            return
        if rule := job.get('release'):
            found = list(release.problems(job['name'], rule, ROOT, version))
            if not found:
                try:
                    runs = self.all_runs(job['name']); state = self.state(job['name'])
                    if rule.get('result_of'):
                        found += release.result_problems(rule, release.read(ROOT / rule['record']), ROOT.parent, self.all_runs(rule['result_of']))
                    if restart or not state:
                        found += list(release.earlier_problems(rule, release.read(ROOT / rule['record']), runs))
                    elif not runs or runs[-1]['run'] != state['attempts'][0]['started_utc']:
                        found += [f'{self.jobs / job["name"]} 不是紀錄裡最新的一次（{runs[-1]["run"] if runs else "紀錄是空的"}），不能續跑']
                except NotStarted as error:
                    found = [str(error)]
            if found:
                yield from found
                return
        first = self.book.get('first'); proof = self.state(first) if first else {}
        if first and job['name'] != first and (proof.get('status') != 'passed' or proof['commit'] != version['commit']):
            yield f'{first} 要先用現在的版本 {version["commit"][:7]} 通過' + (f'（上次通過的是 {proof["commit"][:7]}，加 --restart 重跑它；選單是 -Restart）' if proof.get('status') == 'passed' else '')
        for other in job.get('after', []):
            if other != first and self.state(other).get('status') != 'passed':
                yield f'要先跑完並通過 {other}'
        for key in job.get('needs', []):
            item = self.book['files'][key]; path = Path(self.fill(item['path'], job['name']))
            if not path.is_file():
                yield f'缺少 {path}。{item["how"]}'
            elif sha256_file(path) != item['sha256']:
                yield f'{path} 的 SHA-256 不對。{item["how"]}'
        need = job['disk_gb'] + self.book['reserve_gb']; free = free_gb(self.outputs)
        if free < need:
            yield f'輸出磁碟剩 {free:.0f} GB，需要 {need} GB（這個工作估計用 {job["disk_gb"]} GB，另外要留 {self.book["reserve_gb"]} GB）'
        try:
            self.commands(job)
        except NotStarted as error:
            yield str(error)

    def step(self, step, log, deadline, title):
        """(exit code, reason) of one program. It is stopped with everything it started at the deadline or when the disk fills up."""
        child = Child(*step['args']); reason = []; finished = threading.Event(); found = False

        def watch():
            while not finished.wait(WATCH_S):
                if time.monotonic() > deadline:
                    reason.append((TIMEOUT, '超過時限，已停止'))
                elif free_gb(self.outputs) < self.book['reserve_gb']:
                    reason.append((DISK, f'輸出磁碟剩不到 {self.book["reserve_gb"]} GB，已停止'))
                else:
                    continue
                child.stop()
                return
        guard = threading.Thread(target=watch, daemon=True); guard.start()
        try:
            for line in child.lines:
                line = line.rstrip('\n'); shown = read_progress(line)
                if shown and line.startswith((PROGRESS_LINE, PROGRESS_END)):
                    stage = re.match(rf'(?:{PROGRESS_LINE}|{PROGRESS_END})(.*?) \d', line); progress(f'{title}：{stage[1]}' if stage else title, 100 if shown[1] and shown[0] == 100 else min(shown[0], 99.9), 100)
                    if not shown[1]:
                        continue
                    line = line.removeprefix(PROGRESS_END)
                else:
                    print(line, flush=True)
                found |= bool(step.get('forbid')) and step['forbid'] in line
                log.write(line + '\n'); log.flush()
            code = child.wait()
        finally:
            finished.set(); guard.join(); child.stop()
        if reason:
            return reason[0]
        if code:
            return FAILED, f'程式回傳 {code}'
        return (FAILED, f'輸出有不該出現的「{step["forbid"]}」') if found else (PASSED, '')

    def bring_back(self, job, folder, log, state):
        """Small result files, the job record and the end of the log, in a new folder of lab-reports/."""
        base = f'{datetime.now():%Y%m%d}-{job["name"]}'; name, n = base, 1
        while (self.reports / name).exists():
            n += 1; name = f'{base}-{n}'
        target = self.reports / name; target.mkdir(parents=True); left_out = []
        for pattern in job.get('returns', []):
            for path in sorted(folder.glob(pattern)):
                if path.stat().st_size > job.get('return_limit_mb', RETURN_LIMIT_MB) * 1e6:
                    left_out.append(path.relative_to(folder).as_posix())
                    continue
                copy = target / path.relative_to(folder); copy.parent.mkdir(parents=True, exist_ok=True); shutil.copyfile(path, copy)
        if job.get('release') and (runs := self.jobs / f'{job["name"]}.runs.json').is_file():
            shutil.copyfile(runs, target / 'runs.json')
        write_json(target / 'job.json', dict(state, too_large_to_return=left_out))
        lines = log.read_text(encoding='utf-8', errors='replace').splitlines()[-LOG_TAIL:]; (target / 'log-tail.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8', newline='\n')
        return target

    def run(self, name, restart=False, dry_run=False, version=None):
        job = self.by_name.get(name)
        if not job:
            raise NotStarted(f'清單裡沒有 {name}。有：{"、".join(self.by_name)}')
        self.outputs.mkdir(parents=True, exist_ok=True); found = list(self.problems(job, version, restart))
        if found:
            raise NotStarted('\n'.join(found))
        steps = self.commands(job)
        if dry_run:
            print('\n'.join(' '.join(s['args']) for s in steps)); return PASSED
        self.jobs.mkdir(exist_ok=True)
        with Lock(self.lock):
            self.holder.write_text(name, encoding='utf-8'); self.collect()
            return self.attempt(job, steps, restart, version)

    @staticmethod
    def changed(version):
        """What happened to the program folder since the job started, or ''."""
        now = git_state(ROOT.parent)
        if now['commit'] != version['commit']:
            return f'程式版本在執行中從 {version["commit"][:7]} 換成 {now["commit"][:7]}；切回原版本再續跑'
        return '工作改動了程式資料夾裡的檔案，之後的工作會被拒絕；用 git status --short 看是哪些' if now['dirty'] and not version['dirty'] else ''

    def attempt(self, job, steps, restart, version):
        name = job['name']; folder = self.jobs / name; old = self.state(name); state = {} if restart else old
        if state and state['commit'] != version['commit']:
            raise NotStarted(f'{name} 是用 {state["commit"][:7]} {"通過" if state["status"] == "passed" else "開始"}的，不算現在的版本 {version["commit"][:7]}。加 --restart 用現在的版本重做（選單是 -Restart；舊的輸出會改名保留），或切回原版本')
        if state.get('status') == 'passed':
            print(f'{name} 已經通過（就是現在的版本 {state["commit"][:7]}）。要重做就加 --restart。'); return PASSED
        started_utc = datetime.now(timezone.utc).isoformat(timespec='seconds')
        if job.get('release'):
            self.announce(job, folder, state, started_utc)
        if old and restart:
            print(f'舊的輸出改名為 {aside(folder)}')
        folder.mkdir(exist_ok=True); (folder / 'logs').mkdir(exist_ok=True); stamp = f'{datetime.now():%Y%m%d-%H%M%S}'; log_path = folder / 'logs' / f'{name}-{stamp}.log'
        state = state or dict(schema='bastion.lab-job/1', name=name, commit=version['commit'], tag=version['tag'], dirty=version['dirty'], steps=len(steps), steps_done=0, attempts=[])
        attempt = dict(started_utc=started_utc, workers=workers(), free_gb_before=round(free_gb(self.outputs), 1), step_wall_s={}, log=log_path.name, after={x: self.state(x)['commit'] for x in job.get('after', []) if x != self.book.get('first')}); state['attempts'].append(attempt); state['status'] = 'running'
        write_json(folder / 'job.json', state); started = time.monotonic(); deadline = started + 60 * job['timeout_min']; code, why = PASSED, ''
        print(f'{name}：{job["title"]}。估計 {job["estimate_min"][0]}–{job["estimate_min"][1]} 分鐘，時限 {job["timeout_min"]} 分鐘。日誌：{log_path}', flush=True)
        with open(log_path, 'w', encoding='utf-8', newline='\n') as log:
            log.write(f'# command: py -B Simulation\\tools\\run_lab_job.py {name}\n')
            for other, commit in attempt['after'].items():
                if commit != version['commit']:
                    line = f'注意：沿用 {other} 的輸出，它是用較舊的版本 {commit[:7]} 產生的（已記在 job.json）'; print(line, flush=True); log.write(line + '\n')
            for i in range(state['steps_done'], len(steps)):
                step = steps[i]; title = f'{name} {i + 1}/{len(steps)}'
                if why := self.changed(version):
                    code = FAILED; why = f'步驟 {i + 1} 之前：{why}'; log.write(f'lab job error: {why}\n')
                    break
                if step['output'] and Path(step['output']).exists():
                    print(f'上次沒做完的輸出改名為 {aside(Path(step["output"]))}')
                line = f'步驟 {i + 1}/{len(steps)}：py -B {" ".join(step["args"])}'; print(line, flush=True); log.write(line + '\n'); log.flush(); t = time.monotonic()
                try:
                    code, why = self.step(step, log, deadline, title)
                except KeyboardInterrupt:
                    code, why = FAILED, '被使用者中斷'
                attempt['step_wall_s'][str(i + 1)] = round(time.monotonic() - t, 1)
                if code:
                    why = f'步驟 {i + 1}：{why}'; log.write(f'lab job error: {why}\n')
                    break
                state['steps_done'] = i + 1; write_json(folder / 'job.json', state)
                if free_gb(self.outputs) < self.book['reserve_gb']:     # the watch looks only every WATCH_S seconds
                    code, why = DISK, f'步驟 {i + 1} 做完了，但輸出磁碟剩不到 {self.book["reserve_gb"]} GB'; log.write(f'lab job error: {why}\n')
                    break
            if not code and (why := self.changed(version)):
                code = FAILED; log.write(f'lab job error: {why}\n')
        wall = time.monotonic() - started; attempt.update(exit_code=code, reason=why, wall_s=round(wall, 1), free_gb_after=round(free_gb(self.outputs), 1))
        state['status'] = {PASSED: 'passed', TIMEOUT: 'timeout', DISK: 'disk'}.get(code, 'failed')
        if code:
            print(f'失敗：{why}', file=sys.stderr, flush=True)
        else:
            print(f'通過，用時 {wall / 60:.1f} 分鐘。還要看：{job["passes_when"]}', flush=True)
        self.close(job, folder, log_path, state, code)
        return code


def show(runner):
    for i, j in enumerate(runner.book['jobs'], 1):
        status = '等待：' + j['wait'] if j.get('wait') else '暫停：' + j['hold'] if j.get('hold') else runner.status(j['name']); rule = j.get('release')
        if rule and not (ROOT / rule['record']).is_file():
            status = f'還沒放行（需要 {rule["record"]}）；' + status
        print(f'{i:2d}. {j["name"]:<18} {j["title"]}\n    ' + ('' if j.get('wait') else f'估計 {j["estimate_min"][0]}–{j["estimate_min"][1]} 分鐘，時限 {j["timeout_min"]} 分鐘，磁碟 {j["disk_gb"]} GB；') + status)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('job', nargs='?'); ap.add_argument('--list', action='store_true'); ap.add_argument('--collect', action='store_true', help='write BUG.md and bring back the files of jobs whose runner was killed'); ap.add_argument('--dry-run', action='store_true', help='check the conditions and print the commands')
    ap.add_argument('--restart', action='store_true', help='start over; the old folder is renamed'); ap.add_argument('--allow-dirty', action='store_true', help='allow uncommitted code; recorded in job.json')
    ap.add_argument('--jobs', type=Path, default=JOBS); ap.add_argument('--outputs', type=Path, default=ROOT / 'outputs'); ap.add_argument('--reports', type=Path, default=ROOT.parent / 'lab-reports')
    a = ap.parse_args(argv)
    if bool(a.job) + a.list + a.collect != 1:
        ap.error('give one job, --list or --collect')
    try:
        runner = Runner(read_jobs(a.jobs), a.outputs.resolve(), a.reports.resolve()); own = [f'--{x}' for x in ('outputs', 'jobs', 'reports') if getattr(a, x).resolve() != Path(ap.get_default(x)).resolve()]
        if own and a.job and any(j['name'] == a.job and j.get('release') for j in [*runner.book['jobs'], *read_jobs(JOBS)['jobs']]):
            raise NotStarted(f'{a.job} 用封存的種子，不接受 {"、".join(own)}')
        if a.list:
            show(runner); return PASSED
        if a.collect:
            if runner.lock.is_file():       # no lock file: no job was ever started
                try:
                    with Lock(runner.lock):
                        runner.collect()
                except NotStarted:
                    print('有工作正在執行。它開始時已經補好先前中斷的紀錄，這次不動任何檔案。')
            return PASSED
        version = git_state(ROOT.parent)
        if version['dirty'] and not (a.allow_dirty or a.dry_run):
            raise NotStarted('程式資料夾有未提交的改動，結果對不回版本。先看 git status --short')
        return runner.run(a.job, a.restart, a.dry_run, version)
    except NotStarted as error:
        print(f'沒有開始：{error}', file=sys.stderr)
        return NOT_STARTED


if __name__ == '__main__':
    raise SystemExit(main())
