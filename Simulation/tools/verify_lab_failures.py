"""T25 acceptance: every lab failure can be read from the pushed branch (pure tier, no Unreal, no network).

Runs on every platform:
  workers          64/128-core machine data never gives more than 60 worker processes
  runner_startup   run_autonomous_world.py failing before its main loop writes a complete BUG.md
  resume_startup   a refused --resume writes BUG.md and leaves a completed manifest untouched
  refused_start    any refused start keeps the files and the BUG.md of the earlier run
  step_reports     write_bug_report.py --log turns a scenario / benchmark step log into a complete BUG.md
Needs Windows PowerShell 5.1 (skipped elsewhere): the real Lab-Menu.ps1 is driven through its options in temporary
clones of a small copy of this repository, with a bare repository in the same temp folder as "GitHub".

Git never reads or writes this computer's configuration (GIT_CONFIG_GLOBAL / GIT_CONFIG_NOSYSTEM), and Read-Host,
free disk space and the process list are replaced inside the test, so nothing outside the temp folder is touched.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
sys.path.insert(0, str(ROOT))
from tools.verify_bug_report import parse_bug_report  # noqa: E402

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')

WINDOWS = sys.platform == 'win32'
WORKER_LIMIT = 60
LOG_TAIL = 200
SUCCESS = '已推上'

# Runs the menu with scripted answers. Colours are printed so the checks can tell red text from green text.
WRAPPER = r'''
[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false
$global:Fake = Get-Content -LiteralPath $env:BASTION_TEST_FAKE -Raw -Encoding UTF8 | ConvertFrom-Json
$global:Answers = New-Object Collections.Queue
foreach ($a in $global:Fake.answers) { $global:Answers.Enqueue([string]$a) }
function global:Clear-Host { }
function global:Read-Host($Prompt) {
    if ($global:Answers.Count -eq 0) { [Console]::WriteLine("NO ANSWER LEFT FOR: $Prompt"); [Environment]::Exit(99) }
    $a = $global:Answers.Dequeue(); [Console]::WriteLine("[ask] $Prompt -> $a"); return $a
}
function global:Write-Host { param($Object, $ForegroundColor, [switch]$NoNewline) [Console]::WriteLine("[$ForegroundColor] $Object") }
function global:Get-PSDrive { param($Name) return [pscustomobject]@{ Name = $Name; Free = [double]$global:Fake.free_gb * 1GB } }
function global:Get-Process { param($Name, $Id, $ErrorAction) return @($global:Fake.processes) }
function global:Get-Date { param($Format)
    $d = (Microsoft.PowerShell.Utility\Get-Date).AddDays([int]$global:Fake.day)
    if ($global:Fake.frozen) { $d = [datetime]'2026-01-02T03:04:05' }
    if ($Format) { return $d.ToString($Format) }; return $d }
& $env:BASTION_TEST_MENU -Choice $global:Fake.choice
'''


def writable_rmtree(folder):
    """Remove a temp folder made by this script (git marks object files read-only on Windows)."""
    def retry(func, path, _):
        os.chmod(path, stat.S_IWRITE); func(path)
    shutil.rmtree(folder, onexc=retry)


class Lab:
    """A temp folder with a seed copy of the code, a bare "GitHub" and any number of clones."""

    def __init__(self, folder):
        self.folder = folder
        config = folder / 'gitconfig'
        # useConfigOnly: git must not guess an identity from the login name, as on a new computer without a domain.
        config.write_text('[user]\n\tuseConfigOnly = true\n[init]\n\tdefaultBranch = main\n[protocol "file"]\n\tallow = always\n', encoding='utf-8')
        drop = {'GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'EMAIL', 'BASTION_FAULT', 'GIT_AUTHOR_NAME', 'GIT_AUTHOR_EMAIL', 'GIT_COMMITTER_NAME', 'GIT_COMMITTER_EMAIL'}
        self.env = {k: v for k, v in os.environ.items() if k.upper() not in drop}
        self.env.update(GIT_CONFIG_GLOBAL=str(config), GIT_CONFIG_NOSYSTEM='1', GIT_TERMINAL_PROMPT='0', PYTHONUTF8='1')
        self.bare = folder / 'github.git'
        self.seed()

    def git(self, where, *args, check=True):
        r = subprocess.run(['git', '-C', str(where), *args], env=self.env, capture_output=True, text=True, encoding='utf-8', errors='replace')
        if check and r.returncode:
            raise RuntimeError(f'git {args} failed: {r.stdout}{r.stderr}')
        return r.stdout.strip()

    def commit(self, where, message):
        self.git(where, 'add', '-A')
        self.git(where, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-q', '-m', message)

    def seed(self):
        seed = self.folder / 'seed'
        listed = subprocess.run(['git', '-C', str(REPO), 'ls-files', '-z', '.gitattributes', '.gitignore', 'Simulation/contracts', 'Simulation/scenarios/specs',
                                 'Simulation/tools/lab', 'Simulation/*.py'], capture_output=True, check=True).stdout.decode('utf-8').split('\0')
        for name in filter(None, listed):
            if '/archive/' in name or '/prototypes/' in name or not (REPO / name).is_file():
                continue
            (seed / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO / name, seed / name)
        # The ephemeris reader is only installed with the astronomy packages (not in CI) and is not used before a startup failure.
        (seed / 'Simulation/jplephem').mkdir(); (seed / 'Simulation/jplephem/__init__.py').write_text('')
        (seed / 'Simulation/jplephem/spk.py').write_text('SPK = None\n')
        self.git(self.folder, 'init', '-q', str(seed))
        self.commit(seed, 'seed')
        self.git(self.folder, 'clone', '-q', '--bare', str(seed), str(self.bare))

    def clone(self, name, files=None):
        """A detached clone, like the lab computer on a run tag. files: committed replacements {path: text}."""
        repo = self.folder / name
        self.git(self.folder, 'clone', '-q', str(self.bare), str(repo))
        self.git(repo, 'switch', '-q', '--detach')
        for path, text in (files or {}).items():
            (repo / path).write_text(text, encoding='utf-8', newline='\n')
        if files:
            self.commit(repo, 'test replacement')
        if WINDOWS:
            self.portable_python(repo / 'Simulation/.setup-cache/python313-embed')
        return repo

    @staticmethod
    def portable_python(folder):
        """The menu runs its own python.exe: copy the launcher and point its ._pth at this interpreter's library."""
        folder.mkdir(parents=True)
        base = Path(sys.base_prefix)
        for f in [Path(sys.base_prefix) / 'python.exe', *base.glob('python3*.dll'), *base.glob('vcruntime*.dll')]:
            shutil.copyfile(f, folder / f.name)
        library = [p for p in sys.path if p and Path(p).resolve() not in (ROOT, ROOT / 'tools')]
        (folder / f'python{sys.version_info[0]}{sys.version_info[1]}._pth').write_text('\n'.join(library) + '\n', encoding='utf-8')

    def menu(self, repo, choice, answers=(), free_gb=500, processes=(), day=0, frozen=False):
        fake = self.folder / 'fake.json'; wrapper = self.folder / 'wrapper.ps1'
        fake.write_text(json.dumps(dict(choice=str(choice), answers=[*answers, '', '0'], free_gb=free_gb, processes=list(processes), day=day, frozen=frozen)), encoding='utf-8')
        wrapper.write_text(WRAPPER, encoding='utf-8-sig')
        env = dict(self.env, BASTION_TEST_FAKE=str(fake), BASTION_TEST_MENU=str(repo / 'Simulation/tools/lab/Lab-Menu.ps1'))
        r = subprocess.run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(wrapper)], env=env, cwd=repo,
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=100)
        out = r.stdout.decode('utf-8', 'replace')
        assert r.returncode == 0, f'menu ended with {r.returncode}:\n{out}'
        return out

    def remote_branches(self):
        return self.git(self.bare, 'for-each-ref', '--format=%(refname:short)', 'refs/heads/lab').split()


