"""One real Shipping frame: apparent stellar centre against camera projection."""
import json
import hashlib
import math
from pathlib import Path
import subprocess
import sys
import warnings
import uuid

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from astropy.utils.exceptions import AstropyWarning
from PIL import Image
from adapter.astronomy import Astronomy, read_hipparcos
from adapter.geometry import S, UE_CAMERA_TO_CV, cross, normalized, object_pose, product, rotator, transpose
from assets.apparent_stars import write_star_package


def main():
    warnings.filterwarnings('ignore',message='Invalid keyword for column.*',category=AstropyWarning)
    cache=ROOT/'.setup-cache/environment-assets'
    star=next(r for r in read_hipparcos(cache/'hipparcos.fits') if r['hip']==2021)
    apparent=Astronomy(cache/'de440s.bsp',[star],'2026-10-12T00:00:00').frame(0,[6878137,0,0],[0,7600,0])
    folder=ROOT/'BastionSim/Saved/Debug/visual-realism'/('star-projection-'+uuid.uuid4().hex[:8])
    folder.mkdir(parents=True,exist_ok=False)
    width=1024;fov=5;focal=width/(2*math.tan(math.radians(fov)/2))
    package=write_star_package(folder/'stars',apparent,[star],math.atan(2/focal),gain=100)
    forward=apparent['stars'][0]['apparent_direction_gcrs']
    right=normalized(cross(forward,[0,0,1]));down=cross(forward,right)
    # Deliberately offset 73.25 / -41.75 pixels to detect axis or sign mistakes.
    shifted=normalized([forward[i]-73.25/focal*right[i]+41.75/focal*down[i] for i in range(3)])
    right=normalized(cross(shifted,[0,0,1]));down=cross(shifted,right)
    rwc=transpose([right,down,shifted]);rcw=transpose(rwc)
    projected=[sum(a*b for a,b in zip(row,forward)) for row in rcw]
    expected=[focal*projected[i]/projected[2]+width/2 for i in (0,1)]
    background=dict(package=str(folder/'stars/package.json'),required=True,
        **object_pose(dict(position_m=[0,0,0],quaternion_body_to_world_xyzw=[0,0,0,1]),package,[0,0,0]))
    scene=dict(schema_version=1,width=width,height=width,timestamp_s=0,
        camera=dict(position_m=[0,0,0],rotation_deg=rotator(product(product(S,rwc),UE_CAMERA_TO_CV)),horizontal_fov_deg=fov),
        objects=[dict(instance_id=1,package=str(ROOT/'model-packages/kenney-banana/package.json'),required=True,
                      position_m=[-1000,0,0],rotation_deg=[0,0,0])],backgrounds=[background])
    path=folder/'scene.json';path.write_text(json.dumps(scene,indent=2)+'\n',encoding='utf-8')
    runtime=ROOT/'dist/runtime-proof/Windows/BastionSim/Binaries/Win64/BastionSim-Win64-Shipping.exe'
    result=subprocess.run([str(runtime),'/Game/Runtime/BastionRuntime',f'-BastionScenario={path}',
        f'-BastionOutput={folder/"frame"}','-unattended','-RenderOffscreen','-nosound','-nosplash'],
        cwd=runtime.parent,timeout=60,capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:raise RuntimeError(f'Shipping star capture failed: {result.returncode}')
    image=Image.open(folder/'frame/rgb_000000.png').convert('RGB')
    points=[]
    for y in range(max(0,int(expected[1])-10),min(width,int(expected[1])+11)):
        for x in range(max(0,int(expected[0])-10),min(width,int(expected[0])+11)):
            weight=sum(image.getpixel((x,y)))
            if weight:points.append((x+.5,y+.5,weight))
    if not points:raise RuntimeError('No stellar pixels at predicted location')
    total=sum(p[2] for p in points)
    measured=[sum(p[i]*p[2] for p in points)/total for i in (0,1)]
    error=math.hypot(*(a-b for a,b in zip(expected,measured)))
    report=dict(evidence_label='project-validated',hip=2021,expected_centroid_xy=expected,
        measured_centroid_xy=measured,centroid_error_px=error,gate_px=.25,passed=error<=.25,
        rendering='actual Unreal Shipping; existing runtime; isolated unlit stellar spot',
        runtime_sha256=hashlib.sha256(runtime.read_bytes()).hexdigest(),
        rgb=str(folder/'frame/rgb_000000.png'),limitations=['one star/one frame; no camera noise, PSF or radiometry calibration',
        'whole-flow observer-aware sky smoke is separate; this check isolates one star'])
    (ROOT/'docs/validation/star-projection.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(report))
    if not report['passed']:raise SystemExit(1)


if __name__=='__main__':main()
