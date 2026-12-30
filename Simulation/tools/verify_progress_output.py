"""T27 acceptance: progress stays on one line, and red text means a real failure (pure tier, no Unreal, no network).

Runs on every platform:
  format            stage, percentage, time used and time left, also after a resume; a long line is cut to the window
  redirected        100 updates into a pipe give one line per 10 % and one closing line; the error in between is whole
  only_menu_child   marked lines go only to the menu that started the tool, never into the log of a grandchild
  one_function      no tool prints its own progress (WAITING would list exceptions; there are none)
  bug_report        BUG.md leaves progress lines out, whatever the encoding of the log
  python_console    100 updates in a real console take one row per stage, and an error gets a row of its own, also while a
                    second bar runs in the same process (run_image_chain.py calls run_od.py with its output captured)
Needs PowerShell (5.1 on Windows, and 7 wherever pwsh is installed, on Linux in a pseudo terminal):
  menu_console      Invoke-Py of the real Lab-Menu.ps1: one row per stage, no progress in the log, exit code kept
Needs Windows PowerShell 5.1: the real menu and the real installer in a console without a window. The colours are read from the
console's own screen buffer with the Windows console API. "GitHub" is a bare repository in the temp folder; gh, winget, the desktop shortcut and the last
step (open the menu) are replaced, so nothing is installed, logged in, pushed or changed outside the temp folder:
  menu_git          switching versions and pushing show no red; a failing git shows exactly one red message
  setup             installing and updating show no red; every failing command shows exactly one red message
"""
import argparse
import ast
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapter import provenance  # noqa: E402
from tools.verify_lab_failures import Lab, hook, something_to_bring, writable_rmtree  # noqa: E402

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')

WINDOWS = sys.platform == 'win32'
PYTHON = getattr(sys, '_base_executable', sys.executable)  # not the venv launcher: the tool must be a direct child
COLUMNS = 120  # of a new Windows console; checked in SCREEN
WAITING = set()  # tools that still print their own progress
ERROR = '中途的錯誤訊息：' + 'x' * 60 + ' 結尾'

# Two stages of 100 updates with an error in between, as a tool of the project would send them.
TOOL = f'''
import sys, time
sys.path.insert(0, {str(ROOT)!r})
from adapter.provenance import progress
for stage in ('第一階段', '第二階段'):
    for i in range(101):
        if i == 50 and stage == '第一階段':
            print({ERROR!r}, file=sys.stderr, flush=True)
        if i == 70 and 'crash' in sys.argv:
            raise RuntimeError('injected crash')
        progress(stage, i, 100, '很長的說明' * 30 if 'long' in sys.argv else '說明')
        time.sleep(.012)
print('done')
sys.exit(3 if 'exit3' in sys.argv else 0)
'''

# One finished stage, then a second bar in the same process with its ordinary output captured, and an error in the middle of it.
TWO_BARS = f'''
import contextlib, io, sys, time
sys.path.insert(0, {str(ROOT)!r})
from adapter.provenance import ProgressBar, progress
for i in range(11):
    progress('第一階段', i, 10); time.sleep(.012)
second = ProgressBar()
with contextlib.redirect_stdout(io.StringIO()):
    for i in range(101):
        if i == 50:
            print({ERROR!r}, file=sys.stderr, flush=True)
        second.update('第二階段', i, 100, '說明'); time.sleep(.012)
print('done')
'''

