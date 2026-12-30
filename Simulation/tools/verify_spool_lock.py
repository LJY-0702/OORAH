"""Minimal reproduction of the v5 WinError 32 spool-delete failure and its fix.

On Windows a child process holds the packet open with CPython open(), whose
share mode omits FILE_SHARE_DELETE (same visibility as an external scanner).
Elsewhere the sharing violation is simulated. Writes a validation JSON.
Usage: python -B tools/verify_spool_lock.py [--report docs/validation/spool-lock-repro.json]
"""
import argparse, json, os, subprocess, sys, tempfile, time
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapter.spool import SpoolDeleter, read_packet

WINDOWS = os.name == 'nt'
HOLDER = "import sys,time;f=open(sys.argv[1],'rb');print('held',flush=True);time.sleep(float(sys.argv[2]))"


def hold(path, seconds):
    child = subprocess.Popen([sys.executable, '-c', HOLDER, str(path), str(seconds)], stdout=subprocess.PIPE, text=True)
    assert child.stdout.readline().strip() == 'held'
    return child


def sharing_violation():
    error = PermissionError(13, 'simulated sharing violation'); error.winerror = 32; return error


def simulated_unlink(locked_until):
    real = Path.unlink
    def unlink(self, *a, **k):
        if time.monotonic() < locked_until.get(str(self), 0): raise sharing_violation()
        return real(self, *a, **k)
    return unlink


def packet(folder, name):
    path = Path(folder) / name; path.write_bytes(b'\0' * 1024); return path


def run(folder):
    results = {}; locks = {}
    patch = mock.patch.object(Path, 'unlink', simulated_unlink(locks)) if not WINDOWS else mock.patch.object(Path, 'touch', Path.touch)
    with patch:
        def lock(path, seconds):
            if WINDOWS: return hold(path, seconds)
            locks[str(path)] = time.monotonic() + seconds; return None

        # 1. Reproduce: plain unlink fails exactly like v5.
        p = packet(folder, 'a.pkt'); child = lock(p, 1.0)
        try: Path(p).unlink(); results['baseline_reproduced'] = False
        except PermissionError as e: results['baseline_reproduced'] = getattr(e, 'winerror', None) == 32
        if child: child.wait()
        locks.pop(str(p), None); Path(p).unlink(missing_ok=True)

        # 2. Read still works while held (holder shares read), as in v5.
        p = packet(folder, 'b.pkt'); child = lock(p, .5)
        results['read_while_held'] = len(read_packet(p)) == 1024
        # 3. Short hold: remove() must not raise; drain() must delete it.
        d = SpoolDeleter(); d.remove(p); report = d.drain(5)
        if child: child.wait()
        results['short_hold_no_exception'] = True
        results['short_hold_deleted'] = not p.exists() and not report['still_locked']
        results['short_hold_report'] = report

        # 4. Long hold over several packets: bounded deferral raises explicitly.
        d = SpoolDeleter(limit=2, quick_attempts=1); held = []
        try:
            for i in range(3):
                q = packet(folder, f'c{i}.pkt'); held.append(lock(q, 3.0)); d.remove(q)
            results['overflow_raises'] = False
        except RuntimeError: results['overflow_raises'] = True
        for c in held:
            if c: c.wait()
        results['overflow_cleanup_after_release'] = not d.drain(5)['still_locked']

        # 5. Non-transient errors still propagate.
        e = PermissionError(13, 'denied'); e.winerror = 1314
        with mock.patch.object(Path, 'unlink', side_effect=e):
            try: SpoolDeleter().remove(Path(folder) / 'x.pkt'); results['non_transient_propagates'] = False
            except PermissionError: results['non_transient_propagates'] = True
    return results


def main():
    a = argparse.ArgumentParser(); a.add_argument('--report', type=Path); a = a.parse_args()
    with tempfile.TemporaryDirectory() as folder: results = run(folder)
    checks = {k: v for k, v in results.items() if isinstance(v, bool)}
    report = dict(test='spool packet delete under foreign sharing lock (v5 WinError 32)',
                  mode='windows_real_child_process_lock' if WINDOWS else 'simulated_winerror_32',
                  python=sys.version.split()[0], passed=all(checks.values()), checks=results)
    text = json.dumps(report, indent=2, ensure_ascii=False); print(text)
    if a.report: a.report.parent.mkdir(parents=True, exist_ok=True); a.report.write_text(text + '\n', encoding='utf-8')
    sys.exit(0 if report['passed'] else 1)


if __name__ == '__main__': main()
