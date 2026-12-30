"""Release of sealed seeds: the acceptance worlds (101-103) and the show worlds (301-303) are generated once, with final methods (07 section 3).

A job of tools/lab/lab-jobs.json with a `release` rule starts only with its committed record, tools/lab/releases/<job>.json:

    {"schema": "bastion.release/1", "job": "acceptance-worlds", "commit": "<40 characters: the final methods>", "date": "2027-01-05",
     "conditions": {"<name in the rule>": {"met": true, "evidence": "<where to see it>", "commit": "<40 characters: the version it was made with>"}, ...},
     "choices": {"<name in the rule>": "<one of its values>"},
     "earlier_runs": [{"run": "<its `run` in <job>.runs.json>", "reason": "<why once more>", "user_decision": "<date and words>"}]}

The commit of every evidence is part of the released one. The rule can ask for more (`checks`): `methods`: scored with the same M1 to M5 and scoring files
as the released ones, and `spots_commit`, the version that made the spots; when its image programs differ, `spots_reason` says why the spots are the same.
`phone-session`: releases/phone-session.json, the session.json of the phone test, counts for acceptance, has every item passed, holds the temperature and the times of the
events, and was made with the app and C++ core of the released version. `result_of`: the last run of
that job met its limits (read from its list of runs) with the same methods.

The version that runs must contain the released commit and differ from it only by such records, lab-reports/ and .md files. `earlier_runs` names every
earlier run; `user_decision` is needed when the scores of a run were seen and other methods or choices are to run on the same seeds (08 section 4).
The list of runs is also on GitHub, branch lab/sealed-runs: the start of an attempt is pushed before its first step. This guards against accidents and quiet
second tries, not against a person with write access.
The programs that make, show or score a world read the same record (--release) before they open a sealed seed, and so does every program they start. They also need a run of the job
with the released commit in the list on GitHub: a world cannot be made or scored past the list. Once seen, the list is known without a network.
"""
from datetime import date
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
from adapter.provenance import git_state  # noqa: E402

SCHEMA = 'bastion.release/1'
PHONE_ITEMS = ('same', 'junk', 'long', 'cable')      # issue #36
# Compared between versions. What M1 to M5 and the scoring make of the spots, and what decides the spots (run_image_chain.py: RESULT_SOURCES, SOURCES).
SCORE_FILES = ('Simulation/od', 'Simulation/blocks/trajectory_reader.py', 'Simulation/tools/run_od.py', 'Simulation/tools/score_od.py', 'Simulation/tools/score_image_chain.py', 'Simulation/contracts/od-scoring-default.json')
SPOT_FILES = ('Simulation/tools/run_image_chain.py', 'Simulation/od/m1.py', 'Simulation/od/star_removal.py', 'Simulation/od/detections.py', 'Simulation/adapter/sensor_model.py', 'Simulation/adapter/sensor_scene.py',
              'Simulation/tools/image_spots.py', 'Simulation/tools/score_m1_sensor.py', 'Simulation/blocks/ideal_geometry.py', 'Simulation/blocks/trajectory_reader.py', 'Simulation/blocks/truth_columns.py', 'Simulation/blocks/earthshine.py',
              'Simulation/od/gpu.py', 'Simulation/od/m1_gpu.py', 'Simulation/od/gpu_kernels', 'Simulation/adapter/sensor_gpu.py', 'Simulation/adapter/gpu_kernels', 'Simulation/tools/image_spots_gpu.py')
PHONE_FILES = ('Simulation/phone', 'Simulation/od/cpp')      # the app and the C++ core in it
PASSED_ON = 'BASTION_RELEASE'      # the record a program was opened with, for the programs it starts; each checks it again


def read(path):
    try:
        record = json.loads(Path(path).read_text(encoding='utf-8'))
        return record if isinstance(record, dict) else {}
    except (OSError, ValueError):
        return {}


def _git(repo, *a, **options):
    return subprocess.run(['git', '-C', str(repo), *a], capture_output=True, text=True, encoding='utf-8', **options)


def _filled(x):
    return isinstance(x, str) and bool(x.strip())


def _is_commit(x):
    return isinstance(x, str) and bool(re.fullmatch(r'[0-9a-f]{40}', x))


def differing(repo, one, other, files):
    """Which of these files (or folders) differ between two versions, without documents; None when a version is unknown."""
    run = _git(repo, 'diff', '--name-only', '--no-renames', '-z', one, other, '--', *files)
    return None if run.returncode else [x for x in run.stdout.split('\0') if x and not x.endswith('.md')]


