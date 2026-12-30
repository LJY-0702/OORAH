"""Windows-safe spool packet read/delete.

A consumed packet is already fully decoded and persisted before deletion, so a
transient sharing violation on delete (another process such as an antivirus or
indexer holding the file without FILE_SHARE_DELETE) must not abort recording.
Deletion is retried briefly, then deferred and re-swept; the deferred set is
bounded and every retry/deferral is counted for the run manifest.
"""
from collections import deque
from pathlib import Path
import time

# ERROR_ACCESS_DENIED(5) also appears for delete-pending files; 32 sharing, 33 lock violation.
TRANSIENT_WINERRORS = (5, 32, 33)


def transient(error):
    """Sharing/delete-pending violations. open() goes through the C runtime on Windows and reports only errno 13
    (no winerror), so a PermissionError without winerror is treated as the same transient condition."""
    if not isinstance(error, PermissionError):
        return False
    winerror = getattr(error, 'winerror', None)
    return winerror in TRANSIENT_WINERRORS or (winerror is None and error.errno == 13)


def read_packet(path, budget_s=5.0, sleep=time.sleep):
    """Read a published packet; retry only transient Windows sharing errors."""
    deadline = time.monotonic() + budget_s; delay = .01
    while True:
        try:
            return Path(path).read_bytes()
        except PermissionError as error:
            if not transient(error) or time.monotonic() >= deadline: raise
            sleep(delay); delay = min(delay * 2, .2)


class SpoolDeleter:
    def __init__(self, limit=256, quick_attempts=3, quick_delay_s=.02, sleep=time.sleep):
        self.pending = deque(); self.limit = limit; self.quick_attempts = quick_attempts
        self.quick_delay_s = quick_delay_s; self.sleep = sleep
        self.retries = 0; self.deferred_total = 0; self.max_pending = 0

    def _try(self, path):
        try:
            Path(path).unlink()
        except FileNotFoundError:
            pass
        except PermissionError as error:
            if not transient(error): raise
            self.retries += 1; return False
        return True

    def remove(self, path):
        for attempt in range(self.quick_attempts):
            if self._try(path): break
            if attempt + 1 < self.quick_attempts: self.sleep(self.quick_delay_s * (attempt + 1))
        else:
            self.pending.append(Path(path)); self.deferred_total += 1
        self.sweep()
        if len(self.pending) > self.limit:
            raise RuntimeError(f'{len(self.pending)} consumed spool packets still locked by another process; '
                               f'oldest {self.pending[0]}; stopped explicitly to bound disk use')

    def sweep(self):
        for _ in range(len(self.pending)):
            path = self.pending.popleft()
            if not self._try(path): self.pending.append(path)
        self.max_pending = max(self.max_pending, len(self.pending))

    def drain(self, budget_s=30.0):
        deadline = time.monotonic() + budget_s
        while self.pending and time.monotonic() < deadline:
            self.sweep()
            if self.pending: self.sleep(.1)
        return self.report()

    def report(self):
        return dict(delete_retries=self.retries, delete_deferred=self.deferred_total,
                    max_deferred_pending=self.max_pending, still_locked=[str(p) for p in self.pending])