# Run inside the console: writes what it shows, row by row, with a flag for red cells. The cells are read with the Windows console
# API, so that Windows PowerShell and PowerShell 7 are judged by one reader that neither of them takes part in.
SCREEN = r'''
import ctypes, json, sys
from ctypes import wintypes as w
from pathlib import Path
import traceback

# Our own traceback would show only in the console nobody sees.
sys.excepthook = lambda *e: Path(sys.argv[1]).with_name('screen.error').write_text(''.join(traceback.format_exception(*e)), encoding='utf-8')

class Info(ctypes.Structure):
    _fields_ = [('size', w._COORD), ('cursor', w._COORD), ('attributes', w.WORD), ('window', w.SMALL_RECT), ('largest', w._COORD)]

class Cell(ctypes.Structure):
    _fields_ = [('char', w.WCHAR), ('attributes', w.WORD)]

k = ctypes.WinDLL('kernel32', use_last_error=True)
k.CreateFileW.restype = w.HANDLE
k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]
k.GetConsoleScreenBufferInfo.argtypes = [w.HANDLE, ctypes.POINTER(Info)]
k.ReadConsoleOutputW.argtypes = [w.HANDLE, ctypes.POINTER(Cell), w._COORD, w._COORD, ctypes.POINTER(w.SMALL_RECT)]
handle = k.CreateFileW('CONOUT$', 0xC0000000, 3, None, 3, 0, None)
info = Info()
if not k.GetConsoleScreenBufferInfo(handle, ctypes.byref(info)):
    raise ctypes.WinError(ctypes.get_last_error())
width = info.size.X
if width != 120:
    raise RuntimeError(f'console is {width} columns wide, expected 120')
rows = []
for y in range(info.cursor.Y + 1):
    cells = (Cell * width)()
    if not k.ReadConsoleOutputW(handle, cells, w._COORD(width, 1), w._COORD(0, 0), ctypes.byref(w.SMALL_RECT(0, y, width - 1, y))):
        raise ctypes.WinError(ctypes.get_last_error())
    text, red, x = '', False, 0
    while x < width:
        char = cells[x].char
        text += char
        red |= char != ' ' and cells[x].attributes & 7 == 4  # red without green and blue, dark or bright
        x += 2 if 0x2E80 <= ord(char) <= 0xFFEF else 1  # a wide character takes two cells
    rows.append((text.rstrip(), red))
Path(sys.argv[1]).write_text(json.dumps(rows), encoding='utf-8')
'''
START = '[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false\n'


def emulate(data, columns):
    """The rows a terminal shows after these bytes: CR, LF, wrapping, erase to end of line and red. For the Linux pseudo terminal."""
    rows, reds, x, red = [[]], [False], 0, False
    for m in re.finditer(r'\x1b\[([0-9;?]*)([A-Za-z])|\x1b[=>]|\x1b\][^\x07]*\x07|(.)', data, re.S):
        if m[3] is None:
            if m[2] == 'm':
                codes = (m[1] or '0').split(';')
                red = True if {'31', '91'} & set(codes) else False if {'0', '39'} & set(codes) else red
            elif m[2] == 'K' and m[1] in ('', '0'):
                del rows[-1][x:]
        elif m[3] == '\r':
            x = 0
        elif m[3] == '\n':
            rows.append([]); reds.append(False)
        elif m[3] >= ' ':
            wide = provenance.columns(m[3])
            if x + wide > columns:
                rows.append([]); reds.append(False); x = 0
            row = rows[-1]; row.extend([' '] * (x + wide - len(row))); row[x:x + wide] = [m[3]] + [''] * (wide - 1); x += wide
            reds[-1] |= red and m[3] != ' '
    return [(''.join(r).rstrip(), red) for r, red in zip(rows, reds)]


def in_console(command, env, folder, screen=None):
    """Run a command in a console of its own. Returns its rows; on Windows the command itself saves them to `screen`."""
    if WINDOWS:
        done = subprocess.run(command, env=env, cwd=folder, creationflags=subprocess.CREATE_NO_WINDOW, timeout=100)
        assert screen.is_file(), f'the console script ended with {done.returncode} before saving the screen'
        return [(text, red) for text, red in json.loads(screen.read_text(encoding='utf-8'))]
    import fcntl
    import pty
    import struct
    import termios
    main, side = pty.openpty()
    fcntl.ioctl(side, termios.TIOCSWINSZ, struct.pack('HHHH', 50, COLUMNS, 0, 0))
    process = subprocess.Popen(command, env=dict(env, TERM='xterm-256color'), cwd=folder, stdin=side, stdout=side, stderr=side, start_new_session=True)
    os.close(side); data = b''
    while True:
        try:
            block = os.read(main, 65536)
        except OSError:  # Linux reports the closed terminal this way
            break
        if not block:
            break
        data += block
    os.close(main); process.wait(timeout=100)
    return emulate(data.decode('utf-8', 'replace'), COLUMNS)


def powershell(shell, body, env, folder):
    """Run PowerShell text in a real console and return the rows it shows."""
    env = {k: v for k, v in env.items() if k.upper() != 'NO_COLOR'}  # with it pwsh 7 writes no colour, and red is what is judged
    script = folder / 'console.ps1'; screen = folder / 'screen.json'; screen.unlink(missing_ok=True)
    if WINDOWS:
        failed = "\n} catch { [IO.File]::WriteAllText('%s', \"$_ $($_.ScriptStackTrace)\"); throw }\n" % (folder / 'screen.error')
        (folder / 'screen.py').write_text(SCREEN, encoding='utf-8')
        body = f"try {{\n{START}{body}{failed}& '{PYTHON}' -X utf8 -B '{folder / 'screen.py'}' '{screen}'\n"
        (folder / 'screen.error').unlink(missing_ok=True)
    script.write_text(body, encoding='utf-8-sig')
    try:
        return in_console([shell, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(script)], env, folder, screen)
    except AssertionError as error:
        note = folder / 'screen.error'
        raise AssertionError(f'{error}: {note.read_text(encoding="utf-8") if note.is_file() else "no error text"}')


