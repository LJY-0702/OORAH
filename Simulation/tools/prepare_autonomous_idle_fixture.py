"""Controlled outward-looking cameras; original 50/500 orbital bodies retained."""
import argparse
import copy
import json
import os
from pathlib import Path
import sys
import numpy as np
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from adapter.geometry import rotation
from dynamics.orbital_elements import quaternion_from_matrix
from contracts.validate import read,validate
from adapter.trajectory import Trajectory
from tools.monitor_population import spin


def make(source,destination,trajectory=None):
    source=Path(source).resolve();destination=Path(destination).resolve()
    scenario=copy.deepcopy(read(source))
    scenario['scenario_id']+='-controlled-idle'
    for model in scenario['model_packages']:model['manifest']=os.path.relpath((source.parent/model['manifest']).resolve(),destination.parent).replace('\\','/')
    for key in ('starfield_manifest','earth_manifest','moon_manifest'):
        if key in scenario['environment']:scenario['environment'][key]=os.path.relpath((source.parent/scenario['environment'][key]).resolve(),destination.parent).replace('\\','/')
    path=Trajectory(trajectory) if trajectory else None
    clearances=[]
    samples=[(t,path.at(t)) for t in np.linspace(0,path.duration,25)] if path else []
    angles=np.arange(2048)*np.pi*(3-np.sqrt(5));z=1-2*(np.arange(2048)+.5)/2048
    directions=np.column_stack((np.sqrt(1-z*z)*np.cos(angles),np.sqrt(1-z*z)*np.sin(angles),z)).astype(np.float32)
    for index,observer in enumerate(scenario['observers']):
        forward=np.asarray(observer['initial_state']['position_m']);forward=forward/np.linalg.norm(forward)
        if path:
            rays=[]
            for t,states in samples:
                relative=states[:len(scenario['objects']),:3]-states[len(scenario['objects'])+index,:3]
                relative/=np.linalg.norm(relative,axis=1)[:,None]
                rays.append(relative@np.asarray(rotation(spin(observer['initial_state'],t))))
            rays=np.concatenate(rays).astype(np.float32);scores=[]
            for batch in np.array_split(directions,16):scores.extend(np.max(batch@rays.T,axis=1))
            selected=int(np.argmin(scores));clearances.append(float(np.degrees(np.arccos(np.clip(scores[selected],-1,1)))))
            forward=np.asarray(rotation(observer['initial_state']['quaternion_body_to_world_xyzw']))@directions[selected]
            forward/=np.linalg.norm(forward)
        up=np.eye(3)[np.argmin(np.abs(forward))];right=np.cross(forward,up);right/=np.linalg.norm(right)
        down=np.cross(forward,right);world_camera=np.column_stack((right,down,forward))
        body_camera=np.asarray(rotation(observer['initial_state']['quaternion_body_to_world_xyzw'])).T@world_camera
        observer['camera']['body_from_camera']['quaternion_xyzw']=quaternion_from_matrix(body_camera.tolist())
        observer['camera']['pointing']={'mode':'body_fixed'}
    validate(scenario,destination,destination.parent,True)
    destination.parent.mkdir(parents=True,exist_ok=True)
    destination.write_text(json.dumps(scenario,separators=(',',':')),encoding='utf-8')
    print(json.dumps(dict(fixture=str(destination),observers=len(scenario['observers']),objects=len(scenario['objects']),minimum_sampled_angular_clearance_deg=min(clearances) if clearances else None,scope='controlled camera orientation only; production scenario untouched; native measurement still required')))


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--source',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--trajectory',type=Path)
    a=p.parse_args();make(a.source,a.output,a.trajectory)
