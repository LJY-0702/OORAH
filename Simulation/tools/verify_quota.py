"""quota.py reads saved answers of `claude -p /usage`; claude itself is never called here (pure tier)."""
import contextlib
import io
from datetime import datetime
from pathlib import Path
import subprocess
import sys
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import quota  # noqa: E402

NOW = datetime(2026, 12, 27, 2, 0)


def answer(five, week, five_reset=' · resets Dec 27, 4:30am (Asia/Taipei)', week_reset=' · resets Dec 27, 1pm (Asia/Taipei)'):
    return ('You are currently using your subscription to power your Claude Code usage\n\n'
            f'Current session: {five}% used · 3h 5m of 5h{five_reset}\n'
            f'Current week (all models): {week}% used · day 7 of 7{week_reset}\n'
            'Current week (Opus): 99% used\n\n  84%  Start fresh when you switch tasks · someone@example.invalid\n')


def run(text, code=0, error=None):
    out = io.StringIO()
    done = subprocess.CompletedProcess([], code, text, 'secret-token')
    with mock.patch.object(quota.shutil, 'which', lambda name: 'claude.exe'), \
            mock.patch.object(quota.subprocess, 'run', side_effect=error, return_value=done) as call, contextlib.redirect_stdout(out):
        status = quota.main([], now=NOW)
    return status, out.getvalue().strip(), call


failed = []


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}")
    if not ok:
        failed.append(name)


status, line, call = run(answer(78, 44))
check('five hour share of 75 or more is the wall', status == 20 and line == 'wall 5h=78% reset=12-27 04:30 week=44% reset=12-27 13:00', line)
check('claude is run without a shell', call.call_args.args[0] == ['claude.exe', '-p', '/usage'] and not call.call_args.kwargs.get('shell'))
check('75 is the wall, 74 is not', run(answer(75, 90))[0] == 20 and run(answer(74, 99))[0] == 0)
# 11 hours to the weekly reset: at the normal pace 100 % in 7 days only 6.5 % can be used
check('a rest that cannot be used up is burn', run(answer(10, 93))[:2][0] == 10, run(answer(10, 93))[1])
check('a rest that fits the time left is save', run(answer(10, 94))[0] == 0, run(answer(10, 94))[1])
# only within the last 24 hours before the weekly reset (NOW is Dec 27, 2am)
day = ' · resets Dec 28, 2am (Asia/Taipei)'; over = ' · resets Dec 28, 3am (Asia/Taipei)'
check('24 hours before the reset an unused rest is burn', run(answer(10, 50, week_reset=day))[0] == 10)
check('25 hours before it is save, however much is left', run(answer(10, 0, week_reset=over))[0] == 0)
check('days before the reset it is save', run(answer(10, 0, week_reset=' · resets Jan 2, 9am (Asia/Taipei)'))[0] == 0)
check('the wall comes first also on the last day', run(answer(75, 0, week_reset=day))[0] == 20)
later = ' · resets Jan 2, 9am (Asia/Taipei)'
check('a reset in the next year', run(answer(10, 90, week_reset=later))[1].endswith('week=90% reset=01-02 09:00'))
check('a session reset without a date is the next such time', 'reset=12-28 01:00' in run(answer(10, 94, five_reset=' · resets 1am (Asia/Taipei)'))[1])
check('a session without a reset time', 'reset=none' in run(answer(0, 94, five_reset=''))[1])
status, line, _ = run(answer(78, 44))
check('nothing else of the answer is printed', 'example' not in line and 'secret' not in line and 'Opus' not in line)
bad = {'other text': 'Please run /login', 'empty': '', 'no week': answer(10, 10).split('Current week')[0], 'no weekly reset': answer(10, 10, week_reset=''),
       'share above 100': answer(101, 10), 'reset long past': answer(10, 10, week_reset=' · resets Dec 20, 1pm (Asia/Taipei)'),
       'reset too far': answer(10, 10, week_reset=' · resets Jan 30, 1pm (Asia/Taipei)'), 'unknown time form': answer(10, 10, week_reset=' · resets in 3 days'), 'unknown session reset form': answer(10, 10, five_reset=' · resets soon')}
for name, text in bad.items():
    status, line, _ = run(text)
    check(f'unreadable: {name}', status == 2 and line.startswith('unreadable') and 'login' not in line, line)
check('claude failing is unreadable', run(answer(10, 10), code=1)[0] == 2)
check('claude hanging is unreadable', run('', error=subprocess.TimeoutExpired('claude', 1))[0] == 2)
with mock.patch.object(quota.shutil, 'which', lambda name: None), contextlib.redirect_stdout(io.StringIO()):
    check('no claude is unreadable', quota.main([], now=NOW) == 2)
print('ALL PASSED' if not failed else f'FAILED: {failed}')
raise SystemExit(bool(failed))