def shells():
    found = [s for s in (['powershell'] if WINDOWS else []) + ['pwsh'] if shutil.which(s)]
    assert found or 'GITHUB_ACTIONS' not in os.environ, 'GitHub runners have pwsh; without it menu_console is not tested there'
    return found


def joined(rows):
    return ''.join(text for text, _ in rows)


def red_messages(rows):
    """Red rows; a message that wraps over several rows counts once."""
    out = []
    for i, (text, red) in enumerate(rows):
        if red and (not i or not rows[i - 1][1] or provenance.columns(rows[i - 1][0]) < COLUMNS - 2):
            out.append(text)
        elif red:
            out[-1] += text
    return out


def one_row_each(rows, stages=('第一階段', '第二階段')):
    shown = {s: [t for t, _ in rows if t.startswith(s)] for s in stages}
    assert all(len(v) == 1 and '100%' in v[0] for v in shown.values()), f'rows per stage: {shown}\n' + '\n'.join(t for t, _ in rows)
    assert ERROR in joined(rows), 'error text is not whole:\n' + '\n'.join(t for t, _ in rows)
    return shown


# ---------------------------------------------------------------- all platforms

def check_format(folder):
    line = provenance.progress_line('渲染', 30, 120, 10, 30)
    assert '渲染' in line and '25.0%' in line and '0:00:10' in line and '0:00:30' in line, line
    clock = [0.0]; out = []
    bar = provenance.ProgressBar(now=lambda: clock[0], write=out.append, mode=lambda: 'lines')
    bar.update('續跑', 50, 100); clock[0] = 20; bar.update('續跑', 60, 100)
    assert '剩餘約 0:01:20' in out[-1], out  # 10 of the remaining 50 took 20 s; the first 50 were done before
    bar.update('續跑', 55, 100); bar.update('續跑', 100, 100); n = len(out); bar.update('續跑', 100, 100)
    assert len(out) == n and '100%' in out[-1], f'a finished stage was reported again: {out}'
    bar.update('A', 0, 10); clock[0] = 21; bar.update('A', 3, 10); bar.update('B', 0, 10)
    assert any('A' in x and '停在 30.0%' in x for x in out), out
    bar.update('空的', 0, 0); assert '空的' in out[-1] and '100%' in out[-1], out
    assert provenance.progress_line('x', 999.99, 1000, 1).count('99.9%') == 1, '100 % before the end'
    # A program that starts a tool reads the same lines back, marked or not, and takes no result for progress.
    for mode, first, last in (('lines', '', ''), ('menu', provenance.PROGRESS_LINE, provenance.PROGRESS_END)):
        out = []; bar = provenance.ProgressBar(now=lambda: clock[0], write=out.append, mode=lambda: mode)
        for done in (40, 62.5, 100):
            clock[0] += 1; bar.update('M4 配對', done, 100, '50% 的說明')
        bar.update('下一段', 0, 10); bar.update('下一段', 3, 10); bar.close()
        assert out[0].startswith(first) and out[2].startswith(last) and [provenance.read_progress(x) for x in out[:3]] == [(40, False), (62.5, False), (100, True)], out
        assert provenance.read_progress(out[-1]) == (30, True), out
    for text in ('found 100.0%', '100% 8 tracklets', '8 tracklets, 3 orbits', 'ERROR: 40% [x]', ''):
        assert provenance.read_progress(text) is None, text
    for limit in (10, 11, 40):
        cut = provenance.fit('進度abc' * 20, limit); assert limit - 1 <= provenance.columns(cut) <= limit, (limit, cut)
    return line


def check_redirected(folder):
    r = subprocess.run([PYTHON, '-X', 'utf8', '-B', str(folder / 'tool.py')], capture_output=True, text=True, encoding='utf-8', timeout=60)
    lines = r.stderr.splitlines(); counts = {s: sum(x.startswith(s) for x in lines) for s in ('第一階段', '第二階段')}
    assert r.returncode == 0 and '\r' not in r.stderr and all(v == 11 for v in counts.values()), r.stderr
    assert ERROR in lines and all('已用' in x and '剩餘約' in x for x in lines if '[' in x), r.stderr
    return f'100 updates -> {counts} lines, error whole'