def something_to_bring(repo):
    """One step log and one failure report, as after a failed run."""
    logs = repo / 'Simulation/outputs/lab-logs'; logs.mkdir(parents=True)
    (logs / 'ideal-20260102-000000.log').write_text('x\n', encoding='utf-8')
    (repo / 'lab-reports/some-run').mkdir(parents=True); (repo / 'lab-reports/some-run/BUG.md').write_text('# some-run\n', encoding='utf-8')


def set_state(repo, **values):
    outputs = repo / 'Simulation/outputs'; outputs.mkdir(parents=True, exist_ok=True)
    (outputs / 'lab-state.json').write_text(json.dumps({k: str(v) for k, v in values.items()}), encoding='utf-8')


# Stands in for benchmark_hardware.py: logs its arguments; a plain run gives back an old result, --force a new one.
BENCHMARK = 'Simulation/tools/benchmark_hardware.py'
FAKE_BENCHMARK = """import json, sys
from pathlib import Path
out = Path(sys.argv[sys.argv.index('--output') + 1]); out.mkdir(parents=True)
force = '--force' in sys.argv
with open(out.parent / 'benchmark-calls.txt', 'a') as f: f.write('force\\n' if force else 'plain\\n')
if (out.parent / 'benchmark-broken').exists(): raise RuntimeError('injected benchmark failure')
recs = dict(consumer_workers=1, capture_capacity=8, spool_capacity=64, parallel_worlds=1, bottleneck='cpu')
(out / 'run-config-recommended.json').write_text('{}')
(out / 'benchmark.json').write_text(json.dumps(dict(recommendations=recs, **({} if force else dict(reused=dict(measured_at='2026-01-02T03:04:05'))))))
"""


