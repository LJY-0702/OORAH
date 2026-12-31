"""實驗室電腦與本機代替 GitHub CI：GitHub Actions 沒有分鐘數時用（什麼時候可以用、誰跑，見 06 第 3 節）。

    python -B Simulation/tools/lab_checks.py <commit> [--part all|no-cpp|cpp] [--workers N] [--output DIR] [--publish]
    python -B Simulation/tools/lab_checks.py --combine <report.json> [<report.json> ...] [--publish] [--accept-gate-changes]

步驟讀自「被測 commit」的 .github/workflows/repository-checks.yml 與 verify_all.py（唯一來源），在另一份乾淨的 checkout 執行，
目前資料夾的檔案不動。一台電腦跑不了全部時分成兩份報告：
    --part no-cpp   沒有 C++ 編譯器的電腦（實驗室）：除了需要編譯器的檢查以外全部
    --part cpp      有編譯器的電腦（本機）：需要編譯器的檢查，以及沒有編譯器時會改用 Python 的檢查
--combine 把同一個 commit 的報告合起來：每一項都要在某一份通過、沒有任何一份失敗，才算成功；沒跑的寫「缺少」。
只有 Android 建置可以是「沒有執行，輸入沒有改變」：影響它的檔案和步驟，要和 GitHub 上真的通過過的 main commit 完全相同。
和 GitHub 不同的地方：Windows 不是 Ubuntu；套件不安裝，只核對 requirements 的版本（別的工作可能正在用同一個 Python）。
一定要用被測 commit 自己的 lab_checks.py（不一樣就拒絕）。和 main 比，步驟或檢查變少、變了，或守門的檔案改了，會一項一項列出，
審查者看過並加 --accept-gate-changes 才可能成功。
--workers 是最多用幾個邏輯處理器；所有步驟用低優先權。--publish 把合併結果設成該 commit 的 `lab-checks` 狀態。

回傳碼：0 全部通過（單一報告：它跑的都通過；--combine 與 --publish：全部項目都有著落）；1 有失敗或缺少；2 沒有開始，或沒發出去。
"""
import argparse
import ast
import ctypes
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import merge_pr  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = '.github/workflows/repository-checks.yml'
STEP_TIMEOUT_S = 3 * 3600
PURE_TIER = 'python -B Simulation/tools/verify_all.py --tier pure'
ANDROID_STEP = 'python -B Simulation/tools/verify_od_native.py --need-android'
# Every file that can change what the Android build compiles or how it is judged; the step in the workflow is compared too.
ANDROID_INPUTS = ('Simulation/od/cpp', 'Simulation/od/native.py', 'Simulation/tools/verify_od_native.py')
NEEDS_COMPILER = ('od_native', 'm1_native')
FALLS_BACK = ('stage', 'small_chain')  # without a compiler they use Python instead, so their pass there does not count
VERIFY_ALL = 'Simulation/tools/verify_all.py'
TOOL_FILES = ('Simulation/tools/lab_checks.py', 'Simulation/tools/merge_pr.py')  # what runs here must be what the commit holds
# Set by the shell or agent that starts the tool, never on GitHub's machine. PowerShell 7 hands its module path to 5.1 (each builds
# its own without one); NO_COLOR makes pwsh write no colour, so red cannot be seen.
NOT_INHERITED = {'PSMODULEPATH', 'NO_COLOR', 'FORCE_COLOR', 'CLICOLOR', 'CLICOLOR_FORCE', 'PY_COLORS', 'PYTHON_COLORS', 'PYTHONPATH', 'PYTHONHOME'}
GATE_FILES = (WORKFLOW, *TOOL_FILES)  # a change to these has to be accepted; verify_all.py is compared by its contents
# The only expressions of the workflow that this command can fill in.
EXPRESSIONS = {'${{ github.event.pull_request.base.sha || github.event.before }}': 'base',
               '${{ github.event.pull_request.head.sha || github.sha }}': 'head'}
