"""How much of the Claude quota is left, and which way to work now (06 section 4).

    python -B Simulation/tools/quota.py

Prints one line and gives the mode as the exit code:
    wall  20  the 5-hour share is 75 % or more: commit, push, note where to go on; start nothing large
    burn  10  the weekly reset is at most 24 hours away and at the normal pace (the whole week's quota over 7 days) the rest is not
              used up before it; earlier in the week it is save, whatever the average says
    save   0  otherwise
    unreadable 2  the answer of `claude -p /usage` could not be read; nothing is guessed
Only the shares and the reset times are printed, nothing else of the answer. Times are those of this computer's time zone.
"""
import argparse
from datetime import datetime, timedelta
import re
import shutil
import subprocess
import sys

WALL = 75          # % of the 5-hour share
WEEK_H = 168
BURN_H = 24        # burn only this close to the weekly reset
EXIT = dict(wall=20, burn=10, save=0)
_RESET = r'(?:[^\n]*?· resets (?:(?P<date>[A-Z][a-z]{2} \d{1,2}), )?(?P<time>\d{1,2}(?::\d\d)?[ap]m))?'
_FIVE = re.compile(r'^Current session: (?P<used>\d+)% used' + _RESET, re.M)
_WEEK = re.compile(r'^Current week \(all models\): (?P<used>\d+)% used' + _RESET, re.M)


def moment(date, time, now, span):
    """The reset time as a datetime; it has to lie at most `span` ahead (a few minutes behind are let through)."""
    clock = datetime.strptime(time, '%I:%M%p' if ':' in time else '%I%p')
    earliest = now - timedelta(minutes=10)
    if date:
        days = [datetime.strptime(f'{date} {year}', '%b %d %Y') for year in (now.year, now.year + 1)]
    else:
        days = [now + timedelta(days=d) for d in (0, 1)]
    for day in days:
        at = day.replace(hour=clock.hour, minute=clock.minute, second=0, microsecond=0)
        if at >= earliest:
            if at - now > span:
                break
            return at
    raise ValueError('reset time out of range')


def read(text, now):
    """(5-hour %, its reset or None, weekly %, its reset); ValueError when the text is not as expected."""
    five, week = _FIVE.search(text), _WEEK.search(text)
    # a session without a reset time is fine; a reset written in a form we do not know is not
    if not five or not week or not week['time'] or (not five['time'] and 'resets' in text[five.start():].split('\n')[0]):
        raise ValueError('lines not found')
    used = int(five['used']), int(week['used'])
    if max(used) > 100:
        raise ValueError('share above 100 %')
    reset = moment(five['date'], five['time'], now, timedelta(hours=25)) if five['time'] else None
    return used[0], reset, used[1], moment(week['date'], week['time'], now, timedelta(days=8))


def mode(five, week, week_reset, now):
    if five >= WALL:
        return 'wall'
    hours = max(0.0, (week_reset - now).total_seconds() / 3600)
    return 'burn' if hours <= BURN_H and 100 - week > 100 * hours / WEEK_H else 'save'


def ask():
    program = shutil.which('claude')
    if not program:
        raise ValueError('claude is not on PATH')
    # no shell: Git Bash would turn /usage into a path
    done = subprocess.run([program, '-p', '/usage'], capture_output=True, encoding='utf-8', errors='replace', timeout=120, stdin=subprocess.DEVNULL)
    if done.returncode:
        raise ValueError(f'claude ended with {done.returncode}')
    return done.stdout


def main(argv=None, now=None):
    argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args(argv)
    try:
        text = ask()
        now = now or datetime.now()
        five, five_reset, week, week_reset = read(text, now)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(f'unreadable ({type(error).__name__}: {error})' if isinstance(error, ValueError) else f'unreadable ({type(error).__name__})')
        return 2
    name = mode(five, week, week_reset, now)
    shown = lambda at: 'none' if at is None else f'{at:%m-%d %H:%M}'
    print(f'{name} 5h={five}% reset={shown(five_reset)} week={week}% reset={shown(week_reset)}')
    return EXIT[name]


if __name__ == '__main__':
    sys.exit(main())