def bug_reports(repo):
    return sorted((repo / 'lab-reports').rglob('BUG.md'))


def one_report(repo, first_error):
    found = bug_reports(repo)
    assert len(found) == 1, f'expected one BUG.md, found {found}'
    fields = parse_bug_report(found[0])
    assert first_error in fields['第一個錯誤'], fields['第一個錯誤']
    return found[0], fields


def has_red(out):
    return any(line.startswith('[Red]') for line in out.splitlines())


# ---------------------------------------------------------------- all platforms

def check_workers(lab):
    if importlib.util.find_spec('jplephem') is None:  # same stand-in as in Lab.seed
        sys.modules['jplephem'] = sys.modules['jplephem.spk'] = mock.MagicMock()
    from tools import bench_consumer, benchmark_hardware
    from adapter import autonomous_world
    most = 0
    for cores in (61, 64, 128):
        seen = []

        def replay(fixture, output, workers):
            seen.append(workers); return dict(packets_per_s=float(workers))  # more workers always look faster
        fixture = lab.folder / f'fixture-{cores}'; fixture.mkdir()
        (fixture / 'fixture.json').write_text('{"packets": 1}', encoding='utf-8')
        with mock.patch.object(bench_consumer, 'replay', replay), mock.patch('builtins.print'):
            cpu = benchmark_hardware.bench_cpu(fixture, fixture, cores)
        machine = dict(logical_cores=cores, vram_mb=24000, ram_total_mb=128000)
        recs, _ = benchmark_hardware.recommend(machine, cpu, dict(gpu_util_mean_pct=50, captures_per_s=10), dict(world_peak_mb=8000), dict(mb_per_s=2000))
        most = max(most, recs['consumer_workers'], *seen)
        for requested in (None, 61, cores):
            with mock.patch('os.cpu_count', return_value=cores * 2):
                most = max(most, autonomous_world.worker_processes(requested)[0])
    assert most <= WORKER_LIMIT, f'{most} worker processes'
    return f'most worker processes with 61, 64 and 128 cores = {most} (limit {WORKER_LIMIT})'


def run_runner(lab, repo, *args):
    return subprocess.run([sys.executable, '-X', 'utf8', '-B', str(repo / 'Simulation/tools/run_autonomous_world.py'), *map(str, args),
                           '--bug-report-dir', str(repo / 'lab-reports')], env=lab.env, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=100)


def check_runner_startup(lab):
    repo = lab.clone('startup')
    (repo / 'new.txt').write_text('uncommitted', encoding='utf-8')
    run = repo / 'Simulation/outputs/startup-run'
    r = run_runner(lab, repo, '--scenario', repo / 'missing.json', '--output', run, '--duration', 10)
    assert r.returncode != 0
    path, _ = one_report(repo, 'uncommitted changes')
    manifest = json.loads((run / 'manifest.json').read_text(encoding='utf-8'))
    assert manifest['status'] == 'failed' and not (run / 'run.lock').exists()
    return f'exit {r.returncode}, {path.relative_to(repo).as_posix()} has 9 fields, manifest status {manifest["status"]}'


def check_resume_startup(lab):
    repo = lab.clone('resume-startup')
    run = repo / 'Simulation/outputs/done-run'; run.mkdir(parents=True)
    before = '{"status": "completed"}'
    (run / 'manifest.json').write_text(before, encoding='utf-8')
    (run / 'resume-inputs.json').write_text('{"duration": 10}', encoding='utf-8')
    r = run_runner(lab, repo, '--resume', run)
    assert r.returncode != 0
    one_report(repo, 'scenario.json')
    assert (run / 'manifest.json').read_text(encoding='utf-8') == before, 'a refused resume overwrote the completed manifest'
    return f'exit {r.returncode}, BUG.md has 9 fields, completed manifest unchanged'


