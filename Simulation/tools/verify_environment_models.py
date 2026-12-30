"""Bounded M14/M15 acceptance: source geometry and an Earth-depth control pair."""
import argparse
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import struct
import sys

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from adapter.geometry import normalized,cross,transpose
from adapter.physical_replay import generate
from assets.glb import load,write
from contracts.validate import validate


def read(path):return json.loads(path.read_text(encoding='utf-8-sig'))
def save(path,value):path.write_text(json.dumps(value,indent=2)+'\n',encoding='utf-8')


def verify(output):
    output.mkdir(parents=True,exist_ok=False)
    scene=read(ROOT/'scenarios/earth-model-demo.json')
    validate(scene,'earth-model-demo',ROOT/'scenarios',True)
    # Inspect stored float positions, rather than only comparing manifest constants.
    earth=ROOT/'environment-packages/wgs84-earth/model.glb';blob=earth.read_bytes()
    length=struct.unpack_from('<I',blob,12)[0];doc=json.loads(blob[20:20+length]);binary=blob[28+length:]
    accessor=doc['accessors'][doc['meshes'][0]['primitives'][0]['attributes']['POSITION']]
    view=doc['bufferViews'][accessor['bufferView']];offset=view.get('byteOffset',0)+accessor.get('byteOffset',0)
    a=6378137.;b=a*(1-1/298.257223563)
    stored_error=max(abs(math.sqrt(x*x/(a*a)+y*y/(a*a)+z*z/(b*b))-1)*a
                     for x,y,z in struct.iter_unpack('<3f',binary[offset:offset+accessor['count']*12]))
    assert stored_error<1,stored_error
    stars=read(ROOT/'environment-packages/hyg-starfield/catalogue.json')
    assert len(stars)==5070 and all(row['id']!='0' and float(row['mag'])<=6 for row in stars)
    sky=(ROOT/'environment-packages/hyg-starfield/model.glb').read_bytes()
    size=struct.unpack_from('<I',sky,12)[0];sky_doc=json.loads(sky[20:20+size]);sky_binary=sky[28+size:]
    sky_access=sky_doc['accessors'][sky_doc['meshes'][0]['primitives'][0]['attributes']['POSITION']]
    sky_view=sky_doc['bufferViews'][sky_access['bufferView']];sky_offset=sky_view.get('byteOffset',0)
    direction_error=0
    for index,row in enumerate(stars):
        vertices=[struct.unpack_from('<3f',sky_binary,sky_offset+(index*4+corner)*12) for corner in range(4)]
        direction=normalized([sum(point[i] for point in vertices)/4 for i in range(3)])
        ra=float(row['ra'])*math.pi/12;dec=math.radians(float(row['dec']))
        expected=[math.cos(dec)*math.cos(ra),math.cos(dec)*math.sin(ra),math.sin(dec)]
        direction_error=max(direction_error,math.hypot(*(a-b for a,b in zip(direction,expected))))
    assert direction_error<1e-6,direction_error
    # A normal metre-scale far-side object is subpixel: enlarge this ORIGINAL cube
    # to 100 km so the no-Earth control actually discriminates depth occlusion.
    package=output/'calibration-cube';package.mkdir()
    primitive=load((ROOT/'model-packages/contract-cube/model.glb').read_bytes())
    for part in primitive:part['positions']=[[v*50000 for v in point] for point in part['positions']]
    write(package/'model.glb',primitive)
    model=read(ROOT/'model-packages/contract-cube/model.json')
    model.update(model_id='earth-depth-calibration',display_name='Synthetic 100 km depth calibration cube',dimensions_m=[100000]*3)
    model['asset']['sha256']=hashlib.sha256((package/'model.glb').read_bytes()).hexdigest()
    model['inertia_kg_m2']=[[100000**2/6 if i==j else 0 for j in range(3)] for i in range(3)]
    model['physical_provenance']['dimensions']=dict(kind='synthetic_assumption',source='Original cube uniformly scaled to 100 km solely for visible far-side depth control')
    save(package/'model.json',model);shutil.copyfile(ROOT/'model-packages/contract-cube/LICENSE.txt',package/'LICENSE.txt')
    scene['duration_s']=1/30;scene['model_packages']=[dict(model_id=model['model_id'],manifest='calibration-cube/model.json')]
    origin=scene['observers'][0]['initial_state']['position_m'];forward=normalized([-v for v in origin]);right=normalized(cross(forward,[0,0,1]))
    rotation=transpose([right,[0,0,-1],forward]);w=math.sqrt(1+sum(rotation[i][i] for i in range(3)))/2
    quaternion=[(rotation[2][1]-rotation[1][2])/(4*w),(rotation[0][2]-rotation[2][0])/(4*w),(rotation[1][0]-rotation[0][1])/(4*w),w]
    scene['observers'][0]['camera']['body_from_camera']['quaternion_xyzw']=quaternion
    target=copy.deepcopy(scene['objects'][0]);target['model_id']=model['model_id'];target['initial_state'].update(position_m=[-v for v in origin],quaternion_body_to_world_xyzw=[0,0,0,1],angular_velocity_body_rad_s=[0,0,0])
    scene['objects']=[target]
    for key in ('earth_manifest','starfield_manifest'):scene['environment'][key]=os.path.relpath((ROOT/'scenarios'/scene['environment'][key]).resolve(),output)
    runtime=ROOT/'dist/runtime-proof/Windows/BastionSim/Binaries/Win64/BastionSim-Win64-Shipping.exe'
    lock=read(ROOT/'dependencies/ffmpeg.lock.json');ffmpeg=ROOT/'.setup-cache/ffmpeg'/Path(lock['name']).stem/'bin/ffmpeg.exe'
    cases={}
    for name,with_earth in [('control-without-earth',False),('occluded-by-earth',True)]:
        configuration=copy.deepcopy(scene);configuration['scenario_id']=name
        if not with_earth:configuration.pop('environment')
        source=output/(name+'.json');save(source,configuration)
        generate(source,'observer-1',runtime,ffmpeg,output/name,60)
        annotation=json.loads((output/name/'annotations.jsonl').read_text().splitlines()[0])
        observed=annotation['truth']['targets'][0]
        assert observed['exists'] is True
        cases[name]=dict(visible_pixels=observed['visible_pixel_count'],exists=observed['exists'],instance_id=observed['instance_id'])
    assert cases['control-without-earth']['visible_pixels']>0,cases
    assert cases['occluded-by-earth']['visible_pixels']==0,cases
    return dict(status='passed',source_supported='Pinned sources and notices recorded in SOURCE_CREDITS.md',
                inference='Display appearance, static J2000 sky and ERA-only alignment are approximations',
                project_validated=dict(earth_stored_vertex_surface_error_max_m=stored_error,star_count=len(stars),star_stored_direction_chord_error_max=direction_error,depth_control=cases,
                                       runtime_sha256=hashlib.sha256(runtime.read_bytes()).hexdigest()),
                limitations=['100 km cube is a discriminating calibration fixture, not a dataset target','Surface float error is not a bound on triangular tessellation or geolocation accuracy'],
                artifact_directory=str(output))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--output',type=Path,required=True);parser.add_argument('--report',type=Path,required=True)
    args=parser.parse_args();result=verify(args.output.resolve());save(args.report,result);print(json.dumps(result))
