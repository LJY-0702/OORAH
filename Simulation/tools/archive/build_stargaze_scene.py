"""Synthetic Walker-like LEO fleet, independently defined encounter orbits.

No target position/velocity is generated from camera pixels or screen offsets.
Stargaze is a workflow reference; these are not real Starlink ephemerides.
"""
import copy,json,math,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from adapter.geometry import cross,normalized,rotation
from dynamics.orbital_elements import basis,state_from_basis,quaternion_from_matrix
from contracts.validate import validate

def build():
    scene=json.loads((ROOT/'scenarios/persistent-p3-self-shadow.json').read_text(encoding='utf-8'))
    scene['scenario_id']='stargaze-inspired-50-10';mu=scene['dynamics']['gravity_mu_m3_s2'];radius=6378137+550000;n=math.sqrt(mu/radius**3)
    scene['model_packages'].append(dict(model_id='nasa-bennu-shaped',manifest='../model-packages/nasa-bennu-shaped/model.json'))
    old=scene['observers'][0];angle=math.atan2(old['initial_state']['position_m'][1],old['initial_state']['position_m'][0])+math.radians(50)
    fleet=[];elements=[];p0,q0=basis(math.radians(53),angle)
    for plane in range(5):
        raan=angle+plane*math.tau/5;p,q=basis(math.radians(53),raan);normal=cross(p,q)
        for slot in range(10):
            mean=slot*math.tau/10+plane*math.tau/50;r,v=state_from_basis(radius,0,mean,p,q,mu)
            radial=normalized(r);tangent=normalized(v);frame=[[tangent[i],normal[i],radial[i]] for i in range(3)]
            satellite=copy.deepcopy(old);satellite['observer_id']=f'satellite-{len(fleet)+1:02d}';satellite['body_model_id']='nasa-landsat7'
            satellite['initial_state']=dict(position_m=r,velocity_m_s=v,quaternion_body_to_world_xyzw=quaternion_from_matrix(frame),angular_velocity_body_rad_s=[0,n,0])
            satellite['camera']['body_from_camera']=dict(translation_m=[0,0,0],quaternion_xyzw=[0,0,0,1])
            satellite['camera']['horizontal_fov_deg']=30;satellite['camera']['pointing']=dict(mode='body_fixed');fleet.append(satellite)
            elements.append(dict(role='fleet',identity=satellite['observer_id'],a_m=radius,e=0,inclination_deg=53,raan_deg=math.degrees(raan),arg_periapsis_deg=0,mean_anomaly_rad=mean,
                orbital_speed_m_s=math.hypot(*v),p_hat=p,q_hat=q))
    scene['observers']=fleet;targets=[];normal0=cross(p0,q0)
    for j in range(10):
        # Crossing geometry is defined on the orbital shell, independently of
        # camera orientation. Every target has its own a/e/orbital plane/phase.
        pass_time=3+.55*j;nu=n*pass_time
        radial=[math.cos(nu)*p0[i]+math.sin(nu)*q0[i] for i in range(3)]
        tilt=math.radians(1.8+.6*j);turn=cross(radial,normal0)
        normal=[math.cos(tilt)*normal0[i]+math.sin(tilt)*turn[i] for i in range(3)];tangent=cross(normal,radial)
        e=.001+.0016*j;peri=radius+2000+150*j;a=peri/(1-e);mean=-math.sqrt(mu/a**3)*pass_time
        r,v=state_from_basis(a,e,mean,radial,tangent,mu)
        identity=10001+j
        targets.append(dict(instance_id=identity,model_id='nasa-bennu-shaped' if j%3==0 else 'nasa-landsat7',required=True,
            initial_state=dict(position_m=r,velocity_m_s=v,quaternion_body_to_world_xyzw=[0,0,0,1],angular_velocity_body_rad_s=[.1,.05,.03])))
        node=normalized([-normal[1],normal[0],0]);incl=math.acos(max(-1,min(1,normal[2])));arg=math.atan2(sum(radial[i]*cross(normal,node)[i] for i in range(3)),sum(radial[i]*node[i] for i in range(3)))
        elements.append(dict(role='unknown_target',identity=identity,a_m=a,e=e,inclination_deg=math.degrees(incl),raan_deg=math.degrees(math.atan2(node[1],node[0])),
            arg_periapsis_deg=math.degrees(arg),mean_anomaly_rad=mean,periapsis_altitude_m=peri-6378137,apoapsis_altitude_m=a*(1+e)-6378137,
            orbital_speed_m_s=math.hypot(*v),planned_orbital_crossing_time_s=pass_time,p_hat=radial,q_hat=tangent))
    scene['objects']=targets
    scene['environment']['star_display'].update(normalization='schematic',gain=20)
    scene['dynamics']['approximations'].append('Synthetic Walker-like 5-plane/10-slot 550km fleet; ten independent elliptic encounter orbits, not real Starlink ephemerides')
    validate(scene,'stargaze scene',ROOT/'scenarios',True)
    destination=ROOT/'scenarios/stargaze-inspired-50-10.json';destination.write_text(json.dumps(scene,indent=2)+'\n',encoding='utf-8')
    (ROOT/'scenarios/stargaze-orbital-elements.json').write_text(json.dumps(dict(units='SI/radians except named deg fields',frame='GCRF',mu_m3_s2=mu,
        workflow_reference='https://docs.space-safety.starlink.com/docs/tutorial-basics/stargaze/',source_kind='synthetic orbital assumptions',bodies=elements),indent=2)+'\n',encoding='utf-8')
    return destination

if __name__=='__main__':print(build())