def _names(files):
    return '找不到那個 commit' if files is None else '、'.join(files[:8]) + (f' 等 {len(files)} 個檔案' if len(files) > 8 else '')


def session_problems(session, repo, commit, final):
    """What session.json (phone_session.py) lacks for #36: the phone, every item, one version, temperature and event times, and the program that is released."""
    items = {name: (session.get('items') or {}).get(name) or {} for name in PHONE_ITEMS}; about = session.get('phone') or {}
    if session.get('schema') != 'bastion.phone-session/1' or session.get('counts_for_acceptance') is not True:
        yield '不是算 #36 驗收的 S24+ 測試（session.json）'
        return
    if bad := [name for name, x in items.items() if x.get('ok') is not True]:
        yield f'還有沒通過的項目：{"、".join(bad)}'
    if {((x.get('program') or {}).get('commit'), (x.get('program') or {}).get('dirty')) for x in items.values()} != {(commit, False)}:
        yield f'不是每一項都用 {commit[:7]}（沒有未提交的修改）測的'
    if items['long'].get('temperature_max') is None:
        yield '溫度沒有記錄'
    if not any((items[name].get('speed') or {}).get('event_s') is not None for name in ('long', 'same')):
        yield '每個事件的用時沒有記錄'
    app = _git(repo, 'rev-parse', '--verify', '-q', str(about.get('app', '')).split('，')[-1] + '^{commit}').stdout.strip()
    for what, version in (('手機程式', app), ('測試', commit)):
        if (changed := differing(repo, version, final, PHONE_FILES) if version else None) != []:
            yield f'{what}的版本和放行的 {final[:7]} 不同：{_names(changed)}'
    if about.get('app_behind') is not False:
        yield '手機程式比測試時的筆電版本舊，或查不出來'


def evidence_problems(rule, told, root, final):
    """Whether each piece of evidence belongs to the released methods."""
    repo = Path(root).parent
    for key in rule['conditions']:
        x = told.get(key) or {}; commit = x.get('commit'); kind = rule.get('checks', {}).get(key)
        if not _is_commit(commit):
            yield f'放行條件 {key} 沒有寫證據的 commit（40 個字元）：{rule["conditions"][key]}'
            continue
        if _git(repo, 'merge-base', '--is-ancestor', commit, final).returncode:
            yield f'放行條件 {key} 的證據來自 {commit[:7]}，它不在放行的 {final[:7]} 裡'
            continue
        if kind == 'methods':
            if changed := differing(repo, commit, final, SCORE_FILES):
                yield f'放行條件 {key} 是用別的 M1–M5 或評分程式得到的（{commit[:7]}）：{_names(changed)}。用放行的版本重新評分'
            spots = x.get('spots_commit'); changed = differing(repo, spots, final, SPOT_FILES) if _is_commit(spots) else None
            if changed is None:
                yield f'放行條件 {key} 要寫 spots_commit：產生那些光點的 commit（40 個字元）'
            elif changed and not _filled(x.get('spots_reason')):
                yield f'放行條件 {key} 的 spots_commit {spots[:7]} 用的影像程式和放行的不同：{_names(changed)}。重做光點，或在 spots_reason 寫明為什麼光點不變'
        elif kind == 'phone-session':
            path = Path(root) / 'tools/lab/releases/phone-session.json'
            yield from (f'{path}：{x}' for x in session_problems(read(path), repo, commit, final))


def result_problems(rule, record, repo, runs):
    """`runs`: of the job this one builds on. Its result is read here, not taken from the record."""
    name = rule['result_of']; last = runs[-1] if runs else {}
    if (last.get('result') or {}).get('met') is not True:
        yield f'{name} 最後一次執行沒有達標的成績（{"沒達標" if last.get("result") else "沒有成績"}）'
    elif (changed := differing(repo, last['released_commit'], record['commit'], {*SCORE_FILES, *SPOT_FILES})) != []:
        yield f'{name} 是用別的方法達標的（{last["released_commit"][:7]}）：{_names(changed)}'


