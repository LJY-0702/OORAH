"""The lab job list and its runner (issue #96), with made-up jobs of a few seconds. No Unreal, no GMAT, no network.

  list        every job of lab-jobs.json has programs, options, inputs and jobs before it that exist, a time limit above its estimate, and
              the same order, limits and disk space as the table of 03 section 3; waiting jobs have no commands
  passes      a job passes, brings its files back, and is not run a second time
  fails       a failing program, a forbidden line, a changed program folder: exit 1, a BUG.md, and the next call continues at the step that failed
  time_limit  exit 124; the program and what it started are gone
  disk        too little space: not started; space running out during a job, or found gone when a program
              ends: exit 125
  refuses     waiting jobs, missing jobs before it, missing or wrong files, another program version, a second job at the same time
  versions    a pass of another program version does not count: not for the job itself, not for the smoke job; other jobs before it may be
              older, which is printed and recorded
  release     a job on sealed seeds (acceptance, show) does not start without its committed release record, with an unmet condition, with an open choice, from
              another commit than the released one, or with uncommitted code; the image programs refuse those seeds without the same record
  attempts    every attempt at such a job is kept outside its folder and comes back; a second run needs its reason in the record, and the user's
              decision when other methods are to see seeds whose scores are known
  show_seed   which show world is used
  table       the acceptance table: met only when every world meets every row on clean images of every frame; a missing score, noisy images, another
              seed or other limits are refused, not shown
  interrupted a runner that was killed shows as interrupted, not as running; it gets a BUG.md, comes back, and the job continues
  menu        (Windows PowerShell 5.1) Lab-Menu.ps1 -Job and -Send against a bare repository in the temp folder: exit codes, branch, files,
              no BUG.md for a job that was not started
"""
import argparse
import hashlib
import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import run_lab_job as lab  # noqa: E402
from tools.verify_bug_report import parse_bug_report  # noqa: E402
from tools.verify_lab_failures import WINDOWS, Lab, writable_rmtree  # noqa: E402

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')

# What a made-up job runs. "beat": starts a program of its own that keeps writing, then waits.
FAKE = '''import os, subprocess, sys, time
from pathlib import Path
what, out = sys.argv[1], Path(sys.argv[2])
if what == 'make':
    out.mkdir(); (out / 'result.json').write_text('{}'); (out / 'big.bin').write_bytes(bytes(6_000_000)); print('made it')
elif what == 'fail-once' and not out.exists():
    out.write_text(''); raise RuntimeError('injected failure')
elif what == 'wait-once' and not out.exists():      # until the runner is gone; Windows ends it together with the runner
    parent = os.getppid(); out.write_text('')
    while os.getppid() == parent:
        time.sleep(.05)
elif what == 'score':
    out.mkdir(); (out / 'score.json').write_text('{}'); (out / 'verdict.json').write_text('{"met": false}')
elif what == 'say':
    print('one part NOT tested')
elif what == 'beat':
    subprocess.Popen([sys.executable, '-c', f"import time\\nwhile True:\\n    open({str(out)!r}, 'a').write('x'); time.sleep(.05)"]); print('waiting', flush=True); time.sleep(60)
'''


def job(name, *steps, **changes):
    return dict(dict(name=name, title='假工作', issues=[], estimate_min=[0, 1], timeout_min=1, disk_gb=0, steps=[dict(args=['tools/fake.py', *s]) if isinstance(s, tuple) else s for s in steps], passes_when='-', returns=['made/*']), **changes)


class Bench:
    """A temp folder with a job list, outputs and lab-reports."""

    def __init__(self, folder):
        self.folder = folder; (folder / 'tools').mkdir(parents=True); (folder / 'tools/fake.py').write_text(FAKE, encoding='utf-8')
        self.version = dict(commit='a' * 40, tag=None, dirty=False); self.dirty_after = False; self.commit_after = None

    def run(self, *jobs, name=None, reserve=0, files=None, first=None, watch=.05, **options):
        runner = lab.Runner(dict(schema=lab.SCHEMA, first=first, reserve_gb=reserve, files=files or {}, jobs=list(jobs)), self.folder / 'outputs', self.folder / 'lab-reports'); out = io.StringIO()
        with mock.patch.object(lab, 'ROOT', self.folder), mock.patch.object(lab, 'WATCH_S', watch), mock.patch.object(lab, 'git_state', lambda root: dict(self.version, dirty=self.dirty_after, commit=self.commit_after or self.version['commit'])), redirect_stdout(out), redirect_stderr(out):
            try:
                code = runner.run(name or jobs[0]['name'], version=self.version, **options)
            except lab.NotStarted as error:
                code = lab.NOT_STARTED; out.write(str(error))
        return code, out.getvalue()

    def reports(self, pattern='*'):
        return sorted(p.relative_to(self.folder / 'lab-reports').as_posix() for p in (self.folder / 'lab-reports').rglob(pattern) if p.is_file())