DRAFT_CONDITION = "github.event_name != 'pull_request' || !github.event.pull_request.draft"
PIP = re.compile(r'python -m pip install -r (\S+)')


class Unsupported(RuntimeError):
    pass


class NotStarted(RuntimeError):
    pass


def read_steps(text):
    """The steps of every job, in order. Anything this command cannot run as GitHub would is an error, never left out."""
    import yaml  # comes with astropy, one of the packages the checks need anyway
    steps = []
    workflow = yaml.safe_load(text)
    unknown = set(workflow) - {'name', 'on', True, 'permissions', 'jobs'}  # YAML reads `on` as True
    if unknown:
        raise Unsupported(f'workflow 最上層有不認得的設定：{sorted(map(str, unknown))}')
    for job, body in workflow['jobs'].items():
        if set(body) - {'runs-on', 'steps', 'if'} or body.get('if', DRAFT_CONDITION) != DRAFT_CONDITION:
            raise Unsupported(f'工作 {job} 有不認得的設定：{sorted(body)}')
        for step in body['steps']:
            uses, run, keys = step.get('uses'), step.get('run'), set(step)
            if uses == 'actions/checkout@v4' and keys <= {'uses', 'with'}:
                continue  # the clean checkout with the whole history
            if uses == 'actions/setup-python@v5' and keys == {'uses', 'with'} and set(step['with']) == {'python-version'}:
                steps.append(dict(job=job, name=uses, python=str(step['with']['python-version'])))
                continue
            env, shell = step.get('env', {}), step.get('shell')
            if not run or keys - {'name', 'run', 'shell', 'env'} or shell not in (None, 'pwsh') or '${{' in run or set(env.values()) - set(EXPRESSIONS):
                raise Unsupported(f'工作 {job} 有跑不了的步驟：{step}')
            if not shell and ('\n' in run.strip() or not run.startswith('python ')):
                raise Unsupported(f'工作 {job}：沒有指定 shell 的步驟只能是一行 python 指令：{run!r}')
            steps.append(dict(job=job, name=step.get('name') or run, run=run.strip(), shell=shell, env=env))
    return steps


def git(folder, *args, check=True):
    done = subprocess.run(['git', '-C', str(folder), *args], capture_output=True, text=True, encoding='utf-8', errors='replace')
    if check and done.returncode:
        raise NotStarted(f'git {" ".join(args)}：{done.stderr.strip()}')
    return done.stdout.strip() if check else done.returncode


def missing_pins(path):
    """Requirements of `name==version` lines that this Python does not meet. It installs nothing."""
    wrong = []
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.split('#')[0].strip()
        if not line:
            continue
        name, sep, version = line.partition('==')
        try:
            found = importlib.metadata.version(name.strip())
        except importlib.metadata.PackageNotFoundError:
            found = None
        if not sep or found != version.strip():
            wrong.append(f'{line}（這個 Python：{found or "沒有安裝"}）')
    return wrong


def content_changes(folder):
    """Files a run left with other content than the commit. Other line endings alone are not a change: Windows writes CRLF."""
    listed = lambda *args: [n for n in git(folder, *args, '-z').split('\0') if n]
    changed = []
    for name in listed('diff', '--name-only', 'HEAD'):
        path = folder / name
        before = subprocess.run(['git', '-C', str(folder), 'show', f'HEAD:{name}'], capture_output=True).stdout
        if not path.is_file() or path.read_bytes().replace(b'\r\n', b'\n') != before.replace(b'\r\n', b'\n'):
            changed.append(name)
    return changed + listed('ls-files', '--others', '--exclude-standard')


