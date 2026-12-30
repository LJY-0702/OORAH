"""Reproducibility helpers: SHA-256 of inputs, git commit/dirty state, console progress bar."""
import hashlib
from pathlib import Path
import subprocess


def sha256_file(path,block=1<<20):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        while chunk:=f.read(block):h.update(chunk)
    return h.hexdigest()


def git_state(root):
    """commit hash, exact tag if any, and whether tracked/untracked (non-ignored) files differ from HEAD.
    lab-reports/ is excluded: a failed run writes BUG.md there and that must not block the next run."""
    def run(*a):return subprocess.run(['git','-C',str(root),*a],capture_output=True,text=True,check=True).stdout.strip()
    try:
        commit=run('rev-parse','HEAD');dirty=bool(run('status','--porcelain','--','.',':(exclude)lab-reports'))
        tag=subprocess.run(['git','-C',str(root),'describe','--tags','--exact-match'],capture_output=True,text=True).stdout.strip() or None
    except (subprocess.CalledProcessError,FileNotFoundError) as error:
        raise RuntimeError(f'Cannot determine program version from git: {error}')
    return dict(commit=commit,dirty=dirty,tag=tag)


def require_clean(state,allow_dirty=False):
    """Refuse generation from uncommitted code. allow_dirty is for engineering runs and is recorded."""
    if state['dirty'] and not allow_dirty:
        raise RuntimeError('Working tree has uncommitted changes; commit first or pass --allow-dirty (recorded in manifest)')
    return dict(state,oracle_dirty_override=bool(state['dirty'] and allow_dirty))


def progress_line(done,total,wall_s,width=30):
    fraction=0 if total<=0 else min(1.0,max(0.0,done/total));filled=int(round(fraction*width))
    return f"[{'#'*filled}{'-'*(width-filled)}] {fraction*100:.1f}% sim {done:.1f}/{total:.1f}s wall {wall_s:.0f}s"