def check_list(folder):
    book = lab.read_jobs(lab.JOBS); jobs = book['jobs']; seen = set(); folders = {'sim', 'outputs', 'jobs', 'job', 'workers', 'acceptance_run'}
    assert jobs[0]['name'] == book['first'] == 'smoke' and book['reserve_gb'] >= 20, 'the first job proves that dispatch works; the lab keeps 20 GB free'
    for j in jobs:
        name = j['name']; assert re.fullmatch(r'[a-z0-9-]+', name) and name not in seen and set(j.get('after', [])) <= seen, f'{name}: twice, or before a job it needs'
        seen.add(name)
        if j.get('wait'):
            assert 'steps' not in j, f'{name} waits and must not have commands'
            continue
        low, high = j['estimate_min']; assert 0 < low <= high and 1.4 * high <= j['timeout_min'], f'{name}: time limit too close to the estimate'
        assert set(j.get('needs', [])) <= set(book['files']) and j['returns'] and j['passes_when'], name
        assert 0 < j.get('return_limit_mb', 5) <= 20, f'{name}: GitHub is no place for large files'
        rule = j.get('release'); names = folders | ({'release'} | {f'choice_{k}' for k in rule.get('choices', {})} if rule else set())
        if rule:
            assert rule['record'] == f'tools/lab/releases/{name}.json' and rule['seeds'] and rule['conditions'] and any(Path(rule['result']).match(x) for x in j['returns']), f'{name}: incomplete release rule'
        for s in j['steps']:
            line = ' '.join(s['args']); told = [int(x) for x in [*re.findall(r'(?:world-|--seed )(\d+)', line), *' '.join(re.findall(r'--seeds((?: \d+)+)', line)).split()]]
            assert not rule or '--release' in s['args'] or s['args'][0] in ('tools/verify_designed_world.py', 'tools/acceptance_table.py'), f'{name}: {s["args"][0]} needs --release'
            assert not set(told) & {101, 102, 103, 301, 302, 303} - set(rule['seeds'] if rule else ()), f'{name} uses sealed seeds without a release'
            cut = s['args'].index('--') if '--' in s['args'] else len(s['args'])
            for program, options in ((s['args'][0], s['args'][:cut]), ('tools/run_stage.py', s['args'][cut + 1:])):      # rehearse_stage.py passes the rest on
                source = (ROOT / program).read_text(encoding='utf-8'); options = [x for x in options if x.startswith('--')]
                assert all(re.search(rf"""['"]{x}['"]""", source) for x in options), f'{name}: {program} lacks one of {options}'
            assert all(set(re.findall(r'\{(\w+)\}', x)) <= names for x in [*s['args'], s.get('output', '')]), f'{name}: unknown name in braces'
            assert not any(x.startswith('Simulation') for x in s['args']), f'{name}: paths start at a name in braces'
            for before in re.findall(r'\{jobs\}/([a-z0-9-]+)/', ' '.join(s['args'])):
                assert before in ancestors(jobs, name), f'{name} reads the output of {before} without waiting for it'
    checks = {c['name'] for c in __import__('tools.verify_all', fromlist=['REGISTRY']).REGISTRY}; assert set(jobs[0]['steps'][0]['args'][2].split(',')) <= checks, 'smoke names an unknown check'
    text = next(ROOT.parent.glob('03_*.md')).read_text(encoding='utf-8'); rows = [[x.strip() for x in line.strip('|').split('|')] for line in text.splitlines() if re.match(r'\| \d+ \| `', line)]
    want = [[str(i), f'`{j["name"]}`', *(['等待', '–', '–'] if j.get('wait') else [f'{j["estimate_min"][0]}–{j["estimate_min"][1]}', str(j['timeout_min']), str(j['disk_gb'])])] for i, j in enumerate(jobs, 1)]
    assert [[r[0], r[1], *r[3:6]] for r in rows] == want, f'03 section 3 and lab-jobs.json differ:\n{[r for r in rows if [r[0], r[1], *r[3:6]] not in want]}\n{want}'
    return f'{len(jobs)} jobs, {sum("wait" in j for j in jobs)} waiting'


def ancestors(jobs, name):
    after = {j['name']: j.get('after', []) for j in jobs}; found = set(); todo = list(after[name])
    while todo:
        x = todo.pop(); found.add(x); todo += after[x]
    return found


def check_passes(folder):
    b = Bench(folder); j = job('good', dict(args=['tools/fake.py', 'make', '{job}/made'], output='{job}/made')); code, text = b.run(j)
    assert code == 0 and '通過' in text and 'made it' in text, text
    back = b.reports(); record = json.loads((b.folder / 'lab-reports' / next(x for x in back if x.endswith('job.json'))).read_text(encoding='utf-8'))
    assert len(back) == 3 and any(x.endswith('made/result.json') for x in back) and record['too_large_to_return'] == ['made/big.bin'] and record['status'] == 'passed' and record['attempts'][0]['wall_s'] >= 0 and list(record['attempts'][0]['step_wall_s']) == ['1'], (back, record)      # rounded: 0.0 on a fast computer
    code, text = b.run(j); assert code == 0 and '已經通過' in text and b.reports() == back, text
    code, text = b.run(j, restart=True); assert code == 0 and (folder / 'outputs/lab-jobs/good.previous-1/made').is_dir() and len(b.reports('job.json')) == 2, text
    more = dict(j, name='large', return_limit_mb=20); code, text = b.run(more); assert code == 0 and len(b.reports('big.bin')) == 1, (b.reports(), text)
    return 'files up to 5 MB come back, larger ones when the job says so; a passed job runs again only with --restart'


def check_fails(folder):
    b = Bench(folder); j = job('bad', dict(args=['tools/fake.py', 'make', '{job}/made'], output='{job}/made'), ('fail-once', '{job}/flag')); code, text = b.run(j); bugs = b.reports('BUG.md')
    assert code == 1 and len(bugs) == 1, text
    fields = parse_bug_report(b.folder / 'lab-reports' / bugs[0]); assert 'injected failure' in fields['第一個錯誤'] and 'run_lab_job.py bad' in fields['指令'], fields
    made = (folder / 'outputs/lab-jobs/bad/made').stat().st_mtime_ns; code, text = b.run(j)
    assert code == 0 and '步驟 1/2' not in text and (folder / 'outputs/lab-jobs/bad/made').stat().st_mtime_ns == made, text
    code, text = b.run(job('says', dict(args=['tools/fake.py', 'say', 'x'], forbid='NOT tested'))); assert code == 1 and 'NOT tested' in text and len(b.reports('BUG.md')) == 2, text
    b.dirty_after = True; code, text = b.run(job('dirty', ('say', 'x'))); assert code == 1 and 'git status' in text, text
    return f'BUG.md with 9 fields, first error {fields["第一個錯誤"][:40]!r}; the next call starts at step 2'


def quiet(path):
    """Whether the file stopped growing."""
    size = path.stat().st_size; time.sleep(.6)
    return path.stat().st_size == size


def check_time_limit(folder):
    b = Bench(folder); j = job('slow', ('beat', '{job}/beat.txt'), timeout_min=3 / 60); t = time.monotonic(); code, text = b.run(j); used = time.monotonic() - t; beat = folder / 'outputs/lab-jobs/slow/beat.txt'
    assert code == 124 and used < 20 and beat.stat().st_size > 0 and quiet(beat), (code, used, text)
    assert '時限' in parse_bug_report(b.folder / 'lab-reports' / b.reports('BUG.md')[0])['最後 30 行日誌'] and json.loads((folder / 'outputs/lab-jobs/slow/job.json').read_text(encoding='utf-8'))['status'] == 'timeout'
    return f'stopped after {used:.1f} s with the program it had started'