def check_refused_start(lab):
    """A start that is refused in a folder with earlier results changes none of them and reports under a new name."""
    repo = lab.clone('refused')
    run = repo / 'Simulation/outputs/old-run'; run.mkdir(parents=True)
    for name in ('manifest.json', 'timing.json'):
        (run / name).write_text('{"status": "completed"}', encoding='utf-8')
    (run / 'resume-inputs.json').write_text('{"duration": 10}', encoding='utf-8')
    (run / 'command.json').write_text('{"argv": ["original"]}', encoding='utf-8')
    (run / 'runner-error.txt').write_text('ORIGINAL TRACE', encoding='utf-8')
    (run / 'world').mkdir(); (run / 'world/progress.json').write_text('{"elapsed_s": 10}', encoding='utf-8')
    bug = repo / 'lab-reports/old-run/BUG.md'; bug.parent.mkdir(parents=True); bug.write_text('ORIGINAL CRASH', encoding='utf-8')
    before = {f: f.read_bytes() for f in [bug, *run.rglob('*')] if f.is_file()}
    start = ['--scenario', repo / 'missing.json', '--output', run, '--duration', 10]
    cases = {'resume': ['--resume', run], 'launched': [*start, '--launched'], 'prepared': [*start, '--prepared'], 'prepared, dirty tree': [*start, '--prepared']}
    for i, (name, args) in enumerate(cases.items(), 1):
        if 'dirty' in name:
            (repo / 'dirty.txt').write_text('x')
        r = run_runner(lab, repo, *args)
        assert r.returncode != 0, name
        changed = [str(f.relative_to(repo)) for f, data in before.items() if f.read_bytes() != data]
        assert not changed, f'{name}: changed {changed}'
        reports = [f for f in bug_reports(repo) if f != bug]
        assert len(reports) == i, f'{name}: {len(reports)} new reports, expected {i}'
        for f in reports:
            parse_bug_report(f)
    return f'{", ".join(cases)}: {len(before)} earlier files unchanged, {len(reports)} refusals reported under new names'


def check_step_reports(lab):
    from tools.write_bug_report import write_step_report
    done = []
    for step, error in (('scenario', "ValueError: injected scenario failure"), ('benchmark', 'RuntimeError: injected benchmark failure')):
        log = lab.folder / f'{step}-20260101-000000.log'
        body = f'# command: python Simulation\\tools\\{step}.py\n[cpu] 0/3 0%\nTraceback (most recent call last):\n  File "x.py", line 1, in <module>\n{error}\n'
        log.write_text(body, encoding='utf-8-sig')
        fields = parse_bug_report(write_step_report(log, 1, 12.5, lab.folder / 'step-reports'))
        assert fields['第一個錯誤'] == error and f'{step}.py' in fields['指令'], fields
        done.append(step)
    empty = lab.folder / 'ideal-20260101-000000.log'; empty.write_text('', encoding='utf-8')
    fields = parse_bug_report(write_step_report(empty, 3, None, lab.folder / 'step-reports'))
    assert '不明' in fields['第一個錯誤'] and '不明' in fields['指令'], fields
    return f'{", ".join(done)} and an empty log: 9 fields each, unknown fields say 不明'


# ---------------------------------------------------------------- the real menu, Windows only

