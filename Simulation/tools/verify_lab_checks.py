"""tools/lab_checks.py, the stand-in for GitHub CI (pure tier; temporary git repositories and a made-up GitHub, under a minute).

The steps come from .github/workflows/repository-checks.yml itself; this fails when the workflow gets something the command cannot run."""
import contextlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import lab_checks, merge_pr  # noqa: E402

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')

WORKFLOW = """name: Repository checks
on:
  pull_request:
    branches: [main]
jobs:
  repository-policy:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - name: Range
        env:
          BASE_SHA: ${{ github.event.pull_request.base.sha || github.event.before }}
          HEAD_SHA: ${{ github.event.pull_request.head.sha || github.sha }}
        run: python -B range.py
  verify-pure:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: '%d.%d'
      - name: Install verification packages
        run: python -m pip install -r requirements.txt
      - name: Run pure-tier verification
        run: python -B Simulation/tools/verify_all.py --tier pure
      - name: C++ core and its build for the phone
        run: python -B Simulation/tools/verify_od_native.py --need-android
""" % sys.version_info[:2]
RANGE = """import os, subprocess, sys
base, head = os.environ['BASE_SHA'], os.environ['HEAD_SHA']
sys.exit(0 if 'change.txt' in subprocess.check_output(['git', 'diff', '--name-only', base, head], text=True).split() else 1)
"""
# enough of verify_all.py: a registry, --only and --report
VERIFY_ALL = """import argparse, json, pathlib, subprocess, sys
REGISTRY = [dict(name='plain', tier='pure', args=[]), dict(name='od_native', tier='pure', args=[]), dict(name='m1_native', tier='pure', args=[]),
            dict(name='stage', tier='pure', args=[]), dict(name='small_chain', tier='pure', args=[]), dict(name='big', tier='gmat', args=[])]
if __name__ == '__main__':
    p = argparse.ArgumentParser(); p.add_argument('--tier'); p.add_argument('--only'); p.add_argument('--report'); a = p.parse_args()
    names = a.only.split(',') if a.only else [e['name'] for e in REGISTRY if e['tier'] == a.tier]
    done = [dict(name=n, seconds=0.1, status='FAIL' if subprocess.run([sys.executable, '-B', str(pathlib.Path(__file__).with_name(f'verify_{n}.py'))]).returncode else 'PASS') for n in names]
    if a.report:
        pathlib.Path(a.report).write_text(json.dumps(dict(results=done)))
    sys.exit(any(r['status'] != 'PASS' for r in done))
"""
# a machine without a compiler, as the lab PC is
NEEDS_COMPILER = "import os, sys\nsys.exit(1 if os.environ.get('FAKE_NO_COMPILER') else 0)\n"
CPP = 'Simulation/od/cpp/m1.cpp'
STEP = 'C++ core and its build for the phone'


