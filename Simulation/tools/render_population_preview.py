"""GMAT event-window validation for large populations, preserving global IDs.

Conservative short-window camera culling keeps potentially visible/occluding
unknowns, including subpixel ones. More than 255 selected bodies fails rather
than silently dropping identities. Long-window campaign export remains separate.
"""
import argparse,copy,json,math,os,sys
from pathlib import Path
import numpy as np
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from dynamics.gmat_orbits import GmatOrbits
from tools.monitor_population import spin
from adapter.geometry import camera_pose
from adapter.live_world import run


def render(folder,world_number,observer_id,start,duration,output,runtime,ffmpeg):
    if start<0 or not 0<duration<=10:raise ValueError('Current star geometry gate supports <=10 s per native segment')
    campaign=json.loads((folder/'campaign.json').read_text());path=folder/campaign['worlds'][world_number-1]['scenario'];s=json.loads(path.read_text());entries=s['objects']+s['observers'];n=len(s['objects']);fps=s['fps'];start=round(start*fps)/fps
    states=[copy.deepcopy(x['initial_state']) for x in entries];backend=GmatOrbits([('object',i,x,None) for i,x in enumerate(states)],s['epoch_utc'],s['dynamics']['gravity_mu_m3_s2'])
    elapsed=0.;vectors=[x['position_m']+x['velocity_m_s'] for x in states]
    while elapsed<start:
        dt=min(60,start-elapsed);vectors=backend.step(dt);elapsed+=dt
    for entry,state,vector in zip(entries,states,vectors):state.update(position_m=vector[:3],velocity_m_s=vector[3:],quaternion_body_to_world_xyzw=spin(entry['initial_state'],start))
    observer_index=next(i for i,x in enumerate(s['observers']) if x['observer_id']==observer_id);observer=states[n+observer_index];definition=s['observers'][observer_index]
    _,cam=camera_pose(observer,definition['camera'],definition['initial_state'],{})
    matrix=np.array(cam['T_camera_from_world_m']);positions=np.array([x['position_m'] for x in states[:n]]);cv=positions@matrix[:3,:3].T+matrix[:3,3]
    # A global finite speed upper bound from point-mass energy/pericentre;
    # camera motion rotates the cone by at most |omega|*duration.
    mu=s['dynamics']['gravity_mu_m3_s2'];vmax=[]
    for state in states:
        r=np.array(state['position_m']);v=np.array(state['velocity_m_s']);a=1/(2/np.linalg.norm(r)-np.dot(v,v)/mu);h=np.cross(r,v);e=math.sqrt(max(0,1-np.dot(h,h)/(mu*a)));vmax.append(math.sqrt(mu*(1+e)/(a*(1-e))))
    radii=[]
    models={x['model_id']:json.loads((folder/x['manifest']).read_text()) for x in s['model_packages']}
    for entry in s['objects']:radii.append(math.hypot(*models[entry['model_id']]['dimensions_m'])/2)
    distance=np.linalg.norm(cv,axis=1);margin=(np.array(radii)+(np.array(vmax[:n])+vmax[n+observer_index])*duration)/np.maximum(distance,1e-12)
    half=math.atan(math.hypot(cam['width']/(2*cam['K'][0][0]),cam['height']/(2*cam['K'][1][1])))
    angles=half+np.arcsin(np.minimum(1,margin))+math.hypot(*observer['angular_velocity_body_rad_s'])*duration
    selected=np.flatnonzero((margin>=1)|(cv[:,2]/np.maximum(distance,1e-12)>=np.cos(np.minimum(math.pi,angles)))).tolist()
    if not selected:raise ValueError('No potentially visible geometry in this window; skip rendering')
    if len(selected)>255:raise ValueError(f'{len(selected)} possible occluders exceed mask limit255; shorten segment or extend encoding, never drop objects')
    output.mkdir(parents=True,exist_ok=False);scenario=copy.deepcopy(s);scenario['objects']=[copy.deepcopy(s['objects'][i]) for i in selected]
    scenario['duration_s']=duration
    for package in scenario['model_packages']:package['manifest']=os.path.relpath((folder/package['manifest']).resolve(),output).replace('\\','/')
    for field in ['earth_manifest','starfield_manifest','moon_manifest']:scenario['environment'][field]=os.path.relpath((folder/scenario['environment'][field]).resolve(),output).replace('\\','/')
    scenario_path=output/'scenario.json';scenario_path.write_text(json.dumps(scenario),encoding='utf-8')
    (output/'selection.json').write_text(json.dumps(dict(world_population=n,selected_global_ids=[s['objects'][i]['instance_id'] for i in selected],culled_count=n-len(selected),rule='full-interval finite-speed inflated camera cone, no projected-size or brightness cull',start_s=start,duration_s=duration),indent=2)+'\n',encoding='utf-8')
    records=[]
    for frame in range(round(duration*fps)):
        t=start+frame/fps
        if frame:vectors=backend.step(1/fps)
        for entry,state,vector in zip(entries,states,vectors):state.update(position_m=vector[:3],velocity_m_s=vector[3:],quaternion_body_to_world_xyzw=spin(entry['initial_state'],t))
        records.append(dict(contract='bastion.worldstate',schema_version=1,scenario_id=s['scenario_id'],epoch_utc=s['epoch_utc'],frame_index=round(t*fps),timestamp_s=t,fps=fps,world_frame='GCRF',dynamics=copy.deepcopy(s['dynamics']),producer=dict(name='bastion-gmat-R2026a',version='0.3.0',evidence_kind='simulated'),objects=[dict(instance_id=s['objects'][i]['instance_id'],exists=True,state=copy.deepcopy(states[i])) for i in selected],observers=[dict(observer_id=x['observer_id'],state=copy.deepcopy(states[n+i])) for i,x in enumerate(s['observers'])]))
    result=run(scenario_path,runtime,ffmpeg,output/'capture',observer_id=observer_id,startup_min_lit_target_pixels=0,shared_records=records,save_only_if_visible=True,image_detector=True)
    print(json.dumps(dict(status=result['status'],video=result['video'],observer=observer_id,world=world_number,start_s=start,world_population=n,selected=len(selected))))


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--campaign',type=Path,required=True);p.add_argument('--world',type=int,choices=[1,2],required=True);p.add_argument('--observer',required=True);p.add_argument('--start',type=float,required=True);p.add_argument('--duration',type=float,default=3);p.add_argument('--output',type=Path,required=True);p.add_argument('--runtime',type=Path,required=True);p.add_argument('--ffmpeg',type=Path,required=True);a=p.parse_args();render(a.campaign.resolve(),a.world,a.observer,a.start,a.duration,a.output.resolve(),a.runtime.resolve(),a.ffmpeg.resolve())