def check_only_menu_child(folder):
    env = {**os.environ, provenance.PROGRESS_PARENT: str(os.getpid())}
    command = [PYTHON, '-X', 'utf8', '-B', str(folder / 'tool.py')]
    direct = subprocess.run(command, env=env, capture_output=True, text=True, encoding='utf-8', timeout=60).stderr
    relay = f'import subprocess, sys; sys.exit(subprocess.run({command!r}).returncode)'
    nested = subprocess.run([PYTHON, '-c', relay], env=env, capture_output=True, text=True, encoding='utf-8', timeout=60).stderr
    assert direct.count(provenance.PROGRESS_LINE) > 10 and direct.count(provenance.PROGRESS_END) == 2, direct
    assert '##progress' not in nested and '第二階段 100%' in nested, nested
    return f'direct child: {direct.count(provenance.PROGRESS_LINE)} marked lines; grandchild: 0'


def template(node):
    """Text of an output argument, with \0 for every value that is only known at run time; and those values, in order."""
    if isinstance(node, ast.Constant):
        return (node.value, []) if isinstance(node.value, str) else (str(node.value), [])
    if isinstance(node, ast.JoinedStr):
        parts = [template(x) for x in node.values]
        return ''.join(t for t, _ in parts), [v for _, vs in parts for v in vs]
    if isinstance(node, ast.FormattedValue):
        return '\0' + ('%' if node.format_spec and template(node.format_spec)[0].endswith('%') else ''), [node.value]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        (a, x), (b, y) = template(node.left), template(node.right); return a + b, x + y
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod) and isinstance(node.left, ast.Constant) and isinstance(node.left.value, str):
        values = node.right.elts if isinstance(node.right, ast.Tuple) else [node.right]
        return re.sub(r'%[-+ 0-9.]*[a-z]', '\0', node.left.value).replace('%%', '%'), list(values)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'format' and isinstance(node.func.value, ast.Constant):
        return re.sub(r'\{[^{}]*%\}', '\0%', re.sub(r'\{[^{}%]*\}', '\0', str(node.func.value.value))), list(node.args)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ('strip', 'rstrip', 'lstrip', 'ljust', 'encode'):
        return template(node.func.value)
    return '\0', [node]


def own_progress(source):
    """Lines that print the progress of a running job themselves. A percentage inside a line of results is not progress. Progress is
    an output line that (a) returns to its start, (b) begins with a percentage, (c) has a percentage right after done/total, or
    (d) has a percentage made from a loop counter or held in a variable named like progress. Text put together elsewhere is not seen."""
    tree = ast.parse(source); names = lambda x: {n.id for n in ast.walk(x) if isinstance(n, ast.Name)}  # noqa: E731
    counters = {'done', 'completed', 'finished'}
    for loop in (n for n in ast.walk(tree) if isinstance(n, (ast.For, ast.comprehension))):
        if isinstance(loop.iter, ast.Call) and getattr(loop.iter.func, 'id', '') in ('range', 'enumerate'):
            counters |= names(loop.target.elts[0] if isinstance(loop.target, ast.Tuple) else loop.target)

    def running(value):
        while isinstance(value, ast.Call) and getattr(value.func, 'id', '') in ('int', 'round', 'float') and value.args:
            value = value.args[0]
        if isinstance(value, ast.Name):
            return value.id in ('pct', 'percent', 'percentage', 'progress')
        return any(isinstance(n, ast.BinOp) and isinstance(n.op, (ast.Div, ast.FloorDiv)) and names(n.left) & counters for n in ast.walk(value))
    found = []
    for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
        if getattr(call.func, 'id', getattr(call.func, 'attr', '')) not in ('print', 'log', 'tell', 'write'):
            continue
        parts = [template(x) for x in call.args]; text = ' '.join(t for t, _ in parts); values = [v for _, vs in parts for v in vs]
        if any(isinstance(v, ast.Name) and v.id == '_TOTAL_CHECKS' for v in values):
            continue  # "[2/7 28%] name" above the result of a check
        percent = [values[text[:m.start()].count('\0')] for m in re.finditer(r'\0\s?%', text) if text[:m.start()].count('\0') < len(values)]
        if '\r' in text or re.match(r'\s*[\[(]?(\0|\d+)\s?%', text) or re.search(r'\0/\0[\s(]*\0\s?%', text) or any(map(running, percent)):
            found.append(call.lineno)
    return sorted(set(found))


