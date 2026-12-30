"""Actual native mask entry, full background occlusion, return, and departure."""
import json
import argparse
from pathlib import Path
import subprocess
import sys
import time
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from adapter.live_world import atomic_json
from replay.annotations import mask_labels
import numpy as np


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--probe',action='store_true');parser.add_argument('--name',default='native-occlusion-control');parser.add_argument('--distance',type=float,default=100);parser.add_argument('--yaw',type=float,default=0);parser.add_argument('--width',type=int,default=128)
    parser.add_argument('--background',action='store_true');parser.add_argument('--start-empty',action='store_true')
    parser.add_argument('--blank-frames',type=int,default=1)
    args=parser.parse_args();output=ROOT/'outputs'/args.name
    output.mkdir(exist_ok=False);(output/'queue').mkdir();(output/'ack').mkdir()
    runtime=ROOT/'dist/runtime-streaming-mask16-occlusion-v2/Windows/BastionSim/Binaries/Win64/BastionSim-Win64-Shipping.exe'
    package=ROOT/'model-packages/nasa-bennu-shaped/package.json'
    count=args.blank_frames+1 if args.probe and args.start_empty else (2 if args.probe else 45)
    atomic_json(output/'live.json',dict(schema_version=1,expected_frames=count,fps=30))
    process=None;results=[];started=time.monotonic()
    try:
        for index in range(count):
            scene=dict(schema_version=1,frame_index=index,snapshot_id=f'frame-{index:06d}',timestamp_s=index/30,
                width=args.width,height=args.width,camera=dict(position_m=[0,0,0],rotation_deg=[0,args.yaw,0],horizontal_fov_deg=30),
                objects=[dict(package=str(package),instance_id=500,required=True,position_m=[args.distance,0 if args.probe or 15<=index<=28 else 100,0],rotation_deg=[0,0,0])],
                backgrounds=[dict(package=str(package),required=True,position_m=[50,0 if 19<=index<=24 else 20,0],rotation_deg=[0,0,0],scale_xyz=[3,3,3])],
                unoccluded_mask_capture=True,startup_min_lit_target_pixels=0)
            if args.probe and not args.background:scene['backgrounds']=[]
            if args.probe and args.start_empty and index<args.blank_frames:scene['objects'][0]['position_m'][1]=100
            atomic_json(output/'queue'/f'{index:06d}.json',scene)
            if process is None:
                process=subprocess.Popen([str(runtime),'/Game/Runtime/BastionRuntime',f'-BastionLive={output}',
                    '-unattended','-RenderOffscreen','-nosound','-nosplash','-windowed'],cwd=runtime.parent,
                    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            path=output/'ack'/f'{index:06d}.json'
            while not path.exists():
                if process.poll() is not None or time.monotonic()-started>120:raise RuntimeError('Native controlled occlusion capture failed')
                time.sleep(.01)
            native=json.loads(path.read_text());visible=native['visible_pixel_counts'].get('500',0);potential=native['unoccluded_pixel_counts'].get('500',0)
            _,_,labels=mask_labels(output/'frames'/f'{index:06d}'/native['instance_mask'],'R+256*G')
            _,_,unoccluded=mask_labels(output/'frames'/f'{index:06d}'/native['unoccluded_instance_mask'],'R+256*G')
            assert np.count_nonzero(labels==500)==visible and np.count_nonzero(unoccluded==500)==potential
            results.append(dict(frame=index,visible=visible,unoccluded=potential))
        assert process.wait(timeout=60)==0
        if args.probe:
            print(json.dumps(dict(probe=True,results=results)));assert any(r['visible']>0 and r['unoccluded']>0 for r in results);return
        assert all(r['visible']>0 for r in results[15:19]+results[25:29])
        assert all(r['visible']==0 and r['unoccluded']>0 for r in results[19:25])
        assert all(r['visible']==r['unoccluded']==0 for r in results[:15]+results[29:])
        session=json.loads((output/'native-session.json').read_text())
        assert session['scene_initializations']==1
        report=dict(evidence_kind='project-validated',passed=True,scope='128px proof-local controlled native masks; not orbital scene or month coverage',
            masks=results,occlusion_frames=[19,24],scene_initializations=1,local_label=500)
        (ROOT/'docs/validation/native-occlusion.json').write_text(json.dumps(report,indent=2)+'\n')
        print(json.dumps({k:v for k,v in report.items() if k!='masks'}))
    finally:
        if process and process.poll() is None:process.kill();process.wait()


if __name__=='__main__':main()
