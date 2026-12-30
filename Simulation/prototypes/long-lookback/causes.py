"""THROW-AWAY prototype: why objects with 3 or more passes are missing from a result of catalogue.py or run.py.

    python -B causes.py <result.json> [...]
lookback: 3 passes were never closer together than the look-back. schedule: they were, but never in one search (as `missed` of build_page.py of PR 157).
method: 3 passes were in one search and no orbit came out."""
import json
from pathlib import Path
import sys

for name in sys.argv[1:]:
    r = json.loads(Path(name).read_text(encoding='utf-8')); o = r['options']; got = {x[0] for x in r['snaps'][-1]}; passes = {}
    for a, b, i, _ in r['passes']:
        passes.setdefault(i, []).append((a + b)/2)
    searches = [t for t in range(300, round(o['hours']*3600) + 1, 300) if t % round((o['every'] if t <= 7200 else o['late'])*3600) == 0]
    lost = {i: sorted(p) for i, p in passes.items() if len(p) >= 3 and i not in got}; count = dict(lookback=0, schedule=0, method=0)
    for p in lost.values():
        count['method' if any(sum(t - o['pool']*3600 < x <= t for x in p) >= 3 for t in searches) else 'schedule' if any(c - a < o['pool']*3600 for a, c in zip(p, p[2:])) else 'lookback'] += 1
    print(name, 'missed', len(lost), count, {i: [round(x/3600, 1) for x in p] for i, p in lost.items()})