PROGRESS_SAMPLES = ["print(f'\\r{bar} {name}', end='')", "print('\\r' + text, end='')", "print(f'{p}% {name}', flush=True)", "print(' 60% scenario')", "print(f'[{item}] {i}/{n} {x:.0f}% {note}'.rstrip())",
                    "log(f'{text} {a}/{b} ({100*a//b}%)')", "print('%d%% ready' % x)", "print('{:.0f}% ready'.format(x))", "print(f'{done/total:.0%}')", "print(round(x), '%')",
                    "print(f'reading {pct:.1f}%')", "for i, x in enumerate(y):\n    print(f'reading {name}: {100*(i + 1)/len(y):.0f} %')", "sys.stderr.write(f'\\r{x}')"]
RESULT_SAMPLES = ["print(f'{case:8}{method:6} false/image {r[\"n\"]:7.3f}  V<limit {g(r[\"v\"])} % (lost {x:+.2f})')", "print(f'{a}/{b} found, {r[\"detected_pct\"]} % detected')",
                  "print(f'{name}: {100*passed/total:.1f}% within limits')", "print(f'[{i}/{_TOTAL_CHECKS} {pct}%] {name}')", "print('pairs, % by distance:', x)", "path.write_text(f'{pct}%')",
                  "progress('stage', i, n, f'{x} files')"]


def check_one_function(folder):
    """Every tool reports progress through provenance.progress (rules: own_progress)."""
    missed = [x for x in PROGRESS_SAMPLES if not own_progress(x)]; wrong = [x for x in RESULT_SAMPLES if own_progress(x)]
    assert not missed and not wrong, f'progress not recognised: {missed}; results taken for progress: {wrong}'
    found = []
    for path in sorted(p for d in ('tools', 'adapter', 'od', 'stage') for p in (ROOT / d).glob('*.py')):
        # provenance.py is the function itself; verify_all.py heads the result of every check with "[index/total p%] name"
        if path.name in WAITING | {'provenance.py', 'verify_all.py', Path(__file__).name}:
            continue
        source = path.read_text(encoding='utf-8'); lines = source.splitlines()
        found += [f'{path.name}:{i}: {lines[i - 1].strip()[:120]}' for i in own_progress(source)]
    assert not found, 'own progress output:\n' + '\n'.join(found)
    users = [p.name for p in (ROOT / 'tools').glob('*.py') if re.search(r'import .*\bprogress\b', p.read_text(encoding='utf-8'))]
    return f'{len(PROGRESS_SAMPLES)} samples of progress found, {len(RESULT_SAMPLES)} of results left alone; {len(users)} tools use provenance.progress; still to convert: {", ".join(sorted(WAITING)) or "none"}'


def check_bug_report(folder):
    """The last 30 lines of a BUG.md hold no progress, also when the log is cp950 (a child of run_autonomous_worlds.py on a Chinese Windows)."""
    from tools import write_bug_report
    run = folder / 'bug-run'; run.mkdir(); log = [provenance.progress_line('模擬與擷取', i, 10, i, 10 - i, '影像 3/5 張') for i in range(10)]
    for encoding in ('cp950', 'utf-8'):
        (run / 'stderr.log').write_text('\n'.join(['first message', *log, 'RuntimeError: injected']), encoding=encoding)
        assert write_bug_report._get_last_30_log_lines(run).splitlines() == ['first message', 'RuntimeError: injected'], (encoding, write_bug_report._get_last_30_log_lines(run))
    return f'{len(log)} progress lines left out, messages kept, in cp950 and UTF-8'


def check_python_console(folder):
    (folder / 'two_bars.py').write_text(TWO_BARS, encoding='utf-8'); shown = {}
    for name, extra in (('tool.py', ' long'), ('two_bars.py', '')):
        rows = (powershell('powershell', f'& "{PYTHON}" -X utf8 -B "{folder / name}"{extra}\n', os.environ, folder) if WINDOWS else
                in_console([PYTHON, '-X', 'utf8', '-B', str(folder / name), *extra.split()], os.environ, folder))
        shown[name] = {k: len(v) for k, v in one_row_each(rows).items()}
        assert sum(t.startswith(ERROR[:8]) for t, _ in rows) == 1, f'{name}: the error has no row of its own:\n' + '\n'.join(t for t, _ in rows)
    return f'rows per stage: {shown}, window {COLUMNS} columns'


def check_console_env(folder):
    """NO_COLOR of the shell that started the check (agents set it) makes pwsh 7 write no colour, so no red could be seen."""
    for shell in shells():
        rows = powershell(shell, 'Write-Host "NO_COLOR=<$env:NO_COLOR>"\n', dict(os.environ, NO_COLOR='1'), folder)
        assert 'NO_COLOR=<>' in joined(rows), f'{shell}: the console still has it:\n{joined(rows)}'
    return ', '.join(shells()) + ': NO_COLOR does not reach the console' if shells() else None


