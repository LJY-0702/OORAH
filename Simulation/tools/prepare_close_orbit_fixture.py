"""A sunlit 500-m physical orbital flyby for clearly visible functional tests."""
import argparse
import copy
import json
import math
import os
from pathlib import Path
import sys
import numpy as np
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from adapter.geometry import rotation
from adapter.trajectory import Trajectory
from adapter.live_world import atomic_json
from dynamics.orbital_elements import state_from_basis,quaternion_from_matrix
from contracts.validate import read,validate


def prepare(source,destination,reference,range_m=500):
    source=Path(source).resolve();destination=Path(destination).resolve();s=copy.deepcopy(read(source))
    s['scenario_id']+='-close-physical-flyby';s['duration_s']=12
    trajectory=Trajectory(reference);states=trajectory.at(0);sun=states[-2,:3]
    n=len(s['objects']);index=max(range(len(s['observers'])),key=lambda i:np.dot(states[n+i,:3],sun-states[n+i,:3])/(np.linalg.norm(states[n+i,:3])*np.linalg.norm(sun-states[n+i,:3])))
    observer=s['observers'][index];initial=observer['initial_state'];p=np.asarray(initial['position_m']);v=np.asarray(initial['velocity_m_s'])
    radius=np.linalg.norm(p);phat=p/radius;qhat=v-phat*np.dot(v,phat);qhat/=np.linalg.norm(qhat)
    normal=np.cross(phat,qhat);mu=s['dynamics']['gravity_mu_m3_s2'];rate=math.sqrt(mu/radius**3);closest=6
    phase=rate*closest+range_m/radius
    target_p=math.cos(phase)*phat+math.sin(phase)*qhat;target_q=-math.sin(phase)*phat+math.cos(phase)*qhat
    inclination=.02;target_q=math.cos(inclination)*target_q+math.sin(inclination)*normal
    position,velocity=state_from_basis(radius,0,-rate*closest,target_p,target_q,mu)
    s['objects'][0]['initial_state']['position_m']=position;s['objects'][0]['initial_state']['velocity_m_s']=velocity
    s['objects'][0]['initial_state']['angular_velocity_body_rad_s']=[0,0,0]
    observer_at=radius*(math.cos(rate*closest)*phat+math.sin(rate*closest)*qhat)
    forward=radius*target_p-observer_at;forward/=np.linalg.norm(forward)
    right=np.cross(forward,observer_at/radius);right/=np.linalg.norm(right);down=np.cross(forward,right)
    camera_rotation=np.column_stack((right,down,forward));body_rotation=np.asarray(rotation(initial['quaternion_body_to_world_xyzw']))
    observer['camera']['body_from_camera']['quaternion_xyzw']=quaternion_from_matrix((body_rotation.T@camera_rotation).tolist())
    observer['camera']['pointing']={'mode':'body_fixed'}
    for model in s['model_packages']:model['manifest']=os.path.relpath((source.parent/model['manifest']).resolve(),destination.parent).replace('\\','/')
    for key in ('starfield_manifest','earth_manifest','moon_manifest'):
        if key in s['environment']:s['environment'][key]=os.path.relpath((source.parent/s['environment'][key]).resolve(),destination.parent).replace('\\','/')
    validate(s,destination,destination.parent,True);atomic_json(destination,s)
    report=dict(evidence_kind='inference',scope='Physical circular inclined orbit initial state, not screen displacement; GMAT/native image verification pending',scenario=str(destination),observer_id=observer['observer_id'],target_instance_id=s['objects'][0]['instance_id'],designed_closest_time_s=closest,designed_range_m=range_m,relative_crossing_speed_m_s=math.sqrt(mu/radius)*math.sin(inclination),observers=len(s['observers']),objects=len(s['objects']))
    atomic_json(destination.with_suffix('.fixture.json'),report);print(json.dumps(report))


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--source',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--reference-trajectory',type=Path,required=True)
    p.add_argument('--range-m',type=float,default=200)
    a=p.parse_args();prepare(a.source,a.output,a.reference_trajectory,a.range_m)
