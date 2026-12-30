"""THROW-AWAY prototype (#159): the lab runs over the 24 h of the prepared world. Run it again to continue.

    python -B Simulation/prototypes/maintained-bias/lab_grid.py                  stage 1, at most 6 h (from the root of a clone, on Windows)
    ... lab_grid.py --stage2                                                     everything else, only with this option
    ... lab_grid.py --world <world.npz of rolling-catalogue/world.py>            if the sightings are already built
Stage 1: 10 observing satellites; common error 0, 8, 15 arcsec x drift 0, 1 x model none, pass. Without any error the two models are the same
computation, so these 12 results need 11 runs. The run without error goes first and alone: if it does not reach the end within its limit, 10 is too slow
and stage 1 goes on with 5 satellites (said in the report). Otherwise 5 satellites follow if time is left. 4 runs at a time, each with a time limit,
one process and one BLAS thread each, below-normal priority. After every run its line is pushed to the branch lab/maintained-bias-<date>-<time> as
lab-reports/<run id>/results.md (--no-push: not). A cut run reports the last hour it reached.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
SIM = HERE.parents[1]
sys.path.insert(0, str(HERE.parent/'long-lookback'))
import lab  # noqa: E402  (world(), run() with a time limit, Reports: push without touching the clone)

CELLS = [('8', '1'), ('15', '1'), ('8', '0'), ('15', '0'), ('0', '1')]           # stage 1, the most wanted first
STAGE2 = [(c, d) for d in ('1', '0', '5') for c in ('8', '15', '3')] + [('0', '1'), ('0', '5')]
BASE = ('0', '0', 'none')


def jobs_of(satellites, cells):
    """The run without error first, then each error with both models."""
    return [(satellites, *BASE)] + [(satellites, c, d, m) for c, d in cells for m in ('pass', 'none')]


def name(job):
    return f'sat{job[0]}-common{job[1]}-drift{job[2]}-{job[3]}'


def rows_of(log):
    """The hourly lines of a run log: {hour: values}."""
    out = {}
    for line in log.read_text(encoding='utf-8', errors='replace').splitlines() if log.exists() else []:
        if line.startswith('hour '):
            w = line.split(); r = {k: None if v == 'None' else float(v) for k, v in zip(w[::2], w[1::2])}; out[int(r['hour'])] = r
    return out


def verdict(h, log, base):
    """Failure rules of README.md (method A, last hour); base: the run without error with the same number of satellites."""
    if not h['orbits']:
        return 'F1 empty catalogue' if h['eligible'] else 'nothing to judge: no object seen 3 times'
    bad = []
    if h['good_A'] < .8*base['good_A']: bad.append('F1 fewer correct objects')
    if h['good_A'] < .8*max(h['found'], 1): bad.append('F2 catalogue not correct')
    if h['inside_A'] is None or h['inside_A'] < .9: bad.append('F3 range too small')
    if h['mixed'] or log['wrong'] > .01*max(log['updates'], 1): bad.append('F4 mixed or wrong')
    if h['double'] > .05*max(h['orbits'], 1): bad.append('F5 double orbits')
    return ', '.join(bad) or 'ok'


def main():
    q = argparse.ArgumentParser(); q.add_argument('--world', type=Path); q.add_argument('--out', type=Path, default=SIM/'outputs/maintained-bias'); q.add_argument('--hours', default='24'); q.add_argument('--jobs', type=int, default=4)
    q.add_argument('--stage2', action='store_true'); q.add_argument('--no-push', action='store_true')
    q.add_argument('--satellites', type=int, nargs=2, default=[10, 5], help='stage 1: the number, and the one if that is too slow')
    q.add_argument('--budget', type=float, default=6., help='stage 1: hours in all'); q.add_argument('--limit', type=float, help='hours per run; stage 1: 1.5, stage 2: 8')
    a = q.parse_args(); begin = time.time(); out = a.out.resolve(); out.mkdir(parents=True, exist_ok=True); lock = threading.Lock()
    limit = a.limit or (8. if a.stage2 else 1.5); deadline = None if a.stage2 else begin + a.budget*3600
    marker = out/'run-id.txt'
    if not marker.exists():
        marker.write_text('maintained-bias-' + time.strftime('%Y%m%d-%H%M'), encoding='utf-8')
    reports = lab.Reports(out, not a.no_push)
    built = SIM/'outputs/lookback-lab/world.npz'                                  # the world of PR 160's lab run, if it is there
    npz = a.world.resolve() if a.world else built if built.exists() else lab.world(out)

    def say(key, line):
        print(line, flush=True); reports.add(key, line)
        with lock:
            (out/'summary.txt').write_text('\n'.join([f'{reports.id}, {a.hours} h, pairing by the method, method A (B in brackets)', *reports.lines.values()]) + '\n', encoding='utf-8')

    def result(job):
        p = out/name(job)/f'cameras-{job[0]}-draw-0-seed-42.json'
        r = json.loads(p.read_text(encoding='utf-8')) if p.exists() else None
        return r if r and r['options']['hours'] == float(a.hours) and r['hourly'] else None

    def line(job, seconds):
        r = result(job); rows = {h['hour']: h for h in r['hourly']} if r else rows_of(out/name(job)/'run.log')
        if not rows:
            return f'{name(job)}: NO RESULT, not one hour finished (see {name(job)}/run.log)'
        hour = max(rows); h = rows[hour]; base_job = (job[0], *BASE); b = result(base_job)
        base = {x['hour']: x for x in b['hourly']} if b else rows_of(out/name(base_job)/'run.log')
        inside = ' '.join('-' if h[k] is None else f'{h[k]:.0%}' for k in ('inside_A', 'inside_B'))
        text = f'{name(job)}: in catalogue {h["found"]:.0f} of {h["eligible"]:.0f} eligible, within 100 m {h["good_A"]:.0f} ({h["good_B"]:.0f}), truth inside 95 % {inside}, mixed {h["mixed"]:.0f}, double {h["double"]:.0f}'
        if hour in base:
            text += f'; without error at hour {hour}: within 100 m {base[hour]["good_A"]:.0f}'
        if not r:
            return text + f'; CUT at hour {hour} of {a.hours}, no verdict'
        log = r['log']; word = verdict(h, log, base[hour]) if hour in base else 'no run without error to compare'
        return text + f'; wrong updates {log["wrong"]}/{log["updates"]}; {word}' + (f'; {seconds/60:.0f} min' if seconds else '')

    def one(job):
        """True if the run reached the end."""
        if result(job):
            say(name(job), line(job, 0)); return True
        hours = limit if deadline is None else min(limit, (deadline - time.time())/3600)
        if hours <= min(.1, limit/2):               # too little left to be worth a start
            say(name(job), f'{name(job)}: NOT STARTED, the {a.budget:g} h are used up'); return False
        n, common, drift, model = job; folder = out/name(job); folder.mkdir(exist_ok=True); clock = time.time(); print('start', name(job), f'limit {hours:.2f} h', flush=True)
        code = lab.run([HERE/'bias.py', npz, n, folder, '--common', common, '--drift', drift, '--model', model, '--pool', '24', '--every', '2', '--late', '3', '--workers', '1', '--hours', a.hours], folder/'run.log', hours)
        say(name(job), line(job, time.time() - clock) + (f'; EXIT CODE {code}' if code not in (0, None) else '')); return code == 0

    def many(jobs):
        with ThreadPoolExecutor(min(a.jobs, 4)) as pool:
            list(pool.map(one, jobs))

    if a.stage2:
        many([j for n in (10, 5, 20, 2) for j in jobs_of(n, STAGE2)])
    else:
        first, second = a.satellites; marker = out/'stage1-satellites.txt'
        if marker.exists():
            first = int(marker.read_text(encoding='utf-8'))
        if first != second and not marker.exists():
            if one((first, *BASE)):
                marker.write_text(str(first), encoding='utf-8')
            elif (out/name((first, *BASE))/'run.log').read_text(encoding='utf-8', errors='replace').count('Traceback'):
                raise SystemExit(f'the first run crashed, see {out/name((first, *BASE))/"run.log"}')
            else:
                say('fallback', f'{first} SATELLITES ARE TOO SLOW: the run without error did not reach hour {a.hours} in {limit:g} h. Stage 1 goes on with {second} satellites.')
                first = second; marker.write_text(str(first), encoding='utf-8')
        elif first == second:
            say('fallback', f'stage 1 uses {second} satellites ({a.satellites[0]} were too slow)')
        many(jobs_of(first, CELLS))
        if first != second:
            many(jobs_of(second, CELLS))
    say('end', f'end of stage {2 if a.stage2 else 1} after {(time.time() - begin)/3600:.1f} h')


if __name__ == '__main__':
    main()
