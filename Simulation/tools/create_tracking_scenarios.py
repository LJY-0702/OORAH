"""Original M16/M17 initial conditions; no hand-authored per-frame motion."""
import copy
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from adapter.geometry import rotation,vector
from contracts.validate import validate


def save(name,scenario):
    scenario['scenario_id']=name
    validate(scenario,name,ROOT/'scenarios',True)
    (ROOT/'scenarios'/(name+'.json')).write_text(json.dumps(scenario,indent=2)+'\n',encoding='utf-8')


def create():
    base=json.loads((ROOT/'scenarios/earth-model-demo.json').read_text(encoding='utf-8'))
    base['duration_s']=10
    observer=base['observers'][0]
    origin=observer['initial_state']['position_m'];velocity=observer['initial_state']['velocity_m_s']
    camera=rotation(observer['camera']['body_from_camera']['quaternion_xyzw'])
    forward=vector(camera,[0,0,1]);right=vector(camera,[1,0,0]);down=vector(camera,[0,1,0])
    rotating=copy.deepcopy(base)
    rotating['model_packages']=[copy.deepcopy(base['model_packages'][0])]
    rotating['objects']=[copy.deepcopy(base['objects'][0])]
    target=rotating['objects'][0];target['instance_id']=3101
    target['initial_state'].update(position_m=[origin[i]+forward[i]*35 for i in range(3)],velocity_m_s=list(velocity),angular_velocity_body_rad_s=[.55,0,0])
    rotating['observers']=[]
    for index,(lateral,vertical) in enumerate([(0,0),(-8,0),(8,5)]):
        definition=copy.deepcopy(observer);definition['observer_id']=f'observer-{index+1}'
        definition['initial_state']['position_m']=[origin[i]+right[i]*lateral+down[i]*vertical for i in range(3)]
        definition['camera']['pointing']=dict(mode='ideal_target_lock',target_instance_id=3101)
        rotating['observers'].append(definition)
    save('rotation-three-observers',rotating)
    crossing=copy.deepcopy(base)
    crossing['model_packages']=[copy.deepcopy(base['model_packages'][1])]
    crossing['objects']=[]
    for index,(depth,lateral,speed) in enumerate([(24,-4,.8),(30,4,-.8)]):
        target=copy.deepcopy(base['objects'][1]);target['instance_id']=4101+index
        target['initial_state'].update(position_m=[origin[i]+forward[i]*depth+right[i]*lateral for i in range(3)],
                                      velocity_m_s=[velocity[i]+right[i]*speed for i in range(3)],
                                      quaternion_body_to_world_xyzw=[0,0,0,1],angular_velocity_body_rad_s=[0,0,0])
        crossing['objects'].append(target)
    save('similar-objects-crossing',crossing)
    print(json.dumps(dict(created=['rotation-three-observers','similar-objects-crossing'],frames=300,fps=30,
                         assumptions=['Nearby synthetic orbit initial conditions, not actual Landsat/Bennu orbits','Rotation observers use ideal truth-based target lock','Crossing objects have different depths to avoid world-space collision'])))


if __name__=='__main__':create()
