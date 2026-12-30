"""The whole chain of v2 in one command, small: world -> images -> M1 -> M2 ... M5 -> catalogue -> score -> stage page.

    python -B Simulation/tools/run_small_chain.py [--setup-cache <Simulation/.setup-cache>] [-- --open --phone-fault disconnect ...]

1. World (once, about 80 s): development seed 1 under the conditions of designed-world-v3.json with 3 eligible objects and 2 others
   instead of 65 and 65. Needs GMAT and jplephem, so use python313-embed. --world <folder> takes an existing world instead.
2. Images and M1 (once): run_image_chain.py, one image per second around the passes, with noise; --objects makes only some objects.
3. The stage: run_stage.py with these spots. It computes M2 to M5 and the score while the page is shown. What follows `--` goes to it;
   the phone is simulated unless --phone says otherwise. Ctrl+C ends it.

The same command again goes straight to the stage. After a change of M1 or of the image programs run_image_chain.py refuses the old
images: give --images <new folder>. Few objects say nothing about 07; the page shows that the world has fewer than it asks for.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # embedded Python ignores the script folder
from tools import run_stage

SPEC = ROOT / 'scenarios' / 'specs' / 'designed-world-v3.json'
SEED, ELIGIBLE, OTHERS = 1, 3, 2        # a development seed (07 section 3)


def small_spec():
    """The tracked conditions, with fewer objects."""
    spec = json.loads(SPEC.read_text(encoding='utf-8'))
    spec['selection'] = dict(eligible=ELIGIBLE, bystanders=OTHERS)
    spec['conditions']['eligible_count'] = [ELIGIBLE, spec['conditions']['eligible_count'][1]]
    return spec


def tool(name, *args):
    """Runs another tool to its end; its progress and errors go to this console."""
    code = subprocess.run([sys.executable, '-X', 'utf8', '-B', str(ROOT / 'tools' / name), *map(str, args)]).returncode
    if code:
        raise RuntimeError(f'{name} 沒有完成（結束碼 {code}），原因見上方')


def world_folder(folder, cache, allow_dirty=False):
    """Builds the small world when there is none."""
    if (folder / 'scenario.json').is_file() and (folder / 'native' / 'trajectory.bin').is_file() and any((folder / 'measurements' / 'ideal').glob('l1-*.npz')):
        return
    if folder.exists():
        raise ValueError(f'{folder} 不是完整的世界；用 trash.py 移走後再執行，或用 --world 指定別的')
    with tempfile.TemporaryDirectory() as tmp:
        spec = Path(tmp) / 'designed-world-v3-small.json'
        spec.write_text(json.dumps(small_spec(), ensure_ascii=False, indent=1), encoding='utf-8')
        tool('build_designed_world.py', '--seed', SEED, '--spec', spec, '--output', folder, '--workers', 2, '--setup-cache', cache, *(['--allow-dirty'] if allow_dirty else []))


def images(world, folder, stars, cache, every=10, workers=2, objects=None):
    """Images and M1 with noise; what is there already is kept. Returns the spots, <folder>/noisy/detections.npz."""
    tool('run_image_chain.py', '--world', world, '--output', folder, '--stars', stars, '--hipparcos', cache / 'environment-assets' / 'hipparcos.fits', '--noise', 'noisy',
         '--every', every, '--target-free', 5, 10, '--images-only', '--workers', workers, *(['--objects', *objects] if objects else []))
    return folder / 'noisy' / 'detections.npz'


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    cut = argv.index('--') if '--' in argv else len(argv)
    out = ROOT / 'outputs'
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--world', type=Path, default=out / 'small-world-1', help='built when absent')
    ap.add_argument('--images', type=Path, default=out / 'small-chain-1', help='output of run_image_chain.py')
    ap.add_argument('--stars', type=Path, default=out / 'stars-v12.npz', help='star cache; made when absent')
    ap.add_argument('--every', type=int, default=10, help='frames between images; 10 is one image per second at 10 Hz')
    ap.add_argument('--objects', type=int, nargs='+', help='make only the images of these objects; the others then count as not found')
    ap.add_argument('--setup-cache', type=Path, default=ROOT / '.setup-cache', help='a git worktree has none: give that of the main folder')
    ap.add_argument('--allow-dirty', action='store_true', help='build the world with uncommitted code')
    ap.add_argument('--workers', type=int, default=2)
    a = ap.parse_args(argv[:cut])
    try:
        world_folder(a.world, a.setup_cache, a.allow_dirty)
        spots = images(a.world, a.images, a.stars, a.setup_cache, a.every, a.workers, a.objects)
    except (ValueError, OSError, RuntimeError) as error:
        print(f'錯誤：{error}', file=sys.stderr)
        return 1
    return run_stage.main(['--world', str(a.world), '--detections', str(spots), '--workers', str(a.workers), *argv[cut + 1:]])


if __name__ == '__main__':
    raise SystemExit(main())
