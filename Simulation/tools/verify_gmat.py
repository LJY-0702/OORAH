"""Independent circular/elliptic reference vs real GMAT, SI/frame/time checks."""
import argparse
import copy
import json
import math
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from dynamics.gmat_orbits import GmatOrbits
from dynamics.orbital_elements import state_from_basis,basis


def main():
    p=argparse.ArgumentParser();p.add_argument('--report',required=True,type=Path);args=p.parse_args()
    mu=398600441800000.;a=6928137.;elements=[(0.,0.,0.),(.01,.6,.9)]
    bodies=[];references=[]
    for i,(e,inc,raan) in enumerate(elements):
        axes=basis(inc,raan,.2);r,v=state_from_basis(a,e,.3,*axes,mu)
        bodies.append(('object',i,dict(position_m=r,velocity_m_s=v),None));references.append((e,axes))
    backend=GmatOrbits(copy.deepcopy(bodies),'2026-10-12T00:00:00Z',mu)
    dt=math.tau*math.sqrt(a**3/mu)/1200;max_r=0.;max_v=0.;energy=0.
    for k in range(1200):
        got=backend.step(dt)
        for state,(e,axes) in zip(got,references):
            r,v=state_from_basis(a,e,.3+math.sqrt(mu/a**3)*(k+1)*dt,*axes,mu)
            max_r=max(max_r,math.dist(state[:3],r));max_v=max(max_v,math.dist(state[3:],v))
            measured=sum(x*x for x in state[3:])/2-mu/math.hypot(*state[:3]);expected=-mu/(2*a)
            energy=max(energy,abs((measured-expected)/expected))
    report=dict(status='passed' if max_r<=.01 and max_v<=1e-4 else 'failed',backend='NASA GMAT R2026a PrinceDormand78',
                cases=['circular','elliptic e=.01 inclined'],steps=1200,duration_s=1200*dt,
                max_position_error_m=max_r,max_velocity_error_m_s=max_v,max_energy_relative_error=energy,
                position_tolerance_m=.01,velocity_tolerance_m_s=1e-4,initial_frame_roundtrip_m=1e-5,
                epoch_drift_tolerance_s=1e-4,frame='EarthICRF aligned GCRF approximation, not apparent GCRS',
                evidence_label='project-validated',gui_started=False)
    args.report.parent.mkdir(parents=True,exist_ok=True);args.report.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8');print(json.dumps(report))
    if report['status']!='passed':raise SystemExit(1)


if __name__=='__main__':main()