def run_process(command, folder, env, log):
    """Exit code. Output goes to the log while it runs; a timeout stops the whole tree that was started here."""
    with open(log, 'wb') as out:
        try:
            process = subprocess.Popen(command, cwd=folder, env=env, stdout=out, stderr=subprocess.STDOUT, start_new_session=os.name != 'nt')
        except OSError as error:
            out.write(f'{error}\n'.encode('utf-8', 'replace'))
            return 127
        try:
            return process.wait(STEP_TIMEOUT_S)
        except BaseException as error:  # also Ctrl+C: nothing of ours stays behind
            if os.name == 'nt':
                subprocess.run(['taskkill', '/T', '/F', '/PID', str(process.pid)], capture_output=True)
            else:
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            if not isinstance(error, subprocess.TimeoutExpired):
                raise
            out.write(f'超過 {STEP_TIMEOUT_S} 秒，已停止\n'.encode('utf-8'))
            return 124


def run_step(command, step, folder, env, log, scratch):
    """Exit code of one command of the workflow."""
    env = dict(env, **{name: env[EXPRESSIONS[value].upper() + '_FOR_LAB'] for name, value in step['env'].items()})
    pip = PIP.fullmatch(command)
    if pip:
        wrong = missing_pins(folder / pip[1])
        log.write_text('版本都符合，沒有安裝任何東西\n' if not wrong else 'FAIL 套件版本不符；用 Simulation/tools/Setup-AgentPython.ps1 建一個專用的 Python\n' + '\n'.join(wrong) + '\n', encoding='utf-8')
        return 1 if wrong else 0
    if step['shell'] == 'pwsh':
        script = scratch / 'step.ps1'  # what GitHub adds around a pwsh step
        script.write_text(f"$ErrorActionPreference = 'stop'\n{command}\nif ((Test-Path -LiteralPath variable:\\LASTEXITCODE)) {{ exit $LASTEXITCODE }}\n", encoding='utf-8-sig')
        args = [shutil.which('pwsh') or 'pwsh', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(script)]
    else:
        args = [sys.executable, *shlex.split(command)[1:]]
    # `python` inside a step is this Python too
    env['PATH'] = os.pathsep.join([str(Path(sys.executable).parent), env.get('PATH', '')])
    return run_process(args, folder, env, log)


def assigned(node):
    """The name a top-level assignment sets, else None."""
    target = node.target if isinstance(node, ast.AnnAssign) else node.targets[0] if isinstance(node, ast.Assign) else None
    return getattr(target, 'id', None)


def registry(source):
    """REGISTRY of a verify_all.py, read from its text: the commit under test is not run to say what must run."""
    for node in ast.parse(source).body:
        if assigned(node) == 'REGISTRY':
            return [{k.arg: ast.literal_eval(k.value) for k in entry.keywords} for entry in node.value.elts]
    raise Unsupported('verify_all.py 沒有 REGISTRY')


def pure_scripts(source):
    return [e['name'] for e in registry(source) if e['tier'] == 'pure']


def runner_code(source):
    """verify_all.py without its two lists, so that registering one more check is not a change of the program.

    Only the first literal assignment of each is left out: a later one that shortens the list is part of the program."""
    lists, body = {'REGISTRY': ast.List, 'SCANS_REPOSITORY': ast.Dict}, []
    for node in ast.parse(source).body:
        if isinstance(getattr(node, 'value', None), lists.get(assigned(node), ())):
            del lists[assigned(node)]
        else:
            body.append(node)
    return ast.dump(ast.Module(body, []))


def tool_hash(data):
    return hashlib.sha256(data.replace(b'\r\n', b'\n')).hexdigest()


def tool_hashes():
    root = Path(__file__).resolve().parents[2]
    return {name: tool_hash((root / name).read_bytes()) for name in TOOL_FILES}


