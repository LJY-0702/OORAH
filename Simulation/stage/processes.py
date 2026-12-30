"""Child processes that stop together with every process they started, and with nothing else."""
import os
import signal
import subprocess
import sys

from adapter.provenance import PROGRESS_PARENT

WINDOWS = os.name == 'nt'


class Child:
    """A Python script. Its output lines (stdout and stderr) come from iterating over `lines`; its progress comes as marked lines."""

    def __init__(self, script, *args):
        own_group = dict(creationflags=subprocess.CREATE_NEW_PROCESS_GROUP) if WINDOWS else dict(start_new_session=True)
        self.process = subprocess.Popen([sys.executable, '-X', 'utf8', '-B', str(script), *map(str, args)], stdin=subprocess.DEVNULL,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace',
                                        env={**os.environ, PROGRESS_PARENT: str(os.getpid())}, **own_group)
        self.job = _Job(self.process) if WINDOWS else None
        self.lines = self.process.stdout

    def wait(self):
        return self.process.wait()

    def stop(self):
        """Ends the process and its descendants. Safe to call again."""
        if self.job:
            self.job.stop()
        else:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        self.process.wait()


if WINDOWS:
    import ctypes
    from ctypes import wintypes

    class _Limits(ctypes.Structure):        # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        _fields_ = [('process_time', ctypes.c_int64), ('job_time', ctypes.c_int64), ('flags', wintypes.DWORD),
                    ('min_set', ctypes.c_size_t), ('max_set', ctypes.c_size_t), ('processes', wintypes.DWORD),
                    ('affinity', ctypes.c_size_t), ('priority', wintypes.DWORD), ('scheduling', wintypes.DWORD),
                    ('io', ctypes.c_uint64 * 6), ('memory', ctypes.c_size_t * 4)]

    KILL_ON_JOB_CLOSE, EXTENDED_LIMITS = 0x2000, 9
    _kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    _kernel.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _kernel.CloseHandle.argtypes = [wintypes.HANDLE]

    class _Job:
        """Windows ends the members when the last handle closes, so also when the control program itself is killed."""

        def __init__(self, process):
            self.handle = _kernel.CreateJobObjectW(None, None)
            limits = _Limits(flags=KILL_ON_JOB_CLOSE)
            if not (self.handle and _kernel.SetInformationJobObject(self.handle, EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits))
                    and (_kernel.AssignProcessToJobObject(self.handle, int(process._handle)) or process.poll() is not None)):
                error = ctypes.WinError(ctypes.get_last_error())
                process.kill()
                raise error

        def stop(self):
            handle, self.handle = self.handle, None
            if handle:
                _kernel.CloseHandle(handle)