def check_package_without_identity(lab):
    repo = lab.clone('no-identity')
    logs = repo / 'Simulation/outputs/lab-logs'; logs.mkdir(parents=True)
    (logs / 'scenario-20260101-000000.log').write_text('OLD LOG\n', encoding='utf-8')
    (logs / 'scenario-20260102-000000.log').write_text(''.join(f'line {i}\n' for i in range(1, 501)), encoding='utf-8')
    (logs / 'acceptance-run-20260102-000000.log').write_text('run log\n', encoding='utf-8')
    (repo / 'lab-reports/some-run').mkdir(parents=True); (repo / 'lab-reports/some-run/BUG.md').write_text('# some-run\n', encoding='utf-8')
    start = lab.git(repo, 'rev-parse', 'HEAD')
    out = lab.menu(repo, 6, ['Y'])
    branches = lab.remote_branches()
    assert len(branches) == 1 and SUCCESS in out and not has_red(out), out
    branch = branches[0]; folder = 'lab-reports/' + branch.split('/', 1)[1]
    files = lab.git(lab.bare, 'ls-tree', '-r', '--name-only', branch, '--', 'lab-reports').splitlines()
    assert 'lab-reports/some-run/BUG.md' in files and any(f.startswith(folder + '/') for f in files), files
    tails = [f for f in files if '/logs/' in f]
    assert len(tails) == 2, tails
    text = lab.git(lab.bare, 'show', f'{branch}:' + next(f for f in tails if 'scenario' in f)).splitlines()
    assert len(text) == LOG_TAIL and text[-1] == 'line 500', (len(text), text[-1])
    author = lab.git(lab.bare, 'log', '-1', '--format=%an <%ae>|%cn <%ce>', branch)
    assert author == 'BASTION Lab <lab@bastion.invalid>|BASTION Lab <lab@bastion.invalid>', author
    assert not lab.git(repo, 'config', '--get-regexp', '^user\\.(name|email)$', check=False), 'the menu stored an identity'
    # Resuming needs the commit the run started from, so the menu must not stay on the results branch.
    assert lab.git(repo, 'rev-parse', 'HEAD') == start, 'menu left the checkout on the results branch'
    # A second package on the same day still arrives.
    lab.menu(repo, 6, ['Y'])
    assert len(lab.remote_branches()) == 2, lab.remote_branches()
    return f'remote {branch} has {len(files)} files under lab-reports, log tail {len(text)} lines (limit {LOG_TAIL}), author {author.split("|")[0]}'


def check_existing_identity(lab):
    repo = lab.clone('own-identity')
    lab.git(repo, 'config', 'user.name', 'Lab User'); lab.git(repo, 'config', 'user.email', 'user@example.invalid')
    something_to_bring(repo)
    before = set(lab.remote_branches())
    # Another copy of the program (check_package_without_identity) already pushed today: this one needs its own branch name.
    out = lab.menu(repo, 6, ['Y'])
    added = set(lab.remote_branches()) - before
    assert SUCCESS in out and len(added) == 1, out
    author = lab.git(lab.bare, 'log', '-1', '--format=%an <%ae>', *added)
    assert author == 'Lab User <user@example.invalid>', author
    return f'commit author {author}, pushed as {added.pop()} next to {len(before)} earlier branches of today'


def clear_remote(lab):
    for b in lab.remote_branches():
        lab.git(lab.bare, 'update-ref', '-d', f'refs/heads/{b}')


def stop_case(lab, name, prepare):
    """One git step fails: nothing may reach the remote and nothing may look like success. prepare returns the undo."""
    clear_remote(lab)
    repo = lab.clone(name)
    something_to_bring(repo)
    start = lab.git(repo, 'rev-parse', 'HEAD')
    undo = prepare(repo)
    out = lab.menu(repo, 6, ['Y'])
    assert SUCCESS not in out and has_red(out), out
    assert not lab.remote_branches(), lab.remote_branches()
    undo()
    assert lab.git(repo, 'rev-parse', 'HEAD') == start, 'a failed package moved the checkout'
    out = lab.menu(repo, 6, ['Y'])
    assert SUCCESS in out and len(lab.remote_branches()) == 1, f'second attempt after fixing the cause:\n{out}'
    assert lab.git(repo, 'rev-parse', 'HEAD') == start


def hook(folder, name, body='exit 1'):
    path = folder / name; path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\n{body}\n', encoding='utf-8', newline='\n')
    return path


def check_package_failures(lab):
    def locked(repo):
        paths = [repo / '.git' / n for n in ('index.lock', 'bastion-lab-index.lock')]
        for p in paths:
            p.write_text('')
        return lambda: [p.unlink() for p in paths]

    def bad_date(repo):  # git refuses to write any commit
        lab.env['GIT_COMMITTER_DATE'] = 'not a date'
        return lambda: lab.env.pop('GIT_COMMITTER_DATE')
    stop_case(lab, 'add-fails', locked)
    stop_case(lab, 'commit-fails', bad_date)
    stop_case(lab, 'push-fails', lambda repo: hook(lab.bare / 'hooks', 'pre-receive').unlink)
    # git push exits 0, but the branch is gone afterwards: only the comparison with the remote can notice.
    stop_case(lab, 'remote-lost', lambda repo: hook(lab.bare / 'hooks', 'post-receive', 'while read old new ref; do git update-ref -d "$ref"; done').unlink)
    return 'index locked, commit, push, branch missing after push: 0 remote branches, no success text, red text; all 4 succeed on retry'


