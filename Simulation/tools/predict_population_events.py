"""Conservative conic candidate planner for the current point-mass campaign.

Predictions are NOT world truth, detections, or evidence of a recorded object.
GMAT must produce event states; image detection must authorize the encoder.
"""
import argparse,json,math,sys
from pathlib import Path
import numpy as np
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from dynamics.orbital_elements import basis
from dynamics.physics import rotate
from tools.monitor_population import spin


def predict(folder,world_number,duration=600,step=1,min_pixels=2):
    campaign=json.loads((folder/'campaign.json').read_text());path=folder/campaign['worlds'][world_number-1]['scenario'];s=json.loads(path.read_text())
    entries=json.loads((folder/f'world-{world_number:02d}-elements.json').read_text());mu=s['dynamics']['gravity_mu_m3_s2'];n=len(entries)
    axes=[basis(x['inclination_rad'],x['raan_rad'],x['argp_rad']) for x in entries];p=np.array([x[0] for x in axes]);q=np.array([x[1] for x in axes]);a=np.array([x['a_m'] for x in entries]);e=np.array([x['e'] for x in entries]);mean=np.array([x['mean_anomaly_rad'] for x in entries]);motion=np.sqrt(mu/a**3);root=np.sqrt(1-e*e);vmax=np.sqrt(mu*(1+e)/(a*(1-e)))
    package=next(x for x in s['model_packages'] if x['model_id']==s['objects'][0]['model_id']);model=json.loads((folder/package['manifest']).read_text());radius=math.hypot(*model['dimensions_m'])/2
    observers=s['observers'];r0=np.array([x['initial_state']['position_m'] for x in observers]);v0=np.array([x['initial_state']['velocity_m_s'] for x in observers]);oradius=np.linalg.norm(r0,axis=1);omotion=np.sqrt(mu/oradius**3);tangent=v0/np.linalg.norm(v0,axis=1)[:,None]
    reach=[];angles=[];txs=[];tys=[]
    for obs in observers:
        c=obs['camera'];f=c['width']/(2*math.tan(math.radians(c['horizontal_fov_deg'])/2));tx=c['width']/(2*f);ty=c['height']/(2*f)
        txs.append(tx);tys.append(ty)
        reach.append(radius*(1+2*f/min_pixels)*math.sqrt(1+tx*tx+ty*ty)+2*radius);angles.append(math.atan(math.hypot(tx,ty)))
    reach=np.array(reach)[:,None];angles=np.array(angles)[:,None];speed=np.linalg.norm(v0,axis=1)[:,None]+vmax[None,:]
    active={x['observer_id']:None for x in observers};episodes=[];checks=0
    for left in np.arange(0,duration,step):
        dt=min(step,duration-left);t=float(left+dt/2);M=(mean+motion*t+math.pi)%(2*math.pi)-math.pi;E=M.copy()
        for _ in range(12):E-=(E-e*np.sin(E)-M)/(1-e*np.cos(E))
        targets=a[:,None]*((np.cos(E)-e)[:,None]*p+(root*np.sin(E))[:,None]*q)
        theta=omotion*t;observer_pos=r0*np.cos(theta)[:,None]+tangent*(oradius*np.sin(theta))[:,None]
        delta=targets[None,:,:]-observer_pos[:,None,:];distance=np.linalg.norm(delta,axis=2);forward=[];rights=[];downs=[]
        for obs in observers:
            mount=obs['camera']['body_from_camera']['quaternion_xyzw'];body=spin(obs['initial_state'],t);forward.append(rotate(body,rotate(mount,[0,0,1])));rights.append(rotate(body,rotate(mount,[1,0,0])));downs.append(rotate(body,rotate(mount,[0,1,0])))
        z=np.sum(delta*np.array(forward)[:,None,:],axis=2);x=np.sum(delta*np.array(rights)[:,None,:],axis=2);y=np.sum(delta*np.array(downs)[:,None,:],axis=2)
        inflate=speed*dt/2+radius+omotion[:,None]*dt/2*distance
        tx=np.array(txs)[:,None];ty=np.array(tys)[:,None]
        possible=(distance<=reach+speed*dt/2)&(z+inflate>0)&(np.abs(x)-tx*z<=inflate*np.sqrt(1+tx*tx))&(np.abs(y)-ty*z<=inflate*np.sqrt(1+ty*ty))
        checks+=len(observers)*n
        for i,obs in enumerate(observers):
            identity=obs['observer_id'];ids={entries[j]['instance_id'] for j in np.flatnonzero(possible[i])};current=active[identity]
            if ids:
                if current is None:current=dict(observer_id=identity,start_s=float(left),end_s=float(left+dt),target_ids=set());active[identity]=current
                current['end_s']=float(left+dt);current['target_ids'].update(ids)
            elif current is not None:episodes.append(current);active[identity]=None
    episodes.extend(x for x in active.values() if x is not None)
    for episode in episodes:episode['target_ids']=sorted(episode['target_ids']);episode['status']='predicted_needs_GMAT_and_image_detection'
    report=dict(world_id=s['scenario_id'],duration_predicted_s=duration,step_s=step,pair_interval_checks=checks,episodes=episodes,
                candidate_camera_ids=sorted({x['observer_id'] for x in episodes}),scope='point-mass conic prediction; rectangular pinhole FOV + swept-speed margin, not image detection or finished dataset',
                epoch_utc=s['epoch_utc'],model_id=s['objects'][0]['model_id'])
    destination=folder/f'world-{world_number:02d}-predicted-events.json';destination.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(dict(predicted_episodes=len(episodes),candidate_camera_ids=report['candidate_camera_ids'],path=str(destination))))


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--campaign',type=Path,required=True);p.add_argument('--world',type=int,choices=[1,2],required=True);p.add_argument('--duration',type=float,default=600);p.add_argument('--step',type=float,default=1);a=p.parse_args()
    if a.duration<=0 or a.step<=0:p.error('duration and step must be positive')
    predict(a.campaign.resolve(),a.world,a.duration,a.step)
