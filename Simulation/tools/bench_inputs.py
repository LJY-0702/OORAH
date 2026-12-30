"""Make the git-ignored inputs of m4_bench.py / od_chain.py available in this checkout, checked by SHA-256.

    python Simulation/tools/bench_inputs.py                    # in a worktree: takes them from the main checkout
    python Simulation/tools/bench_inputs.py --source <folder>  # another computer: a copy of Simulation/outputs

The source folder has the same layout as Simulation/outputs. Order: --source, BASTION_DATA_ROOT, main checkout.
Files are hard-linked (copied when that is impossible), so they SHARE data with the source: never write to
them in place. A file that is already here is never replaced. Running again only checks.
Exit code: 0 everything present and correct, 1 otherwise (nothing is linked unless every input is correct).
"""
import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # embedded Python ignores the script folder
from adapter.fsutil import link_or_copy
from adapter.provenance import progress as show_progress, sha256_file
from tools.trash import _query_worktree_for_dir

REPO = ROOT.parent
MANIFEST = ROOT / 'dependencies' / 'bench-inputs.lock.json'


def default_source(repo):
    """BASTION_DATA_ROOT, else the outputs of the main checkout this worktree belongs to."""
    if os.environ.get('BASTION_DATA_ROOT'):
        return Path(os.environ['BASTION_DATA_ROOT'])
    found = _query_worktree_for_dir(str(repo))
    return Path(found[1] if found else repo) / 'Simulation' / 'outputs'


class Progress:
    def __init__(self, total):
        self.total, self.done = total, 0

    def add(self, n):
        self.done += n
        show_progress('核對檔案', self.done, self.total)


def problem(path, entry, progress):
    """None if the file matches the manifest, else what is wrong with it."""
    if not path.is_file():
        progress.add(entry['bytes'])
        return 'missing'
    size = path.stat().st_size
    if size != entry['bytes']:
        progress.add(entry['bytes'])
        return f'size {size}, expected {entry["bytes"]}'
    digest = sha256_file(path, on_block=progress.add)
    return None if digest == entry['sha256'] else f'SHA-256 {digest}, expected {entry["sha256"]}'


def place(src, dst, entry):
    """Link or copy under a temporary name first, so an interrupted copy never looks like an input."""
    partial = dst.with_name(dst.name + '.partial')
    partial.unlink(missing_ok=True)
    how = link_or_copy(src, partial)
    if how == 'copy' and sha256_file(partial) != entry['sha256']:
        raise OSError(f'copy of {src} is damaged; run again')
    if dst.exists():
        raise FileExistsError(f'{dst} appeared meanwhile; not replaced')
    partial.rename(dst)
    return how


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--source', type=Path, help='folder laid out like Simulation/outputs')
    ap.add_argument('--dest', type=Path, help='default: Simulation/outputs of this checkout')
    ap.add_argument('--manifest', type=Path, default=MANIFEST)
    a = ap.parse_args(argv)
    dest = a.dest or REPO / 'Simulation' / 'outputs'
    source = a.source or default_source(REPO)
    groups = json.loads(a.manifest.read_text(encoding='utf-8'))['groups']
    entries = [e for g in groups for e in g['files']]
    print(f'source: {source}\ndest:   {dest}')

    errors, bad = [], set()
    # od_chain.py reads every l1-*.npz in the folder, so an unlisted one would change the score.
    listed = {dest / e['path'] for e in entries}
    for folder in sorted({p.parent for p in listed if p.suffix == '.npz'}):
        errors += [f'{p}: not in the manifest, but od_chain.py would read it; move it away'
                   for p in sorted(folder.glob('*.npz')) if p not in listed]

    progress, todo = Progress(sum(e['bytes'] for e in entries)), []
    for e in entries:
        here = dest / e['path']
        if here.exists():
            wrong = problem(here, e, progress)
            if wrong:
                errors.append(f'{here}: {wrong}; kept as it is, move it away to get the right one')
            continue
        wrong = problem(source / e['path'], e, progress)
        if wrong:
            errors.append(f'{source / e["path"]}: {wrong}')
            bad.add(e['path'])
        todo.append(e)

    if errors:
        print('ERROR: inputs not ready, nothing was linked', file=sys.stderr)
        for line in errors:
            print(f'  {line}', file=sys.stderr)
        for g in groups:
            if any(e['path'] in bad for e in g['files']):
                print(f'\nTo get "{g["name"]}" back:', file=sys.stderr)
                for line in g['regenerate']:
                    print(f'  {line}', file=sys.stderr)
        return 1

    counts = {'link': 0, 'copy': 0}
    try:
        for e in todo:
            counts[place(source / e['path'], dest / e['path'], e)] += 1
    except OSError as error:
        print(f'ERROR: {error}', file=sys.stderr)
        return 1
    print(f'OK: {len(entries)} inputs correct ({counts["link"]} linked, {counts["copy"]} copied, '
          f'{len(entries) - len(todo)} already here). Shared data: never write to these files in place.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
