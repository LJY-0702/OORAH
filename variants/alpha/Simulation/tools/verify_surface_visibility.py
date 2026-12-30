"""Bounded actual-frame visibility check; thresholds are display acceptance only."""
import hashlib
import json
import math
from pathlib import Path
import statistics
import struct
import sys
import numpy as np
from PIL import Image
ROOT=Path(__file__).resolve().parents[1]
before=ROOT/'outputs/realistic-daylight-preview-final'
after=ROOT/'outputs/daylight-surface-star-input'
controls=ROOT/'BastionSim/Saved/Debug/surface-exposure'
rgb_relative='rendered/observer-1/frames/000000/rgb_000000.png'
old=Image.open(before/rgb_relative).convert('RGB')
new=Image.open(after/rgb_relative).convert('RGB')
long=Image.open(controls/'stars-extreme/rgb_000000.png').convert('RGB')
ocean_points=[(200,120),(260,120)]
cloud_points=[(120,800),(100,550)]
metrics=dict(ocean=[dict(xy=p,before=old.getpixel(p),after=new.getpixel(p)) for p in ocean_points],
             clouds=[dict(xy=p,before=old.getpixel(p),after=new.getpixel(p)) for p in cloud_points])
# This intentionally goes red on the rejected frame: chosen ocean patches
# must retain nonblack blue, while these cloud patches must stay unclipped.
def surface_gate(image):
    return all(image.getpixel(p)[2]>=12 for p in ocean_points) and all(max(image.getpixel(p))<250 for p in cloud_points)
old_dirs=np.load(before/'environment/apparent/observer-1/000000/directions.npz')
new_dirs=np.load(after/'environment/apparent/observer-1/000000/directions.npz')
same_directions=all(np.array_equal(old_dirs[k],new_dirs[k]) for k in ('hip','apparent_direction_gcrs'))
environment=json.loads((after/'environment.json').read_text())
stars_folder=after/'environment/apparent/observer-1/000000/render-stars'
blob=(stars_folder/'model.glb').read_bytes();size=struct.unpack_from('<I',blob,12)[0]
document=json.loads(blob[20:20+size])
factors=[m['pbrMetallicRoughness']['baseColorFactor'][0] for m in document['materials']]
stars=json.loads((stars_folder/'apparent-directions.json').read_text())['stars']
camera=json.loads((after/'annotations.jsonl').read_text().splitlines()[0])['inputs']['camera']
focal=camera['K'][0][0];transform=camera['T_camera_from_world_m']
peaks=[]
for star in stars:
    d=star['apparent_direction_gcrs'];cv=[sum(row[i]*d[i] for i in range(3)) for row in transform[:3]]
    x,y=[focal*cv[i]/cv[2]+camera['K'][i][2] for i in (0,1)]
    if not (900<x<1020 and 20<y<1000):continue
    center=[sum(long.getpixel((i,j)))/3 for j in range(int(y)-1,int(y)+2) for i in range(int(x)-1,int(x)+2)]
    ring=[sum(long.getpixel((int(x)+i,int(y)+j)))/3 for i,j in [(-5,0),(5,0),(0,-5),(0,5)]]
    contrast=max(center)-statistics.median(ring)
    if contrast>=5:peaks.append(dict(hip=star['hip'],projected_xy=[x,y],contrast_over_nearby_background=contrast))
mask=json.loads((after/'rendered/observer-1/frames/000000/manifest.json').read_text())['mask_palette_exact']
report=dict(evidence_label='project-validated',baseline_surface_gate=surface_gate(old),corrected_surface_gate=surface_gate(new),
    metrics=metrics,stellar_directions_exactly_unchanged=same_directions,star_count=len(new_dirs['hip']),
    stars_in_camera=environment['frames'][0]['astronomy']['stars_in_camera'],
    star_primitive_count=len(factors),minimum_nonzero_star_input=min(factors),maximum_star_input=max(factors),
    common_exposure_control=dict(daylight_ev=2,high_ev=20,high_ev_is_diagnostic_only=True,
        same_geometry_and_material_inputs=True,visible_star_peaks=peaks),mask_palette_exact=mask,
    rgb_files=dict(before=str(before/rgb_relative),after=str(after/rgb_relative),high_exposure=str(controls/'stars-extreme/rgb_000000.png')),
    source_reference=dict(url='https://nssdc.gsfc.nasa.gov/planetary/factsheet/sunfact.html',location='Bulk parameters: Visual magnitude V(1,0)=-26.74',
        application='V-magnitude flux law and polygon spot solid angle for approximate solar-relative star radiance'),
    limitations=['pixel gates establish this rejected-frame improvement, not agreement with a calibrated camera',
        'historical imagery as PBR colour; no calibrated ocean BRDF or spectral atmospheric radiometry',
        'V-band white point-spread discs; no photon noise, physical shutter integration or spectral sensor response',
        'EV20 diagnostic requires far more exposure and blows out Earth; not a training preset'])
report['passed']=not report['baseline_surface_gate'] and report['corrected_surface_gate'] and same_directions and min(factors)>0 and bool(peaks) and mask
(ROOT/'docs/validation/surface-visibility.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
print(json.dumps(dict(passed=report['passed'],baseline_passed=report['baseline_surface_gate'],corrected_passed=report['corrected_surface_gate'],
    min_star_input=min(factors),star_peaks=len(peaks),unchanged_directions=same_directions)))
if not report['passed']:raise SystemExit(1)
