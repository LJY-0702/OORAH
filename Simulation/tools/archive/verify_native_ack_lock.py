"""Exercise the real Windows sharing violation at the native acknowledgement seam."""
import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from adapter import live_world
from contracts.validate import ContractError


def main():
    folder=Path(tempfile.mkdtemp(dir=ROOT/'outputs'))
    path=folder/'ack.json';path.write_text('{"status":"success","frame_index":1}')
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.CreateFileW.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,wintypes.LPVOID,wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
    kernel.CreateFileW.restype=wintypes.HANDLE
    kernel.CloseHandle.argtypes=[wintypes.HANDLE]
    handle=kernel.CreateFileW(str(path),0x80000000,0,None,3,0,None)
    assert handle!=wintypes.HANDLE(-1).value,ctypes.get_last_error()
    timer=threading.Timer(.2,lambda:kernel.CloseHandle(handle));timer.start()
    started=time.monotonic()
    try:
        reader=getattr(live_world,'read_capture_ack',live_world.read)
        result=reader(path)
        elapsed=time.monotonic()-started
        assert result['status']=='success' and elapsed>=.15
    finally:timer.join()
    path.write_text('{"duplicate":1,"duplicate":2}')
    try:reader(path)
    except ContractError as error:assert 'Duplicate JSON key' in str(error)
    else:raise AssertionError('Invalid native JSON must fail immediately')
    handle=kernel.CreateFileW(str(path),0x80000000,0,None,3,0,None)
    assert handle!=wintypes.HANDLE(-1).value
    started=time.monotonic()
    try:
        try:reader(path,timeout=.1)
        except ContractError as error:assert isinstance(error.__cause__,PermissionError)
        else:raise AssertionError('Permanent lock must not silently pass')
        bounded=time.monotonic()-started
        assert .09<=bounded<.5,bounded
    finally:kernel.CloseHandle(handle)
    report=dict(evidence_kind='project-validated',passed=True,scope='real exclusive Windows file lock, delayed acknowledgement read, bounded permanent lock failure, strict duplicate-key rejection',lock_wait_s=elapsed,permanent_lock_timeout_s=bounded)
    (ROOT/'docs/validation/native-ack-lock.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report))


if __name__=='__main__':main()
