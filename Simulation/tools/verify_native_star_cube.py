"""Native fixed image sky: six directions, seam, translation and target mask."""
import json
import math
from pathlib import Path
import subprocess
import sys
import time
import numpy as np
from PIL import Image
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from assets.fixed_star_cube import FACES,write_fixed_star_cube
from adapter.geometry import object_pose
from adapter.live_world import atomic_json


def verify_results(output):
    session=json.loads((output/'native-session.json').read_text())
    assert session['status']=='success' and session['scene_initializations']==1 and session['completed_frames']==9
    images=[];counts=[]
    for i in range(9):
        native=json.loads((output/'ack'/f'{i:06d}.json').read_text())
        images.append(np.asarray(Image.open(output/'frames'/f'{i:06d}'/native['rgb'])))
        counts.append(native['visible_pixel_counts'].get('500',0))
    brightness=[int(image[116:140,116:140,:3].max()) for image in images[:7]]
    assert min(brightness)>20,brightness
    # Native tonemapping can dither RGB by two byte levels between captures.
    spots=[np.argwhere(image[:,:,:3].max(axis=2)>20) for image in (images[0],images[7])]
    assert np.array_equal(spots[0],spots[1]),'Camera translation changed fixed sky projection'
    delta=int(np.abs(images[0][:,:,:3].astype(int)-images[7][:,:,:3].astype(int)).max())
    assert delta<=2,delta
    assert counts[0]==0 and counts[8]>0,'Sky background changed target-mask semantics'
    report=dict(evidence_kind='project-validated',passed=True,scope='native six-face rotation, edge view, camera translation and target mask fixture',
        centre_brightness=brightness,translation_star_pixels_identical=True,translation_max_rgb_delta=delta,target_pixels=counts[8],scene_initializations=1)
    (ROOT/'docs/validation/native-fixed-star-cube.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report))


def main():
    name=sys.argv[sys.argv.index('--name')+1] if '--name' in sys.argv else 'native-fixed-star-cube'
    output=ROOT/'outputs'/name
    if '--verify-existing' in sys.argv:verify_results(output);return
    output.mkdir(exist_ok=False);(output/'queue').mkdir();(output/'ack').mkdir()
    directions=[n for _,n,_,_ in FACES]+[[2**-.5,-2**-.5,0]]
    catalogue=[dict(hip=i,vmag=1) for i in range(len(directions))]
    apparent=dict(timestamp_utc='2026-10-12T00:00:00Z',stars=[dict(hip=i,apparent_direction_gcrs=d) for i,d in enumerate(directions)])
    sky=write_fixed_star_cube(output/'sky',apparent,catalogue,.006,size=512,radius_m=1e8)
    pose=object_pose(dict(position_m=[0,0,0],quaternion_body_to_world_xyzw=[0,0,0,1]),sky,[0,0,0])
    rotations=[[0,0,0],[0,90,0],[0,180,0],[0,270,0],[90,0,0],[-90,0,0],[0,45,0],[0,0,0],[0,0,0]]
    atomic_json(output/'live.json',dict(schema_version=1,expected_frames=len(rotations),fps=30))
    runtime=ROOT/'dist/runtime-streaming-mask16-occlusion-v2/Windows/BastionSim/Binaries/Win64/BastionSim-Win64-Shipping.exe'
    process=None;images=[];counts=[];started=time.monotonic()
    try:
        for index,rotation in enumerate(rotations):
            center=[1000,2000,500] if index==7 else [0,0,0]
            scene=dict(schema_version=1,frame_index=index,snapshot_id=f'frame-{index:06d}',timestamp_s=index/30,width=256,height=256,
                camera=dict(position_m=center,rotation_deg=rotation,horizontal_fov_deg=30),startup_min_lit_target_pixels=0,
                objects=[dict(package=str(ROOT/'model-packages/nasa-bennu-shaped/package.json'),instance_id=500,required=True,
                    position_m=[100,0 if index==8 else 50,0],rotation_deg=[0,0,0])],
                backgrounds=[dict(package=str(output/'sky/package.json'),required=True,**dict(pose,position_m=center))])
            atomic_json(output/'queue'/f'{index:06d}.json',scene)
            if process is None:process=subprocess.Popen([str(runtime),'/Game/Runtime/BastionRuntime',f'-BastionLive={output}',
                '-unattended','-RenderOffscreen','-nosound','-nosplash','-windowed'],cwd=runtime.parent,
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            ack=output/'ack'/f'{index:06d}.json'
            while not ack.exists():
                if process.poll() is not None or time.monotonic()-started>180:raise RuntimeError('Native sky cube did not acknowledge frame')
                time.sleep(.01)
            native=json.loads(ack.read_text());assert native['status']=='success'
            images.append(np.asarray(Image.open(output/'frames'/f'{index:06d}'/native['rgb'])))
            counts.append(native['visible_pixel_counts'].get('500',0))
        assert process.wait(timeout=60)==0
        verify_results(output)
    finally:
        if process and process.poll() is None:process.kill();process.wait()


if __name__=='__main__':main()