# ---------------------------------------------------------------- the real menu functions, every PowerShell found

def check_menu_console(folder):
    menu = (ROOT / 'tools/lab/Lab-Menu.ps1').read_text(encoding='utf-8-sig')
    here = folder / 'menu/Simulation/tools/lab'; here.mkdir(parents=True, exist_ok=True)
    functions = menu[:menu.index('$menu = @(')]
    red_line = 'Write-Host "失敗（exit $code）。" -ForegroundColor Red'
    assert functions.count(red_line) == 1, 'the red line of Invoke-Py changed; change the negative control with it'
    (here / 'functions.ps1').write_text(functions, encoding='utf-8-sig')
    (here / 'no_red.ps1').write_text(functions.replace(red_line, red_line.replace(' -ForegroundColor Red', '')), encoding='utf-8-sig')
    done = []
    for shell in shells():
        # 'no_red' is the negative control: the same failing run of a menu without its red line must show no red.
        for mode, code, script in (('exit0', 0, 'functions'), ('long', 0, 'functions'), ('exit3', 3, 'functions'), ('crash', 1, 'functions'), ('exit3', 3, 'no_red')):
            logs = folder / f'logs-{shell}-{mode}-{script}'
            # The first row is the positive control: a red line written by this shell itself, in the same console.
            rows = powershell(shell, f". '{here / f'{script}.ps1'}'\nWrite-Host \"red control $($PSVersionTable.PSVersion)\" -ForegroundColor Red\n"
                              f"$Py = '{PYTHON}'; $Logs = '{logs}'; $Sim = '{ROOT}'; $BugRoot = '{folder / 'bugs'}'\n"
                              f"$code = Invoke-Py 'fake' @('{folder / 'tool.py'}', '{mode}')\nWrite-Host \"exit code <$code>\"\n", os.environ, folder)
            text = '\n'.join(('! ' if red else '  ') + t for t, red in rows); log = next(logs.glob('fake-*.log')).read_text(encoding='utf-8-sig')  # ! marks red rows
            if WINDOWS:
                control = [r for r in rows if r[0].startswith('red control')]
                assert len(control) == 1 and control[0][1], f'{shell}: a line written with -ForegroundColor Red is not seen as red, so the menu cannot be judged:\n{text}'
                version = control[0][0].removeprefix('red control '); rows = [r for r in rows if r is not control[0]]
            else:
                rows = [r for r in rows if not r[0].startswith('red control')]; version = ''
            assert f'exit code <{code}>' in text, f'{shell} {mode}:\n{text}'
            assert '##progress' not in text + log and ERROR in log, f'{shell} {mode}:\n{log}'
            if script == 'no_red':
                assert not red_messages(rows), f'{shell}: the menu without its red line still shows red, so this check proves nothing:\n{text}'
                continue
            if mode == 'crash':
                stopped = [x for x in log.splitlines() if x.startswith('第一階段')]
                assert 'injected crash' in joined(rows) and ERROR in joined(rows) and 'injected crash' in log, text + log
                assert len(stopped) == 0 and log.count('中斷時的進度：第一階段') == 1, log
            else:
                one_row_each(rows); per_stage = [sum(x.startswith(s) for x in log.splitlines()) for s in ('第一階段', '第二階段')]
                assert per_stage == [1, 1], f'{shell} {mode}: progress lines in the log {per_stage}\n{log}'
            assert bool(red_messages(rows)) == (code != 0), f'{shell} {mode}: red {red_messages(rows)}\n{text}'
        done.append(f'{shell} {version}'.strip())
    if not done:
        return None
    return f'{", ".join(done)}: 1 row and 1 log line per stage, exit codes 0/3/1 kept, red only on failure' + ('' if any(x.startswith('pwsh') for x in done) else '; PowerShell 7 NOT tested here (pwsh is not installed)')


# ---------------------------------------------------------------- the real menu and installer, Windows PowerShell 5.1

ANSWERS = r'''
function global:Clear-Host { }
$global:Answers = New-Object Collections.Queue
foreach ($a in ($env:T_ANSWERS -split '\|')) { $global:Answers.Enqueue($a) }
function global:Read-Host($Prompt) {
    if ($global:Answers.Count -eq 0) { throw "no answer left for: $Prompt" }
    $a = $global:Answers.Dequeue(); Write-Host "[ask] $Prompt -> $a"; return $a
}
'''


def menu(lab, repo, choice, *answers):
    env = dict(lab.env, T_ANSWERS='|'.join([*answers, '', '0']))
    return powershell('powershell', f"{ANSWERS}& '{repo / 'Simulation/tools/lab/Lab-Menu.ps1'}' -Choice {choice}\n", env, lab.folder)