def check_disk(folder):
    b = Bench(folder); j = job('disk', ('beat', '{job}/beat.txt'), disk_gb=5)
    with mock.patch.object(lab, 'free_gb', lambda p: 24.0):
        code, text = b.run(j, reserve=20)
    assert code == 2 and '需要 25 GB' in text and not (folder / 'outputs/lab-jobs').exists(), text
    beat = folder / 'outputs/lab-jobs/disk/beat.txt'
    with mock.patch.object(lab, 'free_gb', lambda p: 19.0 if beat.is_file() else 30.0):
        code, text = b.run(j, reserve=20)
    assert code == 125 and quiet(beat) and len(b.reports('BUG.md')) == 1, text
    made = folder / 'outputs/lab-jobs/fast/made'; j = job('fast', dict(args=['tools/fake.py', 'make', '{job}/made'], output='{job}/made')); after = job('next', ('say', 'x'), after=['fast'])
    with mock.patch.object(lab, 'free_gb', lambda p: 19.0 if made.is_dir() else 30.0):
        code, text = b.run(j, reserve=20, watch=600)        # the program ends before the watch looks even once
    assert code == 125 and '20 GB' in text and len(b.reports('BUG.md')) == 2 and json.loads((made.parent / 'job.json').read_text(encoding='utf-8'))['status'] == 'disk', (code, text)
    code, text = b.run(j, after, name='next'); assert code == 2 and 'fast' in text, text
    time_made = made.stat().st_mtime_ns; code, text = b.run(j); assert code == 0 and made.stat().st_mtime_ns == time_made and '步驟 1/1' not in text, text      # with space again: the finished program is not run again
    return 'needs its own space plus the reserve; stops when the reserve is touched, also just before a program ends'


def check_refuses(folder):
    b = Bench(folder); first, second = job('first', ('say', 'x')), job('second', ('say', 'x'), after=['first'])
    code, text = b.run(job('later', wait='某個決定')); assert code == 2 and '某個決定' in text, text
    code, text = b.run(job('held', ('say', 'x'), hold='先修某件事')); assert code == 2 and '先修某件事' in text and not (folder / 'outputs/lab-jobs/held').exists(), text  # commands kept, not started
    code, text = b.run(first, second, name='second'); assert code == 2 and 'first' in text, text
    code, _ = b.run(first, second, name='first'); again, text = b.run(first, second, name='second'); assert (code, again) == (0, 0), text
    data = folder / 'star.fits'; item = dict(star=dict(path=str(data), sha256=hashlib.sha256(b'right').hexdigest(), how='請複製')); j = job('needs', ('say', 'x'), needs=['star'])
    code, text = b.run(j, files=item); assert code == 2 and '缺少' in text and '請複製' in text, text
    data.write_bytes(b'wrong'); code, text = b.run(j, files=item); assert code == 2 and 'SHA-256' in text, text
    data.write_bytes(b'right'); code, text = b.run(j, files=item); assert code == 0, text
    code, text = b.run(job('v1', ('say', '{acceptance_run}'))); assert code == 2 and 'acceptance_run' in text, text
    code, text = b.run(first, name='typo'); assert code == 2 and 'first' in text, text
    half = job('half', ('fail-once', '{job}/flag')); assert b.run(half)[0] == 1
    b.version = dict(b.version, commit='b' * 40); code, text = b.run(half); assert code == 2 and '--restart' in text, text
    code, text = b.run(half, restart=True); assert code == 1 and (folder / 'outputs/lab-jobs/half.previous-1').is_dir(), text  # a new folder: fails once again
    held = lab.Lock(folder / 'outputs/lab-jobs/one-at-a-time.lock'); code, text = b.run(half); held.file.close(); assert code == 2 and '一次只跑一個' in text, text
    code, text = b.run(half); assert code == 0, text
    return 'each with its reason, exit 2, nothing run'


def check_versions(folder):
    b = Bench(folder); smoke, data, after = job('smoke', ('say', 'x')), job('data', ('say', 'x'), after=['smoke']), job('next', ('say', 'x'), after=['data']); call = lambda name, **o: b.run(smoke, data, after, name=name, first='smoke', **o)  # noqa: E731
    assert call('smoke')[0] == 0 and call('data')[0] == 0
    b.version = dict(b.version, commit='b' * 40)
    code, text = call('smoke'); assert code == 2 and 'aaaaaaa' in text and '--restart' in text, text
    code, text = call('next'); assert code == 2 and 'smoke' in text and 'bbbbbbb' in text and not (folder / 'outputs/lab-jobs/next').exists(), text
    assert call('smoke', restart=True)[0] == 0
    code, text = call('next'); record = json.loads((folder / 'outputs/lab-jobs/next/job.json').read_text(encoding='utf-8')); assert code == 0 and 'data' in text and 'aaaaaaa' in text and record['attempts'][0]['after'] == {'data': 'a' * 40}, (text, record)
    code, text = call('data'); assert code == 2 and '--restart' in text, text
    return 'exit 2 for a pass of another version; older outputs of other jobs are printed and recorded'


