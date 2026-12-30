"""The world shown on stage: the first of these seeds that meets the design conditions (08 section 4). Called by the lab job show-world.

    python -B Simulation/tools/build_show_world.py --seeds 301 302 303 --output <new folder> [--workers 4] [--release <record>]

Builds and checks one seed (build_designed_world.py, verify_designed_world.py) and stops when it meets every condition with at least 50 eligible objects:
that world becomes <output>/world. The next seed is used only when this one misses a condition; its folder stays as <output>/world-<seed>. No image, orbit
or score is made or read. A program that fails for another reason ends everything: that is a defect, not a reason for another seed.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys

TOOLS = Path(__file__).resolve().parent
MIN_ELIGIBLE = 50       # 07 section 3


def program(name, *args):
    return subprocess.run([sys.executable, '-B', str(TOOLS / name), *map(str, args)]).returncode


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--seeds', type=int, nargs='+', required=True); ap.add_argument('--output', type=Path, required=True, help='must not exist'); ap.add_argument('--workers', type=int, default=4)
    ap.add_argument('--release', type=Path, help='release record of the lab job; only for sealed seeds')
    a = ap.parse_args(argv)
    if a.output.exists():
        ap.error(f'{a.output} exists; choose a new folder')
    for seed in a.seeds:
        world = a.output / f'world-{seed}'; code = program('build_designed_world.py', '--seed', seed, '--output', world, '--workers', a.workers, *(['--release', a.release] if a.release else [])); record = world / 'designed-world.json'
        if not record.is_file():
            print(f'ERROR: seed {seed}: the world was not finished (exit code {code})', file=sys.stderr); return 1
        x = json.loads(record.read_text(encoding='utf-8')); eligible = x['conditions']['eligible_count']['actual']
        if x['status'] == 'passed' and eligible >= MIN_ELIGIBLE:
            if code or program('verify_designed_world.py', '--world', world):
                print(f'ERROR: seed {seed}: the check of the finished world failed', file=sys.stderr); return 1
            world.rename(a.output / 'world'); print(f'Show world: seed {seed}, {eligible} eligible objects', flush=True); return 0
        print(f'Seed {seed} misses the conditions ({eligible} eligible objects): ' + ', '.join(k for k, v in x['conditions'].items() if not v.get('ok')), flush=True)
    print('ERROR: no seed meets the conditions; the user decides what to do', file=sys.stderr)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
