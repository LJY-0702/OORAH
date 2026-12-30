"""Unreal linear-light reference: scaling, incidence and exposure independence."""
import argparse,hashlib,json,math,sys
from pathlib import Path
import numpy as np
from PIL import Image
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from assets.glb import write,flat_material
from tools.probe_render_appearance import probe

CASES=dict(reference=(5,0,2),double=(10,0,2),oblique=(5,60,2),exposure=(5,0,6),dark=(0,0,2),high=(100,0,2))

def read_pfm(path):
    with path.open('rb') as stream:
        if stream.readline()!=b'PF\n':raise AssertionError('Expected RGB PFM')
        width,height=map(int,stream.readline().split());scale=float(stream.readline())
        values=np.frombuffer(stream.read(),dtype='<f4' if scale<0 else '>f4')
    assert values.size==width*height*3 and abs(scale)==1
    return values.reshape(height,width,3)[::-1].copy()

def fixture(destination):
    destination.mkdir(parents=True,exist_ok=True)
    material=flat_material([.5,.5,.5]);material['pbrMetallicRoughness']['roughnessFactor']=0
    material['extensions']={'KHR_materials_specular':{'specularFactor':0}}
    write(destination/'model.glb',[dict(positions=[[-3,-3,0],[3,-3,0],[3,3,0],[-3,3,0]],normals=[[0,0,1]]*4,
        indices=[0,1,2,0,2,3],material=material)])
    (destination/'package.json').write_text(json.dumps(dict(schema_version=1,id='p3-linear-reference',asset='model.glb',mesh_index=0,
        license='CC0-1.0',provenance='Original zero-specular grey reference, not measured spacecraft BRDF')),encoding='utf-8')
    for name,(intensity,angle,ev) in CASES.items():
        scene=dict(schema_version=1,width=256,height=256,timestamp_s=0,
            camera=dict(position_m=[0,0,0],rotation_deg=[0,0,0],horizontal_fov_deg=60),light_rotation_deg=[0,angle,0],
            objects=[dict(instance_id=1,package=str((destination/'package.json').resolve()),required=True,position_m=[10,0,0],rotation_deg=[0,0,0])],
            render_profile=dict(sun_intensity=intensity,exposure_bias_ev=ev,atmosphere_enabled=False,diagnostic_linear_hdr=True,target_shadow_mode='none'))
        (destination/f'{name}.json').write_text(json.dumps(scene,indent=2),encoding='utf-8')
    colored=[]
    for low,high,color in [(0,3,[1,0,0]),(-3,0,[0,0,1])]:
        colored.append(dict(positions=[[-3,low,0],[3,low,0],[3,high,0],[-3,high,0]],normals=[[0,0,1]]*4,
            indices=[0,1,2,0,2,3],material=flat_material(color,unlit=True)))
    write(destination/'orientation.glb',colored)
    (destination/'orientation-package.json').write_text(json.dumps(dict(schema_version=1,id='p3-hdr-orientation',asset='orientation.glb',mesh_index=0,
        license='CC0-1.0',provenance='Original red/blue orientation reference')),encoding='utf-8')
    scene['objects'][0]['package']=str((destination/'orientation-package.json').resolve())
    (destination/'orientation.json').write_text(json.dumps(scene,indent=2),encoding='utf-8')

def verify(output):
    measured={};baseline=None
    for name in CASES:
        folder=output/name/'frames/000000'
        hdr=read_pfm(folder/'scene_linear_000000.pfm')
        mask=np.asarray(Image.open(folder/'instance_000000.png').convert('RGB'))[:,:,0]
        assert np.isfinite(hdr).all() and np.all(mask[120:136,120:136]==1)
        if baseline is None:baseline=mask
        assert np.array_equal(mask,baseline),'Light/exposure change altered geometry labels'
        second=read_pfm(output/name/'frames/000001/scene_linear_000000.pfm')
        rgb=np.asarray(Image.open(folder/'rgb_000000.png').convert('RGB'))
        measured[name]=dict(mean_linear=float(hdr[120:136,120:136].mean()),maximum_linear=float(hdr.max()),
            mean_display_code=float(rgb[120:136,120:136].mean()),
            repeated_roi_max_delta=float(np.abs(second[120:136,120:136]-hdr[120:136,120:136]).max()))
    ref=measured['reference']['mean_linear'];assert ref>0
    ratios={name:value['mean_linear']/ref for name,value in measured.items()}
    expected=dict(double=2,oblique=math.cos(math.radians(60)),exposure=1,dark=0,high=20)
    passed=all(abs(ratios[name]-value)<=.02*max(value,1) for name,value in expected.items()) and measured['high']['maximum_linear']>1
    folder=output/'orientation/frames/000000';hdr=read_pfm(folder/'scene_linear_000000.pfm')
    rgb=np.asarray(Image.open(folder/'rgb_000000.png').convert('RGB'))
    orientation=[dict(xy=[128,y],hdr_rgb=hdr[y,128].tolist(),display_rgb=rgb[y,128].tolist()) for y in (100,156)]
    aligned=all(np.argmax(s['hdr_rgb'])==np.argmax(s['display_rgb']) for s in orientation) and np.argmax(orientation[0]['hdr_rgb'])!=np.argmax(orientation[1]['hdr_rgb'])
    passed=passed and aligned
    return dict(evidence_label='project-validated',passed=bool(passed),measurements=measured,ratios=ratios,expected=expected,orientation=orientation,
        tolerance='2% of max(expected ratio,1); fixed center ROI, all masks identical',
        scope='relative engine SceneColor response; no absolute spectral radiance, camera calibration or measured satellite BRDF')

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--runtime',type=Path);p.add_argument('--output',type=Path,required=True);p.add_argument('--report',type=Path,required=True)
    a=p.parse_args()
    if a.runtime:
        a.output.mkdir(parents=True,exist_ok=False)
        (a.output/'runtime.json').write_text(json.dumps(dict(path=str(a.runtime.resolve()),sha256=hashlib.sha256(a.runtime.read_bytes()).hexdigest())),encoding='utf-8')
        scenes=ROOT/'.cache/p3-linear-reference';fixture(scenes)
        for name in [*CASES,'orientation']:probe(a.runtime,scenes/f'{name}.json',a.output/name)
    report=verify(a.output)
    if (a.output/'runtime.json').exists():report['runtime']=json.loads((a.output/'runtime.json').read_text(encoding='utf-8'))
    a.report.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8');print(json.dumps(report))
    if not report['passed']:raise SystemExit('FAIL: HDR is clipped, exposure-dependent or does not match relative light response')