def remote_has(lab, path):
    return any(path in lab.git(lab.bare, 'ls-tree', '-r', '--name-only', b).splitlines() for b in lab.remote_branches())


def failed_push(lab, name):
    clear_remote(lab)
    repo = lab.clone(name); something_to_bring(repo)
    refuse = hook(lab.bare / 'hooks', 'pre-receive')
    out = lab.menu(repo, 6, ['Y']); refuse.unlink()
    assert SUCCESS not in out and not lab.remote_branches(), out
    return repo


def check_retry_next_day(lab):
    clear_remote(lab)
    start = lab.git(lab.bare, 'rev-parse', 'main')
    repo = failed_push(lab, 'next-day')
    out = lab.menu(repo, 6, ['Y'], day=1)
    assert SUCCESS in out and remote_has(lab, 'lab-reports/some-run/BUG.md'), out
    assert lab.git(repo, 'rev-parse', 'HEAD') == start, 'the checkout did not return to the commit the run started from'
    return f'BUG.md arrived, checkout still on {start[:7]}'


def check_retry_after_update(lab):
    lab.git(lab.bare, 'tag', '-f', 'run-x', 'main')
    repo = failed_push(lab, 'after-update')
    lab.menu(repo, 7, ['1'])
    out = lab.menu(repo, 6, ['Y'])
    assert SUCCESS in out and remote_has(lab, 'lab-reports/some-run/BUG.md'), f'{lab.remote_branches()}\n{out}'
    return f'BUG.md arrived after option 7, remote branches: {len(lab.remote_branches())}'


def check_pending_branch(lab):
    """A lab/ branch committed by hand or by an older menu, never pushed, and no longer on disk."""
    clear_remote(lab)
    repo = lab.clone('pending')
    lab.git(repo, 'switch', '-q', '-c', 'lab/old')
    (repo / 'lab-reports/old').mkdir(parents=True); (repo / 'lab-reports/old/BUG.md').write_text('# old\n')
    lab.commit(repo, 'old report')
    run = repo / 'Simulation/outputs/old-run'; run.mkdir(parents=True); (run / 'resume-inputs.json').write_text('{}')
    set_state(repo, acceptance_run=run)
    for choice in (3, 4):  # resuming from a results branch is refused later with a commit mismatch
        out = lab.menu(repo, choice); assert 'lab/old' in out and has_red(out) and 'Traceback' not in out, out
    lab.git(repo, 'switch', '-q', '--detach', 'origin/main')
    refuse = hook(lab.bare / 'hooks', 'update', 'test "$1" != refs/heads/lab/old')
    out = lab.menu(repo, 6, ['Y']); refuse.unlink()
    assert SUCCESS not in out and has_red(out) and 'lab/old' in out, out
    out = lab.menu(repo, 6, ['Y'])
    assert SUCCESS in out and lab.git(lab.bare, 'rev-parse', 'lab/old') == lab.git(repo, 'rev-parse', 'lab/old'), out
    return 'options 3 and 4 refused on lab/old; option 6 reports the unpushed branch in red, then delivers it'


STUB = "from pathlib import Path\nimport sys\nPath(__file__).resolve().parents[1].joinpath('outputs/{name}-ran.txt').write_text('x')\n{end}\n"


def check_preflight(lab):
    bench = 'Simulation/tools/benchmark_hardware.py'; runner = 'Simulation/tools/run_autonomous_world.py'
    repo = lab.clone('preflight', {bench: STUB.format(name='benchmark', end='sys.exit(1)'), runner: STUB.format(name='runner', end='sys.exit(1)')})
    ran = lambda: sorted(p.name for p in (repo / 'Simulation/outputs').glob('*-ran.txt'))  # noqa: E731
    run = repo / 'Simulation/outputs/old-run'; run.mkdir(parents=True); (run / 'resume-inputs.json').write_text('{}', encoding='utf-8')
    set_state(repo, acceptance_run=run)
    busy = dict(Id=4242, ProcessName='BastionSim-Win64-Shipping', Path='C:\\x\\BastionSim-Win64-Shipping.exe')
    for choice in (3, 4):
        out = lab.menu(repo, choice, free_gb=1); assert has_red(out) and not ran(), out
        out = lab.menu(repo, choice, processes=[busy]); assert '4242' in out and has_red(out) and not ran(), out
    spec = repo / 'Simulation/scenarios/specs/v1-acceptance-5x50-3h.json'; original = spec.read_bytes()
    spec.write_bytes(original + b'\n'); (repo / 'stray.txt').write_text('x')
    for choice in (3, 4):
        out = lab.menu(repo, choice)
        assert 'v1-acceptance-5x50-3h.json' in out and 'stray.txt' in out and has_red(out) and not ran(), out
    assert (repo / 'stray.txt').is_file() and spec.read_bytes() != original, 'the menu must not restore files'
    # Control: with nothing wrong the same choice does reach the benchmark.
    spec.write_bytes(original); (repo / 'stray.txt').unlink()
    lab.menu(repo, 3)
    assert ran() == ['benchmark-ran.txt'], ran()
    return 'options 3 and 4 stop for low disk, a running world and 2 changed files (listed, kept); benchmark starts = 0; clean control starts = 1'


