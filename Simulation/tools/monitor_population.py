"""Bounded/resumable GMAT campaign monitor; conservative distance candidates.

Candidate intervals are NOT image detections, recordings, or completed dataset
coverage. Fine event scheduling must consume them before dataset acceptance.
"""
import argparse,copy,gzip,json,math,os,sys,time,shutil,hashlib
from datetime import datetime,timedelta
from pathlib import Path
import numpy as np
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from dynamics.gmat_orbits import GmatOrbits
from dynamics.physics import quaternion_product
from contracts.validate import read,validate


def atomic(path,data):
    pending=path.with_suffix('.pending');pending.write_text(json.dumps(data,separators=(',',':')),encoding='utf-8')
    for attempt in range(100):
        try:os.replace(pending,path);return
        except PermissionError:
            if attempt==99:raise
            time.sleep(.05) # Windows readers/antivirus may briefly deny rename.


def spin(initial,t):
    q=initial['quaternion_body_to_world_xyzw'];w=initial['angular_velocity_body_rad_s'];rate=math.hypot(*w)
    if not rate:return list(q)
    half=(rate*t/2)%math.tau;rot=[x/rate*math.sin(half) for x in w]+[math.cos(half)]
    return quaternion_product(q,rot)


def monitor(folder,world_number,chunks=12,step=60,checkpoint_every=60,compress=False):
    campaign=read(folder/'campaign.json');definition=campaign['worlds'][world_number-1];path=folder/definition['scenario'];s=read(path);validate(s,'campaign scenario',folder,True)
    target=list(s['objects']);observers=list(s['observers']);entries=target+observers
    result_dir=folder/f'monitor-world-{world_number:02d}';result_dir.mkdir(exist_ok=True)
    checkpoint=result_dir/'checkpoint.json'
    saved=read(checkpoint) if checkpoint.exists() else None;t=saved['elapsed_s'] if saved else 0.;states=saved['states'] if saved else [copy.deepcopy(x['initial_state']) for x in entries]
    scenario_hash=hashlib.sha256(path.read_bytes()).hexdigest()
    if saved and (saved['scenario_id']!=s['scenario_id'] or len(states)!=len(entries) or saved.get('scenario_sha256',scenario_hash)!=scenario_hash):
        raise ValueError('Checkpoint differs from population/scenario; use a new campaign')
    epoch=(datetime.fromisoformat(s['epoch_utc'].replace('Z','+00:00'))+timedelta(seconds=t)).isoformat().replace('+00:00','Z')
    models={x['model_id']:read(folder/x['manifest']) for x in s['model_packages']}
    for entry in target:
        inertia=np.array(models[entry['model_id']]['inertia_kg_m2']);w=np.array(entry['initial_state']['angular_velocity_body_rad_s'])
        if np.linalg.norm(np.cross(w,inertia@w))>1e-7*max(1.,np.linalg.norm(w)*np.linalg.norm(inertia@w)):
            raise ValueError('Campaign exact spin requires a principal-axis initial rate')
    backend=GmatOrbits([('object',str(i),state,None) for i,state in enumerate(states)],epoch,s['dynamics']['gravity_mu_m3_s2'])
    # Point-mass orbital invariants give a conservative maximum speed for the
    # whole trajectory. The nearest endpoint is at most dt/2 away in time.
    mu=s['dynamics']['gravity_mu_m3_s2'];velmax=[]
    for state in states:
        r=np.array(state['position_m']);v=np.array(state['velocity_m_s']);rn=np.linalg.norm(r);energy=np.dot(v,v)/2-mu/rn
        if energy>=0:raise ValueError('Campaign monitor requires bound elliptic orbits')
        a=-mu/(2*energy);h=np.cross(r,v);e=math.sqrt(max(0,1-np.dot(h,h)/(mu*a)));velmax.append(math.sqrt(mu*(1+e)/(a*(1-e))))
    radii=np.array([math.hypot(*models[x['model_id']]['dimensions_m'])/2 for x in target]);n=len(target)
    reach=[]
    for obs in observers:
        cam=obs['camera'];f=cam['width']/(2*math.tan(math.radians(cam['horizontal_fov_deg'])/2));tx=cam['width']/(2*f);ty=cam['height']/(2*f)
        reach.append(radii*(1+2*f/2)*math.sqrt(1+tx*tx+ty*ty)+2*radii)
    reach=np.array(reach);speed=np.array(velmax[n:])[:,None]+np.array(velmax[:n])[None,:]
    started=time.monotonic();processed=0;potential=0
    event_path=result_dir/('candidate-intervals.jsonl.gz' if compress else 'candidate-intervals.jsonl')
    event_open=(lambda:gzip.open(event_path,'at',encoding='utf-8')) if compress else (lambda:event_path.open('a',encoding='utf-8'))
    with event_open() as events:
        for _ in range(chunks):
            if t>=campaign['duration_s']:break
            if shutil.disk_usage(folder).free<5*1024**3:raise RuntimeError('Less than 5 GiB free; resume after freeing space, do not keep filling disk')
            dt=min(step,campaign['duration_s']-t);before=np.array([x['position_m'] for x in states]);after=backend.step(dt);positions=np.array([x[:3] for x in after]);begin=t;t+=dt
            d0=np.linalg.norm(before[n:,None,:]-before[None,:n,:],axis=2);d1=np.linalg.norm(positions[n:,None,:]-positions[None,:n,:],axis=2)
            possible=np.minimum(d0,d1)<=reach+speed*dt/2
            for i,obs in enumerate(observers):
                ids=[target[j]['instance_id'] for j in np.flatnonzero(possible[i])]
                if ids:
                    events.write(json.dumps(dict(observer_id=obs['observer_id'],start_s=begin,end_s=t,target_ids=ids,status='needs_fine_scan_not_detection'))+'\n');potential+=1
            for i,(entry,state,vector) in enumerate(zip(entries,states,after)):
                state.update(position_m=vector[:3],velocity_m_s=vector[3:])
            processed+=1
            if processed%checkpoint_every==0 or processed==chunks or t>=campaign['duration_s']:
                for entry,state in zip(entries,states):state['quaternion_body_to_world_xyzw']=spin(entry['initial_state'],t)
                events.flush()
                atomic(checkpoint,dict(elapsed_s=t,epoch_utc=s['epoch_utc'],states=states,scenario_id=s['scenario_id'],scenario_sha256=scenario_hash,completed_dataset_years=0))
                atomic(result_dir/'progress.json',dict(status='coarse_monitor_running',coarse_elapsed_s=t,total_s=campaign['duration_s'],population=n,world_id=s['scenario_id'],wall_s=time.monotonic()-started,completed_dataset_years=0,fine_scan_complete=False,recording_complete=False))
    report=dict(status='coarse_monitor_completed' if t>=campaign['duration_s'] else 'checkpointed',coarse_elapsed_s=t,total_s=campaign['duration_s'],
        world_id=s['scenario_id'],population=n,observer_count=len(observers),chunks_this_run=processed,wall_s=time.monotonic()-started,
        potential_intervals_this_run=potential,completed_dataset_years=0,fine_scan_complete=False,recording_complete=False,
        scope='GMAT point-mass conservative range filter; candidate intervals require fine FOV/occlusion/image detection; no full-five-year physics validation')
    atomic(result_dir/'progress.json',report);print(json.dumps(report),flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--campaign',type=Path,required=True);p.add_argument('--world',type=int,choices=[1,2],required=True);p.add_argument('--chunks',type=int,default=12);p.add_argument('--step',type=float,default=60);p.add_argument('--checkpoint-every',type=int,default=60);p.add_argument('--compress',action='store_true');a=p.parse_args()
    if a.chunks<1 or a.checkpoint_every<1 or not math.isfinite(a.step) or a.step<=0:p.error('chunks, checkpoint interval and finite step must be positive')
    monitor(a.campaign.resolve(),a.world,a.chunks,a.step,a.checkpoint_every,a.compress)
