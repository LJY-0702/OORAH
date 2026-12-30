"""Reproducibility helpers: SHA-256 of inputs, git commit/dirty state, and progress(), the only way tools report progress."""
import atexit
import hashlib
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import unicodedata


def sha256_file(path,block=1<<20,on_block=None):
    """on_block(bytes_read) is called after each block, for progress display."""
    h=hashlib.sha256()
    with open(path,'rb') as f:
        while chunk:=f.read(block):
            h.update(chunk)
            if on_block:on_block(len(chunk))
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


# Read by tools/lab/Lab-Menu.ps1, which draws the first kind on one line and keeps only the second kind in the log.
PROGRESS_LINE='##progress## '
PROGRESS_END='##progress-end## '
PROGRESS_PARENT='BASTION_PROGRESS_PARENT'  # process id of the menu or the stage control; only its direct children send marked lines


def columns(text):
    """Width on a console: Chinese characters take two columns."""
    return sum(2 if unicodedata.east_asian_width(c) in 'WF' else 1 for c in text)


def fit(text,limit):
    used=0
    for i,c in enumerate(text):
        used+=columns(c)
        if used>limit:return text[:i]
    return text


def _clock(seconds):
    s=int(round(seconds));return f'{s//3600}:{s//60%60:02d}:{s%60:02d}'


def progress_line(stage,done,total,used_s,left_s=None,note='',width=20):
    fraction=1.0 if total<=0 else min(1.0,max(0.0,done/total));filled=int(fraction*width)
    # Rounded down, so 100 % is never shown before the end.
    percent='100%' if fraction==1 else f'{math.floor(fraction*1000+1e-9)/10:.1f}%'
    left='--' if left_s is None else _clock(left_s)
    return f"{stage} {percent} [{'#'*filled}{'-'*(width-filled)}] 已用 {_clock(used_s)} 剩餘約 {left} {note}".rstrip()


def read_progress(line):
    """(percentage, whether the stage ended) of a line that ProgressBar wrote into a pipe; None for any other line."""
    m=re.match(rf'(?:{PROGRESS_LINE}|{PROGRESS_END})?.*?(\d+(?:\.\d+)?)%(?: \[#*-*\] 已用 |(，用時 ))',line)
    return (float(m[1]),m[2] is not None) if m else None


class _Above:
    """A console stream whose ordinary output first clears the progress line, so messages are never glued to it."""
    bars=[]  # every bar of this process that draws in the console: a tool called by another tool has its own
    def __init__(self,stream):self._stream=stream
    def __getattr__(self,name):return getattr(self._stream,name)
    def write(self,text):
        if text:
            for bar in self.bars:bar.clear()
        return self._stream.write(text)


class ProgressBar:
    """One stage at a time. A stage starts with its first update, and ends at 100 % or when another stage starts.

    Console: one line, drawn over itself. Direct child of the lab menu or the stage control: marked lines. Anything else (file, pipe, CI): a line per 10 %.
    Every stage closes with one ordinary line. now, write and mode are replaced in tests."""
    DRAW_S=.1

    def __init__(self,now=time.monotonic,write=None,mode=None):
        self.now,self.write,self.mode=now,write or self._write,mode or self._mode
        self.stage,self.ended,self.drawn,self.last=None,True,0,()

    @staticmethod
    def _mode():
        if os.environ.get(PROGRESS_PARENT)==str(os.getppid()):return 'menu'
        return 'console' if sys.stderr.isatty() else 'lines'

    @staticmethod
    def _write(text):
        sys.stdout.flush()  # keep the order when both streams go to one place
        stream=sys.stderr._stream if isinstance(sys.stderr,_Above) else sys.stderr
        stream.write(text);stream.flush()

    def _draw(self,text):
        """Over the line shown now, in one write; one column is left free so the line cannot wrap."""
        try:limit=os.get_terminal_size(sys.stderr.fileno()).columns-1
        except (OSError,ValueError):limit=79
        text=fit(text,limit);width=columns(text)
        self.write('\r'+text+' '*max(0,min(self.drawn,limit)-width));self.drawn=width

    def clear(self):
        if self.drawn:self._draw('');self.write('\r');self.drawn=0

    def update(self,stage,done,total,note=''):
        if sys.stderr is None or sys.stdout is None:return  # pythonw
        now=self.now()
        if stage!=self.stage or (self.ended and done<total):
            self.close()
            self.stage,self.ended,self.first,self.done,self.started,self.shown,self.tenth,self.out=stage,False,done,done,now,None,-1,self.mode()
            if self.out=='console':
                if self not in _Above.bars:_Above.bars.append(self);atexit.register(lambda:self.drawn and self.write('\n'))
                if not isinstance(sys.stderr,_Above):sys.stderr=_Above(sys.stderr)
                if not isinstance(sys.stdout,_Above) and sys.stdout.isatty():sys.stdout=_Above(sys.stdout)
        if self.ended:return
        self.done=done=max(done,self.done);used=now-self.started;self.last=(done,total)
        if total<=0 or done>=total:return self._end(f'{stage} 100%，用時 {_clock(used)}')
        tenth=int(10*done/total)
        if self.out=='lines':
            if tenth==self.tenth:return
        elif self.shown is not None and now-self.shown<self.DRAW_S:return
        self.tenth,self.shown=tenth,now
        left=used*(total-done)/(done-self.first) if done>self.first else None  # what a resumed run did earlier has no time here
        text=progress_line(stage,done,total,used,left,note)
        if self.out=='console':self._draw(text)
        else:self.write((PROGRESS_LINE if self.out=='menu' else '')+text+'\n')

    def close(self):
        """End a stage that did not reach 100 %."""
        if self.ended:return
        done,total=self.last
        self._end(f"{self.stage} 停在 {math.floor(1000*done/total)/10:.1f}%，用時 {_clock(self.now()-self.started)}")

    def _end(self,text):
        self.ended=True
        if self.out=='console':self._draw(text);self.write('\n');self.drawn=0
        else:self.write((PROGRESS_END if self.out=='menu' else '')+text+'\n')


progress=ProgressBar().update  # progress(stage, done, total, note='')


def progress_env():
    """Environment for a child process that shares our output and may show its own progress there."""
    env=dict(os.environ)
    if env.get(PROGRESS_PARENT)==str(os.getppid()):env.update({PROGRESS_PARENT:str(os.getpid()),'PYTHONUTF8':'1'})
    return env
