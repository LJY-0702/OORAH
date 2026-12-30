"""Measure star aperture flux in actual PNGs; exclude sensor/calibration claims."""
import argparse,json
from pathlib import Path
import numpy as np
from PIL import Image

p=argparse.ArgumentParser();p.add_argument('--event',type=Path,required=True);p.add_argument('--report',type=Path,required=True);a=p.parse_args()
rows=[json.loads(x) for x in (a.event/'annotations.jsonl').read_text().splitlines()]
first=rows[0];files=sorted((a.event/'environment/apparent').rglob('directions.npz'));directions=np.load(files[0])['apparent_direction_gcrs']
camera=first['inputs']['camera'];T=np.array(camera['T_camera_from_world_m']);K=np.array(camera['K']);cv=directions@T[:3,:3].T
uv=(cv@K.T);uv=uv[:,:2]/uv[:,2:3];indices=np.flatnonzero((cv[:,2]>0)&(uv[:,0]>700)&(uv[:,0]<1000)&(uv[:,1]>30)&(uv[:,1]<300))
flux=[]
for row in rows[:30]:
 image=np.asarray(Image.open(a.event/row['inputs']['rgb_file']).convert('RGB')).astype(float)
 c=row['inputs']['camera'];proj=directions[indices]@np.array(c['T_camera_from_world_m'])[:3,:3].T@np.array(c['K']).T;xy=proj[:,:2]/proj[:,2:3]
 flux.append([image[max(0,int(y)-3):int(y)+4,max(0,int(x)-3):int(x)+4].sum() for x,y in xy])
flux=np.array(flux);means=flux.mean(axis=0);keep=means>50;ratios=flux.std(axis=0)[keep]/means[keep]
report=dict(evidence_label='project-validated',frames=len(flux),aperture='7x7 projected catalogue rays, sky ROI x>700 y<300',stars_measured=int(keep.sum()),median_flux_cv=float(np.median(ratios)) if len(ratios) else None,max_flux_cv=float(ratios.max()) if len(ratios) else None,temporal_AA=False,physical_scintillation_not_modelled=True,scope='measured display variation; does not isolate all causes or measure sensor flux')
a.report.write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report))
