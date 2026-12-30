"""THROW-AWAY prototype (V3-P1, #130): results of catalogue.py -> one HTML file that opens without a network.

    python -B build_page.py <folder with cameras-*.json> <out.html> [<cameras-50-*.json of a run with --hours 2 --every 2 --pool 2: everything at once>]
Draw 0 is shown; the other draws only give the ranges in the table. Every number of the page comes from these files.
"""
import json
import math
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
LIMITS = {0: 100, 12: 1000, 24: 2500}
# Not computed here: V3-P2, Simulation/prototypes/pass-bias/README.md at 5e6ba51 (PR 154), sections 3 and 5. 2 h or 6 h, 50 cameras, pairs given by the truth
QUOTED = dict(common15_2h=.527, common15_6h=.894, common3_2h=.912, common3_6h=.992, drift5_2h=.154)


def level(x):
    """Metres as a whole number: 100 log10, rounded up, so that a value above a limit stays above it."""
    return max(0, math.ceil(100*math.log10(max(x, 1)) - 1e-9)) if math.isfinite(x) else 999


def summary(r):
    """The state after the last hour: share of the objects with at least 3 passes that are within the limits, now and predicted."""
    n = r['hourly'][-1]['eligible']; out = dict(r['hourly'][-1], log=r['log'], seconds=r['seconds'], run_s=r['run_s'])
    for h, methods in r['later'].items():
        for m, rows in methods.items():
            best = {}
            for i, k, e, s in rows:
                if i not in best or k > best[i][0]:
                    best[i] = (k, e, s)
            out[f'ok{h}{m}'] = sum(e <= LIMITS[int(h)] for _, e, _ in best.values()); out[f'mid{h}{m}'] = sorted(e for _, e, _ in best.values())[len(best)//2] if best else None
            out[f'in{h}{m}'] = sum(e <= s for *_, e, s in rows)/len(rows) if rows else None
    return out


def missed(r):
    """Objects with at least 3 passes and no orbit at the end: how many, and how many of them had 3 passes inside one search for new objects."""
    o = r['options']; got = {x[0] for x in r['snaps'][-1]}; passes = {}
    for a, b, i, _ in r['passes']:
        passes.setdefault(i, []).append((a + b)/2)
    searches = [t for t in range(300, round(o['hours']*3600) + 1, 300) if t % round((o['every'] if t <= 7200 else o['late'])*3600) == 0]; lost = [p for i, p in passes.items() if len(p) >= 3 and i not in got]
    return len(lost), sum(any(sum(t - o['pool']*3600 < x <= t for x in p) >= 3 for t in searches) for p in lost)


def shown(r):
    N = r['objects']; first = [None]*N; passes = [[] for _ in range(N)]
    for a, b, i, c in r['passes']:
        passes[i].append(round(b))
    objects = []
    for i in range(N):
        born, k, e, s = None, [], [], []
        for j, snap in enumerate(r['snaps']):
            mine = [x for x in snap if x[0] == i]
            if mine:
                x = max(mine, key=lambda x: x[1]); born = j if born is None else born; k.append(x[1]); e.append(level(x[2])); s.append(level(x[3]))
            elif born is not None:
                k.append(0); e.append(0); s.append(0)
        steps = [[j, v] for j, v in enumerate(k) if j == 0 or v != k[j - 1]]
        objects.append(dict(p=passes[i], b=born, k=steps, e=e, s=s))
    return dict(cameras=r['cameras'], objects=objects, end=summary(r), missed=missed(r), hourly=r['hourly'], options=r['options'])


def main(folder, out, batch=None):
    runs = [json.loads(p.read_text(encoding='utf-8')) for p in sorted(Path(folder).glob('cameras-*.json'))]; main_runs = sorted((r for r in runs if r['draw'] == 0 and r['seed'] == 42), key=lambda r: r['cameras'])
    data = dict(runs=[shown(r) for r in main_runs], draws=[dict(cameras=r['cameras'], draw=r['draw'], seed=r['seed'], end=summary(r)) for r in runs], quoted=QUOTED, batch=summary(json.loads(Path(batch).read_text(encoding='utf-8'))) if batch else None)
    text = (HERE/'page_template.html').read_text(encoding='utf-8'); assert text.count('/*DATA*/null') == 1
    Path(out).write_text(text.replace('/*DATA*/null', json.dumps(data, separators=(',', ':'))), encoding='utf-8'); print(out, Path(out).stat().st_size//1024, 'KB', [(r['cameras'], 'missed, of these with 3 passes in one search', missed(r)) for r in main_runs])
    for d in data['draws']:
        print(d['cameras'], d['draw'], {k: (round(v, 3) if isinstance(v, float) else v) for k, v in d['end'].items()})


if __name__ == '__main__':
    main(*sys.argv[1:])