def changed_since(repo, commit, head):
    """Files that differ between the released commit and this version and may change a result; None when that commit is not part of this version."""
    if _git(repo, 'merge-base', '--is-ancestor', commit, head).returncode:
        return None
    run = _git(repo, 'diff', '--name-only', '--no-renames', '-z', commit, head)
    if run.returncode:
        return None
    return [x for x in run.stdout.split('\0') if x and not x.endswith('.md') and not x.startswith(('Simulation/tools/lab/releases/', 'lab-reports/'))]


def problems(name, rule, root, version):
    """Everything that keeps the seeds of this job sealed."""
    path = Path(root) / rule['record']
    if not path.is_file():
        yield f'{name} 還沒有放行：沒有放行紀錄 {path}。種子 {rule["seeds"]} 在那之前不可以產生或查看'
        return
    record = read(path)
    if record.get('schema') != SCHEMA or record.get('job') != name:
        yield f'{path} 不是 {name} 的放行紀錄（schema {record.get("schema")}、job {record.get("job")}）'
        return
    if version['dirty']:
        yield '有未提交的改動，不能確定跑的是放行的方法。放行的工作不能用 --allow-dirty'
    try:
        date.fromisoformat(record.get('date'))
    except (TypeError, ValueError):
        yield '放行紀錄缺少 date（YYYY-MM-DD）'
    told = record.get('conditions') or {}
    for key, text in rule['conditions'].items():
        x = told.get(key) or {}
        if x.get('met') is not True or not _filled(x.get('evidence')):
            yield f'放行條件 {key} 還沒成立，或沒有寫證據：{text}'
    for key, values in rule.get('choices', {}).items():
        if (record.get('choices') or {}).get(key) not in values:
            yield f'放行紀錄的 choices 要寫 {key}，由使用者從 {"、".join(values)} 選一個'
    commit = record.get('commit')
    if not _is_commit(commit):
        yield '放行紀錄的 commit 要是完整的 40 個字元'
        return
    yield from evidence_problems(rule, told, root, commit)
    changed = changed_since(Path(root).parent, commit, version['commit'])
    if changed is None:
        yield f'放行的 commit {commit[:7]} 不在現在的版本 {version["commit"][:7]} 裡'
    elif changed:
        yield f'現在的版本 {version["commit"][:7]} 和放行的 {commit[:7]} 不同：{"、".join(changed[:8])}{f" 等 {len(changed)} 個檔案" if len(changed) > 8 else ""}'


def earlier_problems(rule, record, runs):
    """What the record must say before a new run, when there were earlier ones. `runs`: the list the job runner keeps."""
    told = record.get('earlier_runs') or []; names = [r['run'] for r in runs]
    if [x.get('run') for x in told] != names:
        yield f'這個工作已經跑過 {len(runs)} 次。放行紀錄的 earlier_runs 要依序列出每一次（{"、".join(names) or "目前沒有"}）並寫原因，才能再跑'
        return
    for r, x in zip(runs, told):
        if not _filled(x.get('reason')):
            yield f'earlier_runs 的 {r["run"]} 沒有寫 reason'
        cut_off = not r['attempts'] or r['attempts'][-1]['exit_code'] is None and not r['attempts'][-1]['reason']      # its end was never recorded, so nobody knows
        if (r['scores_seen'] or cut_off) and (r['released_commit'] != record.get('commit') or r['choices'] != record.get('choices', {})) and set(r['seeds']) & set(rule['seeds']) and not _filled(x.get('user_decision')):
            yield f'{r["run"]} 的成績已經看過（或那次沒有結束的紀錄，當作可能看過），現在的方法或 choices 不同。照 08 第 4 節要換新的種子；要用同一組種子，由使用者決定並寫在 user_decision'


RUNS_BRANCH = 'lab/sealed-runs'
RUNS_REF = f'refs/remotes/origin/{RUNS_BRANCH}'      # what this computer last saw of it


def _github(repo, *a, **options):
    """git output, or OSError with the reason; never a question."""
    env = dict(options.pop('env', os.environ), GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='never')
    try:
        run = _git(repo, *a, env=env, timeout=120, **options)
    except subprocess.TimeoutExpired:
        raise OSError(f'git {a[0]}：120 秒沒有回應') from None
    if run.returncode:
        raise OSError(f'git {a[0]}：{(run.stderr or run.stdout).strip()[-300:]}')
    return run.stdout.strip()


def merge_runs(*lists):
    """Every run once, oldest first; of two versions of a run the later list wins unless it knows fewer attempts."""
    found = {}
    for run in (r for runs in lists for r in runs):
        if run['run'] not in found or len(run['attempts']) >= len(found[run['run']]['attempts']):
            found[run['run']] = run
    return sorted(found.values(), key=lambda r: r['run'])


