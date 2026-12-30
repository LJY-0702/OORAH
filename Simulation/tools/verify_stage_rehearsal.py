"""Rehearse the stage demo with run_stage.py on a designed world: a normal run, then every fault, on one port without cleanup.

    python Simulation/tools/verify_stage_rehearsal.py [--world <folder>] [--cases none slow disconnect silent corrupt wrong-world]

Each run must finish with the catalogue of the first one. The page is read over HTTP as a browser does. One run takes about
95 s on the development laptop. Runs stay in --output-root; retire them with trash.py.
"""
import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from od import data
from stage.simulated_phone import FAULTS
from tools.rehearse_stage import play

DEADLINE_S, LABEL_S = 30, 10
REASONS = {'slow': '超過時限', 'disconnect': '中斷', 'silent': '沒有回應', 'corrupt': '損壞', 'wrong-world': '別的世界'}


def rehearse(a, fault, earlier):
    """Follows the page of one run to its end. Returns what was seen."""
    options = ['--world', a.world, '--port', a.port, '--output-root', a.output_root, '--phone-fault', fault, '--phone-delay', 300, '--phone-deadline', DEADLINE_S]
    r = play(options + (['--rehearsal', earlier] if earlier else []))
    label, moved = None, None
    for k, (s, t) in enumerate(zip(r['seen'], r['times'])):
        if not k or s['texts']['phoneState'] != r['seen'][k - 1]['texts']['phoneState']:
            if s['backup']:
                label = label or t
            else:
                moved = t
    return dict(r, total=r['total_s'], label=label and moved and label - moved)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--world', type=Path, default=ROOT / 'outputs' / 'designed-world-1')
    ap.add_argument('--cases', nargs='+', choices=FAULTS, default=['none', 'slow', 'disconnect', 'corrupt', 'wrong-world'])
    ap.add_argument('--output-root', type=Path, default=ROOT / 'outputs' / 'stage 彩排')
    ap.add_argument('--port', type=int, default=8766)
    a = ap.parse_args()
    if not (a.world / 'scenario.json').is_file():
        print(f'FAIL: no world in {a.world}; make it with build_designed_world.py --seed 1, or give --world')
        return 1
    checks, first = [], None

    def check(name, ok, detail=''):
        checks.append(bool(ok))
        print(f'{"PASS" if ok else "FAIL"}: {name}' + (f'\n{detail}' if detail and not ok else ''), flush=True)

    for fault in a.cases:
        r = rehearse(a, fault, first)
        last = r['seen'][-1] if r['seen'] else {}
        if not last.get('result'):
            check(f'{fault}: reaches a result', False, str(last))
            continue
        folder, texts = a.output_root / last['run_id'], last['texts']
        print(f'      {fault}: {r["total"]:.0f} s; {texts["found"]}, orbits {texts["big"]}, {texts["precision"]}; {texts["source"]}; {texts["rehearsal"]}')
        percent = [s['percent'] for s in r['seen']]
        check(f'{fault}: reaches a result, progress only rises', percent == sorted(percent) and percent[-1] == 100, str(percent))
        check(f'{fault}: no result shown before 100%', all(bool(s['result']) == (s['percent'] == 100) for s in r['seen']))
        check(f'{fault}: page stays until stopped, then ends cleanly', r['alive'] and r['code'] == 0, str(r['code']))
        if fault == 'none':
            check('none: the phone share is used', not last['backup'])
        else:
            check(f'{fault}: backup shown with its reason', last['backup'] and REASONS[fault] in texts['source'], texts['source'])
            wait = r['label'] or 1e9
            check(f'{fault}: {wait:.1f} s after the last news of the phone' + (f' (deadline {DEADLINE_S} s)' if fault == 'slow' else ''),
                  wait <= LABEL_S + (DEADLINE_S if fault == 'slow' else 0))
        orbits = data.read_catalogue(folder / 'result' / 'catalogue.json')['orbits']
        if first is None:
            first, reference = folder, orbits
        else:
            check(f'{fault}: the catalogue of the first run', orbits == reference and '分組全部相同' in texts['rehearsal'], texts['rehearsal'])
    print(f'{sum(checks)}/{len(checks)} passed')
    return 0 if all(checks) else 1


if __name__ == '__main__':
    raise SystemExit(main())
