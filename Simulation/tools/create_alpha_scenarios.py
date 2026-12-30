"""Five original physical cases for M18–M20; shared astronomy/daylight profile."""
import argparse
import copy
import json
import math
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from adapter.geometry import product,rotation,vector
from contracts.validate import validate
from dynamics.physics import quaternion_product

CASES=['rotation-alpha','crossing-alpha','partial-occlusion-alpha','occlusion-reappearance-alpha','fov-return-alpha']


def create(fps=30,suffix=''):
    base=json.loads((ROOT/'scenarios/realistic-daylight-preview.json').read_text(encoding='utf-8-sig'))
    base.update(duration_s=10,fps=fps)
    observer=base['observers'][0]
    origin=observer['initial_state']['position_m'];velocity=observer['initial_state']['velocity_m_s']
    orientation=quaternion_product(observer['initial_state']['quaternion_body_to_world_xyzw'],observer['camera']['body_from_camera']['quaternion_xyzw'])
    camera=rotation(orientation)
    right,down,forward=[vector(camera,v) for v in ([1,0,0],[0,1,0],[0,0,1])]
    cube_ref=dict(model_id='contract-cube',manifest='../model-packages/contract-cube/model.json')
    source_refs={r['model_id']:r for r in base['model_packages']};source_refs['contract-cube']=cube_ref

    def scene(name,objects,views=None):
        result=copy.deepcopy(base);result['scenario_id']=name+suffix
        result['objects']=objects
        result['model_packages']=[copy.deepcopy(source_refs[k]) for k in sorted({o['model_id'] for o in objects})]
        if views is not None:result['observers']=views
        validate(result,name,ROOT/'scenarios',True)
        (ROOT/'scenarios'/(name+suffix+'.json')).write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')

    def target(model,identity,depth,lateral=0,speed=0,spin=None):
        return dict(instance_id=identity,model_id=model,required=True,initial_state=dict(
            position_m=[origin[i]+forward[i]*depth+right[i]*lateral for i in range(3)],
            velocity_m_s=[velocity[i]+right[i]*speed for i in range(3)],
            quaternion_body_to_world_xyzw=list(orientation),angular_velocity_body_rad_s=spin or [0,0,0]))

    views=[]
    for index,(x,y) in enumerate([(0,0),(-8,0),(8,5)]):
        view=copy.deepcopy(observer);view['observer_id']=f'observer-{index+1}'
        view['initial_state']['position_m']=[origin[i]+right[i]*x+down[i]*y for i in range(3)]
        view['camera']['pointing']=dict(mode='ideal_target_lock',target_instance_id=3101)
        views.append(view)
    scene(CASES[0],[target('nasa-landsat7',3101,35,spin=[.55,0,0])],views)
    scene(CASES[1],[target('nasa-bennu-shaped',4101,24,-4,.8),target('nasa-bennu-shaped',4102,30,4,-.8)])
    scene(CASES[2],[target('nasa-bennu-shaped',5101,30),target('contract-cube',5102,15,1.3,-.04)])
    scene(CASES[3],[target('nasa-bennu-shaped',6101,30),target('contract-cube',6102,15,-4,.8)])
    rotating_observer=copy.deepcopy(observer)
    # Body-fixed optical axis performs one actual observer-attitude rotation
    # over 10s; no fabricated object disappearance/reappearance or frame keys.
    camera_down_body=vector(rotation(observer['camera']['body_from_camera']['quaternion_xyzw']),[0,1,0])
    rotating_observer['initial_state']['angular_velocity_body_rad_s']=[v*math.tau/10 for v in camera_down_body]
    rotating_observer['camera']['pointing']=dict(mode='body_fixed')
    scene(CASES[4],[target('nasa-bennu-shaped',7101,35)], [rotating_observer])
    print(json.dumps(dict(created=[name+suffix for name in CASES],frames=10*fps,fps=fps,width=1024,
        assumptions=['synthetic orbit initial conditions, not real spacecraft ephemerides',
            'original 2m cube is a labelled synthetic occluder, not a downloaded spacecraft',
            'observer body rate is a configured constant-rate approximation',
            'existing environment/radiance approximations and ESA catalogue NC restriction retained'])))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--fps',type=int,default=30);parser.add_argument('--suffix',default='')
    args=parser.parse_args();create(args.fps,args.suffix)