def expect_red(name, rows, count, says=''):
    red = red_messages(rows); text = '\n'.join(t for t, _ in rows)
    assert len(red) == count and says in ''.join(red), f'{name}: {len(red)} red messages, expected {count} with "{says}": {red}\n{text}'
    assert 'NativeCommandError' not in text and 'RemoteException' not in text, f'{name}:\n{text}'
    return text


def check_menu_git(lab):
    repo = lab.clone('progress-menu'); something_to_bring(repo)
    lab.git(lab.bare, 'tag', '-f', 'run-x', 'main')  # after the clone, so git reports the new tag on stderr
    text = expect_red('switch', menu(lab, repo, 7, '1'), 0); assert '已切換' in text and 'new tag' in text, text
    assert '已推上' in expect_red('push', menu(lab, repo, 6, 'Y'), 0)
    refuse = hook(lab.bare / 'hooks', 'pre-receive', 'echo refused-by-test >&2; exit 1')
    text = expect_red('push refused', menu(lab, repo, 6, 'Y'), 1, '選一次 6'); refuse.unlink()
    assert 'refused-by-test' in text and '已推上' not in text, text
    lab.git(repo, 'remote', 'set-url', 'origin', str(lab.folder / 'nowhere.git'))
    expect_red('fetch fails', menu(lab, repo, 7, ''), 1, '網路')
    lab.git(repo, 'remote', 'set-url', 'origin', str(lab.bare))
    lock = repo / '.git/index.lock'; lab.git(repo, 'switch', '-q', '--detach', 'main')
    lock.write_text('')
    assert '已切換' not in expect_red('switch fails', menu(lab, repo, 7, '1'), 1, '沒有切換'); lock.unlink()
    return 'switch and push: 0 red; push refused, fetch fails, switch fails: 1 red message each'


GH = r'''
import json, os, subprocess, sys
from pathlib import Path
args = sys.argv[1:]; state = Path(os.environ['T_STATE']); fail = os.environ.get('T_FAIL', '')
if args[0] == 'install':
    sys.stdout.write('   - \r   \\ \r\r  \u2588\u2588\u2588\u2592\u2592\u2592  50%\r  \u2588\u2588\u2588\u2588\u2588\u2588  100%\n'); print('Successfully installed'); print('a note on stderr', file=sys.stderr)
    sys.exit(5 if fail == 'winget' else 0)
name = ' '.join(args[:2])
if name == 'auth status':
    print('github.com: status text on stderr', file=sys.stderr); sys.exit(0 if state.exists() else 1)
if name == 'auth login':
    state.with_suffix('.tty').write_text(json.dumps([s.isatty() for s in (sys.stdin, sys.stdout, sys.stderr)]))
    print('! First copy your one-time code: ABCD-1234', file=sys.stderr)
    if fail == 'login': sys.exit(1)
    state.write_text('x'); sys.exit(0)
if name == 'auth setup-git':
    print('setup text', file=sys.stderr); sys.exit(1 if fail == 'setup-git' else 0)
if name == 'repo clone':
    if fail == 'clone': print('fatal: no access', file=sys.stderr); sys.exit(1)
    sys.exit(subprocess.run(['git', 'clone', os.environ['T_BARE'], args[3]]).returncode)
raise SystemExit(f'unexpected {args}')
'''
FAKES = r'''
function global:gh { & $env:T_PY -X utf8 $env:T_GH @args }
function global:winget { & $env:T_PY -X utf8 $env:T_GH @args }
function global:powershell { Write-Host "[menu would open] $args" }
function global:New-Object { [CmdletBinding()] param([Parameter(Position = 0)]$TypeName, [Parameter(Position = 1)]$ArgumentList, $ComObject)
    if (-not $ComObject) { return Microsoft.PowerShell.Utility\New-Object @PSBoundParameters }
    $link = [pscustomobject]@{ TargetPath = ''; WorkingDirectory = '' } | Add-Member ScriptMethod Save { } -PassThru
    return [pscustomobject]@{ Link = $link } | Add-Member ScriptMethod CreateShortcut { param($p) $this.Link } -PassThru
}
function global:Get-Command { [CmdletBinding()] param([Parameter(Position = 0)]$Name)  # pwsh always counts as missing, so winget is always asked
    if ($Name -eq 'pwsh') { return }
    Microsoft.PowerShell.Core\Get-Command @PSBoundParameters
}
$t = [IO.File]::ReadAllText($env:T_SETUP, [Text.Encoding]::UTF8)
Invoke-Expression $t.Substring($t.IndexOf('#PSSTART' + '#'))
'''