def pushed_runs(repo, name):
    """(runs of this job on GitHub, newest commit of the branch or None)."""
    told = _github(repo, 'ls-remote', 'origin', f'refs/heads/{RUNS_BRANCH}')
    if not told:
        return [], None
    tip, path = told.split()[0], f'lab-reports/sealed/{name}.runs.json'; _github(repo, 'fetch', '-q', '--no-tags', '--no-write-fetch-head', 'origin', f'refs/heads/{RUNS_BRANCH}:{RUNS_REF}')
    if not _github(repo, 'ls-tree', '--name-only', tip, '--', f':/{path}'):
        return [], tip
    try:
        return json.loads(_github(repo, 'show', f'{tip}:{path}'))['runs'], tip
    except (ValueError, KeyError, TypeError):
        raise OSError(f'{RUNS_BRANCH} 上的 {path} 讀不出來') from None


def push_runs(repo, name, runs):
    """Add these runs to the branch: a new commit on top of it, never a forced push. Returns all runs that are there now."""
    there, tip = pushed_runs(repo, name); runs = merge_runs(there, runs)
    if runs == there:
        return runs
    text = json.dumps(dict(schema='bastion.lab-runs/1', job=name, runs=runs), ensure_ascii=False, indent=1) + '\n'; blob = _github(repo, 'hash-object', '-w', '--stdin', input=text)
    with tempfile.TemporaryDirectory() as folder:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(folder) / 'index')); _github(repo, 'read-tree', tip or '--empty', env=env)
        _github(repo, 'update-index', '--add', '--cacheinfo', f'100644,{blob},lab-reports/sealed/{name}.runs.json', env=env); tree = _github(repo, 'write-tree', env=env)
    commit = _github(repo, '-c', 'user.name=BASTION Lab', '-c', 'user.email=lab@bastion.invalid', 'commit-tree', tree, *(['-p', tip] if tip else []), '-m', f'lab: runs of {name}')
    _github(repo, 'push', '-q', 'origin', f'{commit}:refs/heads/{RUNS_BRANCH}')
    if _github(repo, 'ls-remote', 'origin', f'refs/heads/{RUNS_BRANCH}').split()[:1] != [commit]:
        raise OSError(f'推送後 {RUNS_BRANCH} 上不是剛才的紀錄')
    return runs


def started(repo, name, commit):
    """Whether a run of this job with this released commit is on GitHub, as far as this computer knows; it asks GitHub only when it does not know of one."""
    def has(runs):
        return any(r['released_commit'] == commit for r in runs)
    seen = _git(repo, 'show', f'{RUNS_REF}:lab-reports/sealed/{name}.runs.json')
    try:
        return (seen.returncode == 0 and has(json.loads(seen.stdout)['runs'])) or has(pushed_runs(repo, name)[0])
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise SystemExit(f'Cannot read the runs of {name} ({RUNS_BRANCH}): {error}') from None


def check_seed(seed, path=None):
    """Raise SystemExit when this seed is sealed, unless this record opens it for this version of the programs."""
    jobs = json.loads((ROOT / 'tools/lab/lab-jobs.json').read_text(encoding='utf-8'))['jobs']
    if not any(seed in job.get('release', {}).get('seeds', ()) for job in jobs):
        return
    path = path or os.environ.get(PASSED_ON)
    if not path:
        raise SystemExit(f'Seed {seed} is sealed (acceptance or show world) and must not be used here')
    path = Path(path).resolve()
    for job in jobs:
        rule = job.get('release')
        if rule and seed in rule['seeds'] and (ROOT / rule['record']).resolve() == path:
            found = list(problems(job['name'], rule, ROOT, git_state(ROOT.parent)))
            if found:
                raise SystemExit('\n'.join(found))
            if not started(ROOT.parent, job['name'], read(path)['commit']):
                raise SystemExit(f'Seed {seed} is released, but no run of {job["name"]} has started with it. Start that first: run_lab_job.py {job["name"]}')
            os.environ[PASSED_ON] = str(path)
            return
    raise SystemExit(f'{path} is not the release record of seed {seed}')


def check_world(scenario, path=None):
    """The same for the world of a scenario.json. A file that cannot be read is left to the program that needs it."""
    check_seed(read(scenario).get('seed'), path)
