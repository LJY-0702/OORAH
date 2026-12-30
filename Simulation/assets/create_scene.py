"""Original Earth-limb scene using declared, traceable external model packages."""
import copy
import json
import math
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from adapter.geometry import normalized,cross,transpose
from adapter.environment import earth_rotation_angle


def quaternion(r):
    # Trace-positive branch is sufficient for this fixed reference camera.
    w=math.sqrt(1+r[0][0]+r[1][1]+r[2][2])/2
    return [(r[2][1]-r[1][2])/(4*w),(r[0][2]-r[2][0])/(4*w),(r[1][0]-r[0][1])/(4*w),w]


scenario=json.loads((ROOT/'scenarios/physical-render-demo.json').read_text(encoding='utf-8'))
scenario.update(scenario_id='earth-model-demo',duration_s=2)
radius=6378137+500000;speed=math.sqrt(scenario['dynamics']['gravity_mu_m3_s2']/radius)
# Place the observer above African longitudes to show land as well as the limb.
longitude=earth_rotation_angle(scenario['epoch_utc'],0)+math.radians(20)
def around_z(v):return [math.cos(longitude)*v[0]-math.sin(longitude)*v[1],math.sin(longitude)*v[0]+math.cos(longitude)*v[1],v[2]]
origin=around_z([radius,0,0]);velocity=around_z([0,speed,0])
forward=normalized(around_z([-.25,1,0]));right=normalized(cross(forward,[0,0,1]));down=[0,0,-1]
camera_rotation=transpose([right,down,forward])
observer=scenario['observers'][0]
observer['initial_state'].update(position_m=origin,velocity_m_s=velocity)
observer['camera']['body_from_camera']=dict(translation_m=[0,0,0],quaternion_xyzw=quaternion(camera_rotation))
observer['camera']['pointing']=dict(mode='inertial_fixed')
names=['nasa-landsat7','nasa-bennu-shaped','kenney-banana']
scenario['model_packages']=[dict(model_id=name,manifest=f'../model-packages/{name}/model.json') for name in names]
scenario['objects']=[]
for index,(name,distance,horizontal,vertical) in enumerate(zip(names,[35,24,1.8],[-4,4,.45],[1,-1,.2])):
    position=[origin[i]+forward[i]*distance+right[i]*horizontal+down[i]*vertical for i in range(3)]
    state=dict(position_m=position,velocity_m_s=[velocity[i]+(.2*forward[i] if index==0 else 0) for i in range(3)],
               quaternion_body_to_world_xyzw=[0,0,0,1],angular_velocity_body_rad_s=[.04,.12,.08] if index==0 else ([.2,.1,.3] if index==1 else [.05,.15,.1]))
    scenario['objects'].append(dict(instance_id=1101+index,model_id=name,required=True,initial_state=state))
scenario['objects'][0]['initial_state']['quaternion_body_to_world_xyzw']=[0,0,math.sin((longitude+math.pi/2)/2),math.cos((longitude+math.pi/2)/2)]
scenario['environment']=dict(earth_manifest='../environment-packages/wgs84-earth/package.json',starfield_manifest='../environment-packages/hyg-starfield/package.json',
                             sun_direction_gcrf=[1,0,.3],earth_orientation='ERA_UTC_as_UT1_CIRS_as_GCRF',starfield_reference='ICRS_J2000_static_no_proper_motion')
(ROOT/'scenarios/earth-model-demo.json').write_text(json.dumps(scenario,indent=2)+'\n',encoding='utf-8')
