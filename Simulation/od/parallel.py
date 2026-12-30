"""Ordered map over worker processes."""
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
import os

DEFAULT_WORKERS = min(6, os.cpu_count() or 1)


@contextmanager
def pool_map(workers, setup=None, args=()):
    """Yields run(fn, jobs, progress=None, chunk=1) -> list in job order. setup(*args) runs once in every process.

    With one worker everything runs in this process. The number of workers never changes a result."""
    if workers > 1:
        with ProcessPoolExecutor(workers, initializer=setup, initargs=args) as pool:
            yield lambda fn, jobs, progress=None, chunk=1: _collect(pool.map(fn, jobs, chunksize=chunk), len(jobs), progress)
    else:
        if setup:
            setup(*args)
        yield lambda fn, jobs, progress=None, chunk=1: _collect(map(fn, jobs), len(jobs), progress)


def _collect(results, total, progress):
    out = []
    for x in results:
        out.append(x)
        if progress:
            progress(len(out) / total)
    return out