def differences(repo, main, sha):
    """Where `sha` asks for less than main, or changes what judges it. New steps and new checks are not listed."""
    at = lambda commit, path: git(repo, 'show', f'{commit}:{path}')
    steps = read_steps(at(sha, WORKFLOW))
    found = [f'main 的步驟被拿掉或改了：{s["job"]}: {s["name"]}' for s in read_steps(at(main, WORKFLOW)) if s not in steps]
    old, new = at(main, VERIFY_ALL), at(sha, VERIFY_ALL)
    args = {e['name']: e['args'] for e in registry(new) if e['tier'] == 'pure'}
    for e in registry(old):
        if e['tier'] == 'pure' and args.get(e['name']) != e['args']:
            found.append(f'main 的檢查 verify_{e["name"]} {"被拿掉" if e["name"] not in args else "參數改了"}')
    if runner_code(old) != runner_code(new):
        found.append(f'{VERIFY_ALL} 的程式改了')
    return found + [f'守門的檔案改了：{f}' for f in git(repo, 'diff', '--name-only', main, sha, '--', *GATE_FILES).splitlines()]


def unit_names(step, scripts):
    """What one step of the workflow consists of: the things that must each be passed."""
    head = f'{step["job"]}: '
    if step.get('run') == PURE_TIER:
        return [f'{head}verify_{n}' for n in scripts]
    if step.get('run') == ANDROID_STEP:
        # its comparisons are verify_od_native without the option, which the pure tier runs; only the Android build is its own
        return [f'{head}{step["name"]} (Android build)']
    return [head + step['name']]


def android_ndk():
    return any(os.environ.get(n) and Path(os.environ[n]).is_dir() for n in ('ANDROID_NDK_LATEST_HOME', 'ANDROID_NDK_HOME', 'ANDROID_NDK'))


def run_unit_steps(step, part, scripts, folder, env, log, scratch):
    """[(unit, exit, seconds)] of what this part runs of one step; nothing when it is another part's."""
    began = time.monotonic()
    done = lambda code, names: [dict(unit=u, exit=code, seconds=round(time.monotonic() - began, 1)) for u in names]
    if 'python' in step:
        ok = platform.python_version() == step['python'] or platform.python_version().startswith(step['python'] + '.')
        log.write_text(f'需要 Python {step["python"]}，這裡是 {platform.python_version()}\n', encoding='utf-8')
        return done(0 if ok else 1, unit_names(step, scripts))
    if step['run'] == PURE_TIER:
        wanted = [n for n in scripts if not (part == 'no-cpp' and n in NEEDS_COMPILER) and not (part == 'cpp' and n not in NEEDS_COMPILER + FALLS_BACK)]
        results = scratch / 'verify_all.json'
        command = f'python -B Simulation/tools/verify_all.py --only {",".join(wanted)} --report {shlex.quote(results.as_posix())}'
        code = run_step(command, step, folder, env, log, scratch)
        found = {r['name']: r for r in json.loads(results.read_text(encoding='utf-8'))['results']} if results.exists() else {}
        return [dict(unit=f'{step["job"]}: verify_{n}', exit=0 if found.get(n, {}).get('status') == 'PASS' else code or 1, seconds=found.get(n, {}).get('seconds', 0)) for n in wanted]
    if step['run'] == ANDROID_STEP:
        if part == 'no-cpp' or not android_ndk():
            return []  # decided when the parts are combined: passed elsewhere, inputs unchanged, or missing
    elif part == 'cpp' and not PIP.fullmatch(step['run']):
        return []
    return done(run_step(step['run'], step, folder, env, log, scratch), unit_names(step, scripts))