def check_setup(lab):
    setup = ROOT / 'tools/lab/BASTION-Lab-Setup.cmd'
    tag = re.search(r"\$Tag = '([^']+)'", setup.read_text(encoding='utf-8'))[1]
    lab.git(lab.bare, 'tag', '-f', tag, 'main')
    gh = lab.folder / 'fake_gh.py'; gh.write_text(GH, encoding='utf-8'); state = lab.folder / 'logged-in'

    def run(target, fail='', bare=None):
        env = dict(lab.env, T_PY=PYTHON, T_GH=str(gh), T_STATE=str(state), T_FAIL=fail, T_BARE=str(lab.bare), T_SETUP=str(setup), T_ANSWERS=f'Y|{lab.folder / target}')
        return powershell('powershell', ANSWERS + FAKES, env, lab.folder)
    text = expect_red('install', run('installed'), 0)
    assert 'menu would open' in text and 'Successfully installed' in text and '\u2588' not in text and (lab.folder / 'installed/BASTION-Lab.cmd').parent.is_dir(), text
    assert lab.git(lab.folder / 'installed', 'describe', '--tags', '--exact-match') and json.loads(state.with_suffix('.tty').read_text()) == [True] * 3, 'gh auth login must own the console'
    assert 'menu would open' in expect_red('update', run('installed'), 0)
    cases = {'clone': ('new-1', '下載失敗'), 'setup-git': ('new-2', 'setup-git'), 'winget': ('installed', 'PowerShell 7')}
    for fail, (target, says) in cases.items():
        text = expect_red(fail, run(target, fail), 1, says); assert ('menu would open' in text) == (fail == 'winget'), text
    state.unlink(); assert 'menu would open' not in expect_red('login', run('new-3', 'login'), 1, '登入'); state.write_text('x')
    copy = lab.folder / 'installed'; lab.git(copy, 'remote', 'set-url', 'origin', str(lab.folder / 'nowhere.git'))
    assert 'menu would open' not in expect_red('fetch', run('installed'), 1, '更新失敗')
    lab.git(copy, 'remote', 'set-url', 'origin', str(lab.bare)); (copy / '.git/index.lock').write_text('')
    assert 'menu would open' not in expect_red('switch', run('installed'), 1, tag)
    return 'install, update: 0 red; clone, setup-git, winget, login, fetch, switch fail: 1 red message each; gh auth login has the console'


CHECKS = [('format', check_format, False), ('redirected', check_redirected, False), ('only_menu_child', check_only_menu_child, False), ('one_function', check_one_function, False), ('bug_report', check_bug_report, False),
          ('python_console', check_python_console, False), ('console_env', check_console_env, False), ('menu_console', check_menu_console, False), ('menu_git', check_menu_git, True), ('setup', check_setup, True)]


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('--report', type=Path, default=ROOT / 'docs/validation/progress-output.json')
    p.add_argument('--only', default='', help='comma-separated check names')
    a = p.parse_args(); only = set(filter(None, a.only.split(','))); results = {}
    folder = Path(tempfile.mkdtemp(prefix='bastion-progress-'))
    try:
        (folder / 'tool.py').write_text(TOOL, encoding='utf-8'); lab = None
        for name, check, needs_lab in CHECKS:
            if only and name not in only:
                continue
            started = time.monotonic()
            try:
                if needs_lab and WINDOWS and lab is None:
                    (folder / 'lab').mkdir(); lab = Lab(folder / 'lab')
                detail = None if needs_lab and not WINDOWS else check(lab if needs_lab else folder)
                results[name] = dict(status='PASS', detail=detail) if detail else dict(status='SKIP', detail='needs Windows PowerShell 5.1' if needs_lab else 'no PowerShell here')
            except Exception as error:
                results[name] = dict(status='FAIL', detail=f'{type(error).__name__}: {error}')
            print(f'{results[name]["status"]} {name}: {results[name]["detail"]} ({time.monotonic() - started:.1f}s)', flush=True)
    finally:
        writable_rmtree(folder)
    failed = [n for n, r in results.items() if r['status'] == 'FAIL']
    if not only:
        a.report.parent.mkdir(parents=True, exist_ok=True)
        a.report.write_text(json.dumps(dict(status='failed' if failed else 'passed', platform=sys.platform, checks=results), indent=2, ensure_ascii=False) + '\n', encoding='utf-8', newline='\n')
    print(f'FAIL verify_progress_output: {", ".join(failed)}' if failed else 'PASS verify_progress_output')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
