"""Checks for bench_inputs.py with tiny synthetic files in a temp folder (no real data needed)."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import bench_inputs

FILES = {'run a/scenario.json': b'{"x":1}\r\n', 'run a/native/trajectory.bin': bytes(range(256)) * 9000, 'ideal/l1-0000.npz': b'angles'}


def make_source(root):
    for name, data in FILES.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


def make_manifest(path):
    entries = [dict(path=n, bytes=len(d), sha256=hashlib.sha256(d).hexdigest()) for n, d in FILES.items()]
    path.write_text(json.dumps(dict(groups=[dict(name='all', regenerate=['REBUILD-HINT'], files=entries)])), encoding='utf-8')
    return path


def run(*args, env_root=None):
    out = io.StringIO()
    env = {k: v for k, v in os.environ.items() if k != 'BASTION_DATA_ROOT'}
    if env_root:
        env['BASTION_DATA_ROOT'] = str(env_root)
    with patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = bench_inputs.main([str(a) for a in args])
    return code, out.getvalue()


def same(dest):
    return all((dest / n).read_bytes() == d for n, d in FILES.items())


def leftovers(dest):
    return [p for p in dest.rglob('*') if p.is_file() and p.relative_to(dest).as_posix() not in FILES]


def main():
    checks = []

    def check(name, ok, detail=''):
        checks.append(bool(ok))
        print(f'{"PASS" if ok else "FAIL"}: {name}' + (f'\n{detail}' if not ok else ''))

    with tempfile.TemporaryDirectory(prefix='verify_bench_inputs_') as tmp:
        tmp = Path(tmp)
        src, manifest = make_source(tmp / 'src'), make_manifest(tmp / 'manifest.json')
        base = ('--manifest', manifest, '--source', src)
        big = 'run a/native/trajectory.bin'

        code, out = run(*base, '--dest', tmp / 'link')
        check('hard link, progress reaches 100%', code == 0 and same(tmp / 'link') and '100%' in out
              and all(os.path.samefile(src / n, tmp / 'link' / n) for n in FILES), out)
        code, out = run(*base, '--dest', tmp / 'link')
        check('second run changes nothing', code == 0 and same(tmp / 'link'), out)
        code, out = run('--manifest', manifest, '--source', tmp / 'nowhere', '--dest', tmp / 'link')
        check('complete destination needs no source', code == 0, out)

        with patch('adapter.fsutil.os.link', side_effect=OSError('cross-device')):
            code, out = run(*base, '--dest', tmp / 'copy')
        check('copy fallback', code == 0 and same(tmp / 'copy') and not leftovers(tmp / 'copy')
              and not os.path.samefile(src / big, tmp / 'copy' / big), out)

        def broken_copy(a, b):
            Path(b).write_bytes(b'cut')
        with patch('adapter.fsutil.os.link', side_effect=OSError('cross-device')), patch('adapter.fsutil.shutil.copy2', broken_copy):
            code, out = run(*base, '--dest', tmp / 'cut')
        check('damaged copy is refused and never gets the final name', code == 1 and not any((tmp / 'cut' / n).exists() for n in FILES), out)
        code, out = run(*base, '--dest', tmp / 'cut')
        check('next run recovers from the damaged copy', code == 0 and same(tmp / 'cut') and not leftovers(tmp / 'cut'), out)

        code, out = run('--manifest', manifest, '--dest', tmp / 'env', env_root=src)
        check('BASTION_DATA_ROOT', code == 0 and same(tmp / 'env'), out)

        mine = tmp / 'differs' / 'run a/scenario.json'
        mine.parent.mkdir(parents=True)
        mine.write_bytes(b'{"x":2}\r\n')  # same size, other content
        code, out = run(*base, '--dest', tmp / 'differs')
        check('differing destination file is kept, nothing is linked', code == 1 and mine.read_bytes() == b'{"x":2}\r\n'
              and 'scenario.json' in out and not (tmp / 'differs' / big).exists(), out)

        extra = tmp / 'extra' / 'ideal/l1-0009.npz'
        extra.parent.mkdir(parents=True)
        extra.write_bytes(b'other run')
        code, out = run(*base, '--dest', tmp / 'extra')
        check('unlisted .npz next to the inputs is reported', code == 1 and 'l1-0009.npz' in out and extra.exists(), out)

        bad = make_source(tmp / 'bad')
        (bad / 'ideal/l1-0000.npz').write_bytes(b'Angles')
        (bad / big).unlink()
        code, out = run('--manifest', manifest, '--source', bad, '--dest', tmp / 'frombad')
        check('missing and mismatched source files named, with rebuild hint', code == 1 and 'missing' in out and 'trajectory.bin' in out
              and 'SHA-256' in out and 'l1-0000.npz' in out and 'REBUILD-HINT' in out and not (tmp / 'frombad').exists(), out)

        # Default source: the main checkout, found from a linked worktree.
        def git(*a):
            subprocess.run(['git', '-C', str(tmp / 'main'), '-c', 'user.name=v', '-c', 'user.email=v@example.com', *a], check=True, capture_output=True)
        make_source(tmp / 'main' / 'Simulation' / 'outputs')
        git('init')
        git('commit', '--allow-empty', '-m', 'init')
        git('worktree', 'add', str(tmp / 'wt'), '-b', 'wt')
        with patch.object(bench_inputs, 'REPO', tmp / 'wt'):
            code, out = run('--manifest', manifest)
        check('worktree finds the main checkout by itself', code == 0 and same(tmp / 'wt' / 'Simulation' / 'outputs'), out)

    # The committed manifest itself.
    groups = json.loads(bench_inputs.MANIFEST.read_text(encoding='utf-8'))['groups']
    entries = [f for g in groups for f in g['files']]
    names = [f['path'] for f in entries]
    check('committed manifest is well formed', len(names) == len(set(names)) and all(g['regenerate'] for g in groups)
          and all(len(f['sha256']) == 64 and f['bytes'] > 0 and '\\' not in f['path'] and '..' not in f['path'] for f in entries))
    source = (ROOT / 'prototypes/stage-demo/od_chain.py').read_text(encoding='utf-8')
    folders = {p.split('/')[0] for p in names}
    check('manifest covers the folders od_chain.py reads', folders and all(f'"{f}"' in source for f in folders)
          and any(n.endswith('/scenario.json') for n in names) and any(n.endswith('/native/trajectory.bin') for n in names))

    print(f'{sum(checks)}/{len(checks)} passed')
    return 0 if all(checks) else 1


if __name__ == '__main__':
    raise SystemExit(main())