def run_checks(repo, commit, workers, output, part='all'):
    """Runs one part of the checks on `commit` in a fresh clone and returns the report, also written to output/report.json."""
    started = time.monotonic()
    git(repo, 'fetch', '-q', 'origin', 'main')
    main = git(repo, 'rev-parse', 'refs/remotes/origin/main')
    if git(repo, 'cat-file', '-e', f'{commit}^{{commit}}', check=False):
        raise NotStarted(f'沒有 commit {commit}，先 git fetch 那個分支')
    sha = git(repo, 'rev-parse', f'{commit}^{{commit}}')
    if git(repo, 'merge-base', '--is-ancestor', main, sha, check=False):
        raise NotStarted(f'{sha[:7]} 沒有包含目前的 main（{main[:7]}）：先把 main 併進分支')
    base = git(repo, 'rev-parse', f'{sha}^') if sha == main else main
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='bastion_lab_checks_', ignore_cleanup_errors=True) as tmp:
        folder = Path(tmp) / 'checkout'
        # LF and no large files, like the checkout of the workflow
        env = dict(os.environ, GIT_LFS_SKIP_SMUDGE='1', PYTHONUTF8='1', BASE_FOR_LAB=base, HEAD_FOR_LAB=sha, OMP_NUM_THREADS=str(workers), OPENBLAS_NUM_THREADS=str(workers))
        for args in (['clone', '-q', '--no-checkout', '-c', 'core.autocrlf=false', str(repo), str(folder)], ['-C', str(folder), 'checkout', '-q', '--detach', sha]):
            done = subprocess.run(['git', *args], env=env, capture_output=True, text=True, errors='replace')
            if done.returncode:
                raise NotStarted(f'做不出乾淨的 checkout：{done.stderr.strip()}')
        env = {k: v for k, v in env.items() if k.upper() not in NOT_INHERITED}
        clean = not git(folder, 'status', '--porcelain')
        steps = read_steps((folder / WORKFLOW).read_text(encoding='utf-8'))
        scripts = pure_scripts((folder / VERIFY_ALL).read_text(encoding='utf-8'))
        units = []
        for number, step in enumerate(steps, 1):
            print(f'[{number}/{len(steps)}] {step["job"]}: {step["name"]} ...', flush=True)
            log = output / f'{number}-{step["job"]}.log'
            found = run_unit_steps(step, part, scripts, folder, env, log, Path(tmp))
            for u in found:
                print(f'  {"PASS" if u["exit"] == 0 else "FAIL"} {u["unit"]}  exit {u["exit"]}, {u["seconds"]} s', flush=True)
            if not found:
                print('  這一份不跑')
            elif any(u['exit'] for u in found):
                print(f'  {log}\n' + '\n'.join(log.read_text(encoding='utf-8', errors='replace').splitlines()[-40:]), flush=True)
            units += found
        changed = content_changes(folder)
        if changed:
            print(f'FAIL 檢查改了 repo 裡檔案的內容：{"、".join(changed)}')
    report = dict(sha=sha, main=main, tool=tool_hashes(), clean=clean, part=part, passed=clean and not changed and bool(units) and all(u['exit'] == 0 for u in units),
                  machine=f'{platform.system()} {platform.machine()}, {os.cpu_count()} logical processors', python=platform.python_version(),
                  workers=workers, units=units, total_seconds=round(time.monotonic() - started, 1), content_changed=changed)
    (output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report


def android_reference(repo, main, step_name, call):
    """The newest push run of main on which GitHub really ran and passed the Android step: dict(commit, run), or None."""
    api = f'repos/{merge_pr.OWNER}/{merge_pr.NAME}/actions'
    for run in json.loads(call('api', f'{api}/workflows/{Path(WORKFLOW).name}/runs?branch=main&event=push&status=success&per_page=20'))['workflow_runs']:
        jobs = json.loads(call('api', f'{api}/runs/{run["id"]}/jobs'))['jobs']
        if any(s['name'] == step_name and s['conclusion'] == 'success' for j in jobs if j['conclusion'] == 'success' for s in j['steps']):
            ref = run['head_sha']
            if not git(repo, 'merge-base', '--is-ancestor', ref, main, check=False):
                return dict(commit=ref, run=run['id'])
    return None


def android_changes(repo, reference, sha, step):
    """What differs from the commit that GitHub passed; empty when the Android build would see the same."""
    changed = git(repo, 'diff', '--name-only', reference, sha, '--', *ANDROID_INPUTS).splitlines()
    before = [s for s in read_steps(git(repo, 'show', f'{reference}:{WORKFLOW}')) if s.get('run') == ANDROID_STEP]
    return changed + ([] if before == [step] else [f'{WORKFLOW} 的這一步'])


def combine(repo, reports, call=merge_pr.gh, accept=False):
    """The verdict on one commit. What must be there comes from the commit and main, not from the reports."""
    sha, main = reports[0]['sha'], reports[0]['main']
    if any((r['sha'], r['main'], r['clean']) != (sha, main, True) for r in reports):
        raise NotStarted('這些報告不是同一個 commit 與 main，或不是在乾淨的 checkout 上跑的')
    git(repo, 'fetch', '-q', 'origin', 'main')
    current = git(repo, 'rev-parse', 'refs/remotes/origin/main')
    if main != current or git(repo, 'merge-base', '--is-ancestor', main, sha, check=False):
        raise NotStarted(f'報告的 main（{main[:7]}）要是目前的 main（{current[:7]}），而且包含在 {sha[:7]} 裡；重跑')
    for name in TOOL_FILES:
        expected = tool_hash(subprocess.run(['git', '-C', str(repo), 'show', f'{sha}:{name}'], capture_output=True, check=True).stdout)
        if any(r.get('tool', {}).get(name) != expected for r in reports) or tool_hashes()[name] != expected:
            raise NotStarted(f'{name} 和 {sha[:7]} 裡的不一樣：用被測 commit 自己的 lab_checks.py 跑與合併')
    steps = read_steps(git(repo, 'show', f'{sha}:{WORKFLOW}'))
    scripts = pure_scripts(git(repo, 'show', f'{sha}:{VERIFY_ALL}'))
    ran = [(u, any(x['exit'] == 0 and x['unit'].endswith(': verify_od_native') for x in r['units'])) for r in reports for u in r['units']]
    units, reference = [], None
    for step in steps:
        for name in unit_names(step, scripts):
            found = [(u, compiler) for u, compiler in ran if u['unit'] == name]
            falls_back = name.rsplit('verify_', 1)[-1] in FALLS_BACK
            state, detail = 'missing', ''
            if any(u['exit'] for u, _ in found):
                state = 'failed'
            elif any(compiler or not falls_back for _, compiler in found):
                state = 'passed'
            elif step.get('run') == ANDROID_STEP:
                reference = android_reference(repo, main, step['name'], call)
                if reference:
                    changed = android_changes(repo, reference['commit'], sha, step)
                    state = 'failed' if changed else 'unchanged'
                    detail = (f'沒有執行，和 {reference["commit"]} 不同：{"、".join(changed)}；要等 GitHub' if changed else
                              f'沒有執行，輸入和 {reference["commit"]} 相同（GitHub run {reference["run"]} 通過）')
            elif found:
                detail = '只在沒有編譯器的電腦上跑過，那裡用的是 Python'
            units.append(dict(unit=name, state=state, detail=detail))
    changed = sorted({name for r in reports for name in r['content_changed']})
    if changed:
        units.append(dict(unit='lab: files unchanged by the checks', state='failed', detail='內容被改動：' + '、'.join(changed)))
    states = {u['state'] for u in units}
    less = differences(repo, main, sha)
    state = 'failure' if 'failed' in states else 'pending' if 'missing' in states or (less and not accept) else 'success'
    words = dict(passed='通過', failed='失敗', missing='缺少', unchanged='未執行（輸入未變）')
    for u in units:
        print(f'  {words[u["state"]]}  {u["unit"]}  {u["detail"]}')
    for line in less:
        print(f'  和 main 不同{"（已接受）" if accept else ""}  {line}')
    if less and not accept:
        print('  看過上面每一項、認為可以，才由不是作者的人加 --accept-gate-changes')
    print(f'{state}  {sha}  main {main}')
    return dict(sha=sha, main=main, state=state, units=units, reference=reference, differences=less, accepted=bool(less) and accept,
                parts=[{k: r[k] for k in ('part', 'machine', 'python', 'total_seconds')} for r in reports])


def publish(result, call=merge_pr.gh):
    """Only fixed fields go out: no host, account or folder names."""
    good = sum(u['state'] == 'passed' for u in result['units'])
    android = f'; Android not built, same inputs as {result["reference"]["commit"][:7]}' if result['reference'] else ''
    seconds = sum(p['total_seconds'] for p in result['parts'])
    android = ('; gate changes accepted' if result['accepted'] else '') + android
    text = f'{good}/{len(result["units"])} passed; main {result["main"][:7]}{android}; {len(result["parts"])} part(s), {seconds:.0f} s'
    call('api', '--method', 'POST', f'repos/{merge_pr.OWNER}/{merge_pr.NAME}/statuses/{result["sha"]}',
         '-f', f'state={result["state"]}', '-f', f'context={merge_pr.LAB_CHECKS}', '-f', f'description={text[:140]}')
    print(f'已發出 {merge_pr.LAB_CHECKS} = {result["state"]} 到 {result["sha"]}：{text}')


def be_gentle(workers):
    """Low priority and at most `workers` logical processors, for this process and everything it starts."""
    if os.name == 'nt':
        kernel = ctypes.windll.kernel32
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel.SetProcessAffinityMask.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        me = kernel.GetCurrentProcess()
        kernel.SetPriorityClass(me, 0x4000)  # below normal; children inherit it
        count = min(os.cpu_count() or 1, 64)
        kernel.SetProcessAffinityMask(me, sum(1 << i for i in range(count - min(workers, count), count)))
    else:
        os.nice(10)
        os.sched_setaffinity(0, sorted(os.sched_getaffinity(0))[-workers:])


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding='utf-8', errors='replace')
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('commit', nargs='?', help='要檢查的 commit')
    p.add_argument('--part', choices=('all', 'no-cpp', 'cpp'), default='all', help='這台電腦跑哪一部分（預設 all）')
    p.add_argument('--workers', type=int, default=4, help='最多用幾個邏輯處理器（預設 4）')
    p.add_argument('--output', type=Path, help='報告與日誌的資料夾（預設 Simulation/outputs/lab-checks/<commit>-<時間>）')
    p.add_argument('--combine', type=Path, nargs='+', metavar='REPORT', help='把幾份 report.json 合成一個結論')
    p.add_argument('--publish', action='store_true', help='把結論發成 lab-checks 狀態')
    p.add_argument('--accept-gate-changes', action='store_true', help='審查者看過和 main 的差異後接受（06 第 3 節）')
    a = p.parse_args(argv)
    if (a.commit is None) == (a.combine is None) or a.workers < 1:
        p.error('給一個 commit，或只給 --combine；--workers 至少 1')
    try:
        output = (a.output or REPO / 'Simulation/outputs/lab-checks').resolve()
        if a.combine:
            reports = [json.loads(r.read_text(encoding='utf-8')) for r in a.combine]
        else:
            be_gentle(a.workers)
            report = run_checks(REPO, a.commit, a.workers, output / f'{a.commit[:7]}-{a.part}-{time.strftime("%Y%m%dT%H%M%S")}', a.part)
            print(f'{"PASS" if report["passed"] else "FAIL"}  {report["sha"]}  main {report["main"]}  {report["total_seconds"]} s')
            if not a.publish:
                return 0 if report['passed'] else 1
            reports = [report]
        result = combine(REPO, reports, accept=a.accept_gate_changes)
        output.mkdir(parents=True, exist_ok=True)
        (output / f'{result["sha"][:7]}-combined.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        if a.publish:
            publish(result)
        return 0 if result['state'] == 'success' else 1
    except (NotStarted, Unsupported, merge_pr.GitHubError, subprocess.SubprocessError, OSError, SyntaxError, ValueError, KeyError) as error:
        print(f'沒有完成：{type(error).__name__}: {error}')
        return 2


if __name__ == '__main__':
    sys.exit(main())
