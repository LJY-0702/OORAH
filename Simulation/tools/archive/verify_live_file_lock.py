"""Deterministically exercise a Windows mailbox publication/read sharing race."""
import argparse
import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import subprocess
import time


def dump(path,data):
    path.write_text(json.dumps(data),encoding='utf-8')


def run(runtime,scene,output):
    output.mkdir(parents=True,exist_ok=False)
    (output/'queue').mkdir();(output/'ack').mkdir()
    sample=json.loads(scene.read_text(encoding='utf-8'))
    sample.update(frame_index=0,snapshot_id='frame-000000',timestamp_s=0)
    dump(output/'live.json',dict(schema_version=1,expected_frames=2,fps=30))
    dump(output/'queue/000000.json',sample)
    process=subprocess.Popen([str(runtime.resolve()),'/Game/Runtime/BastionRuntime',f'-BastionLive={output.resolve()}',
        '-unattended','-RenderOffscreen','-nosound','-nosplash','-windowed'],cwd=runtime.resolve().parent,
        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    started=time.monotonic();handle=None
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.CreateFileW.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,ctypes.c_void_p,wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
    kernel.CreateFileW.restype=wintypes.HANDLE
    kernel.CloseHandle.argtypes=[wintypes.HANDLE]
    try:
        while not (output/'ack/000000.json').exists():
            if process.poll() is not None or time.monotonic()-started>90:
                raise RuntimeError('Initial frame failed before the file-lock probe')
            time.sleep(.01)
        sample.update(frame_index=1,snapshot_id='frame-000001',timestamp_s=1/30)
        temporary=output/'queue/000001.json.tmp'
        dump(temporary,sample)
        # Allow rename, deny concurrent read: simulate the publication window.
        handle=kernel.CreateFileW(str(temporary.resolve()),0x80000000,4,None,3,0x80,None)
        if handle==ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        temporary.replace(output/'queue/000001.json')
        time.sleep(.3)
        kernel.CloseHandle(handle);handle=None
        code=process.wait(timeout=60)
        result=json.loads((output/'native-session.json').read_text(encoding='utf-8'))
        report=dict(evidence_label='project-validated',passed=code==0 and result['status']=='success' and result['completed_frames']==2,
                    denied_read_duration_s=.3,native_result=result,exit_code=code)
        dump(output/'lock-probe.json',report)
        print(json.dumps(report))
        assert report['passed'], 'Mailbox should recover after a transient lock, without dropping or substituting the frame'
    finally:
        if handle:
            kernel.CloseHandle(handle)
        if process.poll() is None:
            process.kill();process.wait()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime',type=Path,required=True)
    parser.add_argument('--scene',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    run(args.runtime,args.scene,args.output)