def check_menu_scenario(lab):
    repo = lab.clone('scenario-fails', {BENCHMARK: FAKE_BENCHMARK, 'Simulation/scenarios/specs/v1-acceptance-5x50-3h.json': '{broken\n'})
    out = lab.menu(repo, 3, ['Y', 'N'])
    path, fields = one_report(repo, 'Expecting property name')
    assert 'build_scenario.py' in fields['指令'] and has_red(out), out
    return f'{path.parent.name}: 9 fields, first error: {fields["第一個錯誤"]}'


def check_menu_benchmark(lab):
    repo = lab.clone('benchmark-fails', {'Simulation/tools/benchmark_hardware.py': "raise RuntimeError('injected benchmark failure')\n"})
    lab.menu(repo, 3)
    path, fields = one_report(repo, 'injected benchmark failure')
    return f'{path.parent.name}: 9 fields, first error: {fields["第一個錯誤"]}'


def check_menu_benchmark_again(lab):
    """Option 2 offers to measure again after an old result, and a failure is not covered by the old result.
    The clock stands still: every benchmark starts in the same second and still needs a folder of its own."""
    repo = lab.clone('benchmark-again', {BENCHMARK: FAKE_BENCHMARK}); outputs = repo / 'Simulation/outputs'
    calls = lambda: (outputs / 'benchmark-calls.txt').read_text().split()  # noqa: E731
    state = lambda: json.loads((outputs / 'lab-state.json').read_text(encoding='utf-8'))['benchmark']  # noqa: E731
    menu = lambda *a: lab.menu(repo, *a, frozen=True)  # noqa: E731
    out = menu(2, ['N']); assert calls() == ['plain'] and '2026-01-02' in out and not has_red(out), out
    old = state(); assert (Path(old) / 'benchmark.json').is_file()
    out = menu(2, ['Y']); assert calls() == ['plain', 'plain', 'force'] and state() != old and not has_red(out), out
    (outputs / 'benchmark-broken').write_text('')
    out = menu(2); assert has_red(out) and state() == '' and '建議設定' not in out, out
    one_report(repo, 'injected benchmark failure')
    out = menu(3); assert calls()[4:] == ['plain'] and '開始？' not in out and has_red(out), out
    return 'N: 1 plain call; Y: plain then --force; a failure is red, forgets the old result and stops option 3'


def check_menu_startup(lab):
    stub = "import json, sys\nfrom pathlib import Path\nout = Path(sys.argv[sys.argv.index('--output') + 1]); out.mkdir(parents=True); (out / 'scenario.json').write_text('{}')\n"
    repo = lab.clone('startup-fails', {BENCHMARK: FAKE_BENCHMARK, 'Simulation/tools/build_scenario.py': stub})
    lab.menu(repo, 3, ['Y', 'N'])
    path, fields = one_report(repo, 'Config root keys')
    run = repo / 'Simulation/outputs' / path.parent.name
    assert path.parent.name.endswith('-run') and run.is_dir(), 'the runner itself must write this report'
    # That run never started, so resuming it must say so instead of failing with a traceback.
    out = lab.menu(repo, 4)
    assert '這次沒有開始，請用選項 3 重新執行' in out and 'Traceback' not in out and len(bug_reports(repo)) == 1, out
    return f'{path.parent.name}: 9 fields, first error: {fields["第一個錯誤"][:40]}...; option 4 says it never started, no Traceback'