def git(folder, *args):
    return subprocess.run(['git', '-C', str(folder), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', *args], check=True, capture_output=True, text=True).stdout.strip()


def write(repo, files):
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding='utf-8', newline='\n')
    git(repo, 'add', '.'); git(repo, 'commit', '-qm', 'files')
    return git(repo, 'rev-parse', 'HEAD')


@contextlib.contextmanager
def repository(plain='print("fine")', requirements='# none\n', change=()):
    """(folder, main SHA, head SHA of a branch one commit ahead); origin is the folder itself."""
    with tempfile.TemporaryDirectory(prefix='verify_lab_checks_', ignore_cleanup_errors=True) as tmp:
        repo = Path(tmp) / 'repo'; repo.mkdir()
        git(repo, 'init', '-q', '-b', 'main')
        tools = {f'Simulation/tools/verify_{n}.py': text for n, text in (('all', VERIFY_ALL), ('plain', 'print(1)'), ('od_native', NEEDS_COMPILER),
                 ('m1_native', NEEDS_COMPILER), ('stage', 'print(1)'), ('small_chain', 'print(1)'))}
        main = write(repo, {'.github/workflows/repository-checks.yml': WORKFLOW, 'range.py': RANGE, 'requirements.txt': requirements, CPP: 'int a;\n',
                            'Simulation/od/native.py': '', **tools,
                            **{f'Simulation/tools/{n}': (ROOT / 'tools' / n).read_text(encoding='utf-8') for n in ('lab_checks.py', 'merge_pr.py')}, 'Simulation/tools/verify_plain.py': plain})
        git(repo, 'remote', 'add', 'origin', str(repo)); git(repo, 'switch', '-qc', 'work')
        head = write(repo, {'change.txt': 'x\n', **dict(change)})
        yield repo, main, head


def quietly(function, *args, **options):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        result = function(*args, **options)
    return result, out.getvalue()


def checks(repo, sha, part='all', compiler=True):
    env = {k: v for k, v in os.environ.items() if not k.startswith('ANDROID_NDK')}
    if not compiler:
        env['FAKE_NO_COMPILER'] = '1'
    with mock.patch.dict(os.environ, env, clear=True):
        return quietly(lab_checks.run_checks, repo, sha, 2, repo.parent / f'out-{part}', part=part)[0]


def github(reference, step='success', job='success'):
    """Answers of GitHub about the last push run of main that passed, on `reference`."""
    def call(*args):
        if '/jobs' in args[1]:
            return json.dumps(dict(jobs=[dict(name='verify-pure', conclusion=job, steps=[dict(name=STEP, conclusion=step)])]))
        assert 'branch=main&event=push&status=success' in args[1], args
        return json.dumps(dict(workflow_runs=[dict(id=7, head_sha=reference)] if reference else []))
    return call


def combined(repo, parts, call, **options):
    result, out = quietly(lab_checks.combine, repo, parts, call, **options)
    return result, {u['unit'].split(': ', 1)[1]: u['state'] for u in result['units']}, out


def two_parts(repo, head, **options):
    """As it is run: everything but the C++ checks where there is no compiler, the C++ checks where there is one."""
    return [checks(repo, head, 'no-cpp', compiler=False), checks(repo, head, 'cpp', **options)]


ANDROID = f'{STEP} (Android build)'
NEED_COMPILER = ['verify_od_native', 'verify_m1_native', 'verify_stage', 'verify_small_chain']


def check_steps_are_the_workflow():
    text = (ROOT.parent / '.github/workflows/repository-checks.yml').read_text(encoding='utf-8')
    steps = lab_checks.read_steps(text)
    assert len(steps) == len(re.findall(r'^\s+(?:- )?run:', text, re.M)) + 1, steps    # + setup-python
    assert [s['job'] for s in steps if s['job'] not in merge_pr.REQUIRED_CHECKS] == [] and {s['job'] for s in steps} == set(merge_pr.REQUIRED_CHECKS)
    commands = [s['run'] for s in steps if s.get('run')]
    for part in ('git diff --check', 'pip install -r Simulation/requirements-ci.txt', 'verify_all.py --tier pure', 'verify_od_native.py --need-android'):
        assert any(part in c for c in commands), part


def check_unknown_workflow_is_refused():
    """A step the command cannot run must stop it, never be left out."""
    last = '        run: python -B Simulation/tools/verify_od_native.py --need-android\n'
    for old, new in (('actions/checkout@v4\n      - name', 'some/other@v1\n      - name'),
                     (last, last + '        if: false\n'),
                     (last, '        run: |\n          python -B a.py\n          python -B b.py\n'),
                     (last, '        run: bash check.sh\n'),
                     ('github.event.before }}', 'github.event.after }}'),
                     ('  verify-pure:\n', '  verify-pure:\n    services: {}\n'),
                     ('  verify-pure:\n', '  verify-pure:\n    if: false\n')):
        assert old in WORKFLOW, old
        try:
            lab_checks.read_steps(WORKFLOW.replace(old, new))
        except lab_checks.Unsupported:
            continue
        raise AssertionError(f'accepted: {new}')


def check_two_machines_cover_everything():
    with repository() as (repo, main, head):
        lab, laptop = two_parts(repo, head)
        assert lab['passed'] and laptop['passed'] and lab['clean'] and lab['sha'] == head and lab['main'] == main, (lab, laptop)
        assert not any(u['unit'].endswith(('verify_od_native', 'verify_m1_native')) for u in lab['units']), lab['units']
        assert lab['python'] == '%d.%d.%d' % sys.version_info[:3] and lab['machine'] and lab['total_seconds'] > 0
        assert json.loads((repo.parent / 'out-no-cpp' / 'report.json').read_text(encoding='utf-8')) == lab
        result, units, out = combined(repo, [lab, laptop], github(main))
        assert result['state'] == 'success' and units.pop(ANDROID) == 'unchanged' and set(units.values()) == {'passed'}, (result, out)
        assert set(units) == {'Range', 'actions/setup-python@v5', 'Install verification packages', 'verify_plain', *NEED_COMPILER}, units
        assert result['reference'] == dict(commit=main, run=7) and main[:7] in out and 'run 7' in out, (result['reference'], out)


def check_a_missing_part_is_missing():
    with repository() as (repo, main, head):
        lab, laptop = two_parts(repo, head)
        # stage and small_chain pass without a compiler by using Python: that is not what GitHub tests
        result, units, _ = combined(repo, [lab], github(main))
        assert result['state'] == 'pending' and [units[n] for n in NEED_COMPILER] == ['missing'] * 4 and units['verify_plain'] == 'passed', units
        result, units, _ = combined(repo, [laptop], github(main))
        assert result['state'] == 'pending' and units['Range'] == units['verify_plain'] == 'missing', units    # "unchanged" is for Android only


def check_a_failure_anywhere_fails():
    with repository(plain='raise SystemExit(3)') as (repo, main, head):
        lab, laptop = two_parts(repo, head)
        everything = checks(repo, head)
        assert not lab['passed'] and laptop['passed'] and not everything['passed']
        for parts in ([lab, laptop], [laptop, lab]):
            result, units, _ = combined(repo, parts, github(main))
            assert result['state'] == 'failure' and units['verify_plain'] == 'failed', units
    for requirements in ('no-such-package-bastion==1.0\n', 'PyYAML==0.0.1\n'):
        with repository(requirements=requirements) as (repo, main, head):
            result, units, _ = combined(repo, two_parts(repo, head), github(main))
            assert result['state'] == 'failure' and units['Install verification packages'] == 'failed', units


def check_android_needs_unchanged_inputs():
    for path in (CPP, 'Simulation/od/cpp/CMakeLists.txt', 'Simulation/od/native.py', 'Simulation/tools/verify_od_native.py'):
        with repository(change={path: NEEDS_COMPILER + '# changed\n'}) as (repo, main, head):
            result, units, out = combined(repo, two_parts(repo, head), github(main))
            assert result['state'] == 'failure' and units[ANDROID] == 'failed' and path in out, (path, units, out)
    changed = WORKFLOW.replace('--need-android', '--need-android\n        env:\n          BASE_SHA: ${{ github.event.pull_request.base.sha || github.event.before }}')
    with repository(change={'.github/workflows/repository-checks.yml': changed}) as (repo, main, head):
        result, units, _ = combined(repo, two_parts(repo, head), github(main))
        assert result['state'] == 'failure' and units[ANDROID] == 'failed', units


def check_android_needs_a_real_pass_on_github():
    with repository() as (repo, main, head):
        parts = two_parts(repo, head)
        for call in (github(None), github(main, step='skipped'), github(main, job='skipped'), github(head)):    # head is not on main
            result, units, _ = combined(repo, parts, call)
            assert result['state'] == 'pending' and units[ANDROID] == 'missing' and result['reference'] is None, units


def check_parts_of_one_commit_only():
    with repository() as (repo, main, head):
        lab, laptop = two_parts(repo, head)
        for other in (dict(laptop, sha=main), dict(laptop, main=head), dict(laptop, clean=False)):
            try:
                combined(repo, [lab, other], github(main))
            except lab_checks.NotStarted:
                continue
            raise AssertionError(f'combined with {other["sha"]} {other["main"]} {other["clean"]}')


def check_refuses_to_start():
    with repository() as (repo, main, head):
        git(repo, 'switch', '-q', 'main'); write(repo, {'other.txt': 'y\n'})
        for sha, word in ((head, 'main'), ('f' * 40, 'f' * 40)):
            try:
                checks(repo, sha)
            except lab_checks.NotStarted as error:
                assert word in str(error), error
            else:
                raise AssertionError(f'started on {sha}')


def check_uncommitted_files_do_not_take_part():
    with repository() as (repo, _, head):
        (repo / 'Simulation/tools/verify_plain.py').write_text('raise SystemExit(1)', encoding='utf-8')
        report = checks(repo, head)
        assert report['passed'] and report['clean'], report


def check_line_endings_are_not_a_change_but_content_is():
    """On Windows a check may rewrite a tracked report with other line endings; new content must still be caught."""
    rewrite = "import pathlib\np = pathlib.Path('change.txt'); p.write_bytes(p.read_bytes().replace(b'\\n', b'\\r\\n'))"
    with repository(plain=rewrite) as (repo, main, head):
        report = checks(repo, head)
        assert report['passed'] and report['content_changed'] == [], report
    for change, name in (("open('change.txt', 'w').write('y\\n')", 'change.txt'), ("import os; os.remove('change.txt')", 'change.txt'), ("open('new.txt', 'w').write('y')", 'new.txt')):
        with repository(plain=change) as (repo, main, head):
            lab, laptop = two_parts(repo, head)
            assert not lab['passed'] and lab['content_changed'] == [name], (change, lab)
            result, units, out = combined(repo, [lab, laptop], github(main))
            assert result['state'] == 'failure' and name in out, (change, out)


def check_utf8_mode():
    with repository(plain='import sys; sys.exit(not sys.flags.utf8_mode)') as (repo, _, head):
        with mock.patch.dict(os.environ, {'PYTHONUTF8': '0'}):
            report = checks(repo, head)
        assert report['passed'], report


FLOW = '.github/workflows/repository-checks.yml'
REGISTERED = "dict(name='plain', tier='pure', args=[]), "
WEAKER = (  # the commit under test decides what runs, so anything less than main asks for has to show
    ({FLOW: WORKFLOW.replace('python -B Simulation/tools/verify_all.py --tier pure', 'python -c pass')}, 'Run pure-tier verification'),
    ({FLOW: WORKFLOW.replace('python -B Simulation/tools/verify_od_native.py --need-android', 'python -V')}, STEP),
    ({FLOW: WORKFLOW.replace('python -B range.py', 'python -c pass')}, 'Range'),
    ({'Simulation/tools/verify_all.py': VERIFY_ALL.replace(REGISTERED, '')}, 'verify_plain'),
    ({'Simulation/tools/verify_all.py': VERIFY_ALL.replace(REGISTERED, "dict(name='plain', tier='pure', args=['--quick']), ")}, 'verify_plain'),
    ({'Simulation/tools/verify_all.py': VERIFY_ALL.replace("'FAIL' if", "'PASS' if")}, 'verify_all.py'),
    ({'Simulation/tools/verify_all.py': VERIFY_ALL.replace("if __name__", "REGISTRY = REGISTRY[1:]\nif __name__")}, 'verify_all.py'),
    ({'Simulation/tools/verify_all.py': VERIFY_ALL.replace("if __name__", "REGISTRY = []\nif __name__")}, 'verify_all.py'),
    ({FLOW: WORKFLOW + '# edited\n'}, FLOW))


def check_less_than_main_is_never_success_on_its_own():
    for change, word in WEAKER:
        assert change.get(FLOW) != WORKFLOW and change.get('Simulation/tools/verify_all.py') != VERIFY_ALL, word
        with repository(change=change) as (repo, main, head):
            parts = two_parts(repo, head)
            result, _, out = combined(repo, parts, github(main))
            assert result['state'] != 'success' and any(word in d for d in result['differences']) and word in out, (word, result['state'], out)
            accepted, _, _ = combined(repo, parts, github(main), accept=True)
            assert accepted['accepted'] and (accepted['state'] == 'success' or accepted['state'] == result['state'] == 'failure'), (word, accepted)
    more = VERIFY_ALL.replace(REGISTERED, REGISTERED + "dict(name='extra', tier='pure', args=[]), ")
    with repository(change={'Simulation/tools/verify_all.py': more, 'Simulation/tools/verify_extra.py': 'print(1)'}) as (repo, main, head):
        result, units, out = combined(repo, two_parts(repo, head), github(main))
        assert result['state'] == 'success' and result['differences'] == [] and units['verify_extra'] == 'passed', out


def refused_to_combine(repo, parts, main, word):
    try:
        combined(repo, parts, github(main))
    except lab_checks.NotStarted as error:
        assert word in str(error), error
        return
    raise AssertionError(f'combined although {word}')


def check_the_tool_that_ran_is_the_tool_of_the_commit():
    with repository() as (repo, main, head):
        lab, laptop = two_parts(repo, head)
        refused_to_combine(repo, [lab, dict(laptop, tool=dict(laptop['tool'], **{'Simulation/tools/lab_checks.py': '0' * 64}))], main, 'lab_checks.py')
        refused_to_combine(repo, [lab, {k: v for k, v in laptop.items() if k != 'tool'}], main, 'lab_checks.py')
    with repository(change={'Simulation/tools/merge_pr.py': '# another version\n'}) as (repo, main, head):
        refused_to_combine(repo, two_parts(repo, head), main, 'merge_pr.py')


def check_main_is_the_current_main():
    with repository() as (repo, main, head):
        parts = two_parts(repo, head)
        refused_to_combine(repo, [dict(r, main='0' * 40) for r in parts], main, 'main')
        refused_to_combine(repo, [dict(r, main=head) for r in parts], main, 'main')      # an ancestor of the head, but not main
        git(repo, 'switch', '-q', 'main'); write(repo, {'other.txt': 'y\n'})
        refused_to_combine(repo, parts, main, 'main')                                   # main moved since the run


def check_nothing_of_the_workflow_is_ignored():
    for extra in ('env:\n  A: 1\n', 'defaults:\n  run:\n    shell: bash\n'):
        try:
            lab_checks.read_steps(WORKFLOW.replace('jobs:\n', extra + 'jobs:\n'))
        except lab_checks.Unsupported:
            continue
        raise AssertionError(f'accepted: {extra}')


def check_the_registry_is_read_not_run():
    source = "raise SystemExit('ran')\nREGISTRY: list = [dict(name='a', tier='pure', args=[]), dict(name='b', tier='gmat', args=[])]\n"
    assert lab_checks.pure_scripts(source) == ['a']


def check_the_shell_that_started_it_does_not_show():
    """PowerShell 7 hands its module path to 5.1, which then lacks Get-FileHash; NO_COLOR makes pwsh write no colour at all."""
    own = dict(PSModulePath='C:/of/powershell7/Modules', NO_COLOR='1', FORCE_COLOR='1', CLICOLOR='0', CLICOLOR_FORCE='1', PY_COLORS='1',
               PYTHON_COLORS='0', PYTHONPATH='C:/elsewhere', PYTHONHOME='')
    check = f"import os, sys; found = sorted({{k.upper() for k in os.environ}} & {{n.upper() for n in {list(own)}}}); print(found); sys.exit(bool(found))"
    with repository(plain=check) as (repo, _, head):
        with mock.patch.dict(os.environ, own):
            report = checks(repo, head)
        assert report['passed'], (report, (repo.parent / 'out-all' / '3-verify-pure.log').read_text(errors='replace'))


def check_android_inputs_of_the_real_repository():
    """The list is complete only while the C++ build reads nothing outside its folder."""
    cmake = (ROOT / 'od/cpp/CMakeLists.txt').read_text(encoding='utf-8')
    assert not re.search(r'\.\./|add_subdirectory|^\s*include\(', cmake, re.M), 'CMakeLists.txt reads files outside od/cpp: extend ANDROID_INPUTS'
    assert all((ROOT.parent / p).exists() for p in lab_checks.ANDROID_INPUTS), lab_checks.ANDROID_INPUTS


def check_published_status():
    result = dict(sha='a' * 40, main='b' * 40, units=[dict(unit='j: n', state='passed')] * 50 + [dict(unit='j: android', state='unchanged')],
                  reference=dict(commit='c' * 40, run=7), accepted=False, parts=[dict(machine='Windows AMD64, 28 logical processors', total_seconds=812.4)] * 2)
    for state in ('success', 'failure', 'pending'):
        calls = []
        quietly(lab_checks.publish, dict(result, state=state), call=lambda *a: calls.append(a) or '{}')
        (args,) = calls
        fields = dict(a.split('=', 1) for a in args if '=' in a)
        assert args[:3] == ('api', '--method', 'POST') and args[3] == f'repos/LJY-0702/BASTION/statuses/{"a" * 40}', args
        assert fields['context'] == 'lab-checks' == merge_pr.LAB_CHECKS and fields['context'] not in merge_pr.REQUIRED_CHECKS and fields['state'] == state, fields
        text = fields['description']
        assert set(fields) == {'context', 'state', 'description'} and len(text) <= 140 and 'main bbbbbbb' in text and 'ccccccc' in text and '50/51' in text and 'accepted' not in text, fields
    calls = []
    quietly(lab_checks.publish, dict(result, state='success', accepted=True), call=lambda *a: calls.append(a) or '{}')
    text = next(a for a in calls[0] if a.startswith('description=')).split('=', 1)[1]
    assert 'gate changes accepted' in text and 'ccccccc' in text and len(text) <= 140, text


def main():
    failed = []
    for name, check in [(n[6:], f) for n, f in globals().items() if n.startswith('check_')]:
        try:
            check(); print(f'PASS {name}')
        except Exception as error:
            failed.append(name); print(f'FAIL {name}: {type(error).__name__}: {error}')
    print(f'FAIL verify_lab_checks: {", ".join(failed)}' if failed else 'PASS verify_lab_checks')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
