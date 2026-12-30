"""Seeded orbital populations, one unknown model per world; no screen offsets."""
import argparse,copy,json,math,os,random,sys
from pathlib import Path
import numpy as np
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from dynamics.orbital_elements import basis,state_from_basis
from contracts.validate import validate


def build(output,count=500,seed=7,years=5,encounter_fraction=.2):
    if not 500<=count<=30000:raise ValueError('Population must be 500..30000 per world')
    if years<=0:raise ValueError('Years must be positive')
    if not 0<=encounter_fraction<=1:raise ValueError('Encounter fraction must be 0..1')
    output.mkdir(parents=True,exist_ok=False)
    base=json.loads((ROOT/'scenarios/stargaze-gmat-50-10.json').read_text())
    models=['nasa-landsat7','nasa-bennu-shaped'];worlds=[]
    for world_index,model in enumerate(models):
        rng=random.Random(seed+world_index);s=copy.deepcopy(base);s['scenario_id']=f'population-{model}-{seed+world_index}-encounter-mixture';s['seed']=seed+world_index
        s['duration_s']=10 # Bounded render fixture, not the campaign's five-year clock.
        for package in s['model_packages']:
            old=(ROOT/'scenarios'/package['manifest']).resolve();package['manifest']=os.path.relpath(old,output).replace('\\','/')
        for field in ['earth_manifest','starfield_manifest','moon_manifest']:
            s['environment'][field]=os.path.relpath((ROOT/'scenarios'/s['environment'][field]).resolve(),output).replace('\\','/')
        model_ref=next(x for x in s['model_packages'] if x['model_id']==model)
        inertia=np.array(json.loads((output/model_ref['manifest']).read_text())['inertia_kg_m2']);_,axes=np.linalg.eigh(inertia)
        bodies=[];elements=[];mu=s['dynamics']['gravity_mu_m3_s2']
        for i in range(count):
            # Half broad population, half near constellation orbital planes;
            # density bias is explicit. Still generate only from orbital elements.
            host=s['observers'][i%50]['initial_state'];pos=host['position_m'];vel=host['velocity_m_s'];normal=np.cross(pos,vel);normal/=np.linalg.norm(normal)
            host_inc=math.acos(float(normal[2]));host_node=math.atan2(float(normal[0]),float(-normal[1]))
            near=i%2==0
            inc=host_inc+rng.uniform(-.025,.025) if near else math.acos(rng.uniform(-1,1))
            node=host_node+rng.uniform(-.025,.025) if near else rng.uniform(0,math.tau)
            e=rng.uniform(0,.005) if near else rng.uniform(0,.04)
            peri=6378137+rng.uniform(551000,565000) if near else 6378137+rng.uniform(500000,1200000)
            a=peri/(1-e);argp=rng.uniform(0,math.tau);mean=rng.uniform(0,math.tau)
            p,q=basis(inc,node,argp);r,v=state_from_basis(a,e,mean,p,q,mu)
            conditioned=i<round(count*encounter_fraction)
            encounter_time=None
            if conditioned:
                # Physical orbit-conditioned positives, never pixel coordinates:
                # choose a host's orbital radial at a random encounter epoch,
                # then randomize pericentre separation and crossing-plane tilt.
                encounter_time=rng.uniform(60,3600);host_radius=math.hypot(*pos);host_n=math.sqrt(mu/host_radius**3)
                radial=np.array(pos)/host_radius*math.cos(host_n*encounter_time)+np.array(vel)/math.hypot(*vel)*math.sin(host_n*encounter_time)
                tilt=rng.uniform(-.08,.08);target_normal=normal*math.cos(tilt)+np.cross(radial,normal)*math.sin(tilt);tangent=np.cross(target_normal,radial)
                peri=host_radius+rng.uniform(100,800);e=rng.uniform(.0005,.01);a=peri/(1-e);mean=-math.sqrt(mu/a**3)*encounter_time
                p,q=radial.tolist(),tangent.tolist();r,v=state_from_basis(a,e,mean,p,q,mu)
                inc=math.acos(float(target_normal[2]));node=math.atan2(float(target_normal[0]),float(-target_normal[1]));line=np.array([math.cos(node),math.sin(node),0]);argp=math.atan2(float(np.dot(radial,np.cross(target_normal,line))),float(np.dot(radial,line)))
            quat=[rng.gauss(0,1) for _ in range(4)];norm=math.hypot(*quat);quat=[x/norm for x in quat]
            principal=rng.randrange(3);rate=rng.uniform(-.3,.3);omega=(axes[:,principal]*rate).tolist();identity=10001+i
            bodies.append(dict(instance_id=identity,model_id=model,required=True,initial_state=dict(position_m=r,velocity_m_s=v,quaternion_body_to_world_xyzw=quat,angular_velocity_body_rad_s=omega)))
            elements.append(dict(instance_id=identity,a_m=a,e=e,inclination_rad=inc,raan_rad=node,argp_rad=argp,mean_anomaly_rad=mean,principal_axis=principal,spin_rate_rad_s=rate,near_fleet_distribution=near,orbit_conditioned_encounter=conditioned,encounter_epoch_s=encounter_time))
        s['objects']=bodies
        validate(s,'large population scenario',output,True)
        path=output/f'world-{world_index+1:02d}.json';path.write_text(json.dumps(s,separators=(',',':'))+'\n',encoding='utf-8')
        (output/f'world-{world_index+1:02d}-elements.json').write_text(json.dumps(elements,separators=(',',':'))+'\n',encoding='utf-8')
        worlds.append(dict(world_id=s['scenario_id'],scenario=path.name,target_model_id=model,population=count,seed=seed+world_index,status='configured_not_simulated'))
    manifest=dict(contract='bastion.population_campaign',schema_version=1,epoch_utc=base['epoch_utc'],duration_s=years*365.25*86400,years_julian=years,
        observer_count=50,worlds=worlds,status='configured_not_simulated',orbit_backend='GMAT_PrinceDormand78',recording='image-based background residual, masks/truth evaluation only',
        sampling_policy='coarse orbital monitor plus conservative swept bounds and fine event rendering; full recall not yet validated',
        distribution=f'{encounter_fraction:.0%} random physically conditioned orbital encounters (100..800m pericentre separation, 60..3600s epoch); remaining mixed isotropic/near-fleet planes with uniform phase; no screen placements',
        dynamics_scope='Earth point-mass baseline; five-year physical fidelity not validated; no drag/J2/collisions',
        remaining_gates=['swept event scheduler and checkpoint/resume','render subset mapping <=255 plus all relevant occluders','validated image trigger and no-event control','five-year coverage and resources'],
        planned_completed_years=0)
    (output/'campaign.json').write_text(json.dumps(manifest,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(dict(status=manifest['status'],worlds=2,objects_per_world=count,campaign_years=years,output=str(output))))


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True);p.add_argument('--count',type=int,default=500);p.add_argument('--seed',type=int,default=7);p.add_argument('--years',type=float,default=5);p.add_argument('--encounter-fraction',type=float,default=.2);a=p.parse_args();build(a.output,a.count,a.seed,a.years,a.encounter_fraction)