def check_menu_geometry(lab):
    """A failed geometry check leaves a BUG.md, does not stop the acceptance report, and its files are delivered."""
    tool = 'Simulation/tools/{}.py'; geometry = "import sys\nfrom pathlib import Path\nrun = Path(sys.argv[sys.argv.index('--run') + 1])\nfor n in ('md', 'json'):\n    (run / f'geometry-report.{n}').write_text('{}')\nraise RuntimeError('injected geometry failure')\n"
    repo = lab.clone('geometry-fails', {tool.format('verify_image_geometry'): geometry, tool.format('summarize_run'): STUB.format(name='report', end='sys.exit(0)')})
    run, ideal = (repo / 'Simulation/outputs' / n for n in ('done-run', 'done-ideal')); run.mkdir(parents=True); ideal.mkdir(); (run / 'manifest.json').write_text('{"status": "completed"}', encoding='utf-8')
    set_state(repo, acceptance_run=run, acceptance_ideal=ideal)
    out = lab.menu(repo, 4); path, _ = one_report(repo, 'injected geometry failure')
    assert (repo / 'Simulation/outputs/report-ran.txt').is_file() and '驗收報告照樣產生' in out, out
    lab.menu(repo, 6, ['N']); assert list((repo / 'lab-reports').glob('*-v1-acceptance*/geometry-report.md')), 'geometry report not packed'
    return f'{path.parent.name}: BUG.md written, report still made, geometry-report.md packed'


def check_file_format(lab):
    raw = {n: (REPO / n).read_bytes() for n in ('Simulation/tools/lab/Lab-Menu.ps1', 'Simulation/tools/lab/BASTION-Lab-Setup.cmd')}
    assert raw['Simulation/tools/lab/Lab-Menu.ps1'].startswith(b'\xef\xbb\xbf'), 'Windows PowerShell 5.1 needs the BOM to read Chinese text'
    assert not raw['Simulation/tools/lab/BASTION-Lab-Setup.cmd'].startswith(b'\xef\xbb\xbf'), 'cmd cannot run a first line with a BOM'
    for name, data in raw.items():
        assert data.count(b'\n') == data.count(b'\r\n'), f'{name}: mixed line endings'
    return 'Lab-Menu.ps1 UTF-8 with BOM, Setup.cmd without, CRLF only'


CHECKS = [('workers', check_workers, False), ('runner_startup', check_runner_startup, False), ('resume_startup', check_resume_startup, False),
          ('refused_start', check_refused_start, False), ('step_reports', check_step_reports, False), ('file_format', check_file_format, False),
          ('package_without_identity', check_package_without_identity, True), ('existing_identity', check_existing_identity, True),
          ('package_failures', check_package_failures, True), ('retry_next_day', check_retry_next_day, True),
          ('retry_after_update', check_retry_after_update, True), ('pending_branch', check_pending_branch, True), ('preflight', check_preflight, True), ('menu_scenario_failure', check_menu_scenario, True),
          ('menu_benchmark_failure', check_menu_benchmark, True), ('menu_benchmark_again', check_menu_benchmark_again, True), ('menu_startup_failure', check_menu_startup, True),
          ('menu_geometry_failure', check_menu_geometry, True)]


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('--report', type=Path, default=ROOT / 'docs/validation/lab-failures.json')
    p.add_argument('--only', default='', help='comma-separated check names')
    a = p.parse_args()
    only = set(filter(None, a.only.split(',')))
    results = {}
    folder = Path(tempfile.mkdtemp(prefix='bastion-lab-failures-'))
    try:
        lab = Lab(folder)
        for i, (name, check, needs_powershell) in enumerate(CHECKS):
            if only and name not in only:
                continue
            started = time.monotonic(); label = f'[{i + 1}/{len(CHECKS)} {100 * (i + 1) // len(CHECKS)}%] {name}'
            if needs_powershell and not WINDOWS:
                results[name] = dict(status='SKIP', detail='needs Windows PowerShell 5.1')
            else:
                try:
                    results[name] = dict(status='PASS', detail=check(lab))
                except Exception as error:
                    results[name] = dict(status='FAIL', detail=f'{type(error).__name__}: {error}')
            print(f'{label}: {results[name]["status"]} {results[name]["detail"]} ({time.monotonic() - started:.1f}s)', flush=True)
    finally:
        writable_rmtree(folder)
    failed = [n for n, r in results.items() if r['status'] == 'FAIL']
    if not only:
        a.report.parent.mkdir(parents=True, exist_ok=True)
        a.report.write_text(json.dumps(dict(status='failed' if failed else 'passed', platform=sys.platform, checks=results), indent=2, ensure_ascii=False) + '\n', encoding='utf-8', newline='\n')
    print(f'FAIL verify_lab_failures: {", ".join(failed)}' if failed else 'PASS verify_lab_failures')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