class Released(Bench):
    """A bench inside a git repository, with one job on sealed seeds."""
    RULE = dict(record='tools/lab/releases/final.json', seeds=[901], conditions=dict(worlds='development worlds', phone='phone test'), choices=dict(noise=['clean', 'noisy']), result='made/verdict.json')

    def __init__(self, folder):
        super().__init__(folder / 'Simulation'); self.repo = folder; self.git('init', '-q'); (folder / '.gitignore').write_text('/Simulation/outputs/\n/Simulation/lab-reports/\n'); self.job = job('final', dict(args=['tools/fake.py', 'score', '{job}/made'], output='{job}/made'), ('fail-once', '{job}/flag-{choice_noise}'), release=self.RULE); self.github = folder.with_name(folder.name + '-github.git'); self.git('init', '-q', '--bare', str(self.github)); self.git('remote', 'add', 'origin', str(self.github)); self.commit()

    def git(self, *a):
        return subprocess.run(['git', '-C', str(self.repo), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', '-c', 'core.autocrlf=false', '-c', 'commit.gpgsign=false', *a], check=True, capture_output=True, text=True, encoding='utf-8').stdout.strip()

    def commit(self, **files):
        for name, text in files.items():
            path = self.folder / name.replace('__', '/').replace('_dot_', '.').replace('_dash_', '-'); path.parent.mkdir(parents=True, exist_ok=True); path.write_text(text, encoding='utf-8')
        self.git('add', '-A'); self.git('commit', '-q', '--allow-empty', '-m', 'x'); self.version = dict(self.version, commit=self.git('rev-parse', 'HEAD')); return self.version['commit']

    def release(self, final, **changes):
        """Commit a record; returns the commit that holds it."""
        record = dict(schema='bastion.release/1', job='final', commit=final, date='2027-01-02', conditions={k: dict(met=True, evidence='lab-reports/x', commit=final) for k in self.RULE['conditions']}, choices=dict(noise='clean'), earlier_runs=[]); record.update(changes)
        return self.commit(**{'tools__lab__releases__final_dot_json': json.dumps(record)})

    def call(self, **options):
        return self.run(self.job, **options)

    def runs(self):
        path = self.folder / 'outputs/lab-jobs/final.runs.json'; return json.loads(path.read_text(encoding='utf-8'))['runs'] if path.is_file() else []


    def pushed(self):
        """What the lab branch on "GitHub" says."""
        r = subprocess.run(['git', '-C', str(self.github), 'show', 'lab/sealed-runs:lab-reports/sealed/final.runs.json'], capture_output=True, text=True, encoding='utf-8'); return json.loads(r.stdout)['runs'] if r.returncode == 0 else []


def check_release(folder):
    b = Released(folder); final = b.version['commit']; nothing = lambda: not (b.folder / 'outputs/lab-jobs/final').exists() and not b.runs()  # noqa: E731
    code, text = b.call(); assert code == 2 and 'final.json' in text and '放行' in text and nothing(), text
    good = dict(met=True, evidence='x', commit=final)
    for name, changes, word in (('an unmet condition', dict(conditions=dict(worlds=good, phone=dict(good, met=False))), 'phone test'), ('no evidence', dict(conditions=dict(worlds=good, phone=dict(good, evidence=' '))), 'phone test'), ('evidence without its commit', dict(conditions=dict(worlds=good, phone=dict(good, commit=None))), 'phone test'), ('evidence of a later or strange commit', dict(conditions=dict(worlds=good, phone=dict(good, commit='e' * 40))), 'e' * 7), ('a missing condition', dict(conditions=dict(worlds=good)), 'phone test'),
                                ('an open choice', dict(choices={}), 'noise'), ('an unknown choice', dict(choices=dict(noise='loud')), 'noise'), ('no date', dict(date=''), 'date'), ('another job', dict(job='other'), 'other'), ('a short commit', dict(commit=final[:7]), 'commit'), ('an unknown commit', dict(commit='c' * 40), 'c' * 7)):
        b.release(final, **changes); code, text = b.call(); assert code == 2 and word in text and nothing(), (name, text)
    b.release(final); b.commit(tools__m4_dot_py='changed'); code, text = b.call(); assert code == 2 and 'm4.py' in text and final[:7] in text and nothing(), text
    side = b.git('rev-parse', 'HEAD'); b.git('checkout', '-q', '-b', 'other', final); b.release(side); code, text = b.call(); assert code == 2 and side[:7] in text and nothing(), text      # the released commit is not part of this version
    b.git('checkout', '-q', '-'); b.release(side); b.version['dirty'] = True; code, text = b.call(); assert code == 2 and '未提交' in text and nothing(), text
    b.version['dirty'] = False; b.commit(手冊_dot_md='docs may change after the release'); code, text = b.call(dry_run=True); assert code == 0 and 'flag-clean' in text and nothing(), text
    assert not b.pushed(); code, text = b.call(); assert code == 1 and b.runs()[0]['released_commit'] == side, text      # it did start; fail-once
    # the image programs
    from tools import release
    from tools.score_m1_sensor import seed_of
    book = dict(schema=lab.SCHEMA, jobs=[b.job, dict(b.job, name='other', release=dict(b.RULE, record='tools/lab/releases/other.json', seeds=[902]))]); (b.folder / 'tools/lab/lab-jobs.json').write_text(json.dumps(book), encoding='utf-8'); record = b.folder / Released.RULE['record']; world = b.folder / 'outputs/world'; world.mkdir()

    def opens(seed, *given, passed_on=None):
        (world / 'scenario.json').write_text(json.dumps(dict(seed=seed)), encoding='utf-8')
        with mock.patch.object(release, 'ROOT', b.folder), mock.patch.object(release, 'git_state', lambda root: b.version), mock.patch('tools.score_m1_sensor.FORBIDDEN_SEEDS', {901, 902}), mock.patch.dict(os.environ, {release.PASSED_ON: str(passed_on)} if passed_on else {}):
            try:
                return seed_of(world, *given) == seed
            except SystemExit as error:
                return str(error)
    assert opens(1) is True and opens(901, record) is True, opens(901, record)
    assert all(isinstance(opens(*x), str) for x in ((901,), (902, record), (901, b.folder / 'other.json'))), 'a sealed seed was opened'
    assert opens(901, passed_on=record) is True and isinstance(opens(902, passed_on=record), str), 'a program started by an opened one checks the same record again'
    away = b.github.with_name('gone.git'); b.github.rename(away); assert opens(901, record) is True, 'on stage there may be no network'
    away.rename(b.github); again = b.commit(tools__m4_dot_py='changed again'); assert 'm4.py' in opens(901, record) and 'm4.py' in opens(901, passed_on=record)
    b.release(again); assert 'run_lab_job.py final' in opens(901, record), 'released, but no job has started with it: a program of its own would leave no trace'
    entrances(b.folder); evidence(folder / 'evidence')
    from tools.score_m1_sensor import FORBIDDEN_SEEDS
    sealed = {s for j in lab.read_jobs(lab.JOBS)['jobs'] for s in j.get('release', {}).get('seeds', [])}; assert sealed == FORBIDDEN_SEEDS == {101, 102, 103, 301, 302, 303}, (sealed, FORBIDDEN_SEEDS)
    return 'exit 2 and nothing made; only the record and .md files may differ from the released commit'


def phone_session(commit, app, counts=True, behind=False, **changes):
    """session.json as phone_session.py wrote it for the practice phone, as if it were an S24+ of this version whose cable was pulled."""
    x = json.loads((ROOT / 'docs/validation/phone-redmi-practice.json').read_text(encoding='utf-8'))['session']; items = x['items']; items['cable'] = dict(items['junk'], problem=None, noticed_s=1.2, works_again=True); x['counts_for_acceptance'] = counts; x['phone'].update(app=f'協定 3，{app}', app_behind=behind)
    for name, item in items.items():
        item['program'].update(commit=commit); item.update(changes.get(name, {}))
    return x


def evidence(folder):
    """The evidence must belong to the released methods; the acceptance result is read, not believed."""
    from tools import release, run_image_chain
    folder.mkdir(); b = Released(folder); session = 'tools__lab__releases__phone_dash_session_dot_json'; rule = dict(b.RULE, checks=dict(worlds='methods', phone='phone-session'), result_of='first'); b.job = dict(b.job, release=rule)
    first = b.commit(od__m4_dot_py='1', adapter__sensor_scene_dot_py='1'); found = lambda commit, runs=None: list(release.problems('final', rule, b.folder, b.version)) + list(release.result_problems(rule, release.read(b.folder / rule['record']), folder, runs or []))  # noqa: E731
    phone = lambda commit=first, app=first[:7], **changes: json.dumps(phone_session(commit, app, **changes))  # noqa: E731
    accepted = [dict(run='1', released_commit=first, result=dict(met=True, ideal_met=False))]
    say = lambda final, scored=first, spots=first, **more: dict(worlds=dict(met=True, evidence='x', commit=scored, spots_commit=spots, **more), phone=dict(met=True, evidence='x', commit=first))  # noqa: E731
    b.commit(**{session: phone()}); b.release(first, conditions=say(first)); assert not found(first, accepted), found(first, accepted)      # ideal_met false does not block
    for runs, word in (([], 'first'), ([dict(accepted[0], result=None)], 'first'), ([dict(accepted[0], result=dict(met=False))], 'first'), ([*accepted, dict(accepted[0], run='2', result=dict(met=False))], 'first')):
        assert any(word in x for x in found(first, runs)), runs
    for text in (phone(counts=False), phone(cable=dict(ok=False)), phone(commit='f' * 40), '{}', phone(long=dict(temperature_max=None)), phone(long=dict(speed=None), same=dict(speed=None)), phone(junk=dict(program=dict(commit=first, dirty=True, tag=None))), phone(behind=True), phone(app='unknown')):
        b.commit(**{session: text}); assert any('phone-session.json' in x for x in found(first, accepted)), text
    b.commit(**{session: phone()}); spots = b.commit(adapter__sensor_scene_dot_py='2'); b.release(spots, conditions=say(spots)); assert any('sensor_scene.py' in x for x in found(spots, accepted)), 'spots of other image programs'
    b.release(spots, conditions=say(spots, spots_reason='only the refusal of seeds changed')); assert not [x for x in found(spots, accepted) if 'spots' in x or 'worlds' in x], found(spots, accepted)
    b.commit(**{session: phone(same=dict(speed=None))}); assert not found(first, accepted) or all('phone-session' not in x for x in found(first, accepted)), 'the times of the long run are enough'
    b.commit(**{session: phone()}); core = b.commit(phone__App_dot_java='2'); b.release(core, conditions=say(core, spots_reason='x')); assert any('App.java' in x for x in found(core, accepted)), 'the app changed after the test'
    second = b.commit(od__m4_dot_py='2'); b.release(second, conditions=say(second, spots_reason='x')); told = found(second, accepted); assert any('m4.py' in x and 'worlds' in x for x in told) and any('m4.py' in x and 'first' in x for x in told), told      # scored, and accepted, with another M4
    covered = lambda files, kind: all(any(f'Simulation/{f}' == x or f'Simulation/{f}'.startswith(x + '/') for x in kind) for f in files)  # noqa: E731
    assert covered(run_image_chain.SOURCES, release.SPOT_FILES) and covered(run_image_chain.RESULT_SOURCES, release.SCORE_FILES) and covered(['contracts/od-scoring-default.json', 'od/cpp'], release.SCORE_FILES) and all((ROOT.parent / x).exists() for x in (*release.SPOT_FILES, *release.SCORE_FILES)), 'a program that decides a result is not compared'


def entrances(folder):
    """Every program that makes, scores or shows a world refuses a sealed seed first. No world can come of this, also when a check is missing: the specification
    does not exist, and the other programs get empty files."""
    world = folder / 'outputs/sealed'; (world / 'measurements/ideal').mkdir(parents=True); (world / 'native').mkdir(); (world / 'scenario.json').write_text('{"seed": 301}', encoding='utf-8'); (world / 'native/trajectory.bin').write_bytes(b''); files = ['--scenario', world / 'scenario.json', '--trajectory', world / 'native/trajectory.bin']
    calls = [('build_designed_world.py', '--seed', '101', '--spec', folder / 'no-such-spec.json', '--allow-dirty', '--output', folder / 'new'), ('run_od.py', '--measurements', world / 'measurements/ideal', *files, '--output', folder / 'new'), ('score_od.py', '--run', folder / 'none', '--truth', world / 'measurements/ideal', *files), ('run_stage.py', '--world', world, '--output-root', folder / 'new')]
    for program, *args in calls:
        for extra in ([], ['--release', str(folder / 'none.json')]):
            r = subprocess.run([sys.executable, '-X', 'utf8', '-B', str(ROOT / 'tools' / program), *map(str, args), *extra], capture_output=True, text=True, encoding='utf-8', timeout=60); text = r.stdout + r.stderr
            assert r.returncode and ('is sealed' in text or 'not the release record' in text) and not (folder / 'new').exists(), (program, extra, text[-300:])


def check_attempts(folder):
    b = Released(folder); first = b.version['commit']; b.release(first); code, text = b.call(); assert code == 1, text
    code, text = b.call(); runs = b.runs(); assert code == 0 and len(runs) == 1 and [x['exit_code'] for x in runs[0]['attempts']] == [1, 0] and '步驟 2' in runs[0]['attempts'][0]['reason'] and runs[0]['scores_seen'] and runs[0]['result'] == dict(met=False) and runs[0]['seeds'] == [901], (runs, text)
    back = [json.loads((b.folder / 'lab-reports' / x).read_text(encoding='utf-8'))['runs'] for x in sorted(b.reports('runs.json'), key=len)]; assert len(back) == 2 and back[-1] == runs, back
    code, text = b.call(restart=True); assert code == 2 and 'earlier_runs' in text and (folder / 'Simulation/outputs/lab-jobs/final/job.json').is_file() and len(b.runs()) == 1, text
    told = dict(run=runs[0]['run'], reason='M4 was wrong'); second = b.commit(tools__m4_dot_py='other method')
    for name, earlier, word in (('silent', [], 'earlier_runs'), ('no reason', [dict(told, reason='')], 'reason'), ('another run', [dict(told, run='2020-01-01T00:00:00+00:00')], 'earlier_runs'), ('scores were seen', [told], 'user_decision')):
        b.release(second, earlier_runs=earlier); code, text = b.call(restart=True); assert code == 2 and word in text and len(b.runs()) == 1 and not list((b.folder / 'outputs/lab-jobs').glob('final.previous-*')), (name, text)
    b.release(second, earlier_runs=[dict(told, user_decision='2027-01-03: once more')]); code, text = b.call(restart=True); runs = b.runs()
    assert code == 1 and len(runs) == 2 and [x['released_commit'] for x in runs] == [first, second] and '第 2 次' in text and (b.folder / 'outputs/lab-jobs/final.previous-1').is_dir(), (runs, text)
    path = b.folder / 'outputs/lab-jobs/final/job.json'; path.write_text(json.dumps(dict(json.loads(path.read_text(encoding='utf-8')), status='running')), encoding='utf-8')      # as after a power cut
    b.run(b.job, job('next', ('say', 'x')), name='next'); assert '被結束' in b.runs()[1]['attempts'][-1]['reason'], b.runs()
    kept = b.folder / 'outputs/lab-jobs/final.runs.json'; (b.folder / 'outputs/lab-jobs/final').rename(b.folder / 'outputs/lab-jobs/moved'); code, text = b.call(); assert code == 2 and 'earlier_runs' in text and len(b.runs()) == 2, text      # moving the folder away hides nothing
    kept.write_text('', encoding='utf-8'); code, text = b.call(); assert code == 2 and 'final.runs.json' in text, text
    remote_record(folder / 'two')
    for passed in (False, True):
        restarted(folder / f'restart-{passed}', passed)
    return'a list of its own, on GitHub before the first step and brought back each time; a second run needs a reason, and after seen scores the decision of the user'


def restarted(folder, passed):
    """A run started with --restart gets nothing from the folder of the run before: not its result, not that its scores were seen."""
    from tools import release
    folder.mkdir(); b = Released(folder); final = b.version['commit']; b.release(final); code, text = b.call()
    if passed:
        code, text = b.call()
    assert code == (0 if passed else 1), text
    (b.folder / 'outputs/lab-jobs/final/made/verdict.json').write_text('{"met": true}', encoding='utf-8'); first = b.runs()[0]
    b.release(final, earlier_runs=[dict(run=first['run'], reason='x')]); time.sleep(1.1); told = []      # a run is named by the second it started in
    def fails(*_):      # before it made anything
        told.append(b.pushed()[-1]); return lab.FAILED, 'injected'
    with mock.patch.object(lab.Runner, 'step', fails):
        code, text = b.call(restart=True)
    runs = b.pushed(); assert code == 1 and len(runs) == 2 and (b.folder / 'outputs/lab-jobs/final.previous-1').is_dir(), (runs, text)
    for run in (told[0], runs[-1]):     # as announced, which is what stays when it is cut off, and as ended
        assert run['run'] != first['run'] and run['result'] is None and not run['scores_seen'], run
    assert list(release.result_problems(dict(result_of='final'), dict(commit=final), b.repo, runs)), 'a run without a result counts as accepted'


def remote_record(folder):
    """The start of every attempt is on GitHub before the first step; without that nothing starts, and another folder or a lost list hides nothing."""
    folder.mkdir(); b = Released(folder); final = b.version['commit']; b.release(final); made = b.folder / 'outputs/lab-jobs/final'; away = b.github.with_name('gone.git'); b.github.rename(away)
    code, text = b.call(); assert code == 2 and 'GitHub' in text and not made.exists() and not b.runs(), text
    away.rename(b.github); seen = []; real = lab.Runner.step
    with mock.patch.object(lab.Runner, 'step', lambda self, *a: (seen.append(b.pushed()), real(self, *a))[1]):
        code, text = b.call(); assert code == 1 and len(seen[0]) == 1 and seen[0][0]['attempts'][0]['exit_code'] is None, (seen, text)
    assert b.pushed() == b.runs() and b.pushed()[0]['attempts'][0]['exit_code'] == 1, b.pushed()
    hook = b.github / 'hooks/pre-receive'; hook.write_text('#!/bin/sh\nexit 1\n'); hook.chmod(0o755); before = b.runs(); code, text = b.call(); assert code == 2 and 'GitHub' in text and b.runs() == before and '步驟' not in text, text      # readable, but a push is refused
    hook.unlink(); (made.parent / 'final.runs.json').unlink(); code, text = b.call(); assert code == 0 and [x['exit_code'] for x in b.runs()[0]['attempts']] == [1, 0] and b.pushed() == b.runs(), (b.runs(), text)      # the list is restored from GitHub
    made.parent.rename(b.folder / 'outputs/elsewhere'); code, text = b.call(); assert code == 2 and 'earlier_runs' in text and before[0]['run'] in text, text      # as in another folder or on another computer
    # the computer went off during that run: nobody knows whether its scores were seen
    cut = [dict(before[0], scores_seen=False, attempts=[dict(before[0]['attempts'][0], exit_code=None, reason=None)])]; other = dict(commit='9' * 40, earlier_runs=[dict(run=before[0]['run'], reason='x')]); from tools import release
    assert any('user_decision' in x for x in release.earlier_problems(b.RULE, other, cut)) and not list(release.earlier_problems(b.RULE, other, [dict(cut[0], attempts=before[0]['attempts'])]))
    # seen scores, the same methods, but another choice
    told = dict(run=before[0]['run'], reason='x'); b.release(final, earlier_runs=[told], choices=dict(noise='noisy')); code, text = b.call(); assert code == 2 and 'user_decision' in text, text
    b.release(final, earlier_runs=[told]); (b.folder / 'outputs/lab-jobs').mkdir(); moved = dict(commit_after='d' * 40); real_step = lab.Runner.step

    def switch(self, *a):      # someone changes the version while the first step runs
        b.commit_after = moved['commit_after']; return real_step(self, *a)
    with mock.patch.object(lab.Runner, 'step', switch):
        code, text = b.call(); assert code == 1 and 'd' * 7 in text and '步驟 2/2：' not in text, text
    b.commit_after = None
    # a killed job whose list is gone or broken does not stop other jobs
    path = b.folder / 'outputs/lab-jobs/final/job.json'; kept = b.folder / 'outputs/lab-jobs/final.runs.json'; b.github.rename(away)
    for harm in (kept.unlink, lambda: kept.write_text('', encoding='utf-8')):
        harm(); path.write_text(json.dumps(dict(json.loads(path.read_text(encoding='utf-8')), status='running')), encoding='utf-8'); code, text = b.run(b.job, job('next', ('say', 'x')), name='next', restart=True); assert code == 0, text
    # a list or folder of one's own is no way around the record
    text = io.StringIO()
    with redirect_stderr(text), redirect_stdout(text):
        codes = [lab.main(['acceptance-worlds', '--dry-run', option, str(folder / 'x')]) for option in ('--outputs', '--reports')]
        own = folder / 'own.json'; own.write_text(json.dumps(dict(schema=lab.SCHEMA, first=None, reserve_gb=0, files={}, jobs=[job('acceptance-worlds', ('say', 'x'))])), encoding='utf-8'); codes.append(lab.main(['acceptance-worlds', '--dry-run', '--jobs', str(own)]))
    assert codes == [2, 2, 2] and all(x in text.getvalue() for x in ('--outputs', '--reports', '--jobs')), text.getvalue()


def check_table(folder):
    from tools import acceptance_table as table
    config = json.loads(table.CONFIG.read_text(encoding='utf-8')); rates = dict.fromkeys(config['limits'], .9); base = dict(eligible=65, found=65, found_rate=1.0, pair_precision=.99, orbit_pass=.9, parameter_pass=rates, pairs=dict(eligible=dict(total=300, missed=4)), error_median=dict(pos_err_m=9.5), limits=config['limits'], targets=config['targets'], limits_status=config['status'], provenance=dict(commit='a' * 40, dirty=False))

    def put(path, value):
        path = folder / path; path.parent.mkdir(parents=True, exist_ok=True); path.write_text(json.dumps(value), encoding='utf-8')

    def score(path, **changes):
        x = dict(base, **changes); t = x['targets']; x['targets_met'] = dict({k: x[k] is not None and x[k] >= t[k] for k in ('eligible', 'found_rate', 'pair_precision', 'orbit_pass')}, parameter_pass=all(v >= t['parameter_pass'] for v in x['parameter_pass'].values())); put(path, x)

    def fresh():
        for s in (101, 102):
            put(f'world-{s}/scenario.json', dict(seed=s)); put(f'images-{s}/chain.json', dict(settings=dict(sensors=dict(clean={}), aperture_m=.0133, frame_plan=dict(every=1, coverage='events', window_s=[0, 7200], observers=None)))); score(f'images-{s}/clean/od/score.json')
            for n in (42, 43):
                score(f'ideal-{s}-{n}/score.json')
    number = iter(range(99))

    def run():
        out = folder / f'table-{next(number)}'; text = io.StringIO()
        with redirect_stdout(text), redirect_stderr(text), mock.patch.object(table, 'git_state', lambda root: dict(commit='a' * 40, dirty=False, tag=None)):
            code = table.main(['--job', str(folder), '--seeds', '101', '102', '--output', str(out)])
        return code, (json.loads((out / 'acceptance.json').read_text(encoding='utf-8')), (out / 'acceptance.md').read_text(encoding='utf-8')) if code == 0 else text.getvalue()
    fresh(); code, x = run(); assert code == 0 and x[0]['met'] is x[0]['ideal_met'] is True and '65/65' in x[1] and '漏配' in x[1] and '9.5' in x[1], x
    for key, value in (('found_rate', .98), ('pair_precision', .94), ('pair_precision', None), ('orbit_pass', .84), ('eligible', 49), ('parameter_pass', dict(rates, sma_err_m=.84))):
        fresh(); score('images-102/clean/od/score.json', **{key: value}); code, x = run(); assert code == 0 and x[0]['met'] is False and x[0]['ideal_met'] and x[0]['worlds']['101']['met'] and '沒達標' in x[1], (key, x)      # one world is enough
    fresh(); score('ideal-101-43/score.json', found_rate=.5); code, x = run(); assert code == 0 and x[0]['met'] and x[0]['ideal_met'] is False, x      # 08 section 4 is judged apart
    fresh(); score('images-101/clean/od/score.json', targets=dict(config['targets'], orbit_pass=.5)); code, x = run(); assert code == 1 and 'images-101' in x, x
    for path, value in (('world-102/scenario.json', dict(seed=1)), ('images-102/chain.json', dict(settings=dict(sensors=dict(noisy={}), frame_plan=dict(every=1, coverage='events', window_s=[0, 7200], observers=None)))),
                        ('images-102/chain.json', dict(settings=dict(sensors=dict(clean={}), frame_plan=dict(every=10, coverage='events', window_s=[0, 7200], observers=None))))):
        fresh(); put(path, value); code, x = run(); assert code == 1 and '102' in x, x
    fresh(); (folder / 'images-102/clean/od/score.json').unlink(); code, x = run(); assert code == 1 and 'images-102' in x, x
    for value in (dict(commit='b' * 40, dirty=False), dict(commit='a' * 40, dirty=True)):
        fresh(); score('images-101/clean/od/score.json', provenance=value); code, x = run(); assert code == 1 and 'images-101' in x, x      # scored with other programs
    return 'one world or one row below its limit is not met; incomplete or other results are refused'


def check_show_seed(folder):
    """301 when it meets the conditions and has 50 eligible objects; a spare only when it does not; a program that breaks changes nothing."""
    from tools import build_show_world as show
    book = {301: True, 302: True, 303: True}; made = []

    def program(name, *args):
        if name == 'verify_designed_world.py':
            return 0
        seed, out = int(args[args.index('--seed') + 1]), Path(args[args.index('--output') + 1]); made.append(seed); x = book[seed]
        if x is None:
            return 1
        out.mkdir(parents=True); (out / 'designed-world.json').write_text(json.dumps(dict(status='passed' if x else 'failed', seed=seed, conditions=dict(eligible_count=dict(actual=x if x is not True else 65)))), encoding='utf-8')
        return 0 if x else 1
    for n, (values, want, order) in enumerate((((True, None, None), 301, [301]), ((False, True, None), 302, [301, 302]), ((49, True, None), 302, [301, 302]), ((False, False, True), 303, [301, 302, 303]), ((None, True, True), None, [301]), ((False, False, False), None, [301, 302, 303]))):
        book.update(zip((301, 302, 303), values)); made.clear(); out = folder / f'{n}'; text = io.StringIO()
        with mock.patch.object(show, 'program', program), redirect_stdout(text), redirect_stderr(text):
            code = show.main(['--seeds', '301', '302', '303', '--output', str(out), '--release', 'x'])
        chosen = json.loads((out / 'world/designed-world.json').read_text(encoding='utf-8'))['seed'] if (out / 'world').is_dir() else None; assert (code == 0, chosen, made) == (want is not None, want, order), (values, code, chosen, made, text.getvalue())
    rule = next(j['release'] for j in lab.read_jobs(lab.JOBS)['jobs'] if j['name'] == 'show-world'); assert rule['choices'] == dict(noise=['clean', 'noisy'], every=['1', '2', '5', '10']), rule['choices']
    return 'spares in order, only for a world that misses the conditions; the choices of the user'


def until(true, process):
    """Wait for something, however slow the computer is; only a process that ended, or two minutes, give up."""
    end = time.monotonic() + 120
    while not true():
        assert process.poll() is None and time.monotonic() < end, process.communicate()[0]
        time.sleep(.05)


def check_interrupted(folder):
    b = Bench(folder); j = job('long', dict(args=[str(folder / 'tools/fake.py'), 'wait-once', '{job}/flag'])); book = dict(schema=lab.SCHEMA, first=None, reserve_gb=0, files={}, jobs=[j]); (folder / 'jobs.json').write_text(json.dumps(book), encoding='utf-8')
    command = [sys.executable, '-X', 'utf8', '-B', str(ROOT / 'tools/run_lab_job.py'), '--jobs', str(folder / 'jobs.json'), '--outputs', str(folder / 'outputs'), '--reports', str(folder / 'lab-reports')]
    cli = lambda *a: subprocess.run([*command, *a], capture_output=True, text=True, encoding='utf-8')  # noqa: E731
    process = subprocess.Popen([*command, '--allow-dirty', 'long'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8')
    try:
        until((folder / 'outputs/lab-jobs/long/flag').is_file, process)
        r = cli('--list'); assert '執行中' in r.stdout, r.stdout + r.stderr
        r = cli('--collect'); assert r.returncode == 0 and not b.reports(), 'a running job was collected'
    finally:
        process.kill(); process.communicate()
    r = cli('--list'); assert '中斷' in r.stdout and '執行中' not in r.stdout, r.stdout + r.stderr
    r = cli('--collect'); back = b.reports(); assert r.returncode == 0 and len(b.reports('BUG.md')) == 1 and any(x.endswith('-long/job.json') for x in back), r.stdout + r.stderr
    fields = parse_bug_report(b.folder / 'lab-reports' / b.reports('BUG.md')[0]); assert '被結束' in fields['第一個錯誤'], fields
    cli('--collect'); assert b.reports() == back, 'collected twice'
    r = cli('--allow-dirty', 'long'); record = json.loads((folder / 'outputs/lab-jobs/long/job.json').read_text(encoding='utf-8')); assert r.returncode == 0 and record['status'] == 'passed' and len(record['attempts']) == 2, r.stdout + r.stderr
    with mock.patch.object(lab.Runner, 'bring_back', side_effect=OSError('injected')):
        try:
            b.run(job('late', ('fail-once', '{job}/flag')))
        except OSError:
            pass
    assert len(b.reports('BUG.md')) == 2, 'no BUG.md when bringing files back fails'
    path = folder / 'outputs/lab-jobs/long/job.json'; path.write_text(json.dumps(dict(record, status='running')), encoding='utf-8'); before = path.read_bytes(), b.reports()
    options = ['--jobs', str(folder / 'jobs.json'), '--outputs', str(folder / 'outputs'), '--reports', str(folder / 'lab-reports')]
    with lab.Lock(folder / 'outputs/lab-jobs/one-at-a-time.lock'), mock.patch.object(lab.Runner, 'running', lambda self: None), redirect_stdout(io.StringIO()):      # a runner started just after --collect looked
        code = lab.main(['--collect', *options])
    assert code == 0 and (path.read_bytes(), b.reports()) == before, 'a job that had just started was recorded as interrupted'
    return 'told apart by the lock, also when a job starts at that moment; one BUG.md; the same command continues'


def check_menu(folder):
    if not WINDOWS:
        return None
    github = Lab(folder); jobs = dict(schema=lab.SCHEMA, first=None, reserve_gb=0, files={}, jobs=[job('good', dict(args=['tools/fake.py', 'make', '{job}/made'], output='{job}/made')), job('bad', ('fail-once', '{job}/flag')), job('later', wait='某個決定')])
    repo = github.clone('lab-pc', {'Simulation/tools/lab/lab-jobs.json': json.dumps(jobs), 'Simulation/tools/fake.py': FAKE}); wrapper = folder / 'call.ps1'
    wrapper.write_text("function global:Get-PSDrive { param($Name) return [pscustomobject]@{ Name = $Name; Free = 500GB } }\nfunction global:Read-Host($Prompt) { [Environment]::Exit(99) }\n"
                       "[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false\n$menu = $args[0]; $name = $args[1]\nif ($name -eq 'send') { & $menu -Send } else { & $menu -Job $name }\nexit $LASTEXITCODE\n", encoding='utf-8-sig')

    def call(name):
        r = subprocess.run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(wrapper), str(repo / 'Simulation/tools/lab/Lab-Menu.ps1'), name], env=github.env, cwd=folder, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=100)
        return r.returncode, r.stdout.decode('utf-8', 'replace')
    code, text = call('send'); assert code == 2 and not github.remote_branches(), text
    code, text = call('good'); assert code == 0 and '通過' in text and '請選擇' not in text, text
    code, text = call('bad'); assert code == 1 and 'injected failure' in text and len(list((repo / 'lab-reports').rglob('BUG.md'))) == 1, text
    code, text = call('nothing'); assert code == 2 and 'good、bad' in text, text
    code, text = call('later'); assert code == 2 and '某個決定' in text, text
    assert len(list((repo / 'lab-reports').rglob('BUG.md'))) == 1, 'a job that was not started has a BUG.md'
    path = repo / 'Simulation/outputs/lab-jobs/bad/job.json'; record = json.loads(path.read_text(encoding='utf-8')); path.write_text(json.dumps(dict(record, status='running')), encoding='utf-8')      # as after a power cut
    head = github.git(repo, 'rev-parse', 'HEAD'); code, text = call('send'); first = github.remote_branches(); assert code == 0 and len(first) == 1 and re.fullmatch(r'lab/\d{8}-jobs', first[0]), text
    names = github.git(github.bare, 'ls-tree', '-r', '--name-only', first[0], '--', 'lab-reports/').splitlines(); assert any(n.endswith('-good/made/result.json') for n in names) and any(n.endswith('BUG.md') for n in names) and not any(n.endswith('big.bin') for n in names), names
    states = [json.loads(github.git(github.bare, 'show', f'{first[0]}:{n}'))['status'] for n in names if '-bad' in n and n.endswith('job.json')]; assert sorted(states) == ['failed', 'interrupted'], (states, text)
    assert github.git(repo, 'rev-parse', 'HEAD') == head and not github.git(repo, 'status', '--porcelain', '--', '.', ':(exclude)lab-reports'), 'sending must not change the program version or its files'
    code, text = call('send'); assert code == 0 and len(github.remote_branches()) == 2, text
    github.git(repo, 'remote', 'set-url', 'origin', str(folder / 'gone.git')); code, text = call('send'); assert code == 1 and '沒有推送' in text, text
    return f'exit codes 0/1/2 reach the caller; {first[0]} holds {len(names)} files; no question asked'


CHECKS = [check_list, check_passes, check_fails, check_time_limit, check_disk, check_refuses, check_versions, check_release, check_attempts, check_table, check_show_seed, check_interrupted, check_menu]


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0]); ap.add_argument('--only', default='', help='comma-separated check names'); only = set(filter(None, ap.parse_args().only.split(','))); failed = []
    folder = Path(tempfile.mkdtemp(prefix='bastion-lab-jobs-'))
    try:
        for check in CHECKS:
            name = check.__name__.removeprefix('check_'); t = time.monotonic()
            if only and name not in only:
                continue
            (folder / name).mkdir()
            try:
                detail = check(folder / name); status = 'SKIP needs Windows PowerShell 5.1' if detail is None else f'PASS {detail}'
            except Exception as error:  # noqa: BLE001
                status = f'FAIL {type(error).__name__}: {error}'; failed.append(name)
            print(f'{name}: {status} ({time.monotonic() - t:.1f}s)', flush=True)
    finally:
        writable_rmtree(folder)
    print(f'FAIL verify_lab_jobs: {", ".join(failed)}' if failed else 'PASS verify_lab_jobs')
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
