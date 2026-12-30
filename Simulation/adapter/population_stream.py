"""Incremental shared GMAT world with conservative camera scheduling.

No full-month precompute: yielded captures finish before the generator advances.
Unknown geometry schedules capture, renderer mask starts events, AI is a sidecar.
"""
import copy
from collections import deque
import json
import math
from pathlib import Path
import shutil
import time
import numpy as np
from adapter.geometry import camera_pose
from contracts.validate import read, validate
from dynamics.gmat_orbits import GmatOrbits
from tools.monitor_population import atomic, spin


class PopulationStream:
    def __init__(self, scenario_path, output, duration_s=30*86400, coarse_step_s=60):
        self.path=Path(scenario_path).resolve()
        self.scenario=read(self.path)
        validate(self.scenario,self.path,self.path.parent,True)
        if not math.isfinite(duration_s) or duration_s<=0:raise ValueError('Finite positive duration required')
        if coarse_step_s<=0 or not math.isfinite(coarse_step_s):raise ValueError('Finite positive coarse step required')
        self.output=Path(output)
        self.output.mkdir(parents=True,exist_ok=False)
        self.duration=duration_s;self.coarse=coarse_step_s;self.fps=self.scenario['fps']
        self.entries=self.scenario['objects']+self.scenario['observers']
        self.n=len(self.scenario['objects'])
        self.states=[copy.deepcopy(x['initial_state']) for x in self.entries]
        self.models={x['model_id']:read(self.path.parent/x['manifest']) for x in self.scenario['model_packages']}
        self.radii=np.array([math.hypot(*self.models[x['model_id']]['dimensions_m'])/2+
            math.hypot(*self.models[x['model_id']]['body_from_asset']['translation_m']) for x in self.scenario['objects']])
        mu=self.scenario['dynamics']['gravity_mu_m3_s2'];speeds=[];accelerations=[]
        for state in self.states:
            r=np.asarray(state['position_m']);v=np.asarray(state['velocity_m_s'])
            energy=np.dot(v,v)/2-mu/np.linalg.norm(r)
            if energy>=0:raise ValueError('Conservative scheduling requires bound point-mass orbits')
            a=-mu/(2*energy);h=np.cross(r,v)
            e=math.sqrt(max(0,1-np.dot(h,h)/(mu*a)))
            speeds.append(math.sqrt(mu*(1+e)/(a*(1-e))))
            accelerations.append(mu/(a*(1-e))**2)
        self.speeds=np.asarray(speeds)
        self.accelerations=np.asarray(accelerations)
        self.active=set();self.last_capture={};self.started=time.monotonic()
        self.capture_count=0;self.steps=0;self.elapsed=0.;self.last_map_time=-math.inf
        self.history=deque(maxlen=math.ceil(.5*self.fps)+1)
        self.pre_roll_requests={}

    def captured(self, observer_id, active):
        if active:self.active.add(observer_id)
        else:self.active.discard(observer_id)

    def request_preroll(self, observer_id, frame):
        records=[r for r in self.history if frame-math.ceil(.5*self.fps)<=r['frame_index']<=frame]
        if len(records)!=math.ceil(.5*self.fps)+1:return False
        if [r['frame_index'] for r in records]!=list(range(frame-math.ceil(.5*self.fps),frame+1)):
            raise ValueError('History lacks dense pre-roll; scheduling cannot claim a complete event')
        self.pre_roll_requests[observer_id]=records[:-1]
        return True

    def possible(self, horizon):
        """Expanded camera-space sphere, including bounded camera rotation.

        Screen boxes must cover a pixel centre for a no-AA mask to rasterize.
        Coarse boxes crossing the camera plane are always retained.
        """
        positions=np.array([s['position_m'] for s in self.states[:self.n]])
        velocities=np.array([s['velocity_m_s'] for s in self.states[:self.n]])
        targets={o['instance_id']:s for o,s in zip(self.scenario['objects'],self.states)}
        result={}
        for i,definition in enumerate(self.scenario['observers']):
            observer=self.states[self.n+i]
            _,camera=camera_pose(observer,definition['camera'],definition['initial_state'],targets)
            if definition['camera']['pointing']['mode'] not in ('inertial_fixed','body_fixed'):
                # No finite camera rotation bound for a target-tracking look-at.
                result[definition['observer_id']]=True;continue
            T=np.asarray(camera['T_camera_from_world_m'])
            cv=positions@T[:3,:3].T+T[:3,3]
            if definition['camera']['pointing']['mode']=='inertial_fixed' and not math.hypot(*definition['camera']['body_from_camera']['translation_m']):
                # Relative linear motion avoids inflating a distant tiny target
                # in all screen directions by the sum of orbital speeds.
                relative_velocity=velocities-np.asarray(observer['velocity_m_s'])
                endpoint=cv+(relative_velocity@T[:3,:3].T)*horizon
                radius=self.radii+.5*(self.accelerations[:self.n]+self.accelerations[self.n+i])*horizon*horizon
                result[definition['observer_id']]=self.pixel_capsule_possible(cv,endpoint,radius,camera)
                continue
            distance=np.linalg.norm(cv,axis=1)
            omega=math.hypot(*observer['angular_velocity_body_rad_s']) if definition['camera']['pointing']['mode']=='body_fixed' else 0.
            offset=math.hypot(*definition['camera']['body_from_camera']['translation_m'])
            motion=(self.speeds[:self.n]+self.speeds[self.n+i]+omega*offset)*horizon
            radius=self.radii+motion+2*distance*math.sin(min(math.pi,omega*horizon)/2)
            tx=camera['width']/(2*camera['K'][0][0]);ty=camera['height']/(2*camera['K'][1][1])
            overlap=(cv[:,2]+radius>0)&(np.abs(cv[:,0])-tx*cv[:,2]<=radius*math.sqrt(1+tx*tx))&(np.abs(cv[:,1])-ty*cv[:,2]<=radius*math.sqrt(1+ty*ty))
            # Tight conservative perspective boxes for spheres wholly in front.
            safe=cv[:,2]>radius
            indices=np.flatnonzero(overlap & safe)
            if len(indices):
                p=cv[indices];r=radius[indices];zlo=p[:,2]-r;zhi=p[:,2]+r
                valid=np.ones(len(indices),dtype=bool)
                for axis,focal,size in ((0,camera['K'][0][0],camera['width']),(1,camera['K'][1][1],camera['height'])):
                    numerators=np.stack((p[:,axis]-r,p[:,axis]+r))
                    ratios=np.stack((numerators/zlo,numerators/zhi))
                    low=ratios.min(axis=(0,1))*focal+size/2
                    high=ratios.max(axis=(0,1))*focal+size/2
                    first=np.maximum(0,np.ceil(low-.5))
                    last=np.minimum(size-1,np.floor(high-.5))
                    valid &= first<=last
                overlap[indices] &= valid
            result[definition['observer_id']]=bool(np.any(overlap))
        return result

    @staticmethod
    def pixel_capsule_possible(start,end,radius,camera):
        """Projected segment expanded for mesh extent and bounded orbit curvature."""
        width,height=camera['width'],camera['height'];f=camera['K'][0][0]
        tx,ty=width/(2*f),height/(2*f)
        eligible=np.maximum(start[:,2],end[:,2])+radius>0
        for axis,tangent in ((0,tx),(1,ty)):
            for sign in (-1,1):
                eligible &= np.maximum(sign*start[:,axis]+tangent*start[:,2],sign*end[:,axis]+tangent*end[:,2])+radius*math.sqrt(1+tangent*tangent)>=0
        indices=np.flatnonzero(eligible)
        if not len(indices):return False
        start,end,radius=start[indices],end[indices],radius[indices]
        zmin=np.minimum(start[:,2],end[:,2])-radius
        if np.any((zmin<=0)&(np.maximum(start[:,2],end[:,2])+radius>0)):return True
        indices=np.flatnonzero(zmin>0)
        if not len(indices):return False
        a,b,r=start[indices],end[indices],radius[indices]
        pa=a[:,:2]/a[:,2,None]*f+np.array([width/2,height/2])
        pb=b[:,:2]/b[:,2,None]*f+np.array([width/2,height/2])
        maximum_ratio=np.maximum(np.linalg.norm(a[:,:2],axis=1)/a[:,2],np.linalg.norm(b[:,:2],axis=1)/b[:,2])
        margins=f*r/zmin[indices]*np.sqrt(1+maximum_ratio*maximum_ratio)
        lows=np.maximum([0,0],np.ceil(np.minimum(pa,pb)-margins[:,None]-.5)).astype(int)
        highs=np.minimum([width-1,height-1],np.floor(np.maximum(pa,pb)+margins[:,None]-.5)).astype(int)
        for i in np.flatnonzero(np.all(lows<=highs,axis=1)):
            lo,hi,margin=lows[i],highs[i],margins[i]
            if int(np.prod(hi-lo+1))>4096:return True
            x,y=np.meshgrid(np.arange(lo[0],hi[0]+1)+.5,np.arange(lo[1],hi[1]+1)+.5)
            pixels=np.stack((x.ravel(),y.ravel()),axis=1)
            delta=pb[i]-pa[i];length2=float(delta@delta)
            fraction=np.clip((pixels-pa[i])@delta/length2,0,1) if length2 else np.zeros(len(pixels))
            closest=pa[i]+fraction[:,None]*delta
            if np.any(np.linalg.norm(pixels-closest,axis=1)<=margin+1e-9):return True
        return False

    def record(self,frame_index):
        s=self.scenario;t=frame_index/self.fps
        return dict(contract='bastion.worldstate',schema_version=1,scenario_id=s['scenario_id'],epoch_utc=s['epoch_utc'],
            frame_index=frame_index,timestamp_s=t,fps=self.fps,world_frame='GCRF',dynamics=copy.deepcopy(s['dynamics']),
            producer=dict(name='bastion-gmat-R2026a',version='0.4.0',evidence_kind='simulated'),
            objects=[dict(instance_id=o['instance_id'],exists=True,state=copy.deepcopy(state)) for o,state in zip(s['objects'],self.states[:self.n])],
            observers=[dict(observer_id=o['observer_id'],state=copy.deepcopy(state)) for o,state in zip(s['observers'],self.states[self.n:])])

    def progress(self,status):
        wall=time.monotonic()-self.started
        atomic(self.output/'progress.json',dict(status=status,elapsed_s=self.elapsed,total_s=self.duration,wall_s=wall,
            observer_count=len(self.scenario['observers']),population=self.n,captures=self.capture_count,world_steps=self.steps,
            active_observers=sorted(self.active),monitored_observers=list(self.last_capture),
            simulation_seconds_per_wall_second=self.elapsed/wall if wall else 0,
            recording_complete=False,
            scope='conservative sphere and pixel-centre scheduler; dense equivalence and month coverage require validation'))
        if hasattr(self,'heartbeat_path'):
            atomic(self.heartbeat_path,dict(world_elapsed_s=self.elapsed,world_steps=self.steps))

    def __iter__(self):
        backend=GmatOrbits([('object',i,x,None) for i,x in enumerate(self.states)],self.scenario['epoch_utc'],self.scenario['dynamics']['gravity_mu_m3_s2'])
        end=round(self.duration*self.fps)-1;frame=0
        if end<0:raise ValueError('At least one world frame required')
        with (self.output/'worldstate.jsonl').open('w',encoding='utf-8') as world,(self.output/'camera-monitor.jsonl').open('w',encoding='utf-8') as monitor:
            try:
                while frame<=end:
                    if shutil.disk_usage(self.output).free<5*1024**3:raise RuntimeError('Less than 5 GiB free; no frames dropped')
                    self.elapsed=frame/self.fps
                    for entry,state in zip(self.entries,self.states):state['quaternion_body_to_world_xyzw']=spin(entry['initial_state'],self.elapsed)
                    dense=self.possible(0)
                    cameras=[o['observer_id'] for o in self.scenario['observers'] if frame==0 or dense[o['observer_id']] or o['observer_id'] in self.active]
                    record=self.record(frame)
                    self.history.append(record)
                    if cameras or self.elapsed-self.last_map_time>=60 or frame==end:
                        if self.elapsed-self.last_map_time>=60 or frame in (0,end):
                            world.write(json.dumps(record,separators=(',',':'))+'\n');world.flush();self.last_map_time=self.elapsed
                    monitor.write(json.dumps(dict(frame_index=frame,timestamp_s=self.elapsed,checked_observer_ids=[o['observer_id'] for o in self.scenario['observers']],capture_observers=cameras))+'\n')
                    monitor.flush()
                    for oid in cameras:
                        yield dict(record,_capture_observer_id=oid)
                        self.last_capture[oid]=frame;self.capture_count+=1
                        prior=self.pre_roll_requests.pop(oid,[])
                        for number,earlier in enumerate(prior):
                            yield dict(earlier,_capture_observer_id=oid,_retro_capture=True,_flush_original=number==len(prior)-1)
                            self.capture_count+=1
                    if frame==end:break
                    dt_frames=1
                    if not self.active and not cameras:
                        for seconds in (self.coarse,10,1):
                            candidate=min(end-frame,max(1,round(seconds*self.fps)))
                            if not any(self.possible(candidate/self.fps+.5).values()):
                                dt_frames=candidate;break
                    dt_frames=min(end-frame,dt_frames)
                    # Anchor to the integer frame grid; millions of additions
                    # of 1/FPS must not drift away from the declared epoch.
                    vectors=backend.step((frame+dt_frames)/self.fps-backend.time)
                    for state,vector in zip(self.states,vectors):state.update(position_m=vector[:3],velocity_m_s=vector[3:])
                    frame+=dt_frames;self.steps+=1
                    if self.steps%30==0:
                        self.progress('running')
                        atomic(self.output/'checkpoint.json',dict(frame_index=frame,states=self.states,captures=self.capture_count,
                            active_observers=sorted(self.active),resume_supported=False))
                self.progress('world_completed')
            except Exception:
                self.progress('failed');raise
